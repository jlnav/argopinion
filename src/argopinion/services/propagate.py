"""Credential + endpoint propagation into harness configs (Sync Center).

README spec (Harnesses tab — Sync Center):
- Preview first: ``build_plan(dry_run=True)`` returns a PropagationPlan whose
  per-harness ``preview()`` output is a unified diff — "Check for Updates"
  never writes. Prune options are passed to opencode, maki, and pi.
- ``apply(plan)`` delegates to each adapter's ``sync()`` (atomic writes +
  timestamped ``<name>.bak.<YYYYMMDD-HHMMSS>`` backups) and records
  ``last_sync``/``last_backup`` per harness plus a top-level
  ``last_sync_batch`` in the harness registry (~/.argopinion/harnesses.toml).
- ``undo_last_sync()`` restores the previous file (exact bytes) for every
  harness touched by the last sync batch.
- Undo history is kept in a top-level ``history`` list (``{batch, harness,
  backup[, path, target]}``, capped at ``HISTORY_CAP``) so repeated syncs can be undone
  one batch at a time. Older registries without ``history`` still work:
  ``undo_last_sync()`` falls back to ``last_sync_batch`` + per-entry
  ``last_backup``. Records without a target can only undo paths without symlinks.
- ``apply()`` re-checks each target file's content hash against what the
  preview saw; if a file changed in between, that harness is refused (nothing
  is written) instead of silently writing something other than the preview.

Security: secrets are never written inline — adapters use ``apiKeyHelper``
(Claude Code) or ``{env:VAR}`` (opencode) indirection.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

from .. import harnesses as harness_registry
from ..harnesses.base import NOTE_NO_MODELS, Selection, SyncResult, format_sync_notes
from ..utils.fs import backup_file

if TYPE_CHECKING:
    from ..data.catalog import Catalog

BATCH_KEY = "last_sync_batch"
HISTORY_KEY = "history"
HISTORY_CAP = 20

_MISSING = "<missing>"


@dataclass
class HarnessPlan:
    name: str
    adapter: Any
    selection: Selection | None = None
    diff: str = ""
    removed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # why parts of a sync wrote nothing (per backend)
    error: str | None = None
    skipped: str | None = None  # reason this item is a no-op (e.g. sync with no config file)
    source_hashes: dict[str, str] = field(default_factory=dict)  # path -> content hash at preview time


@dataclass
class PropagationPlan:
    items: list[HarnessPlan]
    dry_run: bool = False
    catalog: Catalog | None = None

    @property
    def has_changes(self) -> bool:
        return any(i.diff for i in self.items if i.error is None and i.skipped is None)


def _adapter_class(name: str) -> harness_registry.HarnessAdapterClass:
    for cls in harness_registry.HARNESS_ADAPTERS:
        if cls.name == name:
            return cls
    raise KeyError(f"unknown harness {name!r}; known: {', '.join(harness_registry.adapter_names())}")


def _make_adapter(name: str, *, prune: bool, force: bool, prune_nonrecommended: bool = False) -> Any:
    cls = _adapter_class(name)
    if name in ("opencode", "maki", "pi"):
        configurable_cls = cast(
            type[harness_registry.OpenCodeHarness] | type[harness_registry.MakiHarness] | type[harness_registry.PiHarness], cls
        )
        return configurable_cls(prune=prune, force=force, prune_nonrecommended=prune_nonrecommended)
    if name == "claude-code":
        return cls(force=force)
    return cls()


def _err(exc: BaseException) -> str:
    return str(exc) or exc.__class__.__name__


def enabled_harnesses(registry: dict[str, Any] | None = None) -> list[str]:
    registry = registry if registry is not None else harness_registry.load_registry()
    return [e["name"] for e in registry.get("harnesses", []) if e.get("enabled") and e.get("name")]


def _content_hash(path: Path) -> str:
    """Stable fingerprint of a file's bytes; sentinel values when missing/unreadable."""
    try:
        if not path.exists():
            return _MISSING
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        return f"<error:{exc}>"


