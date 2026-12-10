"""opencode adapter — ~/.config/opencode/opencode.json.

The file is JSONC (the real one may contain comments / trailing commas); it is read
with ``load_jsonc`` and rewritten as plain JSON only when something actually changes.

Provider blocks are keyed by ``Endpoint.opencode_id`` (``argo``, ``alcf-inference-<cluster>``,
``asksage-openai``, ``asksage-anthropic``). Any other provider (openrouter, telnyx, …)
is never touched. The top-level provider map is ``providers`` in some real files and
``provider`` in the upstream docs: whichever exists is used (default ``provider``).

- ``render(None)`` (sync): add recommended, tool-capable catalog models missing from
  managed provider blocks, creating a block when its backend has syncable models in the
  catalog (so a fresh config is populated on first sync); only when the file is absent,
  set the default to a model added by sync, ordered by priority (missing last), then
  provider id and model id. Existing configs and entries are left untouched; models no
  longer in the catalog are recorded in ``last_removed`` and deleted with
  ``prune=True``; managed entries known but not sync-eligible are deleted with
  ``prune_nonrecommended=True``.
- ``render(sel)`` (swap): ensure the provider block + model entry exist, then set the
  top-level ``model = "<provider-id>/<model>"``. Secrets are never inlined (``{env:VAR}``);
  Argo's "token" is the ANL username, as in the user's existing config.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..providers.endpoints import ENDPOINTS, Endpoint, endpoint_by_opencode_id, endpoint_for
from ..utils.fs import loads_jsonc
from .base import (
    NOTE_NO_MODELS,
    NOTE_NO_SYNCABLE,
    NOTE_NO_USERNAME,
    IncompatibleSelection,
    JsonHarnessBase,
    Selection,
    TestResult,
    is_syncable_model,
)

if TYPE_CHECKING:
    from ..data.catalog import Catalog
    from ..providers.base import ModelInfo


def _protocols(m: ModelInfo) -> list[str]:
    md = m.metadata or {}
    protos = md.get("protocols") or md.get("api_protocols")
    if isinstance(protos, (list, tuple)):
        return [str(p) for p in protos]
    if m.variant in ("openai", "anthropic"):
        return [m.variant]
    for suffix in ("openai", "anthropic"):
        if m.provider == f"asksage-{suffix}":
            return [suffix]
    return ["openai"]


def _backend_of(m: ModelInfo) -> str:
    return m.provider.split("-", 1)[0]


def _belongs(m: ModelInfo, ep: Endpoint) -> bool:
    if _backend_of(m) != ep.backend:
        return False
    if ep.backend == "alcf":
        return _belongs_cluster(m, ep.cluster)
    if ep.backend == "asksage":
        return ep.protocol in _protocols(m)
    return True


def _model_entry(m: ModelInfo | None, model_id: str) -> dict:
    vision = bool(m and m.supports_vision)
    return {
        "name": (m.display_name if m else None) or model_id,
        "capabilities": {"input": ["text", "image"] if vision else ["text"], "output": ["text"]},
    }


def _provider_label(ep: Endpoint) -> str:
    if ep.backend == "argo":
        return "Argo"
    if ep.backend == "alcf":
        return f"ALCF {(ep.cluster or '').capitalize()}".strip()
    return f"AskSage ({'Anthropic' if ep.protocol == 'anthropic' else 'OpenAI'})"


def _argo_username() -> str | None:
    try:
        from ..config import load_settings

        name = load_settings().argo_username
        if name:
            return name
    except Exception:  # noqa: BLE001, S110 - fall back to token resolution
        pass
    from ..utils.secrets import resolve_token

    return resolve_token("argo")


class OpenCodeHarness(JsonHarnessBase):
    name = "opencode"
    binary = "opencode"

    def __init__(self, prune: bool = False, force: bool = False, prune_nonrecommended: bool = False) -> None:
        self.prune = prune
        self.force = force
        self.prune_nonrecommended = prune_nonrecommended
        self.last_removed: list[str] = []
        self.last_notes: list[tuple[str, str | None, str]] = []

    @property
    def config_path(self) -> Path:
        return Path.home() / ".config" / "opencode" / "opencode.json"

    def _read(self) -> dict:
        path = self.config_path
        if not path.exists():
            return {}
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            return {}
        try:
            data = loads_jsonc(text)
        except ValueError as e:
            raise ValueError(f"invalid JSON in {path}: {e}") from e
        if not isinstance(data, dict):
            raise ValueError(f"expected a JSON object at top level of {path}")  # noqa: TRY004
        return data

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _providers_key(data: dict) -> str:
        if "providers" in data:
            return "providers"
        return "provider"

    @staticmethod
    def _new_provider_block(ep: Endpoint) -> dict:
        block: dict[str, Any] = {"package": ep.opencode_package, "name": _provider_label(ep)}
        if ep.backend == "argo":
            username = _argo_username()
            if not username:
                raise IncompatibleSelection(
                    "Argo username unknown; run `argopinion connect argo` first."
                )
            block["settings"] = {"baseURL": ep.opencode_base}
            block["headers"] = {"Authorization": f"Bearer {username}"}
        else:
            if ep.backend == "alcf" and ep.env_var:
                block["env"] = [ep.env_var]
            settings: dict[str, Any] = {"baseURL": ep.opencode_base}
            if ep.env_var:
                settings["apiKey"] = f"{{env:{ep.env_var}}}"
            block["settings"] = settings
        block["models"] = {}
        return block

    # -- contract ---------------------------------------------------------
    def current(self) -> Selection | None:
        try:
            data = self._read()
        except Exception:  # noqa: BLE001
            return None
        model = data.get("model")
        if not isinstance(model, str) or "/" not in model:
            return None
        pid, mid = model.split("/", 1)
        ep = endpoint_by_opencode_id(pid)
        if ep is None:
            return None
        return Selection(backend=ep.backend, model=mid, cluster=ep.cluster)

    def render(self, sel: Selection | None, catalog: Catalog) -> dict:
        data = copy.deepcopy(self._read())
        key = self._providers_key(data)
        for candidate in ("providers", "provider"):
            if candidate in data and not isinstance(data[candidate], dict):
                raise ValueError(
                    f"expected {candidate!r} in {self.config_path} to be a JSON object, "
                    f"got {type(data[candidate]).__name__}"
                )
        providers = data.get(key, {})
        models = catalog.all_models()
        self.last_removed = []
        self.last_notes = []

        if sel is None:
            initial_config = not self.config_path.exists()
            candidates: list[tuple[bool, int, str, str]] = []
            for ep in ENDPOINTS.values():
                matching = [m for m in models if _belongs(m, ep)]
                if not matching:
                    self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_MODELS))
                    continue
                block = providers.get(ep.opencode_id)
                if not isinstance(block, dict):
                    if not any(is_syncable_model(m) for m in matching):
                        self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_SYNCABLE))
                        continue
                    try:
                        block = self._new_provider_block(ep)
                    except IncompatibleSelection:
                        self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_USERNAME))
                        continue  # e.g. Argo username unknown: nothing sensible to write
                    providers[ep.opencode_id] = block
                cat = {m.id: m for m in matching}
                syncable = {m.id for m in matching if is_syncable_model(m)}
                existing = block.get("models")
                if not isinstance(existing, dict):
                    existing = {}
                for mid, m in cat.items():
                    if mid in syncable and mid not in existing:
                        existing[mid] = _model_entry(m, mid)
                        if initial_config:
                            candidates.append((m.priority is None, m.priority or 0, ep.opencode_id, mid))
                for mid in list(existing):
                    if mid not in cat:
                        self.last_removed.append(f"{ep.opencode_id}/{mid}")
                        if self.prune:
                            del existing[mid]
                        continue
                    if mid not in syncable and self.prune_nonrecommended:
                        self.last_removed.append(f"{ep.opencode_id}/{mid}")
                        del existing[mid]
                block["models"] = existing
            if providers or key in data:
                data[key] = providers
            if candidates:
                _, _, provider_id, model_id = min(candidates)
                data["model"] = f"{provider_id}/{model_id}"
            return data

        # swap
        backend_models = [m for m in models if _backend_of(m) == sel.backend
                          and (sel.backend != "alcf" or _belongs_cluster(m, sel.cluster))]
        info = next((m for m in backend_models if m.id == sel.model), None)
        if info is None and not self.force:
            raise IncompatibleSelection(
                f"Model {sel.model!r} not in catalog for {sel.backend}"
                f"{'/' + sel.cluster if sel.cluster else ''}; use --force to override."
            )
        protocol = "openai"
        if sel.backend == "asksage" and info is not None and "openai" not in _protocols(info):
            protocol = "anthropic"
        try:
            ep = endpoint_for(sel.backend, sel.cluster, protocol=protocol)
        except ValueError as e:
            raise IncompatibleSelection(str(e)) from e
        block = providers.get(ep.opencode_id)
        if not isinstance(block, dict):
            block = self._new_provider_block(ep)
            providers[ep.opencode_id] = block
        if not isinstance(block.get("models"), dict):
            block["models"] = {}
        if sel.model not in block["models"]:
            block["models"][sel.model] = _model_entry(info, sel.model)
        data[key] = providers
        data["model"] = f"{ep.opencode_id}/{sel.model}"
        return data

    def check_warnings(self, catalog: Catalog) -> list[str]:
        try:
            data = self._read()
        except Exception:  # noqa: BLE001
            return []
        providers = data.get(self._providers_key(data), {})
        if not isinstance(providers, dict):
            return []
        models = catalog.all_models()
        warnings: list[str] = []
        for ep in ENDPOINTS.values():
            block = providers.get(ep.opencode_id)
            existing = block.get("models") if isinstance(block, dict) else None
            if not isinstance(existing, dict):
                continue
            matching = {m.id: m for m in models if _belongs(m, ep)}
            stale = [mid for mid in existing if mid in matching and not is_syncable_model(matching[mid])]
            if stale and not self.prune_nonrecommended:
                warnings.append(
                    f"{self.name} ({ep.opencode_id}): {len(stale)} managed model(s) are not recommended/tool-capable; "
                    "use --prune-nonrecommended to remove them"
                )
        return warnings

    def removed_models(self, catalog: Catalog) -> list[str]:
        self.render(None, catalog)
        return list(self.last_removed)

    def test_call(self) -> TestResult:
        from ..services.probe import probe_anthropic, probe_openai
        from ..utils.secrets import resolve_token

        sel = self.current()
        if sel is None:
            return TestResult(self.name, False, detail="no argopinion-managed model configured")
        data = self._read()
        pid = str(data.get("model", "")).split("/", 1)[0]
        ep = endpoint_by_opencode_id(pid)
        if ep is None:
            return TestResult(self.name, False, detail=f"unknown provider {pid!r}")
        token = resolve_token(ep.backend)  # type: ignore[arg-type]
        if ep.protocol == "anthropic":
            base = ep.opencode_base.rstrip("/")
            base = base.removesuffix("/v1")
            return probe_anthropic(base, token, sel.model, auth_style=ep.auth_style,
                                   harness=self.name, backend=ep.backend)
        return probe_openai(ep.opencode_base, token, sel.model, auth_style=ep.auth_style,
                            harness=self.name, backend=ep.backend)


def _belongs_cluster(m: ModelInfo, cluster: str | None) -> bool:
    c = m.cluster or (m.provider.split("-", 1)[1] if "-" in m.provider else None)
    return c == cluster
