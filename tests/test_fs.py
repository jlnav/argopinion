import re
import stat

from argopinion.utils.fs import (
    atomic_write,
    backup_file,
    load_jsonc,
    loads_jsonc,
    merge_json,
)


def test_loads_jsonc_handles_comments_strings_and_trailing_commas(tmp_path):
    text = '''{
        // line comment
        "url": "https://x//y",
        "quote": "escaped \\\" quote",
        "nested": [1, 2,], /* block comment */
    }'''
    expected = {"url": "https://x//y", "quote": 'escaped " quote', "nested": [1, 2]}
    assert loads_jsonc(text) == expected

    path = tmp_path / "settings.json"
    path.write_text(text, encoding="utf-8")
    assert load_jsonc(path) == expected


def test_backup_file_names_and_collision(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("original", encoding="utf-8")
    first = backup_file(path)
    second = backup_file(path)

    assert re.fullmatch(r"settings\.json\.bak\.\d{8}-\d{6}", first.name)
    assert second.name == f"{first.name}-1"
    assert first.read_text(encoding="utf-8") == "original"
    assert second.read_text(encoding="utf-8") == "original"


def test_atomic_write_preserves_mode_and_returns_backup(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    path.parent.mkdir()
    path.write_text("old", encoding="utf-8")
    path.chmod(0o640)

    backup = atomic_write(path, "new")

    assert backup is not None
    assert backup.read_text(encoding="utf-8") == "old"
    assert path.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert atomic_write(path, "newer", backup=False) is None
    assert path.read_text(encoding="utf-8") == "newer"


def test_merge_json_is_nested_and_does_not_mutate_inputs():
    base = {"settings": {"model": "old", "keep": True}, "items": [1, 2]}
    patch = {"settings": {"model": "new"}, "items": [3]}

    result = merge_json(base, patch)

    assert result == {"settings": {"model": "new", "keep": True}, "items": [3]}
    assert base["settings"]["model"] == "old"
    assert base["items"] == [1, 2]


def test_loads_jsonc_backslash_before_quote_roundtrip():
    # Raw JSON text: {"p":"C:\\","q":"a,]"} with two literal backslashes before
    # the quote. The escaped-quote mis-scan used to corrupt q into "a]".
    raw = '{"p":"C:' + "\\" * 2 + '","q":"a,]"}'
    assert loads_jsonc(raw) == {"p": "C:\\", "q": "a,]"}


def test_loads_jsonc_odd_and_even_backslash_runs():
    # Even run (2 backslashes): backslash-quote does NOT terminate the string.
    raw_even = '{"s":"a' + "\\" * 2 + '"}'
    assert loads_jsonc(raw_even) == {"s": "a\\"}
    # Odd run (3 backslashes): \\ -> \ and \" -> " (string continues, then ends).
    raw_odd = '{"s":"a' + "\\" * 3 + '"b"}'
    assert loads_jsonc(raw_odd) == {"s": 'a\\"b'}


def test_loads_jsonc_strings_with_comment_markers_and_trailing_commas():
    text = '''{
        "url": "https://example.com//path/*not-a-comment*/",
        "winpath": "C:\\\\Users\\\\me",
        "esc": "\\\\\\"quoted\\\\\\"",
        "items": [
            1, // trailing line comment
            2, /* trailing block comment before bracket */
        ],
        "obj": {
            "a": true, /* comment between value and comma target */
        },
    }'''
    result = loads_jsonc(text)
    assert result["url"] == "https://example.com//path/*not-a-comment*/"
    assert result["winpath"] == "C:\\Users\\me"
    assert result["esc"] == '\\"quoted\\"'
    assert result["items"] == [1, 2]
    assert result["obj"] == {"a": True}


def test_load_jsonc_strips_utf8_bom(tmp_path):
    path = tmp_path / "bom.json"
    path.write_bytes("\ufeff{\"a\": 1,}".encode("utf-8"))
    assert load_jsonc(path) == {"a": 1}
    assert loads_jsonc("\ufeff{\"a\": 2}") == {"a": 2}


def test_loads_jsonc_unterminated_block_comment_raises():
    import pytest

    with pytest.raises(ValueError, match="Unterminated /\\* comment"):
        loads_jsonc('{"a": 1, /* never closed')


def test_unified_diff_identical_inputs_returns_empty():
    from argopinion.utils.fs import unified_diff

    assert unified_diff("same\ncontent\n", "same\ncontent\n", "f.txt") == ""
    assert unified_diff("", "", "f.txt") == ""


def test_atomic_write_failure_cleans_up_temp_and_keeps_target(tmp_path, monkeypatch):
    import os

    path = tmp_path / "settings.json"
    path.write_text("original", encoding="utf-8")

    def boom(fd):
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(os, "fsync", boom)

    import pytest

    with pytest.raises(OSError, match="simulated fsync failure"):
        atomic_write(path, "corrupted")

    assert path.read_text(encoding="utf-8") == "original"
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".settings.json.")]
    assert leftovers == []


def test_atomic_write_through_symlink_preserves_link(tmp_path):
    target = tmp_path / "real.json"
    target.write_text("original", encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(target)

    atomic_write(link, "updated", backup=False)

    assert link.is_symlink()
    assert link.resolve() == target
    assert target.read_text(encoding="utf-8") == "updated"
