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
