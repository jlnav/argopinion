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
    if path.is_symlink():
        # Dotfiles-friendly: write through the symlink to its target instead
        # of replacing the link itself with a regular file.
        path = Path(os.path.realpath(path))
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
    """Remove JSONC comments and trailing commas in a single string-aware pass.

    Tracks ``in_string`` and escape state so that quotes preceded by any
    number of backslashes are classified correctly (a quote is escaped iff
    the run of backslashes immediately before it has odd length; consuming
    the character after every backslash handles this). ``//`` and ``/* */``
    comments are removed, and commas directly before ``}`` or ``]`` (ignoring
    intervening whitespace and comments) are dropped.
    """
    output: list[str] = []
    index = 0
    length = len(text)
    in_string = False

    def skip_block_comment(start: int) -> int:
        end = text.find("*/", start)
        if end == -1:
            raise ValueError("Unterminated /* comment in JSONC input")
        return end + 2

    def trailing_comma_target(start: int) -> int | None:
        """Return the index of ``}``/``]`` after optional whitespace/comments, else None."""
        lookahead = start
        while lookahead < length:
            char = text[lookahead]
            if char.isspace():
                lookahead += 1
            elif text.startswith("//", lookahead):
                lookahead += 2
                while lookahead < length and text[lookahead] not in "\r\n":
                    lookahead += 1
            elif text.startswith("/*", lookahead):
                lookahead = skip_block_comment(lookahead + 2)
            else:
                return lookahead if char in "}]" else None
        return None

    while index < length:
        char = text[index]
        if in_string:
            output.append(char)
            if char == "\\":
                # Consume the escaped character verbatim so \" never ends the
                # string; consecutive backslashes are handled naturally.
                if index + 1 < length:
                    output.append(text[index + 1])
                    index += 2
                else:
                    index += 1
                continue
            if char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            output.append(char)
            index += 1
        elif text.startswith("//", index):
            index += 2
            while index < length and text[index] not in "\r\n":
                index += 1
        elif text.startswith("/*", index):
            index = skip_block_comment(index + 2)
        elif char == "," and trailing_comma_target(index + 1) is not None:
            index += 1
        else:
            output.append(char)
            index += 1
    return "".join(output)


def loads_jsonc(text: str) -> Any:
    """Parse JSONC text, accepting comments and trailing commas."""
    text = text.removeprefix("\ufeff")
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
