"""Harness registry — discovery + the managed-harness log.

README (Harnesses tab, Sync Center): the app keeps a log of every
harness/config it manages at ~/.argopinion/harnesses.toml
(config.HARNESS_REGISTRY). That registry powers:
- "Scan for Harnesses" → detect() every known adapter, let user opt in/out
- "Sync All"           → sync every opted-in harness
- "Undo Last Sync"     → restore latest backup per registered harness

Registry schema (TOML sketch):

    [[harnesses]]
    name = "claude-code"        # adapter name (see HARNESS_ADAPTERS)
    enabled = true              # user opt-in
    config_paths = [...]
    last_sync = "2026-11-18T12:00:00"
    last_backup = "/Users/.../settings.json.bak.20261118-120000"

Add a new harness by writing an adapter (see claude_code.py) and appending
its class to HARNESS_ADAPTERS — nothing else to teach the UI/CLI.
"""

from __future__ import annotations

import tomllib
from contextlib import suppress
from typing import Any

import tomli_w

from ..config import harness_registry
from ..utils.fs import atomic_write
from .base import (
    Harness,
    HarnessStatus,
    IncompatibleSelection,
    JsonHarnessBase,
    Selection,
    SyncResult,
    TestResult,
)
from .claude_code import ClaudeCodeHarness
from .maki import MakiHarness
from .opencode import OpenCodeHarness

# PiHarness (pi.py) is future work and intentionally not registered.
HarnessAdapterClass = type[ClaudeCodeHarness] | type[OpenCodeHarness] | type[MakiHarness]
HARNESS_ADAPTERS: tuple[HarnessAdapterClass, ...] = (ClaudeCodeHarness, OpenCodeHarness, MakiHarness)

__all__ = [
    "HARNESS_ADAPTERS",
    "Harness",
    "HarnessStatus",
    "IncompatibleSelection",
    "JsonHarnessBase",
    "Selection",
    "SyncResult",
    "TestResult",
    "adapter_names",
    "detect_all",
    "get_adapter",
    "load_registry",
    "registry_entry",
    "save_registry",
    "upsert_entry",
]


def adapter_names() -> list[str]:
    return [cls.name for cls in HARNESS_ADAPTERS]


def get_adapter(name: str) -> ClaudeCodeHarness | OpenCodeHarness | MakiHarness:
    """Instantiate the adapter registered under `name` (KeyError if unknown)."""
    for cls in HARNESS_ADAPTERS:
        if cls.name == name:
            return cls()
    raise KeyError(f"unknown harness {name!r}; known: {', '.join(adapter_names())}")


def load_registry() -> dict[str, Any]:
    """Read harnesses.toml; returns {'harnesses': []} if missing.

    Raises ValueError naming the file when the TOML is malformed — callers
    should treat this as fatal and refuse to touch any config before it is fixed.
    """
    path = harness_registry()
    if not path.exists():
        return {"harnesses": []}
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"malformed harness registry {path}: {exc}") from exc
    data.setdefault("harnesses", [])
    return data


def save_registry(registry: dict[str, Any]) -> None:
    """Atomically write harnesses.toml (None values dropped; TOML has no null)."""
    clean = dict(registry)
    clean["harnesses"] = [
        {k: v for k, v in entry.items() if v is not None} for entry in registry.get("harnesses", [])
    ]
    atomic_write(harness_registry(), tomli_w.dumps(clean), backup=False)


def registry_entry(registry: dict[str, Any], name: str) -> dict[str, Any] | None:
    for entry in registry.get("harnesses", []):
        if entry.get("name") == name:
            return entry
    return None


def upsert_entry(registry: dict[str, Any], name: str, **fields: Any) -> dict[str, Any]:
    """Update (or create) the entry for `name` in place; returns the entry."""
    entry = registry_entry(registry, name)
    if entry is None:
        entry = {"name": name, "enabled": True, "config_paths": []}
        registry.setdefault("harnesses", []).append(entry)
    for key, value in fields.items():
        if key == "config_paths" and value is not None:
            value = [str(p) for p in value]
        entry[key] = value
    return entry


def detect_all() -> list[HarnessStatus]:
    """Run detect() on every adapter; failures become HarnessStatus.error."""
    results: list[HarnessStatus] = []
    for cls in HARNESS_ADAPTERS:
        name = getattr(cls, "name", cls.__name__)
        adapter = None
        try:
            adapter = cls()
            results.append(adapter.detect())
        except Exception as e:  # noqa: BLE001 - one broken adapter must not hide the rest
            paths = []
            with suppress(Exception):
                raw_paths = getattr(adapter if adapter is not None else cls, "config_paths", [])
                paths = list(raw_paths) if isinstance(raw_paths, (list, tuple)) else []
            msg = str(e) or e.__class__.__name__
            results.append(HarnessStatus(name, False, False, paths, error=msg))
    return results
