import json
from pathlib import Path

import pytest

from argopinion.data.catalog import Catalog, ProviderCatalog
from argopinion.harnesses import load_registry, registry_entry, save_registry, upsert_entry
from argopinion.harnesses.base import Selection
from argopinion.providers.base import ModelInfo
from argopinion.services import propagate

ORIGINAL = b'{\n  "model": "sonnet",\n  "permissions": {"allow": ["Bash"]},\n  "env": {"FOO": "bar"}\n}\n'


@pytest.fixture
def catalog():
    return Catalog(providers={
        "alcf": ProviderCatalog(models=[
            ModelInfo(id="gpt-oss-120b", display_name="GPT OSS", provider="alcf", cluster="sophia",
                      is_free=True, metadata={"anthropic_ok": True, "api_protocols": ["chat", "messages"]}),
        ]),
    })


@pytest.fixture
def settings_file():
    path = Path.home() / ".claude" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(ORIGINAL)
    return path


SEL = Selection(backend="alcf", model="gpt-oss-120b", cluster="sophia")


def test_swap_then_undo_restores_exact_bytes(settings_file, catalog):
    plan = propagate.build_plan(["claude-code"], SEL, catalog=catalog)
    assert plan.items[0].error is None
    assert plan.items[0].diff
    results = propagate.apply(plan)
    assert results[0].updated
    data = json.loads(settings_file.read_text())
    assert data["model"] == "gpt-oss-120b"
    assert data["permissions"] == {"allow": ["Bash"]}

    reg = load_registry()
    entry = registry_entry(reg, "claude-code")
    assert entry["last_sync"]
    assert Path(entry["last_backup"]).read_bytes() == ORIGINAL
    assert entry["config_paths"] == [str(settings_file)]
    assert reg["last_sync_batch"] == ["claude-code"]

    out = propagate.undo_last_sync()
    assert out[0][0] == "claude-code" and out[0][1] == settings_file
    assert settings_file.read_bytes() == ORIGINAL
    assert "last_sync_batch" not in load_registry()
    assert propagate.undo_last_sync() == []


def test_incompatible_selection_captured(settings_file, catalog):
    plan = propagate.build_plan(["claude-code"], Selection("alcf", "nope", "sophia"), catalog=catalog)
    assert plan.items[0].error and "nope" in plan.items[0].error
    assert propagate.apply(plan) == []
    assert settings_file.read_bytes() == ORIGINAL


def test_dry_run_writes_nothing(settings_file, catalog):
    plan = propagate.build_plan(["claude-code"], SEL, catalog=catalog, dry_run=True)
    results = propagate.apply(plan)
    assert results[0].diff and not results[0].updated
    assert settings_file.read_bytes() == ORIGINAL
    assert "last_sync_batch" not in load_registry()


def test_sync_skips_disabled(settings_file, catalog):
    reg = load_registry()
    upsert_entry(reg, "claude-code", enabled=False)
    upsert_entry(reg, "opencode", enabled=True)
    save_registry(reg)
    plan = propagate.build_plan(catalog=catalog)
    assert [i.name for i in plan.items] == ["opencode"]
    reg = load_registry()
    upsert_entry(reg, "opencode", enabled=False)
    save_registry(reg)
    assert propagate.build_plan(catalog=catalog).items == []


def test_undo_removes_newly_created_file(catalog):
    path = Path.home() / ".claude" / "settings.json"
    assert not path.exists()
    propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))
    assert path.exists()
    assert "last_backup" not in registry_entry(load_registry(), "claude-code")
    out = propagate.undo_last_sync()
    assert out[0][1] == path
    assert not path.exists()
    assert list(path.parent.glob("settings.json.bak.*"))


def test_unknown_harness_is_error(catalog):
    plan = propagate.build_plan(["nope"], catalog=catalog)
    assert plan.items[0].error
