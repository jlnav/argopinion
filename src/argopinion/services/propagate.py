"""Credential + endpoint propagation into harness configs (Sync Center).

README spec (Harnesses tab — Sync Center):
- Preview first: ``build_plan(dry_run=True)`` returns a PropagationPlan whose
  per-harness ``preview()`` output is a unified diff — "Check for Updates"
  never writes.
- ``apply(plan)`` delegates to each adapter's ``sync()`` (atomic writes +
  timestamped ``<name>.bak.<YYYYMMDD-HHMMSS>`` backups) and records
  ``last_sync``/``last_backup`` per harness plus a top-level
  ``last_sync_batch`` in the harness registry (~/.argopinion/harnesses.toml).
- ``undo_last_sync()`` restores the previous file (exact bytes) for every
  harness touched by the last sync batch.

Security: secrets are never written inline — adapters use ``apiKeyHelper``
(Claude Code) or ``{env:VAR}`` (opencode) indirection.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import harnesses as harness_registry
from ..harnesses.base import Selection, SyncResult
from ..utils.fs import backup_file

if TYPE_CHECKING:
    from ..data.catalog import Catalog

BATCH_KEY = "last_sync_batch"


@dataclass
class HarnessPlan:
    name: str
    adapter: Any
    selection: Selection | None = None
    diff: str = ""
    removed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    skipped: str | None = None  # reason this item is a no-op (e.g. sync with no config file)


@dataclass
class PropagationPlan:
    items: list[HarnessPlan]
    dry_run: bool = False
    catalog: Catalog | None = None

    @property
    def has_changes(self) -> bool:
        return any(i.diff for i in self.items if i.error is None and i.skipped is None)


def _adapter_class(name: str) -> type:
    for cls in harness_registry.HARNESS_ADAPTERS:
        if cls.name == name:
            return cls
    raise KeyError(f"unknown harness {name!r}; known: {', '.join(harness_registry.adapter_names())}")


def _make_adapter(name: str, *, prune: bool, force: bool) -> Any:
    cls = _adapter_class(name)
    if name in ("opencode", "maki"):
        return cls(prune=prune, force=force)
    if name == "claude-code":
        return cls(force=force)
    return cls()


def _err(exc: BaseException) -> str:
    return str(exc) or exc.__class__.__name__


def enabled_harnesses(registry: dict[str, Any] | None = None) -> list[str]:
    registry = registry if registry is not None else harness_registry.load_registry()
    return [e["name"] for e in registry.get("harnesses", []) if e.get("enabled") and e.get("name")]


def build_plan(
    selected: list[str] | None = None,
    sel: Selection | None = None,
    *,
    catalog: Catalog | None = None,
    prune: bool = False,
    force: bool = False,
    dry_run: bool = False,
) -> PropagationPlan:
    """Per-harness diff preview. ``selected=None`` ⇒ every registry entry with ``enabled=True``."""
    if catalog is None:
        from . import discovery

        catalog = discovery.get_cached_catalog()
    names = list(selected) if selected is not None else enabled_harnesses()
    items: list[HarnessPlan] = []
    for name in names:
        item = HarnessPlan(name=name, adapter=None, selection=sel)
        items.append(item)
        try:
            item.adapter = _make_adapter(name, prune=prune, force=force)
        except Exception as exc:  # noqa: BLE001
            item.error = _err(exc)
            continue
        try:
            if sel is None:
                missing = [p for p in item.adapter.config_paths if not Path(p).exists()]
                if missing and len(missing) == len(item.adapter.config_paths):
                    item.skipped = f"no config at {missing[0]}; nothing to sync (use swap to create one)"
                    continue
            item.diff = item.adapter.preview(sel, catalog)
            if sel is None and hasattr(item.adapter, "removed_models"):
                item.removed = list(item.adapter.removed_models(catalog))
            if hasattr(item.adapter, "check_warnings"):
                item.warnings = list(item.adapter.check_warnings(catalog))
        except Exception as exc:  # noqa: BLE001 - IncompatibleSelection, parse errors, …
            item.error = _err(exc)
    return PropagationPlan(items=items, dry_run=dry_run, catalog=catalog)


def apply(plan: PropagationPlan) -> list[SyncResult]:
    """Sync each error-free item; record writes in the registry (no-op bookkeeping on dry-run)."""
    catalog = plan.catalog
    if catalog is None:
        from . import discovery

        catalog = discovery.get_cached_catalog()
    results: list[SyncResult] = []
    written: list[str] = []
    for item in plan.items:
        if item.error is not None or item.skipped is not None or item.adapter is None:
            continue
        try:
            result = item.adapter.sync(item.selection, catalog, dry_run=plan.dry_run)
        except Exception as exc:  # noqa: BLE001
            result = SyncResult(item.name, updated=False, error=_err(exc))
        results.append(result)
        if result.updated and not plan.dry_run:
            written.append(item.name)

    if written:
        registry = harness_registry.load_registry()
        now = datetime.now(UTC).isoformat(timespec="seconds")
        by_name = {r.harness: r for r in results}
        adapters = {i.name: i.adapter for i in plan.items}
        for name in written:
            res = by_name[name]
            harness_registry.upsert_entry(
                registry,
                name,
                last_sync=now,
                last_backup=str(res.backup_path) if res.backup_path else None,
                config_paths=list(getattr(adapters[name], "config_paths", []) or []),
            )
        registry[BATCH_KEY] = written
        harness_registry.save_registry(registry)
    return results


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o7777 if path.exists() else None
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _config_path(name: str, entry: dict[str, Any]) -> Path | None:
    paths = entry.get("config_paths") or []
    if paths:
        return Path(paths[0])
    try:
        return Path(_make_adapter(name, prune=False, force=False).config_paths[0])
    except Exception:  # noqa: BLE001
        return None


def undo_last_sync() -> list[tuple[str, Path | None, str]]:
    """Restore every harness touched by the last sync; returns ``(name, restored_path, message)``."""
    registry = harness_registry.load_registry()
    batch = list(registry.get(BATCH_KEY) or [])
    out: list[tuple[str, Path | None, str]] = []
    for name in batch:
        entry = harness_registry.registry_entry(registry, name) or {}
        path = _config_path(name, entry)
        if path is None:
            out.append((name, None, "no config path recorded; nothing restored"))
            continue
        last_backup = entry.get("last_backup")
        try:
            if last_backup:
                src = Path(last_backup)
                if not src.exists():
                    out.append((name, None, f"backup {src} is missing; nothing restored"))
                    continue
                safety = backup_file(path) if path.exists() else None
                _write_bytes_atomic(path, src.read_bytes())
                msg = f"restored {path} from {src}"
                if safety:
                    msg += f" (pre-undo copy: {safety})"
                out.append((name, path, msg))
            elif path.exists():
                safety = backup_file(path)
                path.unlink()
                out.append((name, path, f"removed {path} (created by last sync; saved to {safety})"))
            else:
                out.append((name, None, f"{path} already absent"))
        except OSError as exc:
            out.append((name, None, f"failed: {exc}"))
    registry.pop(BATCH_KEY, None)
    if batch:
        harness_registry.save_registry(registry)
    return out
