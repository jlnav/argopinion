"""Normalized catalog of models across providers.

JSON schema::

    {
      "refreshed_at": "2026-11-19T...",
      "providers": {
        "alcf": {
          "status": {"provider": "alcf", "reachable": true, "authenticated": true},
          "models": [{"id": "model-id", "provider": "alcf", ...}],
          "refreshed_at": "2026-11-19T...",
          "stale": false
        }
      }
    }

All timestamps are ISO-8601 strings. Unknown keys are ignored when loading so
older and newer cache schemas can be read safely.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..providers.base import ModelInfo, ProviderStatus


@dataclass
class ProviderCatalog:
    status: ProviderStatus | None = None
    models: list[ModelInfo] = field(default_factory=list)
    refreshed_at: datetime | None = None
    stale: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.to_dict() if self.status is not None else None,
            "models": [model.to_dict() for model in self.models],
            "refreshed_at": self.refreshed_at.isoformat() if self.refreshed_at is not None else None,
            "stale": self.stale,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProviderCatalog:
        refreshed_at = data.get("refreshed_at")
        raw_models = data.get("models", [])
        if not isinstance(raw_models, list):
            raw_models = []
        # Skip non-dict model entries instead of crashing on a corrupt cache.
        models = [ModelInfo.from_dict(model) for model in raw_models if isinstance(model, dict)]
        return cls(
            status=ProviderStatus.from_dict(data["status"])
            if isinstance(data.get("status"), dict)
            else None,
            models=models,
            refreshed_at=datetime.fromisoformat(refreshed_at) if isinstance(refreshed_at, str) else None,
            stale=bool(data.get("stale", False)),
        )


@dataclass
class Catalog:
    providers: dict[str, ProviderCatalog] = field(default_factory=dict)
    refreshed_at: datetime | None = None

    def all_models(self) -> list[ModelInfo]:
        """Flatten across providers (provider field distinguishes origin)."""
        return [model for provider in self.providers.values() for model in provider.models]

    def to_dict(self) -> dict[str, Any]:
        return {
            "providers": {name: provider.to_dict() for name, provider in self.providers.items()},
            "refreshed_at": self.refreshed_at.isoformat() if self.refreshed_at is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Catalog:
        if not isinstance(data, dict):
            raise ValueError(f"Catalog.from_dict expects a mapping at the root, got {type(data).__name__}")  # noqa: TRY004
        providers = data.get("providers", {})
        if not isinstance(providers, dict):
            providers = {}
        refreshed_at = data.get("refreshed_at")
        return cls(
            providers={
                name: ProviderCatalog.from_dict(provider)
                for name, provider in providers.items()
                if isinstance(provider, dict)
            },
            refreshed_at=datetime.fromisoformat(refreshed_at) if isinstance(refreshed_at, str) else None,
        )


@dataclass
class CatalogDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)


def _catalog_path(path: str | Path | None) -> Path:
    if path is None:
        from ..config import catalog_cache

        path = catalog_cache()
    return Path(path)


def load_catalog(path: str | Path | None = None) -> Catalog | None:
    """Load a cached catalog, returning None when it does not exist."""
    catalog_path = _catalog_path(path)
    try:
        with catalog_path.open(encoding="utf-8") as catalog_file:
            data = json.load(catalog_file)
    except FileNotFoundError:
        return None
    return Catalog.from_dict(data)


def save_catalog(catalog: Catalog, path: str | Path | None = None) -> None:
    """Atomically persist a catalog using a temporary file in its directory."""
    catalog_path = _catalog_path(path)
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=catalog_path.parent, prefix=f".{catalog_path.name}.", delete=False
        ) as temp_file:
            temp_path = temp_file.name
            json.dump(catalog.to_dict(), temp_file, indent=2)
            temp_file.write("\n")
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, catalog_path)
    finally:
        if temp_path is not None and os.path.exists(temp_path):
            os.unlink(temp_path)


def _model_key(model: ModelInfo) -> tuple[str, str | None, str]:
    return model.provider, model.cluster, model.id


def _display_key(key: tuple[str, str | None, str]) -> str:
    provider, cluster, model_id = key
    return f"{provider}/{cluster}:{model_id}" if cluster else f"{provider}:{model_id}"


def diff_catalogs(old: Catalog | None, new: Catalog) -> CatalogDiff:
    """Compare catalogs by provider, cluster, and model id."""
    old_models = {_model_key(model): model for model in old.all_models()} if old is not None else {}
    new_models = {_model_key(model): model for model in new.all_models()}
    old_keys, new_keys = set(old_models), set(new_models)
    changed_fields = (
        "context_length",
        "supports_tools",
        "supports_vision",
        "price_input_per_mtok",
        "price_output_per_mtok",
        "recommended",
        "display_name",
    )

    def _change_signature(model: ModelInfo) -> tuple[Any, ...]:
        metadata = model.metadata if isinstance(model.metadata, dict) else {}
        return tuple(getattr(model, name) for name in changed_fields) + (metadata.get("anthropic_ok"),)

    changed = [
        _display_key(key)
        for key in old_keys & new_keys
        if _change_signature(old_models[key]) != _change_signature(new_models[key])
    ]
    return CatalogDiff(
        added=sorted(_display_key(key) for key in new_keys - old_keys),
        removed=sorted(_display_key(key) for key in old_keys - new_keys),
        changed=sorted(changed),
    )
