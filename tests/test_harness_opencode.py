import json
import re
import shutil
from pathlib import Path

import pytest

from argopinion.data.catalog import Catalog, ProviderCatalog
from argopinion.harnesses.base import IncompatibleSelection, Selection
from argopinion.harnesses.opencode import OpenCodeHarness
from argopinion.providers.base import ModelInfo
from argopinion.utils.fs import load_jsonc

FIXTURE = Path(__file__).parent / "fixtures" / "opencode" / "opencode.jsonc"


def _catalog(asksage: bool = False) -> Catalog:
    argo = [
        ModelInfo("gpt6luna", "GPT-6-luna", "argo", supports_vision=True, supports_tools=True, recommended=True),
        ModelInfo("gpt-new", "GPT New", "argo", supports_vision=True, supports_tools=True, recommended=True),
    ]
    alcf = [
        ModelInfo("meta-llama/Llama-3.3-70B-Instruct", "Llama", "alcf", cluster="sophia", supports_tools=True, recommended=True),
        ModelInfo("Qwen/Qwen3-32B", "Qwen3 32B", "alcf", cluster="sophia", supports_tools=True, recommended=True),
        ModelInfo("tara-model", "Tara Model", "alcf", cluster="tara", supports_tools=True, recommended=True),
    ]
    providers = {"argo": ProviderCatalog(models=argo), "alcf": ProviderCatalog(models=alcf)}
    if asksage:
        providers["asksage"] = ProviderCatalog(models=[
            ModelInfo("claude-x", "Claude X", "asksage", supports_tools=True, recommended=True, metadata={"protocols": ["anthropic"]}),
            ModelInfo("gpt-x", "GPT X", "asksage", supports_tools=True, recommended=True, metadata={"protocols": ["anthropic", "openai"]}),
        ])
    return Catalog(providers=providers)


@pytest.fixture
def cfg(isolated_home):
    path = isolated_home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    shutil.copy(FIXTURE, path)
    return path


def test_config_path_under_tmp_home(isolated_home):
    assert OpenCodeHarness().config_path == isolated_home / ".config" / "opencode" / "opencode.json"


def test_sync_adds_preserves_and_reports(cfg):
    original = load_jsonc(cfg)
    h = OpenCodeHarness()
    res = h.sync(None, _catalog())
    assert res.updated and res.backup_path and res.backup_path.exists()
    out = json.loads(cfg.read_text())
    assert "provider" not in out and "providers" in out
    prov = out["providers"]
    argo = prov["argo"]["models"]
    assert argo["gpt6luna"] == original["providers"]["argo"]["models"]["gpt6luna"]
    assert argo["gpt-new"] == {"name": "GPT New", "capabilities": {"input": ["text", "image"], "output": ["text"]}}
    assert "gpt-old" in argo  # reported, not deleted
    sophia = prov["alcf-inference-sophia"]["models"]
    assert sophia["meta-llama/Llama-3.3-70B-Instruct"] == {"name": "Llama 3.3 70B", "limit": {"context": 128000}}
    assert sophia["Qwen/Qwen3-32B"]["capabilities"]["input"] == ["text"]
    # asksage has zero catalog models -> skipped entirely
    assert prov["asksage-anthropic"] == original["providers"]["asksage-anthropic"]
    assert prov["openrouter"] == original["providers"]["openrouter"]
    assert h.last_removed == ["argo/gpt-old"]
    assert h.removed_models(_catalog()) == ["argo/gpt-old"]
    tara = prov["alcf-inference-tara"]
    assert set(tara["models"]) == {"tara-model"}
    assert tara["settings"]["apiKey"].startswith("{env:")
    assert "model" not in out or out["model"] == original.get("model")
    # already synced -> no-op
    assert OpenCodeHarness().sync(None, _catalog()).updated is False


def test_sync_prune_deletes(cfg):
    h = OpenCodeHarness(prune=True)
    h.sync(None, _catalog(asksage=True))
    out = json.loads(cfg.read_text())["providers"]
    assert "gpt-old" not in out["argo"]["models"]
    assert "claude-old" not in out["asksage-anthropic"]["models"]
    assert set(out["asksage-anthropic"]["models"]) == {"claude-x", "gpt-x"}
    assert set(out["asksage-openai"]["models"]) == {"gpt-x"}
    assert sorted(h.last_removed) == ["argo/gpt-old", "asksage-anthropic/claude-old"]


def test_preview_equals_written_diff(cfg):
    h = OpenCodeHarness()
    preview = h.preview(None, _catalog())
    assert preview
    assert h.sync(None, _catalog()).diff == preview


