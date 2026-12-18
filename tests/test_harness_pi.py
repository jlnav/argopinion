import json
from pathlib import Path

import pytest

from argopinion.data.catalog import Catalog, ProviderCatalog
from argopinion.harnesses.base import Selection
from argopinion.harnesses.pi import PiHarness
from argopinion.providers.base import ModelInfo


def _catalog() -> Catalog:
    argo = [
        ModelInfo("gpt-new", "GPT New", "argo", supports_tools=True, recommended=True, context_length=128000),
    ]
    alcf = [
        ModelInfo("meta-llama/Llama-3.3-70B-Instruct", "Llama", "alcf", cluster="sophia",
                  supports_tools=True, recommended=True),
    ]
    asksage = [
        ModelInfo("claude-x", "Claude X", "asksage", supports_tools=True, recommended=True,
                  metadata={"protocols": ["anthropic"]}),
    ]
    return Catalog(providers={
        "argo": ProviderCatalog(models=argo),
        "alcf": ProviderCatalog(models=alcf),
        "asksage": ProviderCatalog(models=asksage),
    })


@pytest.fixture
def pi_home(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path))
    monkeypatch.setenv("ANLAI_ARGO_USER", "testuser")
    return tmp_path


def _models_path(tmp_path: Path) -> Path:
    return tmp_path / "models.json"


def _write_models(tmp_path: Path, data: dict) -> None:
    (tmp_path / "models.json").write_text(json.dumps(data))


def test_config_path_uses_env_var(pi_home):
    h = PiHarness()
    assert h.config_path == pi_home / "models.json"


def test_detect_missing_agent_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "nope"))
    monkeypatch.setattr("argopinion.harnesses.pi.shutil.which", lambda _name: None)
    h = PiHarness()
    st = h.detect()
    assert not st.installed and not st.config_exists and st.error is None


def test_detect_broken_models_json(pi_home):
    (pi_home / "models.json").write_text("{not json")
    st = PiHarness().detect()
    assert st.config_exists and st.error and "parse error" in st.error


def test_sync_without_managed_blocks_creates_them_and_keeps_unmanaged(pi_home):
    _write_models(pi_home, {
        "providers": {
            "openrouter": {"baseUrl": "https://openrouter.ai/api/v1", "api": "openai-completions",
                           "apiKey": "keep-me", "models": [{"id": "x/y"}]},
        },
    })
    h = PiHarness()
    res = h.sync(None, _catalog())
    assert res.updated
    out = json.loads(_models_path(pi_home).read_text())["providers"]
    assert out["openrouter"]["apiKey"] == "keep-me"
    assert any(k.startswith("alcf-inference-") for k in out)
    assert not PiHarness().sync(None, _catalog()).updated


def test_sync_adds_recommended_models_to_existing_block_and_preserves_unmanaged(pi_home):
    _write_models(pi_home, {
        "$schema": "https://pi.dev/schemas/models.schema.json",
        "providers": {
            "argo": {"baseUrl": "https://apps.inside.anl.gov/argoapi/v1", "api": "openai-completions",
                     "apiKey": "she-should-not-leak-literal-key-if-user-customized", "models": []},
            "openrouter": {"baseUrl": "https://openrouter.ai/api/v1", "api": "openai-completions",
                           "apiKey": "keep-me", "models": [{"id": "x/y"}]},
        },
    })
    h = PiHarness()
    res = h.sync(None, _catalog())
    assert res.updated
    out = json.loads(_models_path(pi_home).read_text())
    assert out["$schema"] == "https://pi.dev/schemas/models.schema.json"
    assert out["providers"]["argo"]["models"] == [
        {"id": "gpt-new", "name": "GPT New", "contextWindow": 128000}
    ]
    assert out["providers"]["openrouter"] == {
        "baseUrl": "https://openrouter.ai/api/v1", "api": "openai-completions",
        "apiKey": "keep-me", "models": [{"id": "x/y"}],
    }


