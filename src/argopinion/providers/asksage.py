"""AskSage — dual-protocol gateway (OpenAI + Anthropic).

AskSage at ANL is exposed at ``https://api.asksage.anl.gov`` with:
  - OpenAI-compatible: ``https://api.asksage.anl.gov/server/openai/v1``   (chat/completions, models, etc.)
  - Anthropic-compatible: ``https://api.asksage.anl.gov/server/anthropic/v1`` (messages)

The legacy/public domain ``https://api.asksage.ai`` may still appear in examples
but the ANL-internal base above is canonical for this tool — keep the old as
fallback note in ``metadata``.

Auth: single API key (Bearer) issued by AskSage; same key for both protocols.
Stored via keyring as ``asksage`` (not per-variant). UI prompts once, propagates
to both harnesses/client configs as two base_urls sharing the key.

Sub-providers
-------------
``AskSageVariantProvider`` is one protocol slice (the unit a client/harness
points at). ``AskSageProvider`` aggregates both — what discovery + UI use for
"AskSage" as a whole. Mirrors the ALCF cluster pattern.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ..utils.secrets import resolve_token
from ._http import ProviderError, get_json
from .base import ModelInfo, ProviderStatus

ANTHROPIC_VERSION = "2023-06-01"

ASKSAGE_API_BASE = "https://api.asksage.anl.gov"
ASKSAGE_SERVER = f"{ASKSAGE_API_BASE}/server"

ASKSAGE_VARIANTS: dict[str, dict[str, str]] = {
    "openai": {
        "base_url": f"{ASKSAGE_SERVER}/openai/v1",
        "models_endpoint": f"{ASKSAGE_SERVER}/openai/v1/models",
        "chat_endpoint": f"{ASKSAGE_SERVER}/openai/v1/chat/completions",
        "protocol": "openai",
        "harness_key": "openai-compatible",
        "notes": "OpenAI SDK / any OpenAI-compat harness can point here; Bearer <AskSage key>.",
    },
    "anthropic": {
        "base_url": f"{ASKSAGE_SERVER}/anthropic/v1",
        "models_endpoint": f"{ASKSAGE_SERVER}/anthropic/v1/models",  # may 404 → claude* fallback
        "chat_endpoint": f"{ASKSAGE_SERVER}/anthropic/v1/messages",
        "protocol": "anthropic",
        "harness_key": "anthropic-compatible",
        "notes": "Anthropic Messages API compat; same AskSage key sent as x-api-key and Bearer.",
    },
}

# Legacy/alternate host seen in older examples — keep for reference/diagnostics
LEGACY_ASKSAGE_BASE = "https://api.asksage.ai"


def _resolve_asksage_key(explicit: str | None = None) -> str | None:
    """Resolve AskSage API key: explicit → ``secrets.resolve_token('asksage')``."""
    if explicit:
        return explicit
    return resolve_token("asksage")


def _parse_epoch(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _data_list(payload: Any) -> list[dict]:
    if isinstance(payload, dict):
        data = payload.get("data")
    else:
        data = payload
    if not isinstance(data, list):
        raise ProviderError("parse", "AskSage /models response has no 'data' list")
    return [d for d in data if isinstance(d, dict) and isinstance(d.get("id"), str) and d.get("id")]


@dataclass
class AskSageVariantProvider:
    """One AskSage protocol slice (OpenAI or Anthropic)."""

    variant: str  # "openai" | "anthropic"
    api_key: str | None = field(default=None, repr=False)
    base_url: str = field(init=False)
    models_endpoint: str = field(init=False)
    chat_endpoint: str = field(init=False)
    protocol: str = field(init=False)
    name: str = field(init=False)
    models_unavailable: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        if self.variant not in ASKSAGE_VARIANTS:
            raise ValueError(f"Unknown AskSage variant {self.variant!r}; expected {sorted(ASKSAGE_VARIANTS)}")
        cfg = ASKSAGE_VARIANTS[self.variant]
        self.base_url = cfg["base_url"]
        self.models_endpoint = cfg["models_endpoint"]
        self.chat_endpoint = cfg["chat_endpoint"]
        self.protocol = cfg["protocol"]
        self.name = f"asksage-{self.variant}"

    def _key(self, api_key: str | None = None) -> str | None:
        return api_key or self.api_key or _resolve_asksage_key(None)

    def _fetch(self, key: str | None) -> Any:
        if not key:
            raise ProviderError("auth", "No AskSage API key configured")
        if self.variant == "anthropic":
            headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
            return get_json(self.models_endpoint, token=key, headers=headers)
        return get_json(self.models_endpoint, token=key)

    def _normalize(self, item: dict) -> ModelInfo:
        mid = item["id"]
        if self.variant == "anthropic":
            display = item.get("display_name") or mid
            created = _parse_iso(item.get("created_at"))
            owned_by = "anthropic"
        else:
            display = mid
            created = _parse_epoch(item.get("created"))
            owned_by = item.get("owned_by") if isinstance(item.get("owned_by"), str) else None
        return ModelInfo(
            id=mid,
            display_name=str(display),
            provider="asksage",
            variant=self.variant,
            owned_by=owned_by,
            created=created,
            is_free=True,
            metadata={"protocol": self.variant},
        )

    def list_models(self) -> list[ModelInfo]:
        """GET the variant's models endpoint → normalized ModelInfo list.

        Anthropic variant: a 404 means AskSage doesn't expose the listing; returns
        ``[]`` and sets ``models_unavailable`` so the aggregator can fall back.
        """
        self.models_unavailable = False
        try:
            payload = self._fetch(self._key())
        except ProviderError as e:
            if self.variant == "anthropic" and e.kind == "http" and e.status_code == 404:
                self.models_unavailable = True
                return []
            raise
        return [self._normalize(item) for item in _data_list(payload)]

    def validate_key(self, api_key: str | None = None) -> bool:
        """Probe the OpenAI ``/models`` endpoint; auth failure → False."""
        key = self._key(api_key)
        if not key:
            return False
        try:
            get_json(ASKSAGE_VARIANTS["openai"]["models_endpoint"], token=key)
        except ProviderError as e:
            if e.kind == "auth":
                return False
            raise
        return True

    def status(self) -> ProviderStatus:
        try:
            models = self.list_models()
        except ProviderError as e:
            return ProviderStatus(
                provider=self.name,
                reachable=e.kind != "unreachable",
                authenticated=e.kind not in ("auth", "unreachable"),
                error=f"{e.kind}: {e}",
            )
        except Exception as e:  # noqa: BLE001 - status() must never raise
            return ProviderStatus(provider=self.name, reachable=False, authenticated=False, error=str(e))
        return ProviderStatus(provider=self.name, reachable=True, authenticated=True, models_count=len(models))


class AskSageProvider:
    """Top-level AskSage aggregator — owns one API key, exposes both protocols.

    This is what ``services/discovery`` and the UI treat as "AskSage". Harnesses
    that only speak one protocol can still pull a single ``variants[v].base_url``
    + the shared key to emit a single config entry.
    """

    name = "asksage"
    base_url = ASKSAGE_SERVER  # gateway root; not directly a completions URL

    def __init__(self, api_key: str | None = None, variants: list[str] | None = None):
        self.api_key = _resolve_asksage_key(api_key)
        wanted = variants or sorted(ASKSAGE_VARIANTS)
        self.variants: dict[str, AskSageVariantProvider] = {
            v: AskSageVariantProvider(variant=v, api_key=self.api_key) for v in wanted
        }
        self.last_errors: dict[str, ProviderError | Exception] = {}

    def list_models_by_variant(self) -> dict[str, list[ModelInfo]]:
        """``{variant: [ModelInfo, ...]}``; variants that fail are omitted (see ``last_errors``)."""
        self.last_errors = {}
        results: dict[str, list[ModelInfo]] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(self.variants))) as pool:
            futures = {v: pool.submit(p.list_models) for v, p in self.variants.items()}
            for v, fut in futures.items():
                try:
                    results[v] = fut.result()
                except Exception as e:  # noqa: BLE001 - partial-failure tolerant
                    self.last_errors[v] = e
        if not results and self.last_errors:
            raise next(iter(self.last_errors.values()))
        return results

    def list_models(self) -> list[ModelInfo]:
        """Fan out to each variant and dedupe by id, merging ``metadata['protocols']``."""
        by_variant = self.list_models_by_variant()
        anth = self.variants.get("anthropic")
        anthropic_unavailable = anth is not None and anth.models_unavailable
        merged: dict[str, ModelInfo] = {}
        for v in sorted(by_variant):
            for m in by_variant[v]:
                existing = merged.get(m.id)
                if existing is None:
                    m.metadata = dict(m.metadata)
                    m.metadata["protocols"] = [v]
                    merged[m.id] = m
                    continue
                if v not in existing.metadata["protocols"]:
                    existing.metadata["protocols"].append(v)
                if existing.created is None:
                    existing.created = m.created
                if existing.display_name == existing.id and m.display_name != m.id:
                    existing.display_name = m.display_name
        out: list[ModelInfo] = []
        for m in merged.values():
            protocols = sorted(m.metadata["protocols"])
            m.metadata["protocols"] = protocols
            m.metadata.pop("protocol", None)
            m.variant = protocols[0] if len(protocols) == 1 else None
            m.metadata["anthropic_ok"] = "anthropic" in protocols or (
                anthropic_unavailable and m.id.lower().startswith("claude")
            )
            out.append(m)
        return out

    def validate_key(self, api_key: str | None = None) -> bool:
        """Validate on the OpenAI ``/models`` endpoint."""
        probe = self.variants.get("openai") or AskSageVariantProvider(variant="openai", api_key=self.api_key)
        return probe.validate_key(api_key or self.api_key)

    def status(self) -> ProviderStatus:
        """Gateway-level status aggregated over variants. Never raises."""
        try:
            models = self.list_models()
        except ProviderError as e:
            return ProviderStatus(
                provider=self.name,
                reachable=e.kind != "unreachable",
                authenticated=e.kind not in ("auth", "unreachable"),
                error=f"{e.kind}: {e}",
            )
        except Exception as e:  # noqa: BLE001 - status() must never raise
            return ProviderStatus(provider=self.name, reachable=False, authenticated=False, error=str(e))
        errors = [f"{v}: {e}" for v, e in self.last_errors.items()]
        return ProviderStatus(
            provider=self.name,
            reachable=True,
            authenticated=True,
            error="; ".join(errors) or None,
            models_count=len(models),
        )

    def status_by_variant(self) -> dict[str, ProviderStatus]:
        return {v: p.status() for v, p in self.variants.items()}
