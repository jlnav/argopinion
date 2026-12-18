import shutil
import tomllib

import pytest
import tomli_w

from argopinion.data.catalog import Catalog, ProviderCatalog
from argopinion.harnesses.base import IncompatibleSelection, Selection
from argopinion.harnesses.maki import MakiHarness
from argopinion.providers.base import ModelInfo
from argopinion.providers.endpoints import ENDPOINTS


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


def _unmanaged_block() -> dict:
    return {
        "display_name": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
        "default_model": "foo/bar",
        "models": [{"id": "foo/bar", "tier": "high"}],
    }


def _argo_block() -> dict:
    return {
        "display_name": "Argo Gateway API",
        "protocol": "openai",
        "base_url": "https://apps.inside.anl.gov/argoapi/v1",
        "api_key": "jdoe",
        "models": [{"id": "gpt-old", "tier": "medium"}],
    }


def _write_toml(path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tomli_w.dumps(data), encoding="utf-8")


def _read_toml(path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


@pytest.fixture
def cfg(isolated_home):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, {"openrouter": _unmanaged_block(), "argo": _argo_block()})
    return path


# --- detect / paths -------------------------------------------------------

def test_config_path_under_tmp_home(isolated_home):
    assert MakiHarness().config_path == isolated_home / ".config" / "maki" / "providers.toml"


