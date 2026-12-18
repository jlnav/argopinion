import json
import re
import shutil
from pathlib import Path

import pytest
import responses

from argopinion.data.catalog import Catalog, ProviderCatalog
from argopinion.harnesses.base import IncompatibleSelection, Selection, TestResult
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


def test_jsonc_detect_preview_sync_and_noop(cfg):
    path = cfg.with_suffix(".jsonc")
    cfg.rename(path)
    h = OpenCodeHarness()
    status = h.detect()
    assert status.config_paths == [path] and status.config_exists and not status.error
    diff = h.preview(None, _catalog())
    assert str(path) in diff
    result = h.sync(None, _catalog())
    assert result.updated and result.written_path == path and result.diff == diff
    assert not cfg.exists()
    after = path.read_bytes()
    assert not h.sync(None, _catalog()).updated and path.read_bytes() == after


@pytest.mark.parametrize("operation", [None, Selection("alcf", "tara-model", "tara")])
def test_jsonc_unrelated_provider_authorization_redacted(cfg, operation):
    path = cfg.with_suffix(".jsonc")
    cfg.unlink()
    raw = r'''{
      // Preserve the unrelated provider when JSONC is rewritten.
      "provider": {"openrouter": {"options": {"headers": {
        "Auth\u006frization" /* key comment */ : // value comment
        "Bearer jsonc-private-\\\"credential",
        "Proxy-Authorization": "Basic proxy-private",
        "api\u004bey" /* key comment */ :
          "api-private-\napi-second",
        "pass\u0077ord":
          "password-private",
        "client_\u0073ecret": "secret-private",
        "auth_\u0074oken": "token-private",
        "secret_bundle": {"nested": ["nested-private", {"value": "nested-second"}]}
      }}}},
      "visible": "unchanged"
    }
    '''
    path.write_text(raw)
    before = load_jsonc(path)["provider"]["openrouter"]
    h = OpenCodeHarness()
    preview = h.preview(operation, _catalog())
    dry_run = h.sync(operation, _catalog(), dry_run=True)
    assert path.read_text() == raw
    result = h.sync(operation, _catalog())
    for diff in (preview, dry_run.diff, result.diff):
        assert diff == preview and "tara-model" in diff
        assert "jsonc-private" not in diff and "proxy-private" not in diff
        assert "credential" not in diff
        for secret in ("api-private", "api-second", "password-private", "secret-private", "token-private",
                       "nested-private", "nested-second"):
            assert secret not in diff
    assert load_jsonc(path)["provider"]["openrouter"] == before


@pytest.mark.parametrize("dangling", [None, "json", "jsonc"])
def test_both_configs_rejected_for_all_operations(cfg, dangling, no_secret_fallback):
    jsonc = cfg.with_suffix(".jsonc")
    jsonc.write_text("{}")
    if dangling:
        path = cfg if dangling == "json" else jsonc
        path.unlink()
        path.symlink_to(path.parent / "missing")
    h = OpenCodeHarness()
    assert "Both" in h.detect().error
    with pytest.raises(ValueError, match="Both"):
        h.preview(None, _catalog())
    with pytest.raises(ValueError, match="Both"):
        h.sync(None, _catalog())
    assert "Both" in h.test_call().detail


