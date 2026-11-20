"""Filesystem helpers — atomic writes, backups, JSON/TOML merge.

Backup naming per README ("Sync Center"): <file>.bak.<YYYYMMDD-HHMMSS>
(e.g. settings.json.bak.20261119-091500) — the registry in
~/.argopinion/harnesses.toml records the latest backup path per harness so
"Undo Last Sync" can restore it.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


def atomic_write(path: Path, content: str, *, backup: bool = True) -> Path | None:
    """Write text atomically, preserving the existing mode and optionally backing it up."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path = backup_file(path) if backup and path.exists() else None
    mode = path.stat().st_mode & 0o7777 if path.exists() else None
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(temp_name, mode)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return backup_path


def backup_file(path: Path) -> Path:
    """Copy path to a timestamped sibling, adding a suffix if needed."""
    path = Path(path)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak.{timestamp}")
    suffix = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.bak.{timestamp}-{suffix}")
        suffix += 1
    return Path(shutil.copy2(path, backup))


def merge_json(base: dict, patch: dict) -> dict:
    """Deep-merge dictionaries with patch values winning; inputs remain untouched."""
    result = dict(base)
    for key, value in patch.items():
        if isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key] = merge_json(result[key], value)
        else:
            result[key] = value
    return result


def _strip_jsonc(text: str) -> str:
    """Remove JSONC comments and trailing commas with a string-aware scanner."""
    output: list[str] = []
    index = 0
    in_string = False
    while index < len(text):
        char = text[index]
        if in_string:
            output.append(char)
            if char == "\\" and index + 1 < len(text):
                index += 1
                output.append(text[index])
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            output.append(char)
            index += 1
        elif char == "/" and index + 1 < len(text) and text[index + 1] in "/*":
            if text[index + 1] == "/":
                index += 2
                while index < len(text) and text[index] not in "\r\n":
                    index += 1
            else:
                index += 2
                while index + 1 < len(text) and text[index : index + 2] != "*/":
                    index += 1
                index = min(index + 2, len(text))
        else:
            output.append(char)
            index += 1

    text = "".join(output)
    output.clear()
    index = 0
    in_string = False
    while index < len(text):
        char = text[index]
        if char == '"' and (index == 0 or text[index - 1] != "\\"):
            in_string = not in_string
        if char == "," and not in_string:
            lookahead = index + 1
            while lookahead < len(text) and text[lookahead].isspace():
                lookahead += 1
            if lookahead < len(text) and text[lookahead] in "}]":
                index += 1
                continue
        output.append(char)
        index += 1
    return "".join(output)


def loads_jsonc(text: str) -> Any:
    """Parse JSONC text, accepting comments and trailing commas."""
    return json.loads(_strip_jsonc(text))


def load_jsonc(path: Path) -> dict:
    """Read and parse a JSONC file."""
    return loads_jsonc(Path(path).read_text(encoding="utf-8"))


def unified_diff(old: str, new: str, path: str | Path) -> str:
    """Return a unified diff, or an empty string when the contents match."""
    if old == new:
        return ""
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"{path} (current)",
            tofile=f"{path} (new)",
        )
    )
