"""maki.sh adapter — ~/.config/maki/providers.toml.

This file is TOML. Each key is a provider slug (``argo``, ``alcf-inference-sophia``, …)
with ``display_name``, ``protocol``, ``base_url``, ``api_key_env``/``api_key``,
``default_model`` and an array of ``[[slug.models]]`` tables (``id`` + ``tier`` + …).

Managed slugs are exactly the ``Endpoint.opencode_id`` values from
``providers.endpoints`` (``argo``, ``alcf-inference-<cluster>``,
``asksage-openai``, ``asksage-anthropic``). Any other provider (openrouter,
telnyx, …) is never touched. The top-level map is the file itself — there is
no ``providers`` wrapper.

- ``render(None)`` (sync): add recommended, tool-capable catalog models missing
  from managed provider blocks (created if the backend has syncable models); existing entries are left
  untouched; models no longer in the catalog are recorded in ``last_removed``
  and deleted with ``prune=True``; known managed entries that are not sync-eligible
  are deleted with ``prune_nonrecommended=True``.
- ``render(sel)`` (swap): ensure the provider block + model entry exist, then
  set ``default_model = "<model>"`` and clear ``default_model`` from every other managed
  block (so ``current()`` is unambiguous). Secrets are never inlined except for
  Argo's username (``api_key = "<username>"``); ALCF/AskSage use
  ``api_key_env`` indirection.

TOML note: the file is read with ``tomllib`` and rewritten with ``tomli_w``.
``tomli_w`` serialises ``[[slug.models]]`` as inline ``models = [{…}]``
arrays — semantically identical, but the style changes on first write. A
timestamped ``.bak.<YYYYMMDD-HHMMSS>`` backup is made before any write.
"""

from __future__ import annotations

import copy
import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import tomli_w

from ..providers.endpoints import ENDPOINTS, Endpoint, endpoint_for
from ..utils.fs import atomic_write, unified_diff
from .base import (
    NOTE_NO_MODELS,
    NOTE_NO_SYNCABLE,
    NOTE_NO_USERNAME,
    HarnessStatus,
    IncompatibleSelection,
    Selection,
    SyncResult,
    TestResult,
    is_syncable_model,
)

if TYPE_CHECKING:
    from ..data.catalog import Catalog
    from ..providers.base import ModelInfo


_SECRET_KEY_RE = re.compile(r"api[^a-z0-9]*key|token|secret|password|credential|authorization", re.IGNORECASE)
_URL_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:)?//", re.IGNORECASE)
_URL_KEY_RE = re.compile(r"url", re.IGNORECASE)


def _redacted_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        return "***"
    netloc = parts.netloc
    if "@" in netloc:
        netloc = "***@" + netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, netloc, parts.path, "***" if parts.query else "", "***" if parts.fragment else ""))