@pytest.mark.parametrize("suffix", [".json", ".jsonc"])
def test_dangling_config_rejected(isolated_home, suffix, no_secret_fallback):
    path = isolated_home / ".config" / "opencode" / f"opencode{suffix}"
    path.parent.mkdir(parents=True)
    path.symlink_to(path.parent / "missing")
    h = OpenCodeHarness()
    assert "dangling" in h.detect().error
    with pytest.raises(ValueError, match="dangling"):
        h.preview(None, _catalog())
    with pytest.raises(ValueError, match="dangling"):
        h.sync(None, _catalog())
    assert "dangling" in h.test_call().detail
    assert path.is_symlink() and not path.exists()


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
    assert argo["gpt-new"] == {"name": "GPT New", "capabilities": {"input": ["text", "image"], "output": ["text"], "tools": True}}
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
    assert block["package"] == "@opencode/ai/providers/openai-compatible"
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
    assert block["npm"] == "@ai-sdk/openai-compatible"
    assert block["options"] == {"baseURL": "https://apps.inside.anl.gov/argoapi/v1",
                                "headers": {"Authorization": "Bearer jdoe"}}
    assert block["models"]["gpt-new"]["modalities"]["input"] == ["text", "image"]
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

    monkeypatch.setenv("ALCF_INFERENCE_API_KEY", "configured-token")
    monkeypatch.setattr(probe, "probe_openai", lambda base, tok, model, **kw: calls.append((base, tok, model)) or TestResult("opencode", True))
    assert h.test_call().ok
    assert calls == [("https://inference-api.alcf.anl.gov/resource_server/tara/api/v1", "configured-token", "tara-model")]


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

    monkeypatch.setattr(probe, "probe_openai", lambda base, tok, model, **kw: calls.append(("o", base, tok, model, kw)) or TestResult("opencode", True))
    monkeypatch.setattr(probe, "probe_anthropic", lambda base, tok, model, **kw: calls.append(("a", base, tok, model, kw)) or TestResult("opencode", True))
    monkeypatch.setenv("ASKSAGE_API_KEY", "env-token")
    h = OpenCodeHarness()
    h.test_call()
    data = load_jsonc(cfg)
    data["model"] = "asksage-anthropic/claude-old"
    cfg.write_text(json.dumps(data))
    h.test_call()
    assert calls[0][:4] == ("o", "https://apps.inside.anl.gov/argoapi/v1", "jdoe", "gpt6luna")
    assert calls[1][:4] == ("a", "https://api.asksage.anl.gov/server/anthropic", "env-token", "claude-old")
    assert calls[1][4]["auth_style"] == "x-api-key"
    assert all(call[4]["allow_redirects"] is False for call in calls)