def _watch_hash(path: Path, *, opencode: bool) -> str:
    if opencode and path.is_symlink():
        return f"<symlink:{os.readlink(path)}>:{_content_hash(path)}"
    return _content_hash(path)


def _hash_paths(paths: Any, *, opencode: bool = False) -> dict[str, str]:
    return {str(p): _watch_hash(Path(p), opencode=opencode) for p in paths or []}


def _stale_reason(item: HarnessPlan) -> str | None:
    """Return an error message if any config file changed since the plan was built."""
    for raw, expected in (item.source_hashes or {}).items():
        current = _watch_hash(Path(raw), opencode=item.name == "opencode")
        if current != expected:
            return f"{raw} changed on disk since preview; refusing to apply (re-run preview/plan and try again)"
    return None


def build_plan(
    selected: list[str] | None = None,
    sel: Selection | None = None,
    *,
    catalog: Catalog | None = None,
    prune: bool = False,
    force: bool = False,
    prune_nonrecommended: bool = False,
    dry_run: bool = False,
) -> PropagationPlan:
    """Per-harness diff preview. ``selected=None`` ⇒ every registry entry with ``enabled=True``."""
    if catalog is None:
        from . import discovery

        catalog = discovery.get_cached_catalog()
    names = list(dict.fromkeys(selected)) if selected is not None else list(dict.fromkeys(enabled_harnesses()))
    items: list[HarnessPlan] = []
    for name in names:
        item = HarnessPlan(name=name, adapter=None, selection=sel)
        items.append(item)
        try:
            item.adapter = _make_adapter(name, prune=prune, force=force, prune_nonrecommended=prune_nonrecommended)
        except Exception as exc:  # noqa: BLE001
            item.error = _err(exc)
            continue
        try:
            paths = getattr(item.adapter, "plan_watch_paths", None)
            if paths is None:
                paths = getattr(item.adapter, "config_paths", [])
            item.source_hashes = _hash_paths(paths, opencode=name == "opencode")
            if sel is None:
                primary = getattr(item.adapter, "config_path", None)
                primaries = [primary] if primary is not None else list(item.adapter.config_paths)
                missing = [p for p in primaries if not Path(p).exists()]
                # A fresh install: sync may create the file, but only if it has
                # something to put in it (claude-code sync never does).
                if missing and len(missing) == len(primaries) and not item.adapter.render(None, catalog):
                    item.skipped = f"no config at {missing[0]} and nothing to add"
                    item.notes = format_sync_notes(list(getattr(item.adapter, "last_notes", []) or []))
                    continue
            item.diff = item.adapter.preview(sel, catalog)
            if sel is None:
                notes = list(getattr(item.adapter, "last_notes", []) or [])
                if item.diff:  # something is being written: "not connected" is noise, keep actionable notes
                    notes = [n for n in notes if n[2] != NOTE_NO_MODELS]
                item.notes = format_sync_notes(notes)
            if sel is None and hasattr(item.adapter, "removed_models"):
                item.removed = list(item.adapter.removed_models(catalog))
            if hasattr(item.adapter, "check_warnings"):
                item.warnings = list(item.adapter.check_warnings(catalog))
        except Exception as exc:  # noqa: BLE001 - IncompatibleSelection, parse errors, …
            item.error = _err(exc)
    return PropagationPlan(items=items, dry_run=dry_run, catalog=catalog)