def test_swap_creates_missing_alcf_provider(cfg):
    h = OpenCodeHarness()
    h.sync(Selection("alcf", "tara-model", "tara"), _catalog())
    out = json.loads(cfg.read_text())
    block = out["providers"]["alcf-inference-tara"]
    assert block["package"] == "@ai-sdk/openai-compatible"
    assert block["name"] == "ALCF Tara"
    assert block["env"] == ["ALCF_INFERENCE_API_KEY"]
    assert block["settings"]["apiKey"] == "{env:ALCF_INFERENCE_API_KEY}"
    assert block["settings"]["baseURL"].endswith("/tara/api/v1")
    assert "tara-model" in block["models"]
    assert out["model"] == "alcf-inference-tara/tara-model"
    assert "provider" not in out
    assert h.current() == Selection("alcf", "tara-model", "tara")


def test_swap_asksage_picks_protocol(cfg):
    h = OpenCodeHarness()
    assert h.render(Selection("asksage", "claude-x"), _catalog(True))["model"] == "asksage-anthropic/claude-x"
    assert h.render(Selection("asksage", "gpt-x"), _catalog(True))["model"] == "asksage-openai/gpt-x"


def test_swap_unknown_model_blocked_unless_force(cfg):
    with pytest.raises(IncompatibleSelection):
        OpenCodeHarness().render(Selection("argo", "nope"), _catalog())
    out = OpenCodeHarness(force=True).render(Selection("argo", "nope"), _catalog())
    assert out["model"] == "argo/nope"


def test_new_file_defaults_provider_key_and_argo_needs_username(isolated_home, monkeypatch):
    h = OpenCodeHarness()
    with pytest.raises(IncompatibleSelection, match="connect argo"):
        h.render(Selection("argo", "gpt-new"), _catalog())
    monkeypatch.setenv("ANLAI_ARGO_USER", "jdoe")
    res = h.sync(Selection("argo", "gpt-new"), _catalog())
    assert res.updated and res.backup_path is None
    out = json.loads(h.config_path.read_text())
    assert "providers" not in out
    block = out["provider"]["argo"]
    assert block["headers"] == {"Authorization": "Bearer jdoe"}
    assert block["settings"] == {"baseURL": "https://apps.inside.anl.gov/argoapi/v1"}
    assert out["model"] == "argo/gpt-new"


def test_initial_sync_default_preview_repeat_and_test_call(isolated_home, monkeypatch):
    monkeypatch.setattr("argopinion.harnesses.opencode._argo_username", lambda: None)
    cat = _catalog()
    cat.providers["argo"].models[0].priority = -10
    cat.providers["alcf"].models[0].priority = 5
    cat.providers["alcf"].models[1].priority = 2
    cat.providers["alcf"].models[2].priority = 1
    cat.providers["alcf"].models.append(
        ModelInfo("excluded", "Excluded", "alcf", cluster="tara", priority=-20, recommended=True)
    )
    h = OpenCodeHarness()
    preview = h.preview(None, cat)
    assert '+  "model": "alcf-inference-tara/tara-model"' in preview
    assert not h.config_path.exists()
    assert h.sync(None, cat).diff == preview
    out = json.loads(h.config_path.read_text())
    assert out["model"] == "alcf-inference-tara/tara-model"
    assert "argo" not in out["provider"]
    assert "excluded" not in out["provider"]["alcf-inference-tara"]["models"]
    original = h.config_path.read_bytes()
    assert not h.sync(None, cat).updated
    assert h.config_path.read_bytes() == original

    calls = []
    from argopinion.services import probe

    monkeypatch.setattr(probe, "probe_openai", lambda base, tok, model, **kw: calls.append((base, model)) or "r")
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token", lambda b: "tok")
    assert h.test_call() == "r"
    assert calls == [("https://inference-api.alcf.anl.gov/resource_server/tara/api/v1", "tara-model")]


@pytest.mark.parametrize("priority", [None, 4])
def test_initial_default_ties_use_provider_then_model_id(isolated_home, priority):
    models = [
        ModelInfo("z", "Z", "alcf", cluster="tara", supports_tools=True, recommended=True, priority=priority),
        ModelInfo("z", "Z", "alcf", cluster="sophia", supports_tools=True, recommended=True, priority=priority),
        ModelInfo("a", "A", "alcf", cluster="sophia", supports_tools=True, recommended=True, priority=priority),
    ]
    cat = Catalog(providers={"alcf": ProviderCatalog(models=models)})
    h = OpenCodeHarness()
    assert h.render(None, cat)["model"] == "alcf-inference-sophia/a"
    models.reverse()
    assert h.render(None, cat)["model"] == "alcf-inference-sophia/a"


def test_initial_default_prefers_any_priority_over_missing(isolated_home):
    cat = _catalog()
    cat.providers["alcf"].models[2].priority = 1000000000000
    out = OpenCodeHarness().render(None, cat)
    assert out["model"] == "alcf-inference-tara/tara-model"


@pytest.mark.parametrize("contents", ['{}', '{"model": null}', '{"model": "openrouter/custom"}'])
def test_existing_config_default_is_not_changed(cfg, contents):
    cfg.write_text(contents, encoding="utf-8")
    h = OpenCodeHarness()
    h.sync(None, _catalog())
    out = json.loads(cfg.read_text())
    assert out.get("model", "absent") == json.loads(contents).get("model", "absent")


