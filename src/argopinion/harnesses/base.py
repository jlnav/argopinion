"""Harness abstraction — one adapter per downstream config format.

Key idea: `sync()` must be *idempotent* and *non-destructive*:
- Reads existing config (if present) → merges provider endpoints/keys
- Writes atomically (tmp file + rename) and backs up previous version
  (<name>.bak.<YYYYMMDD-HHMMSS>) before any write
- Never clobbers unrelated user settings (deep-merge)

README spec (Harnesses tab — "Sync Center"):
- detect()           → Is this harness installed? Its config path(s)? Parseable?
- preview()          → unified diff ("Check for Updates") — MUST match what sync() writes
- sync()             → atomic write; returns SyncResult(backup_path=…)
- test_call()        → "Test After Sync" — send one tiny prompt through the
                       freshly-written config; ✓/✗ with latency + first tokens
- models_config_entry() → provider→model mapping this harness expects

Each harness declares:
- config_paths: list[Path] it manages
- detect(): is this harness installed / has config?
- preview(changes): unified diff string for the UI/CLI
- sync(changes, dry_run=False): apply, return SyncResult
- test_call(): SyncResult-adjacent TestResult

Registry: harnesses are opt-in per machine; the set + last-sync metadata is
persisted to ~/.argopinion/harnesses.toml (config.HARNESS_REGISTRY) so
"Sync All" and "Undo Last Sync" know what they manage.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..utils.fs import atomic_write, load_jsonc, unified_diff

if TYPE_CHECKING:
    from ..data.catalog import Catalog


@dataclass
class Selection:
    backend: str
    model: str
    cluster: str | None = None


class IncompatibleSelection(ValueError):
    """Raised by render() when the backend/model cannot drive this harness."""


@dataclass
class HarnessStatus:
    name: str
    installed: bool
    config_exists: bool
    config_paths: list[Path]
    error: str | None = None


@dataclass
class SyncResult:
    harness: str
    updated: bool
    backup_path: Path | None = None
    error: str | None = None
    diff: str = ""
    removed_models: list[str] = field(default_factory=list)
    written_path: Path | None = None


@dataclass
class TestResult:
    __test__ = False  # not a pytest class

    harness: str
    ok: bool
    latency_ms: float | None = None
    detail: str = ""          # error message, or first ~200 chars of response
    backend: str | None = None
    model: str | None = None


class Harness(Protocol):
    name: str
    config_paths: list[Path]

    def detect(self) -> HarnessStatus: ...
    def current(self) -> Selection | None: ...
    def render(self, sel: Selection | None, catalog: Catalog) -> dict: ...
    def preview(self, sel: Selection | None, catalog: Catalog) -> str: ...      # unified diff
    def sync(self, sel: Selection | None, catalog: Catalog, dry_run: bool = False) -> SyncResult: ...
    def test_call(self) -> TestResult: ...              # README: "Test After Sync"


class JsonHarnessBase:
    """Generic preview/sync/detect for harnesses backed by a single JSON(C) file.

    Subclasses provide `name`, `binary`, `config_path` and `render()`.
    preview() and sync() share `_new_text()` so the diff shown is exactly what is written.
    """

    name: str = ""
    binary: str = ""

    @property
    def config_path(self) -> Path:
        raise NotImplementedError

    @property
    def config_paths(self) -> list[Path]:
        return [self.config_path]

    def render(self, sel: Selection | None, catalog: Catalog) -> dict:
        raise NotImplementedError

    # -- io helpers -------------------------------------------------------
    def _read(self) -> dict:
        path = self.config_path
        return load_jsonc(path) if path.exists() else {}

    def _raw(self) -> str:
        path = self.config_path
        return path.read_text(encoding="utf-8") if path.exists() else ""

    @staticmethod
    def _dump(data: Any) -> str:
        return json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    def _new_text(self, sel: Selection | None, catalog: Catalog) -> str:
        rendered = self.render(sel, catalog)
        raw = self._raw()
        if raw:
            try:
                if rendered == self._read():
                    return raw  # semantically unchanged: keep user's formatting byte-for-byte
            except ValueError:
                pass
        return self._dump(rendered)

    # -- contract ---------------------------------------------------------
    def detect(self) -> HarnessStatus:
        path = self.config_path
        installed = path.parent.is_dir() or bool(self.binary and shutil.which(self.binary))
        error = None
        if path.exists():
            try:
                self._read()
            except Exception as e:  # noqa: BLE001 - surface any parse problem
                error = f"parse error: {e}"
        return HarnessStatus(self.name, installed, path.exists(), self.config_paths, error)

    def preview(self, sel: Selection | None, catalog: Catalog) -> str:
        return unified_diff(self._raw(), self._new_text(sel, catalog), self.config_path)

    def sync(self, sel: Selection | None, catalog: Catalog, dry_run: bool = False) -> SyncResult:
        path = self.config_path
        old = self._raw()
        new = self._new_text(sel, catalog)
        if new == old:
            return SyncResult(self.name, updated=False)
        diff = unified_diff(old, new, path)
        if dry_run:
            return SyncResult(self.name, updated=False, diff=diff)
        backup = atomic_write(path, new, backup=True)
        return SyncResult(self.name, updated=True, backup_path=backup, diff=diff, written_path=path)
