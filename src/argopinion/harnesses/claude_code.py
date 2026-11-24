"""Claude Code adapter — manages ``~/.claude/settings.json`` only.

``~/.claude.json`` is Claude Code's own state file and is never touched.

swap (``render(sel)``) deep-merges into the existing settings:
- ``model`` and ``env.ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL`` = selected model
  (so Claude Code's aliases never hit models the backend does not serve)
- ``env.ANTHROPIC_BASE_URL`` = the backend's Anthropic-compatible root
- ``apiKeyHelper`` = ``<argopinion> secret get <backend>`` (no inline secrets;
  inline ``ANTHROPIC_AUTH_TOKEN``/``ANTHROPIC_API_KEY`` env entries are removed)
- Argo also gets ``env.CLAUDE_CODE_SKIP_ANTHROPIC_AUTH="1"``.

sync (``render(None)``) is a no-op. Incompatible backend/model selections are
blocked with ``IncompatibleSelection`` unless ``force=True``.
"""

from __future__ import annotations

import copy
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ..providers.endpoints import endpoint_by_anthropic_base, endpoint_for
from ..utils.fs import loads_jsonc, merge_json
from .base import IncompatibleSelection, JsonHarnessBase, Selection, TestResult

if TYPE_CHECKING:
    from ..data.catalog import Catalog
    from ..providers.base import ModelInfo

_ALIAS_ENV = ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL")
_INLINE_SECRET_ENV = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
_SKIP_AUTH = "CLAUDE_CODE_SKIP_ANTHROPIC_AUTH"


def _matches_backend(m: ModelInfo, backend: str, cluster: str | None) -> bool:
    prov = m.provider or ""
    if prov != backend and not prov.startswith(f"{backend}-"):
        return False
    if backend == "alcf":
        m_cluster = m.cluster or (prov.split("-", 1)[1] if "-" in prov else None)
        return m_cluster == cluster
    return True


def _backend_models(catalog: Catalog, backend: str, cluster: str | None) -> list[ModelInfo]:
    return [m for m in catalog.all_models() if _matches_backend(m, backend, cluster)]


class ClaudeCodeHarness(JsonHarnessBase):
    name = "claude-code"
    binary = "claude"

    def __init__(self, force: bool = False) -> None:
        self.force = force

    @property
    def config_path(self) -> Path:
        return Path.home() / ".claude" / "settings.json"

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

    # -- validation -------------------------------------------------------
    def _validate(self, sel: Selection, catalog: Catalog):
        try:
            endpoint = endpoint_for(sel.backend, sel.cluster, protocol="anthropic")
        except ValueError as e:
            raise IncompatibleSelection(str(e)) from e
        where = f"{sel.backend}/{sel.cluster}" if sel.cluster else sel.backend
        if endpoint.anthropic_base is None:
            raise IncompatibleSelection(f"{where} has no Anthropic-compatible endpoint; Claude Code cannot use it")
        if self.force:
            return endpoint
        models = _backend_models(catalog, sel.backend, sel.cluster)
        compatible = sorted({m.id for m in models if (m.metadata or {}).get("anthropic_ok")})
        hint = (
            f" Compatible models: {', '.join(compatible[:10])}" + (" …" if len(compatible) > 10 else "")
            if compatible
            else " No Anthropic-compatible models known for this backend."
        )
        found = next((m for m in models if m.id == sel.model), None)
        if found is None:
            raise IncompatibleSelection(
                f"Model {sel.model!r} not found in catalog for {where}.{hint} (use --force to override)"
            )
        found_meta = found.metadata or {}
        if not found_meta.get("anthropic_ok"):
            raise IncompatibleSelection(
                f"Model {sel.model!r} on {where} does not support the Anthropic messages API"
                " (for alcf, models must be marked anthropic_ok in the catalog)."
                f"{hint} (use --force to override)"
            )
        return endpoint

    # -- contract ---------------------------------------------------------
    def render(self, sel: Selection | None, catalog: Catalog) -> dict:
        current = copy.deepcopy(self._read())
        if sel is None:
            return current
        endpoint = self._validate(sel, catalog)
        exe = shutil.which("argopinion") or str(Path(sys.argv[0]).resolve())
        env_patch: dict[str, str] = {"ANTHROPIC_BASE_URL": endpoint.anthropic_base or ""}
        env_patch.update({k: sel.model for k in _ALIAS_ENV})
        if sel.backend == "argo":
            env_patch[_SKIP_AUTH] = "1"
        patch = {"model": sel.model, "apiKeyHelper": f"{exe} secret get {sel.backend}", "env": env_patch}
        if not isinstance(current.get("env"), dict):
            current.pop("env", None)
        merged = merge_json(current, patch)
        env = merged["env"]
        for key in _INLINE_SECRET_ENV:
            env.pop(key, None)
        if sel.backend != "argo":
            env.pop(_SKIP_AUTH, None)
        return merged

    def current(self) -> Selection | None:
        try:
            config = self._read()
        except ValueError:
            return None
        env = config.get("env")
        if not isinstance(env, dict):
            return None
        endpoint = endpoint_by_anthropic_base(env.get("ANTHROPIC_BASE_URL") or "")
        if endpoint is None:
            return None
        return Selection(backend=endpoint.backend, model=config.get("model") or "", cluster=endpoint.cluster)

    def check_warnings(self, catalog: Catalog) -> list[str]:
        sel = self.current()
        if sel is None or not sel.model:
            return []
        ids = {m.id for m in _backend_models(catalog, sel.backend, sel.cluster)}
        if sel.model not in ids:
            where = f"{sel.backend}/{sel.cluster}" if sel.cluster else sel.backend
            return [f"{self.name}: model {sel.model!r} is not in the catalog for {where}"]
        return []

    def test_call(self) -> TestResult:
        sel = self.current()
        if sel is None:
            return TestResult(self.name, ok=False, detail="not configured by a known backend")
        from ..services.probe import probe_anthropic
        from ..utils.secrets import resolve_token

        endpoint = endpoint_for(sel.backend, sel.cluster, protocol="anthropic")
        token = resolve_token(sel.backend)  # type: ignore[arg-type]
        return probe_anthropic(
            endpoint.anthropic_base or "",
            token,
            sel.model,
            auth_style=endpoint.auth_style,
            harness=self.name,
            backend=sel.backend,
        )
