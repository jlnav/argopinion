import json
import re
import sys
from pathlib import Path

import pytest

from argopinion.data.catalog import Catalog, ProviderCatalog
from argopinion.harnesses.base import IncompatibleSelection, Selection, TestResult
from argopinion.harnesses.claude_code import ClaudeCodeHarness
from argopinion.providers.base import ModelInfo
from argopinion.providers.endpoints import ARGO_API_ROOT, endpoint_for

USER_SETTINGS = {
    "apiKeyHelper": "echo jdoe",
    "env": {"ANTHROPIC_BASE_URL": "https://apps.inside.anl.gov/argoapi", "CLAUDE_CODE_SKIP_ANTHROPIC_AUTH": "1"},
    "model": "sonnet[1m]",
    "skipDangerousModePermissionPrompt": True,
    "permissions": {"allow": ["Bash"]},
}
SOPHIA_BASE = endpoint_for("alcf", "sophia", protocol="anthropic").anthropic_base


def _m(id_, provider, cluster=None, ok=True):
    return ModelInfo(id=id_, display_name=id_, provider=provider, cluster=cluster, metadata={"anthropic_ok": ok})


@pytest.fixture
def catalog():
    return Catalog(providers={
        "alcf": ProviderCatalog(models=[
            _m("gpt-oss-120b", "alcf", "sophia", ok=True),
            _m("llama-8b", "alcf", "sophia", ok=False),
            _m("metis-model", "alcf", "metis", ok=True),
        ]),
        "argo": ProviderCatalog(models=[_m("claudesonnet4", "argo")]),
    })


@pytest.fixture
def settings_file():
    path = Path.home() / ".claude" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(USER_SETTINGS, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def fake_which(monkeypatch):
    monkeypatch.setattr("argopinion.harnesses.claude_code.shutil.which", lambda name: f"/opt/bin/{name}")


SOPHIA = Selection(backend="alcf", model="gpt-oss-120b", cluster="sophia")


def test_config_path_under_tmp_home():
    h = ClaudeCodeHarness()
    assert h.config_path == Path.home() / ".claude" / "settings.json"
    assert h.config_paths == [h.config_path]


def test_golden_swap_to_alcf_sophia(settings_file, catalog):
    h = ClaudeCodeHarness()
    res = h.sync(SOPHIA, catalog)
    assert res.updated and res.backup_path and res.backup_path.exists()
    assert json.loads(res.backup_path.read_text()) == USER_SETTINGS
    assert json.loads(settings_file.read_text()) == {
        "apiKeyHelper": "/opt/bin/argopinion secret get alcf",
        "env": {
            "ANTHROPIC_BASE_URL": SOPHIA_BASE,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "gpt-oss-120b",
            "ANTHROPIC_DEFAULT_SONNET_MODEL": "gpt-oss-120b",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": "gpt-oss-120b",
        },
        "model": "gpt-oss-120b",
        "skipDangerousModePermissionPrompt": True,
        "permissions": {"allow": ["Bash"]},
    }
    assert h.current() == SOPHIA


def test_inline_secrets_removed_and_argo_skip_set(settings_file, catalog):
    data = dict(USER_SETTINGS, env={"ANTHROPIC_AUTH_TOKEN": "s3cret", "ANTHROPIC_API_KEY": "k", "FOO": "bar"})
    settings_file.write_text(json.dumps(data))
    out = ClaudeCodeHarness().render(Selection("argo", "claudesonnet4"), catalog)
    assert out["env"] == {
        "FOO": "bar",
        "ANTHROPIC_BASE_URL": ARGO_API_ROOT,
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "claudesonnet4",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "claudesonnet4",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "claudesonnet4",
        "CLAUDE_CODE_SKIP_ANTHROPIC_AUTH": "1",
    }
    assert out["apiKeyHelper"] == "/opt/bin/argopinion secret get argo"


def test_incompatible_model_blocked(settings_file, catalog):
    h = ClaudeCodeHarness()
    with pytest.raises(IncompatibleSelection, match="gpt-oss-120b"):
        h.render(Selection("alcf", "llama-8b", "sophia"), catalog)
    with pytest.raises(IncompatibleSelection, match="not found"):
        h.render(Selection("alcf", "nope", "sophia"), catalog)
    with pytest.raises(IncompatibleSelection):
        h.sync(Selection("alcf", "metis-model", "sophia"), catalog)  # wrong cluster
    assert json.loads(settings_file.read_text()) == USER_SETTINGS


def test_force_bypasses(settings_file, catalog):
    out = ClaudeCodeHarness(force=True).render(Selection("alcf", "llama-8b", "sophia"), catalog)
    assert out["model"] == "llama-8b"
    out = ClaudeCodeHarness(force=True).render(Selection("alcf", "unknown", "sophia"), catalog)
    assert out["model"] == "unknown"


def test_preview_equals_written_diff(settings_file, catalog):
    h = ClaudeCodeHarness()
    preview = h.preview(SOPHIA, catalog)
    assert preview
    res = h.sync(SOPHIA, catalog)
    assert res.diff == preview


def test_preview_redacts_existing_authorization(settings_file, catalog):
    data = dict(USER_SETTINGS, headers={"Authorization": "Bearer claude-private"})
    settings_file.write_text(json.dumps(data))
    h = ClaudeCodeHarness()
    preview = h.preview(SOPHIA, catalog)
    dry_run = h.sync(SOPHIA, catalog, dry_run=True)
    result = h.sync(SOPHIA, catalog)
    for diff in (preview, dry_run.diff, result.diff):
        assert diff == preview and "gpt-oss-120b" in diff
        assert "claude-private" not in diff
    assert json.loads(settings_file.read_text())["headers"] == data["headers"]


def test_current_parses_argo(settings_file):
    assert ClaudeCodeHarness().current() == Selection(backend="argo", model="sonnet[1m]", cluster=None)


def test_current_none_without_config():
    assert ClaudeCodeHarness().current() is None


def test_render_none_is_noop(settings_file, catalog):
    before = settings_file.read_bytes()
    h = ClaudeCodeHarness()
    assert h.render(None, catalog) == USER_SETTINGS
    res = h.sync(None, catalog)
    assert res.updated is False
    assert settings_file.read_bytes() == before
    assert h.preview(None, catalog) == ""
    assert not list(settings_file.parent.glob("settings.json.bak*"))


def test_check_warnings(settings_file, catalog):
    h = ClaudeCodeHarness()
    warns = h.check_warnings(catalog)
    assert len(warns) == 1 and "sonnet[1m]" in warns[0]
    h.sync(SOPHIA, catalog)
    assert h.check_warnings(catalog) == []


def test_test_call(settings_file, catalog, monkeypatch):
    ClaudeCodeHarness().sync(SOPHIA, catalog)
    calls = {}

    def fake_probe(base, token, model, **kw):
        calls.update(base=base, token=token, model=model, **kw)
        return TestResult(kw["harness"], ok=True, detail="hi", backend=kw["backend"], model=model)

    monkeypatch.setattr("argopinion.services.probe.probe_anthropic", fake_probe)
    monkeypatch.setattr("argopinion.utils.secrets.resolve_token", lambda backend: f"tok-{backend}")
    res = ClaudeCodeHarness().test_call()
    assert res.ok
    assert calls == {
        "base": SOPHIA_BASE, "token": "tok-alcf", "model": "gpt-oss-120b",
        "auth_style": "bearer", "harness": "claude-code", "backend": "alcf",
    }


def test_test_call_unconfigured():
    res = ClaudeCodeHarness().test_call()
    assert not res.ok and res.detail == "not configured by a known backend"


def test_top_level_array_raises_value_error(settings_file, catalog):
    settings_file.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="expected a JSON object at top level"):
        ClaudeCodeHarness().render(SOPHIA, catalog)


