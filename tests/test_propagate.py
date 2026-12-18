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


def test_duplicate_selection_deduped(settings_file, catalog):
    plan = propagate.build_plan(["claude-code", "claude-code"], SEL, catalog=catalog)
    assert [i.name for i in plan.items] == ["claude-code"]


def test_apply_aborts_when_file_changed_since_preview(settings_file, catalog):
    plan = propagate.build_plan(["claude-code"], SEL, catalog=catalog)
    assert plan.items[0].diff
    changed = ORIGINAL + b"\n"
    settings_file.write_bytes(changed)
    results = propagate.apply(plan)
    assert results[0].error and "changed on disk" in results[0].error
    assert settings_file.read_bytes() == changed
    reg = load_registry()
    assert "last_sync_batch" not in reg
    assert not reg.get("history")


def test_malformed_registry_blocks_apply_before_writes(settings_file, catalog):
    from argopinion.config import harness_registry

    reg_path = harness_registry()
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_path.write_text("[[[not valid toml", encoding="utf-8")
    plan = propagate.build_plan(["claude-code"], SEL, catalog=catalog)
    with pytest.raises(ValueError, match=r"malformed harness registry.*harnesses\.toml"):
        propagate.apply(plan)
    assert settings_file.read_bytes() == ORIGINAL
    assert not list(settings_file.parent.glob("*.bak.*"))


def test_mid_loop_failure_keeps_successful_undo_state(settings_file, catalog):
    plan = propagate.build_plan(["claude-code"], SEL, catalog=catalog)
    assert plan.items[0].error is None and plan.items[0].diff

    class _Boom:
        name = "opencode"
        config_paths = (Path.home() / ".config" / "opencode" / "opencode.json",)

        def sync(self, *args, **kwargs):
            raise RuntimeError("boom")

    plan.items.append(propagate.HarnessPlan(name="opencode", adapter=_Boom(), selection=SEL))
    results = propagate.apply(plan)
    by_result = {r.harness: r for r in results}
    assert by_result["claude-code"].updated
    assert "boom" in (by_result["opencode"].error or "")

    reg = load_registry()
    assert registry_entry(reg, "claude-code")["last_sync"]
    assert reg["last_sync_batch"] == ["claude-code"]
    assert [h["harness"] for h in reg.get("history", [])] == ["claude-code"]

    out = propagate.undo_last_sync()
    assert [name for name, _, _ in out] == ["claude-code"]
    assert settings_file.read_bytes() == ORIGINAL


def _two_model_catalog():
    return Catalog(providers={
        "alcf": ProviderCatalog(models=[
            ModelInfo(id="gpt-oss-120b", display_name="GPT OSS 120B", provider="alcf", cluster="sophia",
                      is_free=True, metadata={"anthropic_ok": True, "api_protocols": ["chat", "messages"]}),
            ModelInfo(id="gpt-oss-20b", display_name="GPT OSS 20B", provider="alcf", cluster="sophia",
                      is_free=True, metadata={"anthropic_ok": True, "api_protocols": ["chat", "messages"]}),
        ]),
    })


def test_two_batch_undo_restores_in_order(settings_file):
    catalog = _two_model_catalog()
    sel_a = Selection(backend="alcf", model="gpt-oss-120b", cluster="sophia")
    sel_b = Selection(backend="alcf", model="gpt-oss-20b", cluster="sophia")

    propagate.apply(propagate.build_plan(["claude-code"], sel_a, catalog=catalog))
    after_a = settings_file.read_bytes()
    assert b"gpt-oss-120b" in after_a

    propagate.apply(propagate.build_plan(["claude-code"], sel_b, catalog=catalog))
    assert b"gpt-oss-20b" in settings_file.read_bytes()

    reg = load_registry()
    assert len(reg.get("history", [])) == 2
    assert {h["harness"] for h in reg["history"]} == {"claude-code"}
    assert all(h.get("batch") for h in reg["history"])

    out = propagate.undo_last_sync()
    assert out[0][1] == settings_file
    assert settings_file.read_bytes() == after_a  # undid batch 2 only
    reg = load_registry()
    assert len(reg.get("history", [])) == 1
    assert reg.get("last_sync_batch") == ["claude-code"]

    out = propagate.undo_last_sync()
    assert settings_file.read_bytes() == ORIGINAL  # undid batch 1
    reg = load_registry()
    assert "history" not in reg
    assert "last_sync_batch" not in reg
    assert "last_backup" not in (registry_entry(reg, "claude-code") or {})

    assert propagate.undo_last_sync() == []