@pytest.fixture
def no_secret_fallback(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected credential lookup or probe")

    monkeypatch.setattr("argopinion.utils.secrets.resolve_token", unexpected)
    monkeypatch.setattr("argopinion.services.probe.probe_openai", unexpected)
    monkeypatch.setattr("argopinion.services.probe.probe_anthropic", unexpected)
    monkeypatch.setattr("argopinion.services.probe.probe_responses", unexpected)


def test_probe_missing_global_config(isolated_home, no_secret_fallback):
    result = OpenCodeHarness().test_call()
    assert not result.ok and "global" in result.detail and "project" in result.detail


def test_probe_global_jsonc(cfg, monkeypatch):
    from argopinion.services import probe

    jsonc = cfg.with_suffix(".jsonc")
    cfg.rename(jsonc)
    calls = []
    monkeypatch.setattr(probe, "probe_openai", lambda *args, **kw: calls.append(args) or TestResult("opencode", True))
    result = OpenCodeHarness().test_call()
    assert result.ok and calls[0][1:3] == ("jdoe", "gpt6luna")


def test_probe_rejects_both_global_configs(cfg, no_secret_fallback):
    cfg.with_suffix(".jsonc").write_text("{}")
    result = OpenCodeHarness().test_call()
    assert not result.ok and "Both" in result.detail and "opencode.jsonc" in result.detail


@pytest.mark.parametrize("pid", ["argo", "asksage-openai", "asksage-anthropic", "alcf-inference-sophia"])
def test_probe_missing_model_entry(cfg, no_secret_fallback, pid):
    data = load_jsonc(cfg)
    data["model"] = f"{pid}/missing-model"
    cfg.write_text(json.dumps(data))
    result = OpenCodeHarness().test_call()
    assert not result.ok and "model entry is missing" in result.detail


@pytest.mark.parametrize("value", [None, "", "   "])
@pytest.mark.parametrize("pid,var", [
    ("asksage-openai", "ASKSAGE_API_KEY"),
    ("alcf-inference-sophia", "ALCF_INFERENCE_API_KEY"),
])
def test_probe_missing_env(cfg, monkeypatch, no_secret_fallback, value, pid, var):
    data = load_jsonc(cfg)
    data["model"] = f"{pid}/model"
    data["providers"][pid]["models"]["model"] = {}
    cfg.write_text(json.dumps(data))
    if value is None:
        monkeypatch.delenv(var, raising=False)
    else:
        monkeypatch.setenv(var, value)
    result = OpenCodeHarness().test_call()
    assert not result.ok and var in result.detail


@pytest.mark.parametrize("pid,var", [
    ("asksage-openai", "ASKSAGE_API_KEY"),
    ("alcf-inference-sophia", "ALCF_INFERENCE_API_KEY"),
])
def test_probe_env_and_literal(cfg, monkeypatch, pid, var):
    from argopinion.services import probe

    calls = []
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token", lambda *a: pytest.fail("fallback"))
    capture = lambda base, tok, model, **kw: calls.append(tok) or TestResult("opencode", True, detail=tok)
    monkeypatch.setattr(probe, "probe_openai", capture)
    monkeypatch.setattr(probe, "probe_responses", capture)
    data = load_jsonc(cfg)
    data["model"] = f"{pid}/model"
    data["providers"][pid]["models"]["model"] = {}
    monkeypatch.setenv(var, "env-secret")
    cfg.write_text(json.dumps(data))
    result = OpenCodeHarness().test_call()
    assert result.ok and "env-secret" not in result.detail
    data["providers"][pid]["settings"]["apiKey"] = "literal-secret"
    cfg.write_text(json.dumps(data))
    result = OpenCodeHarness().test_call()
    assert result.ok and "literal-secret" not in result.detail
    assert calls == ["env-secret", "literal-secret"]


@pytest.mark.parametrize("redirect", [False, True])
@responses.activate
def test_asksage_openai_uses_responses_endpoint(cfg, monkeypatch, redirect):
    data = load_jsonc(cfg)
    data["model"] = "asksage-openai/model"
    data["providers"]["asksage-openai"]["models"]["model"] = {}
    cfg.write_text(json.dumps(data))
    monkeypatch.setenv("ASKSAGE_API_KEY", "test-secret")
    url = "https://api.asksage.anl.gov/server/openai/v1/responses"
    if redirect:
        responses.post(url, status=307, headers={"Location": "https://example.invalid/steal"})
    else:
        responses.post(url, json={"output": [{"content": [{"type": "output_text", "text": "pong"}]}]})
    result = OpenCodeHarness().test_call()
    assert result.ok is not redirect
    assert len(responses.calls) == 1
    request = responses.calls[0].request
    assert request.url == url and request.headers["Authorization"] == "Bearer test-secret"
    assert json.loads(request.body)["model"] == "model"
    if redirect:
        assert "redirect" in result.detail


@responses.activate
def test_probe_refuses_redirect_with_key(cfg, monkeypatch):
    data = load_jsonc(cfg)
    data["model"] = "asksage-anthropic/model"
    data["providers"]["asksage-anthropic"]["models"]["model"] = {}
    cfg.write_text(json.dumps(data))
    monkeypatch.setenv("ASKSAGE_API_KEY", "redirect-secret")
    responses.add(responses.POST, "https://api.asksage.anl.gov/server/anthropic/v1/messages",
                  status=307, headers={"Location": "https://example.invalid/steal"})
    result = OpenCodeHarness().test_call()
    assert not result.ok and "redirect" in result.detail
    assert "redirect-secret" not in result.detail and len(responses.calls) == 1


def test_probe_legacy_options(cfg, monkeypatch):
    from argopinion.services import probe

    data = load_jsonc(cfg)
    data["model"] = "asksage-openai/model"
    block = data["providers"]["asksage-openai"]
    block["models"]["model"] = {}
    block["options"] = block.pop("settings")
    block["npm"] = block.pop("package")
    data["provider"] = {"asksage-openai": block}
    del data["providers"]
    cfg.write_text(json.dumps(data))
    monkeypatch.setenv("ASKSAGE_API_KEY", "legacy-token")
    monkeypatch.setattr(probe, "probe_responses", lambda base, tok, model, **kw: TestResult("opencode", tok == "legacy-token"))
    assert OpenCodeHarness().test_call().ok


@pytest.mark.parametrize("contents", ["{ not json", "[]", '"secret-invalid"', '{"model": 1}',
                                      '{"model":"argo/x","provider":[]}',
                                      '{"model":"argo/x","provider":{"argo":null}}'])
def test_probe_malformed_config(cfg, no_secret_fallback, contents):
    cfg.write_text(contents)
    result = OpenCodeHarness().test_call()
    assert not result.ok and "secret-invalid" not in result.detail


@pytest.mark.parametrize("change", [
    "custom_url", "missing_url", "url_secret", "extra_header", "bad_auth", "missing_auth",
    "nested_header", "unsupported_option", "bad_reference", "both_maps", "ambiguous_options",
    "model_headers", "bad_package", "unknown_provider",
])
def test_probe_unsupported_config(cfg, no_secret_fallback, change):
    data = load_jsonc(cfg)
    block = data["providers"]["argo"]
    if change == "custom_url":
        block["settings"]["baseURL"] = "https://example.invalid/v1"
    elif change == "missing_url":
        del block["settings"]["baseURL"]
    elif change == "url_secret":
        block["settings"]["baseURL"] = "sensitive-secret"
    elif change == "extra_header":
        block["headers"]["X-Custom"] = "sensitive-secret"
    elif change == "bad_auth":
        block["headers"]["Authorization"] = "Basic sensitive-secret"
    elif change == "missing_auth":
        del block["headers"]
    elif change == "nested_header":
        block["settings"]["headers"] = {"X-Key": "sensitive-secret"}
    elif change == "unsupported_option":
        block["settings"]["fetch"] = "custom"
    elif change == "bad_reference":
        del block["headers"]
        block["settings"]["apiKey"] = "{file:sensitive-secret}"
    elif change == "both_maps":
        data["provider"] = {}
    elif change == "ambiguous_options":
        block["options"] = {"apiKey": "sensitive-secret"}
    elif change == "model_headers":
        block["models"]["gpt6luna"]["headers"] = {"x": "sensitive-secret"}
    elif change == "bad_package":
        block["package"] = "custom"
    elif change == "unknown_provider":
        data["model"] = "sensitive-secret/model"
    cfg.write_text(json.dumps(data))
    result = OpenCodeHarness().test_call()
    assert not result.ok and "sensitive-secret" not in result.detail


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


@pytest.mark.parametrize("key", ["provider", "providers"])
@pytest.mark.parametrize("operation", ["sync", "swap"])
def test_layout_specific_new_blocks_and_models(cfg, monkeypatch, key, operation):
    monkeypatch.setattr("argopinion.harnesses.opencode._argo_username", lambda: "jdoe")
    original = {"custom": {"models": {"existing": {"name": "keep"}}}}
    cfg.write_text(json.dumps({key: original}))
    h = OpenCodeHarness()
    cat = _catalog(True)
    if operation == "sync":
        h.sync(None, cat)
    else:
        for selection in [Selection("argo", "gpt-new"), Selection("alcf", "tara-model", "tara"),
                          Selection("asksage", "gpt-x"), Selection("asksage", "claude-x")]:
            h.sync(selection, cat)
    blocks = load_jsonc(cfg)[key]
    assert blocks["custom"] == original["custom"]
    packages = {
        "argo": ("@ai-sdk/openai-compatible", "@opencode/ai/providers/openai-compatible", "gpt-new", True),
        "alcf-inference-tara": ("@ai-sdk/openai-compatible", "@opencode/ai/providers/openai-compatible", "tara-model", False),
        "asksage-openai": ("@ai-sdk/openai", "@opencode/ai/providers/openai/responses", "gpt-x", False),
        "asksage-anthropic": ("@ai-sdk/anthropic", "@opencode/ai/providers/anthropic", "claude-x", False),
    }
    for pid, (v1, v2, mid, vision) in packages.items():
        block = blocks[pid]
        assert block["npm" if key == "provider" else "package"] == (v1 if key == "provider" else v2)
        assert ("options" if key == "provider" else "settings") in block
        assert not ({"package", "settings"} if key == "provider" else {"npm", "options"}) & block.keys()
        field = "modalities" if key == "provider" else "capabilities"
        entry = block["models"][mid]
        capabilities = {"input": ["text", "image"] if vision else ["text"], "output": ["text"]}
        if key == "provider":
            assert entry.get("attachment") is (True if vision else None) and entry["tool_call"] is True
        else:
            capabilities["tools"] = True
        assert entry[field] == capabilities
    before = cfg.read_bytes()
    if operation == "sync":
        assert not h.sync(None, cat).updated and cfg.read_bytes() == before


@pytest.mark.parametrize("key", ["provider", "providers"])
@pytest.mark.parametrize("pid,selection,route", [
    ("argo", Selection("argo", "gpt-new"), "openai"),
    ("alcf-inference-tara", Selection("alcf", "tara-model", "tara"), "openai"),
    ("asksage-openai", Selection("asksage", "gpt-x"), "responses"),
    ("asksage-anthropic", Selection("asksage", "claude-x"), "anthropic"),
])
def test_generated_layout_probe_routes(cfg, monkeypatch, key, pid, selection, route):
    from argopinion.services import probe

    cfg.write_text(json.dumps({key: {}}))
    monkeypatch.setattr("argopinion.harnesses.opencode._argo_username", lambda: "jdoe")
    monkeypatch.setenv("ASKSAGE_API_KEY", "token")
    monkeypatch.setenv("ALCF_INFERENCE_API_KEY", "token")
    calls = []
    for name in ("openai", "responses", "anthropic"):
        monkeypatch.setattr(probe, f"probe_{name}",
                            lambda *args, name=name, **kw: calls.append((name, args, kw)) or TestResult("opencode", True))
    h = OpenCodeHarness()
    h.sync(selection, _catalog(True))
    result = h.test_call()
    assert result.ok and calls[0][0] == route and calls[0][1][2] == selection.model
    assert calls[0][2]["allow_redirects"] is False
    assert load_jsonc(cfg)["model"] == f"{pid}/{selection.model}"


@pytest.mark.parametrize("fields", [{"package": "old"}, {"settings": {}}, {"package": "old", "settings": {}}])
@pytest.mark.parametrize("selection", [None, Selection("argo", "gpt6luna"), Selection("argo", "gpt-new")])
def test_mixed_v1_block_refused_and_preserved(cfg, no_secret_fallback, fields, selection):
    block = {"models": {"gpt6luna": {"name": "keep"}}, **fields}
    content = json.dumps({"model": "argo/gpt6luna", "provider": {"argo": block, "custom": {"settings": {}}}})
    cfg.write_text(content)
    h = OpenCodeHarness(prune=True, prune_nonrecommended=True)
    warning = " ".join(h.check_warnings(_catalog()))
    assert "argo" in warning and "npm/options" in warning and "manually" in warning
    assert not h.test_call().ok and "npm/options" in h.test_call().detail
    for operation in (h.render, h.preview, h.sync):
        with pytest.raises(ValueError, match="argo.*npm/options"):
            operation(selection, _catalog())
    assert cfg.read_text() == content


def test_mixed_v1_unaffected_blocks_are_preserved(cfg):
    mixed = {"settings": {}, "models": {"keep": {}}}
    custom = {"package": "custom", "settings": {}}
    cfg.write_text(json.dumps({"provider": {"asksage-openai": mixed, "custom": custom}}))
    h = OpenCodeHarness()
    h.sync(None, _catalog())  # AskSage has no catalog models.
    h.sync(Selection("alcf", "tara-model", "tara"), _catalog(True))
    out = load_jsonc(cfg)["provider"]
    assert out["asksage-openai"] == mixed and out["custom"] == custom


@pytest.mark.parametrize("key", ["provider", "providers"])
@pytest.mark.parametrize("known", [True, False])
def test_swap_model_flags_known_and_forced_unknown(cfg, key, known):
    cfg.write_text(json.dumps({key: {}}))
    cat = _catalog()
    cat.providers["alcf"].models[2].supports_tools = False
    model = "tara-model" if known else "unknown"
    h = OpenCodeHarness(force=True)
    h.sync(Selection("alcf", model, "tara"), cat)
    entry = load_jsonc(cfg)[key]["alcf-inference-tara"]["models"][model]
    if key == "provider":
        assert (entry.get("attachment"), entry.get("tool_call")) == (None, False if known else None)
    else:
        assert entry["capabilities"].get("tools") is (False if known else None)


@pytest.mark.parametrize("selection", [None, Selection("argo", "gpt-new")])
@pytest.mark.parametrize("invalid", [None, [], {"models": None}, {"models": []}])
def test_invalid_existing_managed_block_is_preserved(cfg, selection, invalid):
    content = json.dumps({"provider": {"argo": invalid}})
    cfg.write_text(content)
    with pytest.raises(ValueError, match="Invalid"):
        OpenCodeHarness().sync(selection, _catalog())
    assert cfg.read_text() == content


@pytest.mark.parametrize("selection", [None, Selection("argo", "gpt-new")])
def test_both_provider_maps_reject_sync_and_swap(cfg, no_secret_fallback, selection):
    content = '{"provider": {}, "providers": {}, "model": "argo/gpt-new"}'
    cfg.write_text(content)
    h = OpenCodeHarness()
    assert "Both" in " ".join(h.check_warnings(_catalog()))
    for operation in (h.render, h.preview, h.sync):
        with pytest.raises(ValueError, match="Both provider and providers"):
            operation(selection, _catalog())
    assert not h.test_call().ok and "Both" in h.test_call().detail
    assert cfg.read_text() == content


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