def test_empty_config_treated_as_empty(settings_file, catalog):
    settings_file.write_text("   \n", encoding="utf-8")
    out = ClaudeCodeHarness().render(SOPHIA, catalog)
    assert out["model"] == "gpt-oss-120b"
    assert out["env"]["ANTHROPIC_BASE_URL"] == SOPHIA_BASE


def test_invalid_json_names_path(settings_file, catalog):
    settings_file.write_text("{ not json", encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(str(settings_file))):
        ClaudeCodeHarness().render(SOPHIA, catalog)


def test_metadata_none_does_not_crash_validation(settings_file):
    m_none = _m("meta-none", "alcf", "sophia")
    m_none.metadata = None
    cat = Catalog(providers={"alcf": ProviderCatalog(models=[
        _m("gpt-oss-120b", "alcf", "sophia", ok=True), m_none,
    ])})
    out = ClaudeCodeHarness().render(SOPHIA, cat)
    assert out["model"] == "gpt-oss-120b"
    with pytest.raises(IncompatibleSelection):
        ClaudeCodeHarness().render(Selection("alcf", "meta-none", "sophia"), cat)


def test_incompatible_message_mentions_anthropic_ok(settings_file, catalog):
    with pytest.raises(IncompatibleSelection, match="anthropic_ok"):
        ClaudeCodeHarness().render(Selection("alcf", "llama-8b", "sophia"), catalog)


def test_apikeyhelper_falls_back_to_argv0(settings_file, catalog, monkeypatch):
    monkeypatch.setattr("argopinion.harnesses.claude_code.shutil.which", lambda name: None)
    monkeypatch.setattr(sys, "argv", ["bin/argopinion", "sync"])
    out = ClaudeCodeHarness().render(SOPHIA, catalog)
    assert out["apiKeyHelper"] == f"{Path('bin/argopinion').resolve()} secret get alcf"


def test_matches_backend_alcf_cluster_semantics():
    from argopinion.harnesses.claude_code import _matches_backend

    sophia = _m("a", "alcf", "sophia")
    clusterless = _m("b", "alcf", None)
    sophia_prov = _m("c", "alcf-sophia", None)
    assert _matches_backend(sophia, "alcf", "sophia")
    assert not _matches_backend(clusterless, "alcf", "sophia")
    assert _matches_backend(clusterless, "alcf", None)
    assert not _matches_backend(sophia, "alcf", None)
    assert _matches_backend(sophia_prov, "alcf", "sophia")
