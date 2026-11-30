"""Provider abstraction.

Each provider (ALCF, AskSage, Argo) implements this protocol so discovery + UI
can treat them uniformly.

Design notes:
- list_models() hits the live endpoint (/v1/models or equivalent) and returns
  normalized ModelInfo. Cache fallback lives in services/discovery.
- validate_key() does a cheap authenticated request to confirm credentials.
- All network I/O via requests — keep timeouts short (5s).
- Fields `price_*_per_mtok`, `aa_score`, `is_free` are what the Models tab
  sorts/badges on (README: Newest/Strongest/Cheapest + `💰 Free` /
  `👑 Strongest`). Providers that can't supply them leave them None; the
  catalog may backfill from the Artificial Analysis daily cache
  (see config.ARTIFICIAL_ANALYSIS_CACHE).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass
class ModelInfo:
    id: str                      # provider-native id, e.g. "gpt-oss-120b" or "meta-llama/Llama-3.1-8B-Instruct"
    display_name: str            # human label
    provider: str                # "alcf" | "alcf-sophia" | "alcf-minerva" | "alcf-tara" | "alcf-metis" | "asksage" | "asksage-openai" | "asksage-anthropic" | "argo"
    cluster: str | None = None  # ALCF: "sophia" | "minerva" | "tara" | "metis"
    variant: str | None = None  # AskSage: "openai" | "anthropic"; ALCF mirrors cluster
    owned_by: str | None = None
    context_length: int | None = None
    supports_tools: bool = False
    supports_vision: bool = False
    supports_streaming: bool = True
    created: datetime | None = None  # drives the "🆕 New (7d)" badge / Newest sort
    # --- Pricing / strength (Models tab) ----------------------------------
    price_input_per_mtok: float | None = None   # $ per 1M input tokens; None = unknown/free-tier
    price_output_per_mtok: float | None = None
    aa_score: float | None = None               # Artificial Analysis index (Strongest sort)
    is_free: bool = False                          # drives 💰 Free badge / --free-only filter
    recommended: bool | None = None                # opinionated curation; None = unknown (treated as not recommended)
    priority: int | None = None                   # curated rank for harness picker (lower = earlier)
    metadata: dict = field(default_factory=dict)   # raw capabilities + framework, base_url, api_protocols, reasoning, etc.

    def to_dict(self) -> dict:
        """Serialize model metadata, encoding datetimes as ISO strings."""
        result = {name: getattr(self, name) for name in self.__dataclass_fields__}
        result["created"] = self.created.isoformat() if self.created is not None else None
        return result

    @classmethod
    def from_dict(cls, data: dict) -> ModelInfo:
        """Deserialize model metadata, ignoring unknown keys and missing fields."""
        fields = cls.__dataclass_fields__
        values = {key: value for key, value in data.items() if key in fields}
        created = values.get("created")
        if isinstance(created, str):
            values["created"] = datetime.fromisoformat(created)
        return cls(**values)


@dataclass
class ProviderStatus:
    provider: str
    reachable: bool
    authenticated: bool
    error: str | None = None
    models_count: int = 0

    def to_dict(self) -> dict:
        """Serialize provider status."""
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @classmethod
    def from_dict(cls, data: dict) -> ProviderStatus:
        """Deserialize provider status, ignoring unknown keys and missing fields."""
        fields = cls.__dataclass_fields__
        return cls(**{key: value for key, value in data.items() if key in fields})


class Provider(Protocol):
    name: str
    base_url: str

    def list_models(self) -> list[ModelInfo]: ...
    def validate_key(self, api_key: str) -> bool: ...
    def status(self) -> ProviderStatus: ...
