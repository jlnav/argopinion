"""Harness abstraction — one adapter per downstream config format.

Key idea: `sync()` must be *idempotent* and *non-destructive*:
- Reads existing config (if present) → merges provider endpoints/keys
- Writes atomically (tmp file + rename) and backs up previous version
  (<name>.bak.<YYYYMMDD-HHMMSS>) before any write
- Never clobbers unrelated user settings (deep-merge)

README spec (Harnesses tab — "Sync Center"):
- detect()           → Is this harness installed? Its config path(s)? Parseable?
- preview()          → unified diff ("Check for Updates") of sync() writes, with secrets masked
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
"Sync All" and "Undo Last Sync" know what they manage. JSON(C) diffs mask
assignment-style secret values before diffing, including escaped keys and reformatting;
legacy diff redaction is also applied.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..utils.fs import atomic_write, load_jsonc, unified_diff

_INLINE_LIST_RE = re.compile(r'("(?:[^"\\]|\\.)*")\s*:\s*(\[[^\[\]{}\n]*\])')
_JSONC_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|//[^\r\n]*|/\*[\s\S]*?\*/|[^\s{}\[\],:/"]+|[^\s]')
_SECRET_KEY_RE = re.compile(r"AUTH_TOKEN|API[_-]?KEY|SECRET|PASSWORD|AUTHORIZATION", re.IGNORECASE)

# Assignment-style secret lines (JSON `"KEY": "…"`, TOML `KEY = "…"`, `KEY=…`) whose
# key looks like an auth token / API key / secret / password. Used to scrub diffs so
# removed (or context) lines never print live credentials.
_SECRET_ASSIGN_RE = re.compile(
    rf"(?P<key>\"?[A-Za-z0-9_.\-]*(?:{_SECRET_KEY_RE.pattern})[A-Za-z0-9_.\-]*\"?)"
    r"(?P<sep>\s*[:=]\s*)"
    r"(?P<value>\"(?:[^\"\\\n]|\\.)*\"|'(?:[^'\\\n]|\\.)*'|[^,\n}\]#]+)",
    re.IGNORECASE,
)


def _mask_jsonc_secrets(text: str) -> str:
    """Mask secret values without altering surrounding JSONC."""
    tokens = [m for m in _JSONC_TOKEN_RE.finditer(text) if not m.group().startswith(("//", "/*"))]
    replacements: list[tuple[int, int]] = []
    i = 0
    while i + 2 < len(tokens):
        if tokens[i].group().startswith('"') and tokens[i + 1].group() == ":":
            try:
                key = json.loads(tokens[i].group())
            except ValueError:
                key = None
            if isinstance(key, str) and _SECRET_KEY_RE.search(key):
                start = i + 2
                end = start
                if tokens[start].group() in ("{", "["):
                    depth = 1
                    while depth and end + 1 < len(tokens):
                        end += 1
                        value = tokens[end].group()
                        if value in ("{", "["):
                            depth += 1
                        elif value in ("}", "]"):
                            depth -= 1
                replacements.append((tokens[start].start(), tokens[end].end()))
                i = end + 1
                continue
        i += 1
    for start, end in reversed(replacements):
        text = text[:start] + '"***"' + text[end:]
    return text


def safe_json_diff(old: str, new: str, path: Path) -> str:
    """Diff JSON(C) after masking secret values, then apply legacy redaction."""
    if old == new:
        return ""
    diff = unified_diff(_mask_jsonc_secrets(old), _mask_jsonc_secrets(new), path)
    return redact_diff(diff) or "Configuration changed (sensitive values and formatting omitted).\n"


def is_syncable_model(m: ModelInfo) -> bool:
    """Return True for models eligible for automatic harness syncing."""
    return bool(m.recommended and m.supports_tools)


def redact_diff(text: str) -> str:
    """Mask values of assignment-style secret lines in a unified diff.

    Any line carrying something like ``…AUTH_TOKEN… = "…"`` or an authorization
    assignment (JSON/TOML/env style)
    keeps its key but has the value replaced by ``***``. Diff headers (``+++``/``---``)
    are left alone. Every adapter that renders diffs through this helper gets redaction.
    """
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if line.startswith(("+++", "---")):
            out.append(line)
            continue

        def _mask(m: re.Match[str]) -> str:
            value = m.group("value")
            if value[:1] in "\"'":
                return f"{m.group('key')}{m.group('sep')}{value[0]}***{value[0]}"
            return f"{m.group('key')}{m.group('sep')}***"

        out.append(_SECRET_ASSIGN_RE.sub(_mask, line))
    return "".join(out)

if TYPE_CHECKING:
    from ..data.catalog import Catalog
    from ..providers.base import ModelInfo


@dataclass
class Selection:
    backend: str
    model: str
    cluster: str | None = None


NOTE_NO_MODELS = "no_models"
NOTE_NO_SYNCABLE = "no_syncable"
NOTE_NO_USERNAME = "no_username"

_NOTE_TEXT = {
    NOTE_NO_MODELS: "no models in the catalog — not connected, offline, or never refreshed "
                    "(check `argopinion status`, then `argopinion models list --refresh`)",
    NOTE_NO_SYNCABLE: "models found, but none are recommended + tool-capable — nothing to add "
                      "(recommend one in the Models tab, or use swap to pick one explicitly)",
    NOTE_NO_USERNAME: "Argo username unknown — run `argopinion connect argo`",
}


def format_sync_notes(entries: list[tuple[str, str | None, str]]) -> list[str]:
    """Turn ``(opencode_id, cluster, reason)`` triples from ``render(None)`` into readable lines.

    ALCF clusters (and AskSage protocol variants) sharing a reason collapse into one line,
    so a user who never connected ALCF sees one note, not four.
    """
    grouped: dict[tuple[str, str], list[str]] = {}
    for pid, cluster, reason in entries:
        if cluster:
            label, detail = "alcf", cluster
        elif pid.startswith("asksage-"):
            label, detail = "asksage", pid.removeprefix("asksage-")
        else:
            label, detail = pid, None
        grouped.setdefault((label, reason), [])
        if detail:
            grouped[(label, reason)].append(detail)
    out: list[str] = []
    for (label, reason), clusters in grouped.items():
        name = f"{label} ({', '.join(clusters)})" if clusters else label
        out.append(f"{name}: {_NOTE_TEXT.get(reason, reason)}")
    return out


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
    extra_writes: list[tuple[Path, Path | None]] = field(default_factory=list)  # (path, backup) beyond the first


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
    def _dump(data: Any, raw: str = "") -> str:
        """Pretty JSON (indent=2). Lists written inline in `raw` (same key + values) stay inline,
        so rewriting a user's file only changes what actually changed."""
        inline: set[tuple[str, str]] = set()
        for m in _INLINE_LIST_RE.finditer(raw):
            try:
                inline.add((json.loads(m.group(1)), json.dumps(json.loads(m.group(2)))))
            except ValueError:
                continue

        def enc(o: Any, level: int, key: str | None = None) -> str:
            pad, inner = "  " * level, "  " * (level + 1)
            if isinstance(o, dict):
                if not o:
                    return "{}"
                items = [f"{inner}{json.dumps(k, ensure_ascii=False)}: {enc(v, level + 1, k)}" for k, v in o.items()]
                return "{\n" + ",\n".join(items) + f"\n{pad}}}"
            if isinstance(o, list):
                if not o:
                    return "[]"
                if key is not None and (key, json.dumps(o)) in inline:
                    return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in o) + "]"
                return "[\n" + ",\n".join(f"{inner}{enc(v, level + 1)}" for v in o) + f"\n{pad}]"
            return json.dumps(o, ensure_ascii=False)

        return enc(data, 0) + "\n"

    def _new_text(self, sel: Selection | None, catalog: Catalog) -> str:
        rendered = self.render(sel, catalog)
        raw = self._raw()
        if raw:
            try:
                if rendered == self._read():
                    return raw  # semantically unchanged: keep user's formatting byte-for-byte
            except ValueError:
                pass
        return self._dump(rendered, raw)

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
        return safe_json_diff(self._raw(), self._new_text(sel, catalog), self.config_path)

    def sync(self, sel: Selection | None, catalog: Catalog, dry_run: bool = False) -> SyncResult:
        path = self.config_path
        old = self._raw()
        new = self._new_text(sel, catalog)
        if new == old:
            return SyncResult(self.name, updated=False)
        diff = safe_json_diff(old, new, path)
        if dry_run:
            return SyncResult(self.name, updated=False, diff=diff)
        backup = atomic_write(path, new, backup=True)
        return SyncResult(self.name, updated=True, backup_path=backup, diff=diff, written_path=path)