def test_undo_clears_last_backup(settings_file, catalog):
    propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))
    assert registry_entry(load_registry(), "claude-code").get("last_backup")
    propagate.undo_last_sync()
    assert "last_backup" not in (registry_entry(load_registry(), "claude-code") or {})


@pytest.mark.parametrize("legacy", [False, True])
def test_undo_missing_backup_can_be_retried(settings_file, catalog, legacy):
    propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))
    registry = load_registry()
    backup = Path(registry_entry(registry, "claude-code")["last_backup"])
    backup_bytes = backup.read_bytes()
    backup.unlink()
    if legacy:
        registry.pop("history")
        save_registry(registry)

    result = propagate.undo_last_sync()
    assert "missing" in result[0][2]
    registry = load_registry()
    assert registry_entry(registry, "claude-code")["last_backup"] == str(backup)
    assert registry["last_sync_batch"] == ["claude-code"]
    if not legacy:
        assert len(registry["history"]) == 1

    backup.write_bytes(backup_bytes)
    propagate.undo_last_sync()
    assert settings_file.read_bytes() == ORIGINAL


@pytest.mark.parametrize("legacy", [False, True])
def test_undo_preserves_config_symlink(settings_file, catalog, tmp_path, legacy):
    target = tmp_path / "linked-settings.json"
    target.write_bytes(ORIGINAL)
    settings_file.unlink()
    settings_file.symlink_to(target)
    propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))
    assert settings_file.is_symlink()
    if legacy:
        registry = load_registry()
        registry.pop("history")
        save_registry(registry)
    propagate.undo_last_sync()
    assert settings_file.is_symlink()
    assert target.read_bytes() == ORIGINAL


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("had_backup", [False, True])
def test_undo_refuses_retargeted_symlink(settings_file, catalog, tmp_path, legacy, had_backup):
    target = tmp_path / "original.json"
    if had_backup:
        target.write_bytes(ORIGINAL)
    settings_file.unlink()
    settings_file.symlink_to(target)
    assert propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))[0].updated
    written = target.read_bytes()
    unrelated = tmp_path / "unrelated.json"
    unrelated.write_bytes(b"unrelated")
    settings_file.unlink()
    settings_file.symlink_to(unrelated)
    if legacy:
        registry = load_registry()
        registry.pop("history")
        save_registry(registry)

    out = propagate.undo_last_sync()
    assert out[0][1] is None and "refusing undo" in out[0][2]
    assert unrelated.read_bytes() == b"unrelated"
    assert target.read_bytes() == written
    registry = load_registry()
    assert registry["last_sync_batch"] == ["claude-code"]
    if not legacy:
        assert len(registry["history"]) == 1

    settings_file.unlink()
    settings_file.symlink_to(target)
    assert propagate.undo_last_sync()[0][1] == settings_file
    assert settings_file.is_symlink()
    if had_backup:
        assert target.read_bytes() == ORIGINAL
    else:
        assert not target.exists()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("existing_target", [False, True])
def test_undo_refuses_regular_file_replaced_by_symlink(settings_file, catalog, tmp_path, legacy, existing_target):
    propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))
    unrelated = tmp_path / "unrelated.json"
    if existing_target:
        unrelated.write_bytes(b"unrelated")
    settings_file.unlink()
    settings_file.symlink_to(unrelated)
    if legacy:
        registry = load_registry()
        registry.pop("history")
        save_registry(registry)

    result = propagate.undo_last_sync()
    assert result[0][1] is None and "refusing undo" in result[0][2]
    assert settings_file.is_symlink()
    if existing_target:
        assert unrelated.read_bytes() == b"unrelated"
    else:
        assert not unrelated.exists()
    assert load_registry()["last_sync_batch"] == ["claude-code"]


