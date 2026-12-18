"""opencode adapter — global ~/.config/opencode/opencode.json or opencode.jsonc.

Use the existing file, or opencode.json if neither exists; refuse both files or a
selected dangling symlink. JSONC is rewritten as plain JSON only when changed.

Provider blocks are keyed by ``Endpoint.opencode_id`` (``argo``, ``alcf-inference-<cluster>``,
``asksage-openai``, ``asksage-anthropic``). Any other provider (openrouter, telnyx, …)
is never touched. ``provider`` uses V1 npm/options and model modalities; ``providers``
uses V2 package/settings and model capabilities. New configs use V1. Both maps together
are rejected. Existing blocks are not migrated; sync and swap refuse affected V1 blocks
with V2 package/settings fields. New model entries carry known vision and tool flags.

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
- ``test_call()`` probes only the managed global config, supported explicit credentials,
  configured model entries, and exact known endpoints in the selected JSON or JSONC file.
  OpenCode's process environment, stored credentials and project overrides may differ.
"""

from __future__ import annotations

import copy
import os
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..providers.endpoints import ENDPOINTS, Endpoint, endpoint_by_opencode_id, endpoint_for
from ..utils.fs import loads_jsonc
from .base import (
    NOTE_NO_MODELS,
    NOTE_NO_SYNCABLE,
    NOTE_NO_USERNAME,
    HarnessStatus,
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


def _model_entry(m: ModelInfo | None, model_id: str, key: str) -> dict:
    vision = bool(m and m.supports_vision)
    entry = {
        "name": (m.display_name if m else None) or model_id,
        "modalities" if key == "provider" else "capabilities": {
            "input": ["text", "image"] if vision else ["text"], "output": ["text"]
        },
    }
    if m is not None:
        if key == "provider":
            entry["tool_call"] = m.supports_tools
            if vision:
                entry["attachment"] = True
        else:
            entry["capabilities"]["tools"] = m.supports_tools
    return entry


def _v2_package(ep: Endpoint) -> str:
    if ep.backend == "asksage":
        suffix = "anthropic" if ep.protocol == "anthropic" else "openai/responses"
    else:
        suffix = "openai-compatible"
    return f"@opencode/ai/providers/{suffix}"


def _mixed_v1_warning(pid: str) -> str:
    return (f"opencode ({pid}): V1 provider contains V2 package/settings fields; "
            "manually convert to V1 npm/options (including headers and model modalities) "
            "or move it to a V2 providers map. No automatic migration is performed.")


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


def global_config_path(directory: Path) -> Path:
    """Select a single global config without treating dangling links as absent."""
    json_path = directory / "opencode.json"
    jsonc_path = directory / "opencode.jsonc"
    present = [p for p in (json_path, jsonc_path) if p.exists() or p.is_symlink()]
    if len(present) == 2:
        raise ValueError(f"Both {json_path} and {jsonc_path} exist; remove the ambiguity before proceeding")
    path = present[0] if present else json_path
    if path.is_symlink() and not path.exists():
        raise ValueError(f"Cannot use dangling symlink {path}")
    return path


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
        return global_config_path(Path.home() / ".config" / "opencode")

    @property
    def plan_watch_paths(self) -> list[Path]:
        directory = Path.home() / ".config" / "opencode"
        return [directory / "opencode.json", directory / "opencode.jsonc"]

    def detect(self) -> HarnessStatus:
        try:
            return super().detect()
        except ValueError as exc:
            paths = self.plan_watch_paths
            installed = paths[0].parent.is_dir() or bool(shutil.which(self.binary))
            return HarnessStatus(self.name, installed, True, paths, str(exc))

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
        if "provider" in data and "providers" in data:
            raise ValueError("Both provider and providers maps are present; resolve the ambiguity before proceeding")
        if "providers" in data:
            return "providers"
        return "provider"

    @staticmethod
    def _new_provider_block(ep: Endpoint, key: str) -> dict:
        v1 = key == "provider"
        block: dict[str, Any] = {
            "npm" if v1 else "package": ep.opencode_package if v1 else _v2_package(ep),
            "name": _provider_label(ep),
        }
        if ep.backend == "argo":
            username = _argo_username()
            if not username:
                raise IncompatibleSelection(
                    "Argo username unknown; run `argopinion connect argo` first."
                )
            headers = {"Authorization": f"Bearer {username}"}
            if v1:
                block["options"] = {"baseURL": ep.opencode_base, "headers": headers}
            else:
                block["settings"] = {"baseURL": ep.opencode_base}
                block["headers"] = headers
        else:
            if ep.backend == "alcf" and ep.env_var:
                block["env"] = [ep.env_var]
            settings: dict[str, Any] = {"baseURL": ep.opencode_base}
            if ep.env_var:
                settings["apiKey"] = f"{{env:{ep.env_var}}}"
            block["options" if v1 else "settings"] = settings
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
                if ep.opencode_id in providers and not isinstance(block, dict):
                    raise ValueError(f"Invalid managed provider block {ep.opencode_id!r}; fix it before syncing")
                if key == "provider" and isinstance(block, dict) and ({"package", "settings"} & block.keys()):
                    raise ValueError(_mixed_v1_warning(ep.opencode_id))
                if block is None:
                    if not any(is_syncable_model(m) for m in matching):
                        self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_SYNCABLE))
                        continue
                    try:
                        block = self._new_provider_block(ep, key)
                    except IncompatibleSelection:
                        self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_USERNAME))
                        continue  # e.g. Argo username unknown: nothing sensible to write
                    providers[ep.opencode_id] = block
                cat = {m.id: m for m in matching}
                syncable = {m.id for m in matching if is_syncable_model(m)}
                existing = block.get("models")
                if existing is None and "models" not in block:
                    existing = {}
                elif not isinstance(existing, dict):
                    raise ValueError(f"Invalid models in managed provider {ep.opencode_id!r}; fix it before syncing")
                for mid, m in cat.items():
                    if mid in syncable and mid not in existing:
                        existing[mid] = _model_entry(m, mid, key)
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
        if ep.opencode_id in providers and not isinstance(block, dict):
            raise ValueError(f"Invalid managed provider block {ep.opencode_id!r}; fix it before swapping")
        if key == "provider" and isinstance(block, dict) and ({"package", "settings"} & block.keys()):
            raise ValueError(_mixed_v1_warning(ep.opencode_id))
        if block is None:
            block = self._new_provider_block(ep, key)
            providers[ep.opencode_id] = block
        if "models" not in block:
            block["models"] = {}
        elif not isinstance(block["models"], dict):
            raise ValueError(f"Invalid models in managed provider {ep.opencode_id!r}; fix it before swapping")
        if sel.model not in block["models"]:
            block["models"][sel.model] = _model_entry(info, sel.model, key)
        data[key] = providers
        data["model"] = f"{ep.opencode_id}/{sel.model}"
        return data

    def check_warnings(self, catalog: Catalog) -> list[str]:
        try:
            data = self._read()
        except Exception:  # noqa: BLE001
            return []
        try:
            key = self._providers_key(data)
        except ValueError as exc:
            return [str(exc)]
        providers = data.get(key, {})
        if not isinstance(providers, dict):
            return []
        models = catalog.all_models()
        warnings: list[str] = []
        for ep in ENDPOINTS.values():
            block = providers.get(ep.opencode_id)
            if key == "provider" and isinstance(block, dict) and ({"package", "settings"} & block.keys()):
                warnings.append(_mixed_v1_warning(ep.opencode_id))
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
        from ..services.probe import probe_anthropic, probe_openai, probe_responses

        def fail(detail: str) -> TestResult:
            return TestResult(self.name, False, detail=detail)

        try:
            _ = self.config_path
        except ValueError as exc:
            return fail(str(exc))
        try:
            data = self._read()
        except (OSError, UnicodeError, ValueError):
            return fail("Cannot read global OpenCode config; check that it is valid JSONC and readable.")
        model = data.get("model")
        if not isinstance(model, str) or "/" not in model:
            return fail("No managed default model in global OpenCode config; project settings may differ.")
        pid, mid = model.split("/", 1)
        ep = endpoint_by_opencode_id(pid)
        if ep is None or not mid:
            return fail("Global OpenCode default is not a supported managed model.")
        if "provider" in data and "providers" in data:
            return fail("Both provider maps are present; cannot determine OpenCode configuration.")
        key = self._providers_key(data)
        providers = data.get(key)
        if not isinstance(providers, dict) or not isinstance(providers.get(pid), dict):
            return fail("Managed provider is missing or invalid in global OpenCode config.")
        block = providers[pid]
        if key == "provider" and ({"package", "settings"} & block.keys()):
            return fail(_mixed_v1_warning(pid))
        allowed = {"npm", "name", "env", "models", "options"} if key == "provider" else {
            "package", "name", "env", "models", "settings", "headers"
        }
        if set(block) - allowed:
            return fail("Unsupported managed provider configuration; cannot faithfully probe it.")
        package_key = "npm" if key == "provider" else "package"
        packages = {ep.opencode_package} if key == "provider" else {ep.opencode_package, _v2_package(ep)}
        if package_key in block and (not isinstance(block[package_key], str) or block[package_key] not in packages):
            return fail("Unsupported managed provider package; cannot faithfully probe it.")
        models = block.get("models", {})
        if not isinstance(models, dict):
            return fail("Invalid managed provider models configuration.")
        if mid not in models:
            return fail("Default model entry is missing from the managed provider configuration.")
        entry = models[mid]
        model_fields = {"name", "limit", "modalities", "attachment", "tool_call"} if key == "provider" else {
            "name", "limit", "capabilities"
        }
        if not isinstance(entry, dict) or set(entry) - model_fields:
            return fail("Unsupported model-specific request configuration; cannot faithfully probe it.")
        config = block.get("options" if key == "provider" else "settings", {})
        if not isinstance(config, dict):
            return fail("Invalid provider settings/options; cannot faithfully probe them.")
        allowed_config = {"baseURL", "apiKey", "headers"} if key == "provider" else {"baseURL", "apiKey"}
        if set(config) - allowed_config:
            return fail("Unsupported provider settings/options, including custom headers or authentication.")
        if config.get("baseURL") != ep.opencode_base:
            return fail("Missing or unsupported custom endpoint in global OpenCode provider config.")
        headers = config.get("headers", {}) if key == "provider" else block.get("headers", {})
        if not isinstance(headers, dict):
            return fail("Invalid provider headers in global OpenCode config.")
        if headers:
            if ep.backend != "argo" or len(headers) != 1:
                return fail("Unsupported custom provider headers; cannot faithfully probe them.")
            key, value = next(iter(headers.items()))
            if not isinstance(key, str) or key.lower() != "authorization" or not isinstance(value, str):
                return fail("Unsupported provider authorization header.")
            match = re.fullmatch(r"Bearer ([^\s{}]+)", value, flags=re.IGNORECASE)
            if not match or "apiKey" in config:
                return fail("Unsupported or ambiguous provider authorization.")
            token = match.group(1)
        else:
            token = config.get("apiKey")
            if not isinstance(token, str) or not token.strip():
                return fail("No supported credential in global OpenCode config; stored credentials may differ.")
            match = re.fullmatch(r"\{env:([A-Za-z_][A-Za-z0-9_]*)\}", token)
            if match:
                var = match.group(1)
                token = os.environ.get(var, "")
                if not token.strip():
                    return fail(
                        f"Environment variable {var} is unset or empty in argopinion's environment; "
                        "OpenCode's process environment may differ."
                    )
            elif "{" in token or "}" in token:
                return fail("Unsupported OpenCode credential reference.")
        if not token.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in token):
            return fail("Unsupported characters in OpenCode credential.")
        if ep.protocol == "anthropic":
            base = ep.opencode_base.removesuffix("/v1")
            result = probe_anthropic(base, token, mid, auth_style=ep.auth_style,
                                     harness=self.name, backend=ep.backend, allow_redirects=False)
        elif ep.opencode_package == "@ai-sdk/openai":
            result = probe_responses(ep.opencode_base, token, mid, auth_style=ep.auth_style,
                                     harness=self.name, backend=ep.backend, allow_redirects=False)
        else:
            result = probe_openai(ep.opencode_base, token, mid, auth_style=ep.auth_style,
                                  harness=self.name, backend=ep.backend, allow_redirects=False)
        result.detail = result.detail.replace(token, "[REDACTED]")
        if result.ok:
            result.detail = f"Global config probe; OpenCode environment may differ — {result.detail}"
        return result


def _belongs_cluster(m: ModelInfo, cluster: str | None) -> bool:
    c = m.cluster or (m.provider.split("-", 1)[1] if "-" in m.provider else None)
    return c == cluster