def _record_sync(
    registry: dict[str, Any],
    item: HarnessPlan,
    result: SyncResult,
    *,
    now: str,
    batch_id: str,
    written: list[str],
    targets: dict[str, str],
) -> None:
    """Persist undo state for one just-written harness; caller saves the registry."""
    name = item.name
    entry: dict[str, Any] = {"batch": batch_id, "harness": name}
    if result.backup_path:
        entry["backup"] = str(result.backup_path)
    written_path = result.written_path
    if written_path is None:
        paths = list(getattr(item.adapter, "config_paths", []) or [])
        written_path = paths[0] if paths else None
    target = targets.get(str(written_path)) if written_path is not None else None
    if written_path is not None:
        entry["path"] = str(written_path)
    if target is not None:
        entry["target"] = target
    extras = [
        {k: v for k, v in (("path", str(path)), ("backup", str(bak) if bak else None), ("target", targets.get(str(path)))) if v}
        for path, bak in result.extra_writes
    ]
    if extras:
        entry["extra"] = extras
    harness_registry.upsert_entry(
        registry,
        name,
        last_sync=now,
        last_backup=str(result.backup_path) if result.backup_path else None,
        last_sync_target=target,
        config_paths=list(getattr(item.adapter, "config_paths", []) or []),
    )
    history = [h for h in (registry.get(HISTORY_KEY) or []) if isinstance(h, dict)]
    history.append(entry)
    registry[HISTORY_KEY] = history[-HISTORY_CAP:]
    registry[BATCH_KEY] = list(written)
    harness_registry.save_registry(registry)


def apply(plan: PropagationPlan) -> list[SyncResult]:
    """Sync each error-free item; record writes in the registry (no-op bookkeeping on dry-run).

    The registry is loaded (and validated) BEFORE any file is written; a malformed
    harnesses.toml therefore aborts the apply with nothing written. Undo state is
    recorded incrementally after each harness is written, so a mid-loop failure
    leaves the registry covering the harnesses that did get written.
    """
    catalog = plan.catalog
    if catalog is None:
        from . import discovery

        catalog = discovery.get_cached_catalog()
    # Fail fast: an unreadable/malformed registry must abort before ANY writes.
    registry = harness_registry.load_registry()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    batch_id = f"{now}-{uuid4().hex[:8]}"
    results: list[SyncResult] = []
    written: list[str] = []
    for item in plan.items:
        if item.error is not None or item.skipped is not None or item.adapter is None:
            continue
        stale = _stale_reason(item)
        if stale:
            results.append(SyncResult(item.name, updated=False, error=stale))
            continue
        try:
            targets = {
                str(p): os.path.realpath(p) for p in (getattr(item.adapter, "config_paths", []) or [])
            }
            result = item.adapter.sync(item.selection, catalog, dry_run=plan.dry_run)
        except Exception as exc:  # noqa: BLE001
            result = SyncResult(item.name, updated=False, error=_err(exc))
        results.append(result)
        if result.updated and not plan.dry_run:
            written.append(item.name)
            try:
                _record_sync(registry, item, result, now=now, batch_id=batch_id, written=written, targets=targets)
            except Exception as exc:  # noqa: BLE001 - config file already written; surface it
                suffix = f"registry update failed: {_err(exc)}"
                result.error = f"{result.error}; {suffix}" if result.error else suffix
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


def _restore_one(
    name: str, path: Path | None, backup: Any, recorded_target: Any = None
) -> tuple[str, Path | None, str, bool]:
    try:
        if path is None:
            return (name, None, "no config path recorded; nothing restored", False)
        if name == "opencode" and path.name in ("opencode.json", "opencode.jsonc"):
            alternate = path.with_suffix(".jsonc" if path.suffix == ".json" else ".json")
            if alternate.exists() or alternate.is_symlink():
                return (name, None, f"{alternate} exists; refusing ambiguous OpenCode undo", False)
            if path.is_symlink() and not path.exists():
                return (name, None, f"{path} is a dangling symlink; refusing undo", False)
        current_target = Path(os.path.realpath(path))
        target = Path(recorded_target) if recorded_target else Path(os.path.abspath(path))
        if current_target != target:
            return (name, None, f"{path} target changed or cannot be verified; refusing undo", False)
        if backup:
            src = Path(backup)
            if not src.exists():
                return (name, None, f"backup {src} is missing; nothing restored", False)
            safety = backup_file(target) if target.exists() else None
            _write_bytes_atomic(target, src.read_bytes())
            msg = f"restored {path} from {src}"
            if safety:
                msg += f" (pre-undo copy: {safety})"
            return (name, path, msg, True)
        if target.exists():
            safety = backup_file(target)
            target.unlink()
            return (name, path, f"removed {path} (created by last sync; saved to {safety})", True)
        return (name, None, f"{path} already absent", True)
    except OSError as exc:
        return (name, None, f"failed: {exc}", False)