@pytest.mark.parametrize("legacy", [False, True])
def test_old_undo_record_refuses_unverifiable_symlink(settings_file, catalog, tmp_path, legacy):
    target = tmp_path / "target.json"
    target.write_bytes(ORIGINAL)
    settings_file.unlink()
    settings_file.symlink_to(target)
    propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))
    written = target.read_bytes()
    registry = load_registry()
    registry_entry(registry, "claude-code").pop("last_sync_target")
    if legacy:
        registry.pop("history")
    else:
        registry["history"][0].pop("target")
    save_registry(registry)

    out = propagate.undo_last_sync()
    assert out[0][1] is None and "cannot be verified" in out[0][2]
    assert target.read_bytes() == written
    assert load_registry()["last_sync_batch"] == ["claude-code"]


@pytest.mark.parametrize("legacy", [False, True])
def test_old_undo_record_restores_regular_file(settings_file, catalog, legacy):
    propagate.apply(propagate.build_plan(["claude-code"], SEL, catalog=catalog))
    registry = load_registry()
    registry_entry(registry, "claude-code").pop("last_sync_target")
    if legacy:
        registry.pop("history")
    else:
        registry["history"][0].pop("target")
    save_registry(registry)
    assert propagate.undo_last_sync()[0][1] == settings_file
    assert settings_file.read_bytes() == ORIGINAL


def test_diff_redacts_inline_secrets(settings_file, catalog):
    settings_file.write_text(
        '{\n  "model": "sonnet",\n  "env": {\n'
        '    "ANTHROPIC_AUTH_TOKEN": "sk-live-secret-123",\n'
        '    "UNRELATED": "keepme"\n  }\n}\n',
        encoding="utf-8",
    )
    plan = propagate.build_plan(["claude-code"], SEL, catalog=catalog)
    diff = plan.items[0].diff
    assert diff, "expected a diff"
    assert "sk-live-secret-123" not in diff
    assert "ANTHROPIC_AUTH_TOKEN" in diff
    assert "***" in diff
    assert "keepme" in diff


def test_redact_diff_helper():
    from argopinion.harnesses.base import redact_diff

    raw = (
        "--- a/x\n+++ b/x\n"
        '-  "ANTHROPIC_AUTH_TOKEN": "sk-live-secret-123",\n'
        '+  "ANTHROPIC_API_KEY": "sk-live-secret-456",\n'
        "-ANTHROPIC_AUTH_TOKEN=sk-env-secret\n"
        "-MY_PASSWORD = \"p4ssw0rd\"\n"
        "-ordinary_thing: keepme\n"
    )
    redacted = redact_diff(raw)
    assert "sk-live-secret-123" not in redacted
    assert "sk-live-secret-456" not in redacted
    assert "sk-env-secret" not in redacted
    assert "p4ssw0rd" not in redacted
    assert '"ANTHROPIC_AUTH_TOKEN": "***"' in redacted
    assert "ANTHROPIC_AUTH_TOKEN=***" in redacted
    assert "ordinary_thing: keepme" in redacted
    assert "--- a/x" in redacted and "+++ b/x" in redacted


