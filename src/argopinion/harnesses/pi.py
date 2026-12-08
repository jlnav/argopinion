"""pi.dev adapter — ``~/.pi/agent/models.json``.

Manages ``models.json`` in the pi agent directory (``~/.pi/agent`` or
``$PI_CODING_AGENT_DIR``). Each provider is keyed by ``Endpoint.opencode_id``
(``argo``, ``alcf-inference-<cluster>``, ``asksage-openai``,
``asksage-anthropic``) — the same managed set as the maki/opencode adapters.
Unmanaged providers (openrouter, etc.) are never touched.

File is JSONC (comments/trailing commas allowed) and is rewritten as plain JSON
only when something actually changes. ``providers`` holds the provider map; the
top-level ``$schema`` is preserved when present.

- ``render(None)`` (sync): add recommended, tool-capable catalog models missing
  from managed provider blocks (created if the backend has syncable models); existing entries untouched;
  models no longer in catalog are recorded in ``last_removed`` and deleted with
  ``prune=True``; managed entries not sync-eligible are deleted with
  ``prune_nonrecommended=True``.
- ``render(sel)`` (swap): ensure the provider block + model entry exist in
  ``models.json``. pi's startup default lives in a second file, so ``preview()`` and
  ``sync()`` also compute ``settings.json`` ``defaultProvider``/``defaultModel`` and
  include both files in the diff. Each file is written (with its own backup) only if
  it changed, so a swap whose model entry already exists still updates the default.
  ``config_paths`` lists both files; ``SyncResult.extra_writes`` carries the second
  write so Undo restores both. Sync-all never touches ``settings.json``. Secrets are
  never inlined (``!argopinion secret get <backend>``).

Direct OpenAI-compatible wiring is used (not the LiteLLM proxy).
"""

from __future__ import annotations

import copy
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..providers.endpoints import ENDPOINTS, Endpoint, endpoint_by_opencode_id, endpoint_for
from ..utils.fs import atomic_write, loads_jsonc, unified_diff
from .base import (
    NOTE_NO_MODELS,
    NOTE_NO_SYNCABLE,
    NOTE_NO_USERNAME,
    HarnessStatus,
    IncompatibleSelection,
    JsonHarnessBase,
    Selection,
    SyncResult,
    TestResult,
    is_syncable_model,
    redact_diff,
)

if TYPE_CHECKING:
    from ..data.catalog import Catalog
    from ..providers.base import ModelInfo