def test_swap_creates_provider_and_writes_settings(pi_home):
    h = PiHarness()
    sel = Selection(backend="alcf", model="meta-llama/Llama-3.3-70B-Instruct", cluster="sophia")
    res = h.sync(sel, _catalog())
    assert res.updated
    models = json.loads(_models_path(pi_home).read_text())
    block = models["providers"]["alcf-inference-sophia"]
    assert block["api"] == "openai-completions"
    assert "meta-llama/Llama-3.3-70B-Instruct" in [m["id"] for m in block["models"]]
    assert block["apiKey"].startswith("!") and "secret get alcf" in block["apiKey"]
    settings = json.loads((pi_home / "settings.json").read_text())
    assert settings["defaultProvider"] == "alcf-inference-sophia"
    assert settings["defaultModel"] == "meta-llama/Llama-3.3-70B-Instruct"
    assert h.current() == sel


def test_swap_anthropic_provider_selection(pi_home):
    h = PiHarness()
    sel = Selection(backend="asksage", model="claude-x", cluster=None)
    h.sync(sel, _catalog())
    models = json.loads(_models_path(pi_home).read_text())
    block = models["providers"]["asksage-anthropic"]
    assert block["api"] == "anthropic-messages"
    settings = json.loads((pi_home / "settings.json").read_text())
    assert settings["defaultProvider"] == "asksage-anthropic"


def _settings(pi_home) -> dict:
    return json.loads((pi_home / "settings.json").read_text())


def test_swap_updates_default_when_model_entry_already_exists(pi_home):
    h = PiHarness()
    sel = Selection(backend="argo", model="gpt-new", cluster=None)
    assert h.sync(sel, _catalog()).updated
    models_before = _models_path(pi_home).read_bytes()
    (pi_home / "settings.json").write_text(json.dumps({"keep": 1, "defaultProvider": "other", "defaultModel": "x"}))
    assert "settings.json" in h.preview(sel, _catalog())
    res = h.sync(sel, _catalog())
    assert res.updated and "settings.json" in res.diff
    assert _models_path(pi_home).read_bytes() == models_before
    assert _settings(pi_home) == {"keep": 1, "defaultProvider": "argo", "defaultModel": "gpt-new"}
    assert [p.name for p, _ in res.extra_writes] + [res.written_path.name] == ["settings.json"]


def test_swap_noop_when_both_files_already_match(pi_home):
    h = PiHarness()
    sel = Selection(backend="argo", model="gpt-new", cluster=None)
    h.sync(sel, _catalog())
    before = (_models_path(pi_home).read_bytes(), (pi_home / "settings.json").read_bytes())
    assert h.preview(sel, _catalog()) == ""
    res = h.sync(sel, _catalog())
    assert not res.updated and not res.diff and res.error is None
    assert before == (_models_path(pi_home).read_bytes(), (pi_home / "settings.json").read_bytes())


def test_swap_fresh_config_writes_both_files_with_extra_write(pi_home):
    res = PiHarness().sync(Selection(backend="argo", model="gpt-new"), _catalog())
    assert res.updated and res.written_path == _models_path(pi_home)
    assert [p for p, _ in res.extra_writes] == [pi_home / "settings.json"]
    assert _settings(pi_home) == {"defaultProvider": "argo", "defaultModel": "gpt-new"}


def test_swap_preview_matches_sync_and_models_json_has_no_marker(pi_home):
    h = PiHarness()
    sel = Selection(backend="alcf", model="meta-llama/Llama-3.3-70B-Instruct", cluster="sophia")
    diff = h.preview(sel, _catalog())
    assert str(_models_path(pi_home)) in diff and str(pi_home / "settings.json") in diff
    assert h.sync(sel, _catalog()).diff == diff
    assert "_argopinion" not in _models_path(pi_home).read_text()