@pytest.mark.parametrize("with_unsyncable", [False, True])
def test_missing_config_without_syncable_models_renders_empty(isolated_home, with_unsyncable):
    models = [ModelInfo("new", "New", "alcf", cluster="sophia", supports_tools=True)] if with_unsyncable else []
    cat = Catalog(providers={"alcf": ProviderCatalog(models=models)})
    h = OpenCodeHarness()
    assert h.render(None, cat) == {}
    assert not h.config_path.exists()


def test_current_splits_on_first_slash(cfg):
    data = load_jsonc(cfg)
    data["model"] = "alcf-inference-sophia/meta-llama/Llama-3.3-70B-Instruct"
    cfg.write_text(json.dumps(data))
    assert OpenCodeHarness().current() == Selection("alcf", "meta-llama/Llama-3.3-70B-Instruct", "sophia")


def test_test_call_routes_probe(cfg, monkeypatch):
    calls = []
    from argopinion.services import probe

    monkeypatch.setattr(probe, "probe_openai", lambda base, tok, model, **kw: calls.append(("o", base, model)) or "r")
    monkeypatch.setattr(probe, "probe_anthropic", lambda base, tok, model, **kw: calls.append(("a", base, model)) or "r")
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token", lambda b: "tok")
    h = OpenCodeHarness()
    h.test_call()
    data = load_jsonc(cfg)
    data["model"] = "asksage-anthropic/claude-old"
    cfg.write_text(json.dumps(data))
    h.test_call()
    assert calls[0] == ("o", "https://apps.inside.anl.gov/argoapi/v1", "gpt6luna")
    assert calls[1] == ("a", "https://api.asksage.anl.gov/server/anthropic", "claude-old")


def test_top_level_array_raises_value_error(cfg):
    cfg.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="expected a JSON object at top level"):
        OpenCodeHarness().render(None, _catalog())


def test_invalid_json_names_path(cfg):
    cfg.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(str(cfg))):
        OpenCodeHarness().render(None, _catalog())


def test_empty_config_treated_as_empty(cfg):
    cfg.write_text("  \n", encoding="utf-8")
    out = OpenCodeHarness().render(None, _catalog())
    assert "model" not in out
    assert set(out["provider"]["alcf-inference-sophia"]["models"]) == {
        "meta-llama/Llama-3.3-70B-Instruct", "Qwen/Qwen3-32B"}
    assert OpenCodeHarness().sync(None, _catalog()).updated is True
    assert OpenCodeHarness().sync(None, _catalog()).updated is False


def test_first_sync_populates_alcf_without_existing_blocks(cfg):
    cfg.write_text('{"provider": {"openrouter": {"models": {}}}}', encoding="utf-8")
    h = OpenCodeHarness()
    assert h.sync(None, _catalog()).updated
    out = load_jsonc(cfg)
    assert out["provider"]["openrouter"] == {"models": {}}
    assert set(out["provider"]["alcf-inference-tara"]["models"]) == {"tara-model"}
    assert "model" not in out


@pytest.mark.parametrize("key", ["providers", "provider"])
@pytest.mark.parametrize("bad", ["null", "\"oops\"", "[1]"])
def test_non_dict_provider_key_raises(cfg, key, bad):
    cfg.write_text(f'{{"{key}": {bad}}}', encoding="utf-8")
    with pytest.raises(ValueError, match=key):
        OpenCodeHarness().render(None, _catalog())
    with pytest.raises(ValueError, match=key):
        OpenCodeHarness().sync(None, _catalog())


def test_plural_providers_key_preserved_on_swap(cfg):
    h = OpenCodeHarness()
    h.sync(Selection("alcf", "tara-model", "tara"), _catalog())
    out = json.loads(cfg.read_text())
    assert "providers" in out and "provider" not in out
    assert "tara-model" in out["providers"]["alcf-inference-tara"]["models"]
    assert out["model"] == "alcf-inference-tara/tara-model"


def test_sync_adds_only_recommended_tool_models(cfg):
    cat = _catalog()
    cat.providers["argo"].models[0].recommended = False  # gpt6luna already present
    cat.providers["argo"].models[1].supports_tools = False  # gpt-new should not be added
    OpenCodeHarness().sync(None, cat)
    out = json.loads(cfg.read_text())["providers"]
    assert set(out["argo"]["models"]) == {"gpt6luna", "gpt-old"}


def test_sync_nonrecommended_prune_opt_in(cfg):
    cat = _catalog()
    cat.providers["argo"].models[0].recommended = False
    h = OpenCodeHarness()
    h.sync(None, cat)
    assert "gpt6luna" in json.loads(cfg.read_text())["providers"]["argo"]["models"]
    assert "not recommended" in " ".join(h.check_warnings(cat))

    h = OpenCodeHarness(prune_nonrecommended=True)
    h.sync(None, cat)
    out = json.loads(cfg.read_text())["providers"]
    assert "gpt6luna" not in out["argo"]["models"]
    assert "gpt-new" in out["argo"]["models"]
