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


def test_settings_written_even_when_models_unchanged(pi_home):
    h = PiHarness()
    sel = Selection(backend="argo", model="gpt-new", cluster=None)
    first = h.sync(sel, _catalog())
    assert first.updated
    (pi_home / "settings.json").write_text("{}\n")
    second = h.sync(sel, _catalog())
    assert not second.updated
    settings = json.loads((pi_home / "settings.json").read_text())
    assert settings["defaultProvider"] == "argo"
    assert settings["defaultModel"] == "gpt-new"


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


def test_invalid_models_json_detect_reports_error(pi_home):
    (pi_home / "models.json").write_text("{not json")
    st = PiHarness().detect()
    assert st.error and "parse error" in st.error


def test_invalid_models_json_read_raises(pi_home):
    (pi_home / "models.json").write_text("{not json")
    with pytest.raises(ValueError):
        PiHarness()._read()


def test_base_redact_api_key_camelcase():
    from argopinion.harnesses.base import redact_diff
    raw = '+  "apiKey": "sk-secret-value-123",\n'
    assert "sk-secret-value-123" not in redact_diff(raw)