def _clear_last_backup(registry: dict[str, Any], name: str) -> None:
    entry = harness_registry.registry_entry(registry, name)
    if entry is not None:
        entry.pop("last_backup", None)
        entry.pop("last_sync_target", None)


def undo_last_sync(harness: str | None = None) -> list[tuple[str, Path | None, str]]:
    """Restore the most recent sync batch (or the most recent batch for ``harness``).

    Returns ``(name, restored_path, message)`` per restored harness. Consumed
    history entries are removed; per-harness ``last_backup`` pointers are
    cleared so a second undo does not re-apply the same backup. Falls back to
    the legacy ``last_sync_batch``/``last_backup`` scheme for registries written
    before history tracking existed.
    """
    registry = harness_registry.load_registry()
    history = [h for h in (registry.get(HISTORY_KEY) or []) if isinstance(h, dict) and h.get("harness")]
    out: list[tuple[str, Path | None, str]] = []
    if history:
        if harness is not None:
            target = next((h.get("batch") for h in reversed(history) if h.get("harness") == harness), None)
            selected = [h for h in history if h.get("harness") == harness and h.get("batch") == target]
        else:
            target = history[-1].get("batch")
            selected = [h for h in history if h.get("batch") == target]
        restored_ids: set[int] = set()
        for entry in selected:
            name = str(entry["harness"])
            if entry.get("path"):
                path: Path | None = Path(entry["path"])
            else:
                path = _config_path(name, harness_registry.registry_entry(registry, name) or {})
            restored_name, restored_path, message, success = _restore_one(
                name, path, entry.get("backup"), entry.get("target")
            )
            out.append((restored_name, restored_path, message))
            for extra in entry.get("extra") or []:
                if not isinstance(extra, dict) or not extra.get("path"):
                    continue
                _, e_path, e_msg, e_ok = _restore_one(
                    name, Path(extra["path"]), extra.get("backup"), extra.get("target")
                )
                out.append((name, e_path, e_msg))
                success = success and e_ok
            if success:
                restored_ids.add(id(entry))
                _clear_last_backup(registry, name)
        remaining = [h for h in history if id(h) not in restored_ids]
        if remaining:
            registry[HISTORY_KEY] = remaining[-HISTORY_CAP:]
            latest = remaining[-1].get("batch")
            registry[BATCH_KEY] = [str(h.get("harness")) for h in remaining if h.get("batch") == latest]
        else:
            registry.pop(HISTORY_KEY, None)
            registry.pop(BATCH_KEY, None)
        harness_registry.save_registry(registry)
        return out
    # Legacy path: registry written before history tracking existed.
    batch = list(registry.get(BATCH_KEY) or [])
    if harness is not None:
        batch = [n for n in batch if n == harness]
    restored: list[str] = []
    for name in batch:
        entry = harness_registry.registry_entry(registry, name) or {}
        path = _config_path(name, entry)
        restored_name, restored_path, message, success = _restore_one(
            name, path, entry.get("last_backup"), entry.get("last_sync_target")
        )
        out.append((restored_name, restored_path, message))
        if success:
            restored.append(name)
            _clear_last_backup(registry, name)
    if batch:
        remaining_batch = [n for n in (registry.get(BATCH_KEY) or []) if n not in restored]
        if remaining_batch:
            registry[BATCH_KEY] = remaining_batch
        else:
            registry.pop(BATCH_KEY, None)
        harness_registry.save_registry(registry)
    return out