def test_sync_on_fresh_opencode_explains_why_nothing_written(monkeypatch):
    """Fresh install + no syncable models: skipped, with a reason per backend (not 'up to date')."""
    monkeypatch.setattr("argopinion.harnesses.opencode._argo_username", lambda: None)
    cat = Catalog(providers={
        "alcf": ProviderCatalog(models=[
            ModelInfo("m1", "M1", "alcf", cluster="sophia", supports_tools=True, recommended=None),
        ]),
        "argo": ProviderCatalog(models=[
            ModelInfo("a1", "A1", "argo", supports_tools=True, recommended=True),
        ]),
    })
    plan = propagate.build_plan(["opencode"], catalog=cat, dry_run=True)
    item = plan.items[0]
    assert item.skipped and "nothing to add" in item.skipped
    assert not plan.has_changes
    joined = "\n".join(item.notes)
    assert "alcf (sophia): models found, but none are recommended" in joined
    assert "argo: Argo username unknown" in joined
    assert "asksage (openai, anthropic): no models in the catalog" in joined
    alcf_missing = next(n for n in item.notes if n.startswith("alcf (") and "no models" in n)
    assert all(c in alcf_missing for c in ("metis", "minerva", "tara")) and "sophia" not in alcf_missing


def test_fresh_opencode_plan_default_apply_and_undo(isolated_home):
    path = isolated_home / ".config" / "opencode" / "opencode.json"
    cat = Catalog(providers={"asksage": ProviderCatalog(models=[
        ModelInfo("second", "Second", "asksage", supports_tools=True, recommended=True, priority=2),
        ModelInfo("first", "First", "asksage", supports_tools=True, recommended=True, priority=1),
    ])})
    plan = propagate.build_plan(["opencode"], catalog=cat)
    assert '+  "model": "asksage-openai/first"' in plan.items[0].diff
    assert not path.exists()
    assert propagate.apply(plan)[0].updated
    assert json.loads(path.read_text())["model"] == "asksage-openai/first"
    assert not propagate.build_plan(["opencode"], catalog=cat).has_changes
    assert propagate.undo_last_sync()[0][1] == path
    assert not path.exists()


def test_fresh_opencode_plan_rejects_file_created_after_preview(isolated_home):
    path = isolated_home / ".config" / "opencode" / "opencode.json"
    cat = Catalog(providers={"asksage": ProviderCatalog(models=[
        ModelInfo("first", "First", "asksage", supports_tools=True, recommended=True, priority=1),
    ])})
    plan = propagate.build_plan(["opencode"], catalog=cat)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{}')
    assert "changed on disk" in propagate.apply(plan)[0].error
    assert path.read_text() == '{}'


@pytest.mark.parametrize("selection", [None, SEL])
def test_opencode_plan_surfaces_mixed_v1_error_without_writes(isolated_home, catalog, selection):
    path = isolated_home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    original = json.dumps({"provider": {"alcf-inference-sophia": {"settings": {}, "models": {}}}})
    path.write_text(original)
    plan = propagate.build_plan(["opencode"], sel=selection, catalog=catalog)
    assert "alcf-inference-sophia" in plan.items[0].error
    assert "npm/options" in plan.items[0].error
    assert not plan.has_changes
    assert propagate.apply(plan) == []
    assert path.read_text() == original


def test_jsonc_plan_apply_undo_restores_original(isolated_home, catalog):
    path = isolated_home / ".config" / "opencode" / "opencode.jsonc"
    path.parent.mkdir(parents=True)
    original = b'{\n  // keep this comment\n  "provider": {},\n}\n'
    path.write_bytes(original)
    plan = propagate.build_plan(["opencode"], sel=SEL, catalog=catalog)
    assert not plan.items[0].error and str(path) in plan.items[0].diff
    assert propagate.apply(plan)[0].updated
    assert not path.with_suffix(".json").exists()
    assert propagate.undo_last_sync()[0][1] == path
    assert path.read_bytes() == original


@pytest.mark.parametrize("initial", [None, ".json", ".jsonc"])
@pytest.mark.parametrize("new_kind", ["file", "dangling"])
def test_opencode_plan_detects_alternate_appearing(isolated_home, catalog, initial, new_kind):
    directory = isolated_home / ".config" / "opencode"
    directory.mkdir(parents=True)
    if initial:
        (directory / f"opencode{initial}").write_text("{}")
    plan = propagate.build_plan(["opencode"], sel=SEL, catalog=catalog)
    assert not plan.items[0].error
    alternate = directory / ("opencode.json" if initial == ".jsonc" else "opencode.jsonc")
    if new_kind == "file":
        alternate.write_text("{}")
    else:
        alternate.symlink_to(directory / "missing")
    result = propagate.apply(plan)[0]
    assert not result.updated and "changed on disk" in result.error
    assert alternate.is_symlink() if new_kind == "dangling" else alternate.read_text() == "{}"