def test_dry_run_swap_writes_nothing(pi_home):
    res = PiHarness().sync(Selection(backend="argo", model="gpt-new"), _catalog(), dry_run=True)
    assert not res.updated and res.diff
    assert not _models_path(pi_home).exists() and not (pi_home / "settings.json").exists()


def test_sync_all_leaves_settings_json_alone(pi_home):
    (pi_home / "settings.json").write_text('{"defaultProvider": "x", "defaultModel": "y"}\n')
    before = (pi_home / "settings.json").read_bytes()
    assert PiHarness().sync(None, _catalog()).updated
    assert (pi_home / "settings.json").read_bytes() == before


def test_config_paths_include_settings_json(pi_home):
    assert PiHarness().config_paths == [pi_home / "models.json", pi_home / "settings.json"]


def test_undo_restores_both_pi_files(isolated_home, tmp_path, monkeypatch):
    from argopinion.services import propagate

    agent = tmp_path / "agent"
    agent.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent))
    monkeypatch.setenv("ANLAI_ARGO_USER", "testuser")
    models_orig = '{"providers": {"openrouter": {"models": []}}}\n'
    settings_orig = '{"theme": "dark"}\n'
    (agent / "models.json").write_text(models_orig)
    (agent / "settings.json").write_text(settings_orig)
    sel = Selection(backend="argo", model="gpt-new")
    plan = propagate.build_plan(["pi"], sel, catalog=_catalog())
    assert plan.items[0].error is None
    assert propagate.apply(plan)[0].updated
    assert _settings(agent)["defaultModel"] == "gpt-new"
    out = propagate.undo_last_sync("pi")
    assert {p.name for _, p, _ in out if p} == {"models.json", "settings.json"}
    assert (agent / "models.json").read_text() == models_orig
    assert (agent / "settings.json").read_text() == settings_orig


def test_undo_removes_both_files_created_by_fresh_swap(isolated_home, tmp_path, monkeypatch):
    from argopinion.services import propagate

    agent = tmp_path / "agent"
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent))
    monkeypatch.setenv("ANLAI_ARGO_USER", "testuser")
    plan = propagate.build_plan(["pi"], Selection(backend="argo", model="gpt-new"), catalog=_catalog())
    assert propagate.apply(plan)[0].updated
    propagate.undo_last_sync("pi")
    assert not (agent / "models.json").exists() and not (agent / "settings.json").exists()


def test_sync_all_fresh_install_skips_when_nothing_to_add(isolated_home, tmp_path, monkeypatch):
    from argopinion.services import propagate

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    plan = propagate.build_plan(["pi"], None, catalog=Catalog(providers={}), dry_run=True)
    assert plan.items[0].skipped and "nothing to add" in plan.items[0].skipped


def test_settings_backup_created(pi_home):
    (pi_home / "settings.json").write_text('{"defaultModel": "old/model"}\n')
    h = PiHarness()
    h.sync(Selection(backend="argo", model="gpt-new"), _catalog())
    backups = list(pi_home.glob("settings.json.bak.*"))
    assert backups and "old/model" in backups[0].read_text()


def test_swap_argo_without_username_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path))
    monkeypatch.delenv("ANLAI_ARGO_USER", raising=False)
    h = PiHarness()
    from argopinion.harnesses.base import IncompatibleSelection

    with pytest.raises(IncompatibleSelection):
        h.sync(Selection("argo", "gpt-new"), _catalog())


def test_preview_redacts_api_key_values(pi_home):
    h = PiHarness()
    sel = Selection(backend="argo", model="gpt-new", cluster=None)
    diff = h.preview(sel, _catalog())
    assert "secret get argo" not in diff  # masked in the diff
    assert "***" in diff