def _redacted_toml(text: str) -> str:
    def mask(value: Any, url_key: bool = False) -> Any:
        if isinstance(value, dict):
            return {
                key: "***" if _SECRET_KEY_RE.search(key) else mask(item, bool(_URL_KEY_RE.search(key)))
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [mask(item, url_key) for item in value]
        if isinstance(value, str):
            normalized = value.strip().replace("\n", "").replace("\r", "").replace("\t", "")
            if _URL_RE.match(normalized):
                return _redacted_url(normalized)
            if url_key and value:
                return "***"
        return value

    return tomli_w.dumps(mask(tomllib.loads(text))) if text else ""


def _safe_diff(old: str, new: str, path: Path) -> str:
    if old == new:
        return ""
    diff = unified_diff(_redacted_toml(old), _redacted_toml(new), path)
    return diff or "Configuration changed (sensitive values and formatting omitted).\n"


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


def _belongs_cluster(m: ModelInfo, cluster: str | None) -> bool:
    c = m.cluster or (m.provider.split("-", 1)[1] if "-" in m.provider else None)
    return c == cluster


def _protocol_for(ep: Endpoint) -> str:
    if ep.opencode_id == "asksage-openai":
        return "openai-responses"
    return ep.protocol


def _provider_label(ep: Endpoint) -> str:
    if ep.backend == "argo":
        return "Argo Gateway API"
    if ep.backend == "alcf":
        return f"ALCF Inference {(ep.cluster or '').capitalize()}".strip()
    if ep.opencode_id == "asksage-openai":
        return "AskSage OpenAI"
    if ep.opencode_id == "asksage-anthropic":
        return "AskSage (Anthropic)"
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


def _model_entry(m: ModelInfo | None, model_id: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": model_id, "tier": "medium"}
    if m is not None:
        if m.context_length:
            entry["context_window"] = m.context_length
        if m.supports_vision:
            entry["supports_vision"] = True
    return entry



def _block_token(block: dict[str, Any], backend: str) -> tuple[str | None, str | None]:
    """Resolve the credential the way maki itself would for this block.

    Returns ``(token, error)``. An inline ``api_key`` wins (Argo uses the username);
    otherwise the variable named by ``api_key_env`` must be set in the current
    environment — maki does not fall back to argopinion's keyring, so neither may the
    probe. Blocks with neither fall back to ``resolve_token`` for legacy configs.
    """
    api_key = block.get("api_key")
    if isinstance(api_key, str) and api_key.strip():
        return api_key.strip(), None
    env_name = block.get("api_key_env")
    if isinstance(env_name, str) and env_name.strip():
        value = os.environ.get(env_name)
        if value:
            return value, None
        return None, f"environment variable {env_name} is not set"
    from ..utils.secrets import resolve_token

    token = resolve_token(backend)  # type: ignore[arg-type]
    if token:
        return token, None
    return None, f"no credential for {backend} (set {env_name or 'api_key_env'} or run connect)"

class MakiHarness:
    name = "maki"
    binary = "maki"

    def __init__(self, prune: bool = False, force: bool = False, prune_nonrecommended: bool = False) -> None:
        self.prune = prune
        self.force = force
        self.prune_nonrecommended = prune_nonrecommended
        self.last_removed: list[str] = []
        self.last_notes: list[tuple[str, str | None, str]] = []

    @property
    def config_path(self) -> Path:
        return Path.home() / ".config" / "maki" / "providers.toml"

    @property
    def config_paths(self) -> list[Path]:
        return [self.config_path]

    def _read(self) -> dict[str, Any]:
        path = self.config_path
        if not path.exists():
            return {}
        with path.open("rb") as f:
            data = tomllib.load(f)
        return data if isinstance(data, dict) else {}

    def _raw(self) -> str:
        path = self.config_path
        return path.read_text(encoding="utf-8") if path.exists() else ""

    @staticmethod
    def _dump(data: dict[str, Any]) -> str:
        return tomli_w.dumps(data)

    def _new_text(self, sel: Selection | None, catalog: Catalog) -> str:
        rendered = self.render(sel, catalog)
        raw = self._raw()
        if raw:
            try:
                if rendered == self._read():
                    return raw
            except ValueError:
                pass
        text = self._dump(rendered)
        if text and not text.endswith("\n"):
            text += "\n"
        return text

    @staticmethod
    def _new_provider_block(ep: Endpoint) -> dict[str, Any]:
        block: dict[str, Any] = {
            "display_name": _provider_label(ep),
            "protocol": _protocol_for(ep),
            "base_url": ep.opencode_base,
        }
        if ep.backend == "argo":
            username = _argo_username()
            if not username:
                raise IncompatibleSelection(
                    "Argo username unknown; run `argopinion connect argo` first."
                )
            block["api_key"] = username
        else:
            if ep.env_var:
                block["api_key_env"] = ep.env_var
            # api_key itself is not set — key comes from env
        block["models"] = []
        return block

    def detect(self) -> HarnessStatus:
        path = self.config_path
        installed = path.parent.is_dir() or bool(self.binary and shutil.which(self.binary))
        error = None
        if path.exists():
            try:
                self._read()
            except Exception as e:  # noqa: BLE001
                error = f"parse error: {e}"
        return HarnessStatus(self.name, installed, path.exists(), self.config_paths, error)

    def current(self) -> Selection | None:
        """Return the selection named by ``default_model`` in a managed block.

        If several managed blocks carry a ``default_model`` (e.g. a hand-edited
        file), the first one in ``ENDPOINTS`` definition order wins — argo,
        then asksage-openai, asksage-anthropic, then the ALCF clusters. This is
        deterministic; ``render(sel)`` clears ``default_model`` from all other
        managed blocks so a fresh swap never leaves ambiguity.
        """
        try:
            data = self._read()
        except Exception:  # noqa: BLE001
            return None
        for ep in ENDPOINTS.values():
            block = data.get(ep.opencode_id)
            if not isinstance(block, dict):
                continue
            mid = block.get("default_model")
            if isinstance(mid, str) and mid:
                return Selection(backend=ep.backend, model=mid, cluster=ep.cluster)
        return None

    def render(self, sel: Selection | None, catalog: Catalog) -> dict[str, Any]:
        data = copy.deepcopy(self._read())
        models = catalog.all_models()
        self.last_removed = []
        self.last_notes = []

        if sel is None:
            for ep in ENDPOINTS.values():
                pid = ep.opencode_id
                matching = [m for m in models if _belongs(m, ep)]
                if not matching:
                    self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_MODELS))
                    continue
                block = data.get(pid)
                if not isinstance(block, dict):
                    if not any(is_syncable_model(m) for m in matching):
                        self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_SYNCABLE))
                        continue
                    try:
                        block = self._new_provider_block(ep)
                    except IncompatibleSelection:
                        self.last_notes.append((ep.opencode_id, ep.cluster, NOTE_NO_USERNAME))
                        continue
                    data[pid] = block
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
                    mid = entry.get("id") if isinstance(entry, dict) else None
                    if isinstance(mid, str) and mid not in cat:
                        self.last_removed.append(f"{pid}/{mid}")
                        if self.prune:
                            existing.remove(entry)
                        continue
                    if isinstance(mid, str) and mid not in syncable and self.prune_nonrecommended:
                        self.last_removed.append(f"{pid}/{mid}")
                        existing.remove(entry)
            return data

        backend_models = [
            m for m in models if _backend_of(m) == sel.backend and (sel.backend != "alcf" or _belongs_cluster(m, sel.cluster))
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
            ep = endpoint_for(sel.backend, sel.cluster, protocol=protocol)
        except ValueError as e:
            raise IncompatibleSelection(str(e)) from e
        pid = ep.opencode_id
        block = data.get(pid)
        if not isinstance(block, dict):
            block = self._new_provider_block(ep)
            data[pid] = block
        if not isinstance(block.get("models"), list):
            block["models"] = []
        existing_ids = {e.get("id") for e in block["models"] if isinstance(e, dict) and isinstance(e.get("id"), str)}
        if sel.model not in existing_ids:
            block["models"].append(_model_entry(info, sel.model))
        block["default_model"] = sel.model
        # Swap semantics: exactly one managed block may carry ``default_model``.
        # Clear it from every other managed block so ``current()`` is unambiguous.
        managed_ids = {ep.opencode_id for ep in ENDPOINTS.values()}
        for other_pid, other in data.items():
            if other_pid == pid or other_pid not in managed_ids:
                continue
            if isinstance(other, dict):
                other.pop("default_model", None)
        return data

    def preview(self, sel: Selection | None, catalog: Catalog) -> str:
        return _safe_diff(self._raw(), self._new_text(sel, catalog), self.config_path)

    def sync(self, sel: Selection | None, catalog: Catalog, dry_run: bool = False) -> SyncResult:
        path = self.config_path
        old = self._raw()
        new = self._new_text(sel, catalog)
        if new == old:
            return SyncResult(self.name, updated=False)
        diff = _safe_diff(old, new, path)
        if dry_run:
            return SyncResult(self.name, updated=False, diff=diff)
        backup = atomic_write(path, new, backup=True)
        return SyncResult(self.name, updated=True, backup_path=backup, diff=diff, written_path=path)

    def removed_models(self, catalog: Catalog) -> list[str]:
        self.render(None, catalog)
        return list(self.last_removed)

    def check_warnings(self, catalog: Catalog) -> list[str]:
        try:
            data = self._read()
        except Exception:  # noqa: BLE001
            return []
        warnings: list[str] = []
        for ep in ENDPOINTS.values():
            block = data.get(ep.opencode_id) if isinstance(data, dict) else None
            if not isinstance(block, dict):
                continue
            matching = [m for m in catalog.all_models() if _belongs(m, ep)]
            syncable = {m.id for m in matching if is_syncable_model(m)}
            entries = block.get("models")
            existing = [e.get("id") for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)] if isinstance(entries, list) else []
            stale = [mid for mid in existing if mid in {m.id for m in matching} and mid not in syncable]
            if stale and not self.prune_nonrecommended:
                warnings.append(
                    f"{self.name} ({ep.opencode_id}): {len(stale)} managed model(s) are not recommended/tool-capable; "
                    "use --prune-nonrecommended to remove them"
                )
            mid = block.get("default_model")
            if not isinstance(mid, str) or not mid:
                continue
            ids = {m.id for m in matching}
            if not ids:
                continue
            if mid not in ids:
                where = f"{ep.backend}/{ep.cluster}" if ep.cluster else ep.backend
                warnings.append(f"{self.name} ({ep.opencode_id}): model {mid!r} is not in the catalog for {where}")
            elif mid not in syncable:
                where = f"{ep.backend}/{ep.cluster}" if ep.cluster else ep.backend
                warnings.append(
                    f"{self.name} ({ep.opencode_id}): default model {mid!r} is not recommended/tool-capable for {where}; "
                    "pick a recommended default (e.g. muse-spark-bf16 / inkling-2-small / gemma-4-31B-it)"
                )
        return warnings

    def test_call(self) -> TestResult:
        """Probe each managed provider block using its configured protocol."""

        from ..services.probe import probe_anthropic, probe_openai, probe_responses

        try:
            data = self._read()
        except Exception:  # noqa: BLE001
            data = {}
        eps: list[tuple[Endpoint, str, str, str, dict[str, Any]]] = []
        for ep in ENDPOINTS.values():
            block = data.get(ep.opencode_id) if isinstance(data, dict) else None
            if not isinstance(block, dict):
                continue
            mid = block.get("default_model")
            if not isinstance(mid, str) or not mid:
                continue
            base = block.get("base_url")
            if not isinstance(base, str) or not base.strip():
                base = ep.opencode_base
            protocol = block.get("protocol") or _protocol_for(ep)
            eps.append((ep, mid, base.rstrip("/"), protocol, block))
        if not eps:
            return TestResult(self.name, False, detail="no argopinion-managed model configured")
        failures: list[str] = []
        successes: list[str] = []
        latencies: list[float] = []
        for ep, mid, base, protocol, block in eps:
            token, cred_error = _block_token(block, ep.backend)  # type: ignore[arg-type]
            if cred_error:
                failures.append(f"{ep.opencode_id}/{mid}: {cred_error}")
                continue
            if protocol == "anthropic":
                anthropic_base = base.removesuffix("/v1")
                if anthropic_base.endswith("/server/anthropic"):
                    anthropic_base = anthropic_base.removesuffix("/server")
                result = probe_anthropic(
                    anthropic_base, token, mid, auth_style=ep.auth_style,
                    harness=self.name, backend=ep.backend, timeout=10,
                )
            elif protocol == "openai-responses":
                result = probe_responses(
                    base, token, mid, auth_style=ep.auth_style,
                    harness=self.name, backend=ep.backend, timeout=10,
                )
            elif protocol == "openai":
                result = probe_openai(
                    base, token, mid, auth_style=ep.auth_style,
                    harness=self.name, backend=ep.backend, timeout=10,
                )
            else:
                failures.append(f"{ep.opencode_id}/{mid}: unsupported protocol {protocol!r}")
                continue
            if not result.ok:
                failures.append(f"{ep.opencode_id}/{mid}: {result.detail}")
                continue
            if result.latency_ms is not None:
                latencies.append(result.latency_ms)
            successes.append(f"{ep.opencode_id}/{mid}")
        if failures:
            return TestResult(self.name, False, detail="; ".join(failures), backend=None, model=None)
        latency = sum(latencies) / len(latencies) if latencies else None
        return TestResult(self.name, True, latency_ms=latency, detail="ok: " + ", ".join(successes), backend=None, model=None)