def test_opencode_ambiguous_plan_and_undo_refused(isolated_home, catalog):
    directory = isolated_home / ".config" / "opencode"
    directory.mkdir(parents=True)
    path = directory / "opencode.jsonc"
    path.write_text("{}")
    plan = propagate.build_plan(["opencode"], sel=SEL, catalog=catalog)
    assert propagate.apply(plan)[0].updated
    json_path = directory / "opencode.json"
    json_path.symlink_to(directory / "missing")
    assert "Both" in propagate.build_plan(["opencode"], sel=SEL, catalog=catalog).items[0].error
    assert "ambiguous" in propagate.undo_last_sync()[0][2]
    assert path.exists() and json_path.is_symlink()
    json_path.unlink()
    assert propagate.undo_last_sync()[0][1] == path
    assert path.read_text() == "{}"


def test_opencode_jsonc_symlink_sync_and_undo(isolated_home, catalog):
    directory = isolated_home / ".config" / "opencode"
    directory.mkdir(parents=True)
    target = isolated_home / "actual.jsonc"
    target.write_text('{ // original\n "provider": {},\n}')
    original = target.read_bytes()
    path = directory / "opencode.jsonc"
    path.symlink_to(target)
    plan = propagate.build_plan(["opencode"], sel=SEL, catalog=catalog)
    assert propagate.apply(plan)[0].updated
    assert path.is_symlink()
    assert propagate.undo_last_sync()[0][1] == path
    assert path.is_symlink() and target.read_bytes() == original


def test_opencode_plan_rejects_symlink_retarget_same_bytes(isolated_home, catalog):
    directory = isolated_home / ".config" / "opencode"
    directory.mkdir(parents=True)
    first, second = isolated_home / "first", isolated_home / "second"
    first.write_text("{}")
    second.write_text("{}")
    path = directory / "opencode.jsonc"
    path.symlink_to(first)
    plan = propagate.build_plan(["opencode"], sel=SEL, catalog=catalog)
    path.unlink()
    path.symlink_to(second)
    assert "changed on disk" in propagate.apply(plan)[0].error
    assert first.read_text() == second.read_text() == "{}"


def test_opencode_undo_refuses_dangling_recorded_symlink(isolated_home, catalog):
    directory = isolated_home / ".config" / "opencode"
    directory.mkdir(parents=True)
    target = isolated_home / "actual.jsonc"
    target.write_text("{}")
    path = directory / "opencode.jsonc"
    path.symlink_to(target)
    plan = propagate.build_plan(["opencode"], sel=SEL, catalog=catalog)
    assert propagate.apply(plan)[0].updated
    target.unlink()
    assert "dangling" in propagate.undo_last_sync()[0][2]
    assert path.is_symlink() and not target.exists()


def test_sync_that_writes_omits_not_connected_noise_but_keeps_actionable_notes(monkeypatch):
    monkeypatch.setattr("argopinion.harnesses.opencode._argo_username", lambda: None)
    cat = Catalog(providers={
        "alcf": ProviderCatalog(models=[
            ModelInfo("m1", "M1", "alcf", cluster="tara", supports_tools=True, recommended=True),
        ]),
        "argo": ProviderCatalog(models=[ModelInfo("a1", "A1", "argo", supports_tools=True, recommended=True)]),
    })
    plan = propagate.build_plan(["opencode"], catalog=cat, dry_run=True)
    item = plan.items[0]
    assert item.skipped is None and item.diff and plan.has_changes
    assert not any("no models in the catalog" in n for n in item.notes)
    assert any(n.startswith("argo: Argo username unknown") for n in item.notes)


