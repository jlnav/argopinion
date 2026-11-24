"""Argo provider (ANL's Argo gateway).

Auth is user-based: the ANL username is sent as ``Authorization: Bearer <username>``.
``GET {base}/models`` is tried first (OpenAI shape); if the endpoint is missing or
returns something unparseable, a static list (``data/model_meta.json`` entries whose
``backends`` include ``"argo"``) is used and flagged ``metadata["source"]="static"``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..utils.secrets import resolve_token
from ._http import ProviderError, get_json
from .base import ModelInfo, ProviderStatus
from .endpoints import ARGO_OPENAI_BASE

# Argo chat models support tool calling except these known embedding/special-case
# ids (OpenAI ada-002 and the v3 embedding variants).
ARGO_NO_TOOLS_IDS: frozenset[str] = frozenset({"ada002", "v3large", "v3small"})

ARGO_STATIC_MODELS: tuple[str, ...] = (
    "gpt6luna",
    "gpt61terra",
    "gpt61sol",
    "claudehaiku55",
    "claudesonnet55",
    "claudeopus55",
    "gemini38flash",
    "gemini4argon",
)

_MODEL_META_PATH = Path(__file__).resolve().parent.parent / "data" / "model_meta.json"
_NO_USER_ERROR = "ANL username not configured; run argopinion connect argo"


def _load_model_meta() -> dict[str, Any]:
    try:
        data = json.loads(_MODEL_META_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _models_map(meta: dict[str, Any]) -> dict[str, Any]:
    """Select the real ``{"models": {id: entry}}`` mapping from model_meta.json.

    Falls back to treating the top level as a flat ``{id: entry}`` mapping when
    no ``models`` key is present (backwards compat with flat fixtures).
    """
    if not isinstance(meta, dict):
        return {}
    if "models" in meta:
        inner = meta.get("models")
        return inner if isinstance(inner, dict) else {}
    return meta


def _static_ids(meta: dict[str, Any]) -> list[str]:
    ids = []
    for mid, entry in _models_map(meta).items():
        if not isinstance(entry, dict):
            continue
        backends = entry.get("backends")
        if isinstance(backends, str):
            backends = [backends]
        if not isinstance(backends, list):
            backends = []
        if "argo" in backends:
            ids.append(mid)
    return ids or list(ARGO_STATIC_MODELS)


def _parse_created(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and value > 0:
        try:
            return datetime.fromtimestamp(value, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return None


class ArgoProvider:
    name = "argo"
    base_url = ARGO_OPENAI_BASE

    def __init__(self, api_key: str | None = None, username: str | None = None):
        self.username = username or api_key or resolve_token("argo")

    # -- helpers -----------------------------------------------------------
    def _model(self, mid: str, *, owned_by: str | None = None, created: Any = None,
               source: str = "live", meta: dict[str, Any] | None = None) -> ModelInfo:
        entry = (meta or {}).get(mid)
        entry = entry if isinstance(entry, dict) else {}
        # Argo chat models support tools except known embedding/special cases
        supports_tools = mid not in ARGO_NO_TOOLS_IDS
        return ModelInfo(
            id=mid,
            display_name=entry.get("display_name") or mid,
            provider="argo",
            owned_by=owned_by,
            context_length=entry.get("context_length"),
            created=_parse_created(created),
            supports_tools=supports_tools,
            is_free=False,
            recommended=entry.get("recommended") if isinstance(entry, dict) else None,
            metadata={
               "source": source,
               "anthropic_ok": mid.lower().startswith("claude"),
               "base_url": self.base_url,
            },
        )

    def _static_models(self) -> list[ModelInfo]:
        meta = _load_model_meta()
        models_map = _models_map(meta)
        models = [self._model(mid, source="static", meta=models_map) for mid in _static_ids(meta)]
        # Live endpoint unavailable/unparseable — flag fallback so callers can tell
        for m in models:
            m.metadata["argo_fallback"] = True
        return models

    def _fetch(self, username: str) -> Any:
        return get_json(f"{self.base_url}/models", token=username)

    # -- Provider protocol -------------------------------------------------
    def list_models(self) -> list[ModelInfo]:
        if not self.username:
            raise ProviderError("auth", _NO_USER_ERROR)
        try:
            payload = self._fetch(self.username)
        except ProviderError as e:
            if e.kind in ("http", "parse"):
                return self._static_models()
            raise
        items = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            return self._static_models()
        # Argo's `created` is the response timestamp (identical for every model).
        # Models lacking `created` are excluded from the uniformity check; the
        # shared timestamp is only distrusted when >=2 models report the same
        # value. A lone report carries no uniformity signal and is trusted.
        reported = [
            i.get("created")
            for i in items
            if isinstance(i, dict) and i.get("created") is not None
        ]
        trust_created = not (len(reported) >= 2 and len(set(reported)) == 1)
        models: list[ModelInfo] = []
        for item in items:
            if isinstance(item, str):
                models.append(self._model(item))
            elif isinstance(item, dict) and (item.get("internal_id") or item.get("id")):
                # Live Argo: `id` is a display label ("GPT-4o"); `internal_id` ("gpt4o") is what
                # requests and harness configs use.
                mid = str(item.get("internal_id") or item["id"])
                m = self._model(mid, owned_by=item.get("owned_by"),
                                created=item.get("created") if trust_created else None)
                if item.get("internal_id") and item.get("id") and m.display_name == mid:
                    m.display_name = str(item["id"])
                models.append(m)
        return models or self._static_models()

    def validate_key(self, key: str | None = None) -> bool:
        username = key or self.username
        if not username:
            return False
        try:
            self._fetch(username)
        except ProviderError:
            # Any failure (auth, 404, 4xx/5xx, unreachable, unparseable body)
            # means we could not verify the key — only a clean 2xx counts.
            return False
        return True

    def status(self) -> ProviderStatus:
        if not self.username:
            return ProviderStatus(provider=self.name, reachable=False, authenticated=False,
                                  error=_NO_USER_ERROR)
        try:
            models = self.list_models()
        except ProviderError as e:
            return ProviderStatus(provider=self.name, reachable=e.kind != "unreachable",
                                  authenticated=False, error=str(e))
        except Exception as e:  # noqa: BLE001 - status() must never raise
            return ProviderStatus(provider=self.name, reachable=False, authenticated=False,
                                  error=f"{e.__class__.__name__}: {e}")
        return ProviderStatus(provider=self.name, reachable=True, authenticated=True,
                              models_count=len(models))