def test_detect_not_installed(isolated_home, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    st = MakiHarness().detect()
    assert st.installed is False
    assert st.config_exists is False
    assert st.error is None
    assert st.config_paths == [isolated_home / ".config" / "maki" / "providers.toml"]


def test_detect_installed_via_binary(isolated_home, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/local/bin/maki")
    st = MakiHarness().detect()
    assert st.installed is True
    assert st.config_exists is False


def test_detect_installed_via_dir_and_parse_error(isolated_home, tmp_path):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    path.parent.mkdir(parents=True)
    path.write_text("not = [valid\n", encoding="utf-8")
    st = MakiHarness().detect()
    assert st.installed is True  # config dir exists
    assert st.config_exists is True
    assert st.error and "parse error" in st.error


# --- current() ------------------------------------------------------------

def test_current_empty_file(isolated_home):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    assert MakiHarness().current() is None


def test_current_missing_file(isolated_home):
    assert MakiHarness().current() is None


def test_current_malformed_toml(isolated_home):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    path.parent.mkdir(parents=True)
    path.write_text("not = [valid\n", encoding="utf-8")
    assert MakiHarness().current() is None


def test_current_multiple_defaults_first_in_endpoint_order_wins(isolated_home):
    data = {
        "alcf-inference-sophia": {
            "display_name": "ALCF Inference Sophia",
            "protocol": "openai",
            "base_url": "https://inference-api.alcf.anl.gov/resource_server/sophia/vllm/v1",
            "default_model": "Qwen/Qwen3-32B",
            "models": [{"id": "Qwen/Qwen3-32B", "tier": "medium"}],
        },
        "argo": {
            "display_name": "Argo Gateway API",
            "protocol": "openai",
            "base_url": "https://apps.inside.anl.gov/argoapi/v1",
            "default_model": "gpt6luna",
            "models": [{"id": "gpt6luna", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    # ENDPOINTS order: argo first — must win over the alcf block even though the
    # file lists alcf first.
    assert MakiHarness().current() == Selection("argo", "gpt6luna")


# --- sync / render(None): add missing catalog models ----------------------

def test_sync_adds_missing_keeps_existing_and_unmanaged(cfg):
    h = MakiHarness()
    res = h.sync(None, _catalog())
    assert res.updated and res.backup_path and res.backup_path.exists()
    out = _read_toml(cfg)
    argo = out["argo"]
    ids = [m["id"] for m in argo["models"]]
    assert "gpt-old" in ids  # reported, not deleted
    assert "gpt6luna" in ids and "gpt-new" in ids
    entry = next(m for m in argo["models"] if m["id"] == "gpt6luna")
    assert entry["supports_vision"] is True
    assert entry["tier"] == "medium"
    # sync creates missing managed blocks for backends that have syncable models
    assert "alcf-inference-sophia" in out
    assert "default_model" not in out["alcf-inference-sophia"]
    # unmanaged slug untouched, including its default_model
    assert out["openrouter"] == _unmanaged_block()
    assert h.last_removed == ["argo/gpt-old"]
    # second run is a no-op
    assert MakiHarness().sync(None, _catalog()).updated is False


def test_sync_keeps_existing_managed_entries_untouched(cfg):
    data = _read_toml(cfg)
    data["argo"]["models"].append({"id": "gpt6luna", "tier": "high", "context_window": 123})
    _write_toml(cfg, data)
    MakiHarness().sync(None, _catalog())
    out = _read_toml(cfg)
    entry = next(m for m in out["argo"]["models"] if m["id"] == "gpt6luna")
    assert entry == {"id": "gpt6luna", "tier": "high", "context_window": 123}


def test_sync_prune_removes_only_missing_managed(cfg):
    h = MakiHarness(prune=True)
    h.sync(None, _catalog())
    out = _read_toml(cfg)
    assert "gpt-old" not in {m["id"] for m in out["argo"]["models"]}
    assert set(out["argo"]["models"][0]) >= {"id", "tier"}
    assert out["openrouter"] == _unmanaged_block()  # unmanaged never pruned
    assert "argo/gpt-old" in h.last_removed


def test_removed_models_reported_without_prune(cfg):
    assert MakiHarness().removed_models(_catalog()) == ["argo/gpt-old"]


def test_empty_providers_toml_treated_as_empty(isolated_home):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    h = MakiHarness()
    rendered = h.render(None, _catalog())
    assert "alcf-inference-sophia" in rendered
    assert all("default_model" not in b for b in rendered.values())
    assert h.sync(None, _catalog()).updated is True
    assert h.current() is None
    assert MakiHarness().sync(None, _catalog()).updated is False


def test_unmanaged_block_byte_equal_after_sync(cfg):
    before = cfg.read_text(encoding="utf-8")
    MakiHarness().sync(None, _catalog())
    after = cfg.read_text(encoding="utf-8")

    def section(text: str, start: str) -> str:
        i = text.index(start)
        j = text.find("\n[", i + 1)
        return text[i:] if j == -1 else text[i:j]

    assert section(before, "[openrouter]") == section(after, "[openrouter]")
    assert _read_toml(cfg)["openrouter"] == _unmanaged_block()


# --- swap -----------------------------------------------------------------

def test_swap_argo_then_alcf_clears_other_default(isolated_home, monkeypatch):
    monkeypatch.setenv("ANLAI_ARGO_USER", "jdoe")
    h = MakiHarness()
    h.sync(Selection("argo", "gpt-new"), _catalog())
    assert h.current() == Selection("argo", "gpt-new")
    h.sync(Selection("alcf", "tara-model", "tara"), _catalog())
    assert h.current() == Selection("alcf", "tara-model", "tara")
    out = _read_toml(h.config_path)
    assert "default_model" not in out["argo"]
    assert out["alcf-inference-tara"]["default_model"] == "tara-model"
    # swap back
    h.sync(Selection("argo", "gpt-new"), _catalog())
    assert h.current() == Selection("argo", "gpt-new")
    out = _read_toml(h.config_path)
    assert out["argo"]["default_model"] == "gpt-new"
    assert "default_model" not in out["alcf-inference-tara"]


def test_swap_clears_default_model_in_all_other_managed_blocks(isolated_home, monkeypatch):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    block = {"display_name": "x", "protocol": "openai", "base_url": "https://x", "default_model": "m", "models": []}
    _write_toml(path, {pid: dict(block) for pid in
                       ("argo", "asksage-anthropic", "alcf-inference-sophia", "alcf-inference-tara")})
    monkeypatch.setenv("ANLAI_ARGO_USER", "jdoe")
    h = MakiHarness()
    h.sync(Selection("argo", "gpt-new"), _catalog())
    out = _read_toml(path)
    assert out["argo"]["default_model"] == "gpt-new"
    for pid in ("asksage-anthropic", "alcf-inference-sophia", "alcf-inference-tara"):
        assert "default_model" not in out[pid]


def test_swap_unmanaged_default_model_untouched(cfg, monkeypatch):
    monkeypatch.setenv("ANLAI_ARGO_USER", "jdoe")
    MakiHarness().sync(Selection("argo", "gpt-new"), _catalog())
    out = _read_toml(cfg)
    assert out["openrouter"]["default_model"] == "foo/bar"


def test_swap_creates_block_without_argo_username_raises(isolated_home):
    h = MakiHarness()
    with pytest.raises(IncompatibleSelection, match="connect argo"):
        h.render(Selection("argo", "gpt-new"), _catalog())


def test_swap_creates_block_with_argo_username(isolated_home, monkeypatch):
    monkeypatch.setenv("ANLAI_ARGO_USER", "jdoe")
    h = MakiHarness()
    res = h.sync(Selection("argo", "gpt-new"), _catalog())
    assert res.updated and res.backup_path is None  # new file: nothing to back up
    out = _read_toml(h.config_path)
    block = out["argo"]
    assert block["api_key"] == "jdoe"
    assert block["base_url"] == "https://apps.inside.anl.gov/argoapi/v1"
    assert block["protocol"] == "openai"
    assert block["default_model"] == "gpt-new"
    assert any(m["id"] == "gpt-new" for m in block["models"])
    assert h.current() == Selection("argo", "gpt-new")


def test_swap_creates_alcf_block_with_env_ref(isolated_home):
    h = MakiHarness()
    h.sync(Selection("alcf", "tara-model", "tara"), _catalog())
    out = _read_toml(h.config_path)
    block = out["alcf-inference-tara"]
    assert block["api_key_env"] == "ALCF_INFERENCE_API_KEY"
    assert "api_key" not in block
    assert block["base_url"].endswith("/tara/api/v1")
    assert block["default_model"] == "tara-model"


def test_swap_asksage_picks_protocol(isolated_home):
    h = MakiHarness()
    out = h.render(Selection("asksage", "claude-x"), _catalog(asksage=True))
    assert out["asksage-anthropic"]["default_model"] == "claude-x"
    assert out["asksage-anthropic"]["protocol"] == "anthropic"
    assert "default_model" not in out.get("asksage-openai", {})
    out = h.render(Selection("asksage", "gpt-x"), _catalog(asksage=True))
    assert out["asksage-openai"]["default_model"] == "gpt-x"
    assert out["asksage-openai"]["protocol"] == "openai-responses"


def test_swap_unknown_model_blocked_unless_force(cfg):
    with pytest.raises(IncompatibleSelection):
        MakiHarness().render(Selection("argo", "nope"), _catalog())
    monkeypatched = MakiHarness(force=True).render(Selection("argo", "nope"), _catalog())
    assert monkeypatched["argo"]["default_model"] == "nope"


def test_swap_appends_model_to_existing_block(cfg):
    out = MakiHarness().render(Selection("argo", "gpt6luna"), _catalog())
    ids = [m["id"] for m in out["argo"]["models"]]
    assert ids.count("gpt6luna") == 1
    assert "gpt-old" in ids  # pre-existing entry kept
    assert out["argo"]["default_model"] == "gpt6luna"


# --- preview / sync / backup ----------------------------------------------

def test_sync_preview_matches_written_and_backup(cfg):
    before = cfg.read_bytes()
    h = MakiHarness()
    preview = h.preview(None, _catalog())
    res = h.sync(None, _catalog())
    assert res.diff == preview
    assert res.updated and res.written_path == cfg
    assert res.backup_path is not None and res.backup_path.exists()
    assert res.backup_path.read_bytes() == before
    assert cfg.read_bytes() != before


def test_maki_diff_redacts_inline_keys(cfg):
    data = _read_toml(cfg)
    data["openrouter"]["api_key"] = "private-key-123"
    data["argo"]["api_key"] = "private-argo-123"
    _write_toml(cfg, data)
    harness = MakiHarness()
    preview = harness.preview(None, _catalog())
    result = harness.sync(None, _catalog())
    for diff in (preview, result.diff):
        assert diff
        assert "private-key-123" not in diff
        assert "private-argo-123" not in diff
    assert _read_toml(cfg)["openrouter"]["api_key"] == "private-key-123"


@pytest.mark.parametrize(
    ("secret_assignment", "secrets"),
    [
        ("'api_key' = 'single-quoted-private'", ["single-quoted-private"]),
        (r'"api\u005fkey" = "escaped-key-private"', ["escaped-key-private"]),
        ('"api_key" = """first-private\nsecond-private\nthird-private"""',
         ["first-private", "second-private", "third-private"]),
        ("api_key = '''first-literal\nsecond-literal\nthird-literal'''",
         ["first-literal", "second-literal", "third-literal"]),
        (('auth_token = """start-private\nline-one-private\nline-two-private\nline-three-private\n'
          'line-four-private\nend-private"""'),
         ["start-private", "line-one-private", "line-two-private", "line-three-private", "line-four-private",
          "end-private"]),
        ('secret = ["array-private", "other-private"]', ["array-private", "other-private"]),
        ('headers = { Authorization = "Bearer maki-private" }', ["maki-private"]),
        ('credentials = { nested = { "api_key" = "inline-private" } }', ["inline-private"]),
        ('auth = { "api_key" = "nested-private", label = "visible-label" }', ["nested-private"]),
        ('"api_key".nested = "dotted-private"', ["dotted-private"]),
    ],
)
def test_maki_diff_redacts_toml_values_before_diff(cfg, secret_assignment, secrets):
    raw = (
        '[openrouter]\n'
        f'{secret_assignment}\n'
        '# comment-private\n'
        'display_name = "visible-provider"\n'
        '[argo]\n'
        'api_key = "managed-private"\n'
        'models = []\n'
    )
    cfg.write_text(raw, encoding="utf-8")
    original = _read_toml(cfg)
    harness = MakiHarness()
    preview = harness.preview(None, _catalog())
    dry_run = harness.sync(None, _catalog(), dry_run=True)
    assert cfg.read_text(encoding="utf-8") == raw
    result = harness.sync(None, _catalog())
    for diff in (preview, dry_run.diff, result.diff):
        assert diff == preview
        assert "gpt6luna" in diff
        for secret in [*secrets, "comment-private", "managed-private"]:
            assert secret not in diff
    written = _read_toml(cfg)
    assert written["openrouter"] == original["openrouter"]
    assert written["argo"]["api_key"] == original["argo"]["api_key"]


@pytest.mark.parametrize(
    ("url", "visible", "secrets"),
    [
        ("https://private-user:private-pass@example.test:8443/v1", "https://***@example.test:8443/v1",
         ["private-user", "private-pass"]),
        ("https://example.test/v1?key=query-private&mode=other-private", "https://example.test/v1?***",
         ["query-private", "other-private", "mode="]),
        ("https://example.test/v1#fragment-private", "https://example.test/v1#***", ["fragment-private"]),
        ("https://private-user:private-pass@example.test/v1?query-private#fragment-private",
         "https://***@example.test/v1?***#***",
         ["private-user", "private-pass", "query-private", "fragment-private"]),
        ("//private-user:private-pass@example.test/v1?query-private#fragment-private",
         "//***@example.test/v1?***#***",
         ["private-user", "private-pass", "query-private", "fragment-private"]),
        ("https://private-user:private-pass@[bad-host/v1?query-private#fragment-private", "***",
         ["private-user", "private-pass", "query-private", "fragment-private"]),
        ("example.test/v1?query-private#fragment-private", "***", ["query-private", "fragment-private"]),
        ("  https://private-user:private-pass@example.test/v1?query-private#fragment-private  ",
         "https://***@example.test/v1?***#***",
         ["private-user", "private-pass", "query-private", "fragment-private"]),
    ],
)
def test_maki_diff_redacts_url_components(cfg, url, visible, secrets):
    data = _read_toml(cfg)
    data["argo"].pop("base_url")
    data["argo"]["base_url"] = url
    data["argo"]["models"] = [{"id": "gpt-old", "base_url": url}]
    nested_key = "base_url" if url.startswith("example.test") else "endpoint"
    data["argo"]["nested"] = {nested_key: [url]}
    _write_toml(cfg, data)
    harness = MakiHarness()
    preview = harness.preview(None, _catalog())
    dry_run = harness.sync(None, _catalog(), dry_run=True)
    assert _read_toml(cfg) == data
    result = harness.sync(None, _catalog())
    for diff in (preview, dry_run.diff, result.diff):
        assert diff == preview
        assert visible in diff
        assert "gpt6luna" in diff
        for secret in secrets:
            assert secret not in diff
    written = _read_toml(cfg)
    assert written["argo"]["base_url"] == url
    assert written["argo"]["models"][0]["base_url"] == url
    assert written["argo"]["nested"] == data["argo"]["nested"]


def test_maki_safe_diff_reports_redacted_only_changes():
    from argopinion.harnesses.maki import _safe_diff

    old = "api_key = 'old-private'\n"
    new = 'api_key = "new-private"\n'
    diff = _safe_diff(old, new, MakiHarness().config_path)
    assert diff
    assert "old-private" not in diff and "new-private" not in diff
    assert not _safe_diff(old, old, MakiHarness().config_path)


def test_sync_new_file_has_no_backup(isolated_home, monkeypatch):
    monkeypatch.setenv("ANLAI_ARGO_USER", "jdoe")
    h = MakiHarness()
    res = h.sync(Selection("argo", "gpt-new"), _catalog())
    assert res.updated and res.backup_path is None


# --- check_warnings --------------------------------------------------------

def test_check_warnings_ok_and_stale(isolated_home):
    data = {
        "argo": {
            "display_name": "Argo Gateway API",
            "protocol": "openai",
            "base_url": "https://apps.inside.anl.gov/argoapi/v1",
            "default_model": "gpt-old",
            "models": [{"id": "gpt-old", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    warnings = MakiHarness().check_warnings(_catalog())  # catalog has gpt6luna, gpt-new
    assert len(warnings) == 1
    assert "gpt-old" in warnings[0] and "argo" in warnings[0]
    data["argo"]["default_model"] = "gpt-new"
    _write_toml(path, data)
    assert MakiHarness().check_warnings(_catalog()) == []


def test_check_warnings_malformed_toml_returns_empty(isolated_home):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    path.parent.mkdir(parents=True)
    path.write_text("not = [valid\n", encoding="utf-8")
    assert MakiHarness().check_warnings(_catalog()) == []


def test_check_warnings_default_not_recommended(isolated_home):
    data = {
        "alcf-inference-sophia": {
            "display_name": "ALCF Inference Sophia",
            "protocol": "openai",
            "base_url": "https://inference-api.alcf.anl.gov/resource_server/sophia/vllm/v1",
            "default_model": "meta-llama/Llama-3.3-70B-Instruct",
            "models": [{"id": "meta-llama/Llama-3.3-70B-Instruct", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    cat = _catalog()
    # make the sophia default present but no longer recommended/tool-capable
    for m in cat.providers["alcf"].models:
        if m.id == "meta-llama/Llama-3.3-70B-Instruct":
            m.recommended = False
    warnings = MakiHarness().check_warnings(cat)
    assert any("not recommended/tool-capable" in w for w in warnings)
    assert any("default model" in w for w in warnings)


def test_check_warnings_cluster_scoped(isolated_home):
    data = {
        "alcf-inference-tara": {
            "display_name": "ALCF Inference Tara",
            "protocol": "openai",
            "base_url": "https://inference-api.alcf.anl.gov/resource_server/tara/api/v1",
            "default_model": "meta-llama/Llama-3.3-70B-Instruct",  # sophia-only in catalog
            "models": [{"id": "meta-llama/Llama-3.3-70B-Instruct", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    warnings = MakiHarness().check_warnings(_catalog())
    assert len(warnings) == 1 and "alcf-inference-tara" in warnings[0]


# --- test_call (monkeypatched HTTP) ----------------------------------------

def _managed_config(isolated_home):
    data = {
        "argo": {
            "display_name": "Argo Gateway API",
            "protocol": "openai",
            "base_url": "https://apps.inside.anl.gov/argoapi/v1",
            "api_key": "jdoe",
            "default_model": "gpt6luna",
            "models": [{"id": "gpt6luna", "tier": "medium"}],
        },
        "asksage-openai": {
            "display_name": "AskSage OpenAI",
            "protocol": "openai-responses",
            "base_url": "https://api.asksage.anl.gov/openai/v1",
            "api_key_env": "ASKSAGE_API_KEY",
            "default_model": "gpt-x",
            "models": [{"id": "gpt-x", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    return path


def test_test_call_probes_completion_endpoint(isolated_home, monkeypatch):
    _managed_config(isolated_home)
    calls = []

    def fake_openai(base, token, model, **kwargs):
        calls.append(("openai", base, token, model, kwargs))
        from argopinion.harnesses.base import TestResult
        return TestResult(kwargs["harness"], True, latency_ms=2)

    def fake_responses(base, token, model, **kwargs):
        calls.append(("responses", base, token, model, kwargs))
        from argopinion.harnesses.base import TestResult
        return TestResult(kwargs["harness"], True, latency_ms=2)

    monkeypatch.setattr("argopinion.services.probe.probe_openai", fake_openai)
    monkeypatch.setattr("argopinion.services.probe.probe_responses", fake_responses)
    monkeypatch.setattr("argopinion.services.probe.probe_anthropic", fake_openai)
    monkeypatch.setenv("ASKSAGE_API_KEY", "env-asksage")
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token",
                        lambda backend: (_ for _ in ()).throw(AssertionError("keyring must not be consulted")))
    res = MakiHarness().test_call()
    assert res.ok
    assert res.latency_ms == 2
    assert [(call[0], call[1], call[2]) for call in calls] == [
        ("openai", "https://apps.inside.anl.gov/argoapi/v1", "jdoe"),
        ("responses", "https://api.asksage.anl.gov/openai/v1", "env-asksage"),
    ]
    assert res.detail == "ok: argo/gpt6luna, asksage-openai/gpt-x"


def test_test_call_failure_is_reported_not_raised(isolated_home, monkeypatch):
    _managed_config(isolated_home)

    def fake_probe(base, token, model, **kwargs):
        from argopinion.harnesses.base import TestResult
        return TestResult("maki", False, detail=f"HTTP 401 from {base}")

    monkeypatch.setattr("argopinion.services.probe.probe_openai", fake_probe)
    monkeypatch.setattr("argopinion.services.probe.probe_responses", fake_probe)
    monkeypatch.setattr("argopinion.services.probe.probe_anthropic", fake_probe)
    monkeypatch.setenv("ASKSAGE_API_KEY", "tok-env-asksage")
    res = MakiHarness().test_call()
    assert not res.ok
    assert "tok-env-asksage" not in res.detail  # token redacted (probes receive it, never echo it)
    assert "401" in res.detail


def test_test_call_no_managed_blocks(isolated_home):
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, {"openrouter": _unmanaged_block()})
    res = MakiHarness().test_call()
    assert not res.ok
    assert "no argopinion-managed model" in res.detail


def test_test_call_routes_anthropic_provider(isolated_home, monkeypatch):
    data = {
        "asksage-anthropic": {
            "display_name": "AskSage (Anthropic)",
            "protocol": "anthropic",
            "base_url": "https://api.asksage.anl.gov/anthropic/v1",
            "api_key_env": "ASKSAGE_API_KEY",
            "default_model": "claude-x",
            "models": [{"id": "claude-x", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    calls = []

    def fake_probe(base, token, model, **kwargs):
        calls.append((base, token, model, kwargs))
        from argopinion.harnesses.base import TestResult
        return TestResult(kwargs["harness"], True)

    monkeypatch.setattr("argopinion.services.probe.probe_anthropic", fake_probe)
    monkeypatch.setenv("ASKSAGE_API_KEY", "tok-asksage")
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token",
                        lambda backend: (_ for _ in ()).throw(AssertionError("keyring must not be consulted")))
    res = MakiHarness().test_call()
    assert res.ok
    assert calls == [(
        "https://api.asksage.anl.gov/anthropic",
        "tok-asksage",
        "claude-x",
        {"auth_style": "x-api-key", "harness": "maki", "backend": "asksage", "timeout": 10},
    )]


def test_test_call_falls_back_to_endpoint_base_when_block_lacks_base_url(isolated_home, monkeypatch):
    data = {
        "argo": {
            "display_name": "Argo Gateway API",
            "default_model": "gpt6luna",
            "models": [{"id": "gpt6luna", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    calls = []
    from argopinion.harnesses.base import TestResult
    monkeypatch.setattr("argopinion.services.probe.probe_openai",
                        lambda base, token, model, **kw: calls.append(base) or TestResult("maki", True))
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token", lambda backend: "tok")
    res = MakiHarness().test_call()
    assert res.ok
    assert calls == [ENDPOINTS["argo"].opencode_base]


def test_test_call_missing_env_credential_fails_without_probing(isolated_home, monkeypatch):
    data = {
        "asksage-openai": {
            "display_name": "AskSage OpenAI",
            "protocol": "openai-responses",
            "base_url": "https://api.asksage.anl.gov/openai/v1",
            "api_key_env": "ASKSAGE_API_KEY",
            "default_model": "gpt-x",
            "models": [{"id": "gpt-x", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    monkeypatch.delenv("ASKSAGE_API_KEY", raising=False)
    probed = []

    def fake_probe(*args, **kwargs):
        probed.append(True)
        from argopinion.harnesses.base import TestResult
        return TestResult("maki", True)

    monkeypatch.setattr("argopinion.services.probe.probe_responses", fake_probe)
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token",
                        lambda backend: (_ for _ in ()).throw(AssertionError("keyring must not be consulted")))
    res = MakiHarness().test_call()
    assert not res.ok
    assert not probed
    assert "ASKSAGE_API_KEY" in res.detail


def test_sync_adds_catalog_models_to_existing_alcf_block_only(isolated_home):
    data = {
        "alcf-inference-sophia": {
            "display_name": "ALCF Inference Sophia",
            "protocol": "openai",
            "base_url": "https://inference-api.alcf.anl.gov/resource_server/sophia/vllm/v1",
            "api_key_env": "ALCF_INFERENCE_API_KEY",
            "models": [{"id": "meta-llama/Llama-3.3-70B-Instruct", "tier": "medium"}],
        },
    }
    path = isolated_home / ".config" / "maki" / "providers.toml"
    _write_toml(path, data)
    MakiHarness().sync(None, _catalog())
    out = _read_toml(path)
    ids = {m["id"] for m in out["alcf-inference-sophia"]["models"]}
    assert ids == {"meta-llama/Llama-3.3-70B-Instruct", "Qwen/Qwen3-32B"}  # tara-model excluded


def test_swap_roundtrip_preserves_model_entries(cfg, monkeypatch):
    monkeypatch.setenv("ANLAI_ARGO_USER", "jdoe")
    MakiHarness().sync(Selection("argo", "gpt-new"), _catalog())
    out = _read_toml(cfg)
    assert [m["id"] for m in out["argo"]["models"]].count("gpt-old") == 1


def test_sync_adds_only_recommended_tool_models(cfg):
    cat = _catalog()
    cat.providers["argo"].models[0].recommended = False
    cat.providers["argo"].models[1].supports_tools = False
    MakiHarness().sync(None, cat)
    out = _read_toml(cfg)
    assert {m["id"] for m in out["argo"]["models"]} == {"gpt-old"}


def test_sync_nonrecommended_prune_opt_in(cfg):
    data = _read_toml(cfg)
    data["argo"]["models"].append({"id": "gpt6luna", "tier": "high"})
    _write_toml(cfg, data)
    cat = _catalog()
    cat.providers["argo"].models[0].recommended = False
    h = MakiHarness()
    h.sync(None, cat)
    assert {m["id"] for m in _read_toml(cfg)["argo"]["models"]} >= {"gpt-old", "gpt6luna"}
    assert "not recommended" in " ".join(h.check_warnings(cat))

    h = MakiHarness(prune_nonrecommended=True)
    h.sync(None, cat)
    ids = {m["id"] for m in _read_toml(cfg)["argo"]["models"]}
    assert "gpt6luna" not in ids
    assert "gpt-new" in ids