def _pi_agent_dir() -> Path:
    env = os.environ.get("PI_CODING_AGENT_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".pi" / "agent"


def _models_path() -> Path:
    return _pi_agent_dir() / "models.json"


def _settings_path() -> Path:
    return _pi_agent_dir() / "settings.json"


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


def _belongs_cluster(m: ModelInfo, cluster: str | None) -> bool:
    c = m.cluster or (m.provider.split("-", 1)[1] if "-" in m.provider else None)
    return c == cluster


def _belongs(m: ModelInfo, ep: Endpoint) -> bool:
    if _backend_of(m) != ep.backend:
        return False
    if ep.backend == "alcf":
        return _belongs_cluster(m, ep.cluster)
    if ep.backend == "asksage":
        return ep.protocol in _protocols(m)
    return True


def _api_for(ep: Endpoint) -> str:
    if ep.protocol == "anthropic":
        return "anthropic-messages"
    return "openai-completions"


def _base_url_for(ep: Endpoint) -> str:
    if ep.protocol == "anthropic":
        return ep.anthropic_base or ep.opencode_base
    return ep.openai_base or ep.opencode_base


def _provider_label(ep: Endpoint) -> str:
    if ep.backend == "argo":
        return "Argo"
    if ep.backend == "alcf":
        return f"ALCF {(ep.cluster or '').capitalize()}".strip()
    if ep.opencode_id == "asksage-openai":
        return "AskSage OpenAI"
    if ep.opencode_id == "asksage-anthropic":
        return "AskSage Anthropic"
    return ep.opencode_id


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


def _api_key_for(ep: Endpoint) -> str:
    exe = shutil.which("argopinion") or str(Path(sys.argv[0]).resolve())
    return f"!{exe} secret get {ep.backend}"


def _model_entry(m: ModelInfo | None, model_id: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": model_id}
    if m is not None:
        if m.display_name and m.display_name != model_id:
            entry["name"] = m.display_name
        if m.context_length:
            entry["contextWindow"] = m.context_length
        if m.supports_vision:
            entry["input"] = ["text", "image"]
        if m.metadata and m.metadata.get("reasoning"):
            entry["reasoning"] = True
    return entry


class PiHarness(JsonHarnessBase):
    name = "pi"
    binary = "pi"

    def __init__(self, prune: bool = False, force: bool = False, prune_nonrecommended: bool = False) -> None:
        self.prune = prune
        self.force = force
        self.prune_nonrecommended = prune_nonrecommended
        self.last_removed: list[str] = []
        self.last_notes: list[tuple[str, str | None, str]] = []

    @property
    def config_path(self) -> Path:
        return _models_path()

    @property
    def config_paths(self) -> list[Path]:
        return [self.config_path, _settings_path()]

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

    def _read_settings(self) -> dict:
        path = _settings_path()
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

    @staticmethod
    def _new_provider_block(ep: Endpoint) -> dict[str, Any]:
        block: dict[str, Any] = {
            "name": _provider_label(ep),
            "baseUrl": _base_url_for(ep),
            "api": _api_for(ep),
            "apiKey": _api_key_for(ep),
        }
        if ep.backend == "argo" and not _argo_username():
            raise IncompatibleSelection("Argo username unknown; run `argopinion connect argo` first.")
        block["models"] = []
        return block

    def detect(self) -> HarnessStatus:
        path = self.config_path
        agent_dir = _pi_agent_dir()
        installed = agent_dir.is_dir() or bool(self.binary and shutil.which(self.binary))
        error = None
        if path.exists():
            try:
                self._read()
            except Exception as e:  # noqa: BLE001
                error = f"parse error: {e}"
        # also surface settings.json parse errors
        if error is None and _settings_path().exists():
            try:
                self._read_settings()
            except Exception as e:  # noqa: BLE001
                error = f"parse error: {e}"
        return HarnessStatus(self.name, installed, path.exists(), self.config_paths, error)

    def current(self) -> Selection | None:
        self._current_endpoint = None  # type: ignore[attr-defined]
        ep = self._endpoint_from_settings()
        if ep is None:
            return None
        try:
            model_id = self._read_settings().get("defaultModel")
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(model_id, str) or not model_id:
            return None
        self._current_endpoint = ep  # type: ignore[attr-defined]
        return Selection(backend=ep.backend, model=model_id, cluster=ep.cluster)

    def _endpoint_from_settings(self) -> Endpoint | None:
        try:
            provider_id = self._read_settings().get("defaultProvider")
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(provider_id, str) or not provider_id:
            return None
        return endpoint_by_opencode_id(provider_id)

    def render(self, sel: Selection | None, catalog: Catalog) -> dict:
        data = copy.deepcopy(self._read())
        providers = data.get("providers")
        if providers is not None and not isinstance(providers, dict):
            raise ValueError(f"expected 'providers' in {self.config_path} to be a JSON object, got {type(providers).__name__}")
        if providers is None:
            providers = {}
        models = catalog.all_models()
        self.last_removed = []
        self.last_notes = []

        if sel is None:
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
                        continue
                    providers[ep.opencode_id] = block
                cat = {m.id: m for m in matching}
                syncable = {m.id for m in matching if is_syncable_model(m)}
                existing = block.get("models")
                if not isinstance(existing, list):
                    existing = []
                    block["models"] = existing
                existing_ids = {e.get("id") for e in existing if isinstance(e, dict) and isinstance(e.get("id"), str)}
                for model_id, m in cat.items():
                    if model_id in syncable and model_id not in existing_ids:
                        existing.append(_model_entry(m, model_id))
                        existing_ids.add(model_id)
                for entry in list(existing):
                    mid: str | None = entry.get("id") if isinstance(entry, dict) else None
                    if not isinstance(mid, str):
                        continue
                    if mid not in cat:
                        self.last_removed.append(f"{ep.opencode_id}/{mid}")
                        if self.prune:
                            existing.remove(entry)
                        continue
                    if mid not in syncable and self.prune_nonrecommended:
                        self.last_removed.append(f"{ep.opencode_id}/{mid}")
                        existing.remove(entry)
                # preserve block even if empty
            if providers or "providers" in data:
                data["providers"] = providers
            return data

        # swap
        ep, info = self._resolve_swap(sel, models)
        block = providers.get(ep.opencode_id)
        if not isinstance(block, dict):
            block = self._new_provider_block(ep)
            providers[ep.opencode_id] = block
        models_list = block.get("models")
        if not isinstance(models_list, list):
            models_list = []
            block["models"] = models_list
        if not any(isinstance(e, dict) and e.get("id") == sel.model for e in models_list):
            models_list.append(_model_entry(info, sel.model))
        data["providers"] = providers
        return data

    def _resolve_swap(self, sel: Selection, models: list[ModelInfo]) -> tuple[Endpoint, ModelInfo | None]:
        backend_models = [
            m for m in models
            if _backend_of(m) == sel.backend and (sel.backend != "alcf" or _belongs_cluster(m, sel.cluster))
        ]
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
            return endpoint_for(sel.backend, sel.cluster, protocol=protocol), info
        except ValueError as e:
            raise IncompatibleSelection(str(e)) from e

    def _raw_settings(self) -> str:
        path = _settings_path()
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def _new_settings_text(self, sel: Selection, catalog: Catalog) -> str:
        ep, _ = self._resolve_swap(sel, catalog.all_models())
        existing = self._read_settings()
        raw = self._raw_settings()
        if existing.get("defaultProvider") == ep.opencode_id and existing.get("defaultModel") == sel.model:
            return raw
        updated = copy.deepcopy(existing)
        updated["defaultProvider"] = ep.opencode_id
        updated["defaultModel"] = sel.model
        return self._dump(updated, raw)

    def preview(self, sel: Selection | None, catalog: Catalog) -> str:
        diff = super().preview(sel, catalog)
        if sel is None:
            return diff
        settings_diff = redact_diff(
            unified_diff(self._raw_settings(), self._new_settings_text(sel, catalog), _settings_path())
        )
        return diff + settings_diff

    def sync(self, sel: Selection | None, catalog: Catalog, dry_run: bool = False) -> SyncResult:
        if sel is None:
            return super().sync(sel, catalog, dry_run=dry_run)
        files = [
            (self.config_path, self._raw(), self._new_text(sel, catalog)),
            (_settings_path(), self._raw_settings(), self._new_settings_text(sel, catalog)),
        ]
        changed = [(path, old, new) for path, old, new in files if old != new]
        diff = "".join(redact_diff(unified_diff(old, new, path)) for path, old, new in changed)
        if not changed:
            return SyncResult(self.name, updated=False)
        if dry_run:
            return SyncResult(self.name, updated=False, diff=diff)
        writes: list[tuple[Path, Path | None]] = []
        error: str | None = None
        for path, _old, new in changed:
            try:
                writes.append((path, atomic_write(path, new, backup=True)))
            except Exception as e:  # noqa: BLE001
                error = f"{path.name}: {e}"
                break
        if not writes:
            return SyncResult(self.name, updated=False, diff=diff, error=error)
        (first_path, first_backup), extra = writes[0], writes[1:]
        return SyncResult(
            self.name, updated=True, backup_path=first_backup, diff=diff, written_path=first_path,
            error=error, extra_writes=extra,
        )

    def check_warnings(self, catalog: Catalog) -> list[str]:
        try:
            data = self._read()
        except Exception:  # noqa: BLE001
            return []
        providers = data.get("providers", {})
        if not isinstance(providers, dict):
            return []
        models = catalog.all_models()
        warnings: list[str] = []
        for ep in ENDPOINTS.values():
            block = providers.get(ep.opencode_id)
            existing = block.get("models") if isinstance(block, dict) else None
            if not isinstance(existing, list):
                continue
            matching = {m.id: m for m in models if _belongs(m, ep)}
            stale = [e.get("id") for e in existing if isinstance(e, dict) and isinstance(e.get("id"), str) and e.get("id") in matching and not is_syncable_model(matching[e.get("id")])]  # type: ignore[index]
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
        endpoint: Endpoint | None = getattr(self, "_current_endpoint", None)
        if sel is None:
            try:
                data = self._read()
                providers = data.get("providers", {}) if isinstance(data.get("providers"), dict) else {}
                for ep in ENDPOINTS.values():
                    block = providers.get(ep.opencode_id)
                    if not isinstance(block, dict):
                        continue
                    ml = block.get("models")
                    if isinstance(ml, list) and ml:
                        first = next((e.get("id") for e in ml if isinstance(e, dict) and isinstance(e.get("id"), str)), None)
                        if first:
                            sel = Selection(backend=ep.backend, model=first, cluster=ep.cluster)
                            endpoint = ep
                            break
            except Exception:  # noqa: BLE001, S110
                pass
            if sel is None:
                return TestResult(self.name, False, detail="no argopinion-managed model configured")
        if endpoint is None:
            endpoint = self._endpoint_from_settings()
        if endpoint is None:
            return TestResult(self.name, False, detail="could not resolve provider for configured default")
        token = resolve_token(endpoint.backend)  # type: ignore[arg-type]
        if endpoint.protocol == "anthropic":
            base = (_base_url_for(endpoint) or "").rstrip("/").removesuffix("/v1")
            return probe_anthropic(base, token, sel.model, auth_style=endpoint.auth_style, harness=self.name, backend=endpoint.backend)
        return probe_openai(_base_url_for(endpoint), token, sel.model, auth_style=endpoint.auth_style, harness=self.name, backend=endpoint.backend)
