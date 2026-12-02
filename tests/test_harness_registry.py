from pathlib import Path
from typing import ClassVar

import pytest

import argopinion.harnesses as h
from argopinion.config import harness_registry
from argopinion.harnesses import (
    HarnessStatus,
    JsonHarnessBase,
    Selection,
    load_registry,
    registry_entry,
    save_registry,
    upsert_entry,
)
from argopinion.utils.fs import load_jsonc, merge_json, unified_diff


def test_registry_empty_default():
    assert load_registry() == {"harnesses": []}


def test_registry_round_trip_and_upsert(tmp_path):
    reg = load_registry()
    upsert_entry(reg, "claude-code", config_paths=[tmp_path / "settings.json"], last_sync=None)
    upsert_entry(reg, "opencode", enabled=False)
    upsert_entry(reg, "claude-code", last_backup="/x/settings.json.bak.1")
    save_registry(reg)
    assert harness_registry().exists()
    got = load_registry()
    cc = registry_entry(got, "claude-code")
    assert cc == {
        "name": "claude-code",
        "enabled": True,
        "config_paths": [str(tmp_path / "settings.json")],
        "last_backup": "/x/settings.json.bak.1",
    }
    assert registry_entry(got, "opencode")["enabled"] is False
    assert registry_entry(got, "nope") is None
    assert len(got["harnesses"]) == 2


class _Boom:
    name = "boom"
    config_paths: ClassVar[list[Path]] = [Path("/nonexistent/boom.json")]

    def detect(self):
        raise NotImplementedError


class _Good:
    name = "good"
    config_paths: ClassVar[list[Path]] = []

    def detect(self):
        return HarnessStatus("good", True, False, [])


def test_detect_all_catches(monkeypatch):
    monkeypatch.setattr(h, "HARNESS_ADAPTERS", (_Boom, _Good))
    res = h.detect_all()
    assert [r.name for r in res] == ["boom", "good"]
    assert res[0].error and not res[0].installed
    assert res[1].installed and res[1].error is None


def test_detect_all_handles_constructor_and_property_failures(monkeypatch):
    class ConstructorFails:
        name = "constructor"
        config_paths = property(lambda self: [])

        def __init__(self):
            raise RuntimeError("constructor failed")

    class DetectFails:
        name = "detect"
        config_paths = property(lambda self: [Path("/tmp/example")])

        def detect(self):
            raise RuntimeError("detect failed")

    monkeypatch.setattr(h, "HARNESS_ADAPTERS", (ConstructorFails, DetectFails, _Good))
    results = h.detect_all()
    assert [result.name for result in results] == ["constructor", "detect", "good"]
    assert results[0].config_paths == []
    assert results[1].config_paths == [Path("/tmp/example")]
    assert results[2].installed


def test_get_adapter(monkeypatch):
    monkeypatch.setattr(h, "HARNESS_ADAPTERS", (_Good,))
    assert isinstance(h.get_adapter("good"), _Good)
    with pytest.raises(KeyError):
        h.get_adapter("pi")


def test_pi_not_registered():
    assert "pi" not in h.adapter_names()


class _Tiny(JsonHarnessBase):
    name = "tiny"
    binary = "definitely-not-a-binary-xyz"

    def __init__(self, path: Path):
        self._path = path

    @property
    def config_path(self) -> Path:
        return self._path

    def render(self, sel, catalog):
        cur = self._read()
        if sel is None:
            return cur
        return merge_json(cur, {"model": sel.model, "env": {"BACKEND": sel.backend}})


@pytest.fixture
def tiny(tmp_path):
    p = tmp_path / "cfg" / "settings.json"
    p.parent.mkdir()
    p.write_text('{\n  // comment\n  "keep": 1, "env": {"X": "y"}\n}\n')
    return _Tiny(p)


def test_preview_equals_written(tiny):
    sel = Selection("alcf", "m1", "sophia")
    before = tiny.config_path.read_text()
    diff = tiny.preview(sel, None)
    assert diff
    res = tiny.sync(sel, None)
    assert res.updated and res.written_path == tiny.config_path
    after = tiny.config_path.read_text()
    assert unified_diff(before, after, tiny.config_path) == diff == res.diff
    assert res.backup_path and res.backup_path.read_text() == before
    data = load_jsonc(tiny.config_path)
    assert data == {"keep": 1, "env": {"X": "y", "BACKEND": "alcf"}, "model": "m1"}
    # second sync is a no-op
    again = tiny.sync(sel, None)
    assert not again.updated and again.backup_path is None and tiny.preview(sel, None) == ""


def test_dry_run_writes_nothing(tiny):
    before = tiny.config_path.read_text()
    res = tiny.sync(Selection("argo", "m2"), None, dry_run=True)
    assert not res.updated and res.diff and res.backup_path is None
    assert tiny.config_path.read_text() == before
    assert list(tiny.config_path.parent.iterdir()) == [tiny.config_path]


def test_detect(tiny, tmp_path):
    st = tiny.detect()
    assert st.installed and st.config_exists and st.error is None
    tiny.config_path.write_text("{not json")
    assert "parse error" in tiny.detect().error
    missing = _Tiny(tmp_path / "nope" / "x.json").detect()
    assert not missing.installed and not missing.config_exists


def test_dump_preserves_inline_lists():
    from argopinion.harnesses.base import JsonHarnessBase

    raw = '{\n  "env": ["A"],\n  "caps": [\n    "text"\n  ]\n}\n'
    out = JsonHarnessBase._dump({"env": ["A"], "caps": ["text"], "new": ["x"]}, raw)
    assert '"env": ["A"]' in out
    assert '"caps": [\n    "text"\n  ]' in out
    assert '"new": [\n    "x"\n  ]' in out