def test_swap_redacts_authorization_in_both_files(pi_home):
    models = {"providers": {"external": {"headers": {"authorization": "Bearer models-private"}}}}
    settings = {"headers": {"Authorization": "Bearer settings-private"}}
    _write_models(pi_home, models)
    (pi_home / "settings.json").write_text(json.dumps(settings))
    h = PiHarness()
    sel = Selection("alcf", "meta-llama/Llama-3.3-70B-Instruct", "sophia")
    preview = h.preview(sel, _catalog())
    dry_run = h.sync(sel, _catalog(), dry_run=True)
    result = h.sync(sel, _catalog())
    for diff in (preview, dry_run.diff, result.diff):
        assert diff == preview and "defaultModel" in diff and "alcf-inference-sophia" in diff
        assert "models-private" not in diff and "settings-private" not in diff
    assert json.loads((pi_home / "models.json").read_text())["providers"]["external"] == models["providers"]["external"]
    assert json.loads((pi_home / "settings.json").read_text())["headers"] == settings["headers"]


def test_swap_redacts_escaped_secrets_in_both_files(pi_home):
    models_raw = r'''{"providers": {"external": {"api\u004bey":
        "models-private-\nmodels-second", "auth_\u0074oken": "models-token"}}}'''
    settings_raw = r'''{"pass\u0077ord":
        "settings-private-\nsettings-second", "client_\u0073ecret": "settings-secret"}'''
    (pi_home / "models.json").write_text(models_raw)
    (pi_home / "settings.json").write_text(settings_raw)
    h = PiHarness()
    sel = Selection("alcf", "meta-llama/Llama-3.3-70B-Instruct", "sophia")
    preview = h.preview(sel, _catalog())
    dry_run = h.sync(sel, _catalog(), dry_run=True)
    assert (pi_home / "models.json").read_text() == models_raw
    assert (pi_home / "settings.json").read_text() == settings_raw
    result = h.sync(sel, _catalog())
    for diff in (preview, dry_run.diff, result.diff):
        assert diff == preview and "defaultModel" in diff and "alcf-inference-sophia" in diff
        for secret in ("models-private", "models-second", "models-token", "settings-private", "settings-second",
                       "settings-secret"):
            assert secret not in diff
    assert json.loads((pi_home / "models.json").read_text())["providers"]["external"] == json.loads(models_raw)["providers"]["external"]
    settings = json.loads((pi_home / "settings.json").read_text())
    assert all(settings[key] == value for key, value in json.loads(settings_raw).items())


@pytest.mark.parametrize("key", [r"api\u004bey", r"pass\u0077ord", r"client_\u0073ecret", r"auth_\u0074oken"])
def test_sensitive_only_escaped_json_diff_is_not_silent(key):
    from argopinion.harnesses.base import safe_json_diff

    old = f'{{"{key}":\n "old-private-\\nold-second"}}'
    new = f'{{"{key}":\n "new-private-\\nnew-second"}}'
    diff = safe_json_diff(old, new, Path("models.json"))
    assert "changed" in diff
    assert all(secret not in diff for secret in ("old-private", "old-second", "new-private", "new-second"))
    assert not safe_json_diff(old, old, Path("models.json"))


def test_invalid_models_json_detect_reports_error(pi_home):
    (pi_home / "models.json").write_text("{not json")
    st = PiHarness().detect()
    assert st.error and "parse error" in st.error


def test_invalid_models_json_read_raises(pi_home):
    (pi_home / "models.json").write_text("{not json")
    with pytest.raises(ValueError):
        PiHarness()._read()


def test_sensitive_only_json_diff_is_not_silent():
    from argopinion.harnesses.base import safe_json_diff

    old = '{"headers": {"Authorization": "Bearer old-private"}}\n'
    new = '{"headers": {"Authorization": "Bearer new-private"}}\n'
    diff = safe_json_diff(old, new, Path("models.json"))
    assert "changed" in diff and "old-private" not in diff and "new-private" not in diff
    assert not safe_json_diff(old, old, Path("models.json"))


def test_base_redact_api_key_camelcase():
    from argopinion.harnesses.base import redact_diff
    raw = '+  "apiKey": "sk-secret-value-123",\n'
    assert "sk-secret-value-123" not in redact_diff(raw)