@pytest.mark.parametrize(
    ("prune", "prune_nonrecommended"),
    [(False, False), (True, False), (False, True), (True, True)],
)
def test_pi_prune_through_plan_and_apply(tmp_path, monkeypatch, capsys, prune, prune_nonrecommended):
    from argopinion.cli import _print_plan

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path))
    path = tmp_path / "models.json"
    settings = tmp_path / "settings.json"
    original = {
        "custom": {"keep": True},
        "providers": {
            "alcf-inference-sophia": {
                "api": "openai-completions",
                "custom": "keep",
                "models": [
                    {"id": "keep", "name": "Customized"},
                    {"id": "gone"},
                    {"id": "not-recommended"},
                    {"id": "new-arrival"},
                    {"id": "no-tools"},
                ],
            },
            "alcf-inference-metis": {"models": [{"id": "offline"}]},
            "other": {"models": [{"id": "gone"}, {"id": "not-recommended"}], "custom": [1, 2]},
        },
    }
    path.write_text(json.dumps(original), encoding="utf-8")
    settings.write_text('{"defaultProvider": "other", "defaultModel": "gone"}', encoding="utf-8")
    before = path.read_bytes()
    settings_before = settings.read_bytes()
    cat = Catalog(providers={"alcf": ProviderCatalog(models=[
        ModelInfo("keep", "Keep", "alcf", cluster="sophia", supports_tools=True, recommended=True),
        ModelInfo("not-recommended", "Not Recommended", "alcf", cluster="sophia",
                  supports_tools=True, recommended=False),
        ModelInfo("new-arrival", "New Arrival", "alcf", cluster="sophia",
                  supports_tools=True, recommended=None),
        ModelInfo("no-tools", "No Tools", "alcf", cluster="sophia",
                  supports_tools=False, recommended=True),
    ])})
    removed = ({"gone"} if prune else set()) | (
        {"not-recommended", "new-arrival", "no-tools"} if prune_nonrecommended else set()
    )

    plan = propagate.build_plan(["pi"], catalog=cat, prune=prune, prune_nonrecommended=prune_nonrecommended)
    item = plan.items[0]
    assert item.error is None and item.skipped is None
    assert path.read_bytes() == before
    assert settings.read_bytes() == settings_before
    _print_plan(plan)
    output = capsys.readouterr().out
    assert "alcf-inference-sophia/gone is outside the sync set; see the diff for planned changes" in output
    assert "use --prune for missing models" not in output
    results = propagate.apply(plan)
    assert len(results) == 1 and results[0].error is None
    assert plan.has_changes == bool(removed)
    assert bool(item.diff) == bool(removed)
    assert set(item.removed) == {f"alcf-inference-sophia/{mid}" for mid in removed | {"gone"}}
    assert results[0].updated == bool(removed)
    expected = json.loads(json.dumps(original))
    models = expected["providers"]["alcf-inference-sophia"]["models"]
    expected["providers"]["alcf-inference-sophia"]["models"] = [m for m in models if m["id"] not in removed]
    assert json.loads(path.read_text(encoding="utf-8")) == expected
    assert settings.read_bytes() == settings_before


def test_cli_sync_prints_notes_instead_of_up_to_date(monkeypatch):
    from click.testing import CliRunner

    from argopinion import cli as cli_mod

    cat = Catalog(providers={"alcf": ProviderCatalog(models=[
        ModelInfo("m1", "M1", "alcf", cluster="sophia", supports_tools=True, recommended=False),
    ])})
    monkeypatch.setattr(cli_mod, "_catalog", lambda: cat)
    monkeypatch.setattr(propagate, "enabled_harnesses", lambda *a, **k: ["maki"])
    res = CliRunner().invoke(cli_mod.cli, ["harnesses", "sync", "--yes"])
    assert res.exit_code == 0, res.output
    assert "Everything up to date" not in res.output
    assert "ℹ alcf (sophia): models found, but none are recommended" in res.output
    assert "Nothing written" in res.output
