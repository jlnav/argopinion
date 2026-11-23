import json
from datetime import datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from argopinion import cli as cli_mod
from argopinion.cli import cli
from argopinion.data.catalog import Catalog, ProviderCatalog
from argopinion.harnesses import load_registry
from argopinion.providers.asksage import AskSageProvider
from argopinion.providers.base import ModelInfo, ProviderStatus
from argopinion.utils import secrets

ORIGINAL = b'{\n  "model": "sonnet",\n  "env": {"FOO": "bar"}\n}\n'


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def catalog():
    models = [
        ModelInfo(id="gpt-4o", display_name="GPT-4o", provider="argo", context_length=128000,
                  supports_tools=True, price_input_per_mtok=2.5, price_output_per_mtok=10.0, aa_score=60,
                  created=datetime(2024, 5, 13)),
        ModelInfo(id="claudeopus4", display_name="Opus", provider="argo", supports_tools=True,
                  price_input_per_mtok=15.0, price_output_per_mtok=75.0, aa_score=70, metadata={"anthropic_ok": True}),
        ModelInfo(id="gpt-oss-120b", display_name="GPT OSS", provider="alcf", cluster="sophia",
                  supports_tools=True, context_length=131072, is_free=True, created=datetime(2025, 8, 5),
                  metadata={"anthropic_ok": True}),
        ModelInfo(id="llama-8b", display_name="Llama", provider="alcf", cluster="metis", is_free=True),
    ]
    return Catalog(providers={
        "argo": ProviderCatalog(models=models[:2]),
        "alcf": ProviderCatalog(models=models[2:]),
    })


@pytest.fixture
def cached(monkeypatch, catalog):
    monkeypatch.setattr(cli_mod.discovery, "get_cached_catalog", lambda: catalog)

    def no_refresh(**kw):
        raise AssertionError("network refresh not expected")

    monkeypatch.setattr(cli_mod.discovery, "refresh_all", no_refresh)
    return catalog


def _model_order(output: str) -> list[str]:
    lines = output.strip().splitlines()[2:]
    return [ln.split()[0] for ln in lines]


def test_status_formatting(runner, monkeypatch):
    monkeypatch.setattr(cli_mod.discovery, "status_all", lambda: [
        ProviderStatus("argo", True, True, models_count=12),
        ProviderStatus("asksage", True, False, error="HTTP 401 from https://x"),
        ProviderStatus("alcf-sophia", False, False, error="connection refused"),
    ])
    res = runner.invoke(cli, ["status"])
    assert res.exit_code == 0, res.output
    lines = res.output.strip().splitlines()
    assert lines[0].startswith("● ok") and "argo" in lines[0] and "12 models" in lines[0]
    assert lines[1].startswith("◐ auth") and "HTTP 401" in lines[1]
    assert lines[2].startswith("○ down") and "alcf-sophia" in lines[2] and "connection refused" in lines[2]


def test_models_list_sorts(runner, cached):
    res = runner.invoke(cli, ["models", "list", "--sort", "strongest"])
    assert res.exit_code == 0, res.output
    assert _model_order(res.output)[:2] == ["claudeopus4", "gpt-4o"]
    assert "Anth" in res.output and "alcf/sophia" in res.output and "128k" in res.output

    res = runner.invoke(cli, ["models", "list", "--sort", "newest"])
    assert _model_order(res.output)[:2] == ["gpt-oss-120b", "gpt-4o"]

    res = runner.invoke(cli, ["models", "list", "--sort", "cheapest", "--all"])
    order = _model_order(res.output)
    assert order.index("gpt-4o") > order.index("llama-8b")
    assert order[-1] == "claudeopus4"

    res = runner.invoke(cli, ["models", "list", "--sort", "most-expensive"])
    assert _model_order(res.output)[0] == "claudeopus4"


def test_models_list_free_only_and_backend(runner, cached):
    res = runner.invoke(cli, ["models", "list", "--free-only", "--all"])
    assert sorted(_model_order(res.output)) == ["gpt-oss-120b", "llama-8b"]
    assert "free" in res.output
    res = runner.invoke(cli, ["models", "list", "--backend", "argo"])
    assert sorted(_model_order(res.output)) == ["claudeopus4", "gpt-4o"]


def test_models_list_hides_non_tool_models_by_default(runner, cached):
    res = runner.invoke(cli, ["models", "list"])
    assert "llama-8b" not in res.output
    assert "gpt-4o" in res.output
    res = runner.invoke(cli, ["models", "list", "--all"])
    assert "llama-8b" in res.output


def test_models_compare(runner, cached):
    res = runner.invoke(cli, ["models", "compare", "gpt-4o", "gpt-oss-120b", "missing"])
    assert res.exit_code == 0
    assert "gpt-4o" in res.output and "gpt-oss-120b" in res.output
    assert "missing" in res.output  # warning (stderr is mixed in by CliRunner)


def test_secret_get(runner):
    res = runner.invoke(cli, ["secret", "get", "asksage"])
    assert res.exit_code == 1
    assert res.stdout == ""
    secrets.set_key("asksage", "sk-123")
    res = runner.invoke(cli, ["secret", "get", "asksage"])
    assert res.exit_code == 0
    assert res.stdout == "sk-123\n"


def test_connect_asksage_valid(runner, monkeypatch):
    monkeypatch.setattr(AskSageProvider, "validate_key", lambda self, key=None: True)
    res = runner.invoke(cli, ["connect", "asksage", "--key", "good"])
    assert res.exit_code == 0, res.output
    assert secrets.get_key("asksage") == "good"
    assert "good" not in res.output


def test_connect_asksage_invalid(runner, monkeypatch):
    monkeypatch.setattr(AskSageProvider, "validate_key", lambda self, key=None: False)
    res = runner.invoke(cli, ["connect", "asksage"], input="bad\n")
    assert res.exit_code == 1
    assert secrets.get_key("asksage") is None


def test_connect_alcf_without_token(runner, monkeypatch):
    monkeypatch.setattr(cli_mod.secrets, "resolve_token", lambda p: None)
    res = runner.invoke(cli, ["connect", "alcf"])
    assert res.exit_code == 1
    assert "alcf-tokens authenticate" in res.output


def test_swap_alcf_requires_cluster(runner):
    res = runner.invoke(cli, ["harnesses", "swap", "--harness", "claude-code", "--backend", "alcf",
                              "--model", "gpt-oss-120b"])
    assert res.exit_code == 2
    assert "--cluster" in res.output


def test_swap_and_undo_via_cli(runner, cached):
    path = Path.home() / ".claude" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(ORIGINAL)
    res = runner.invoke(cli, ["harnesses", "swap", "--harness", "claude-code", "--backend", "alcf",
                              "--cluster", "sophia", "--model", "gpt-oss-120b", "--yes"])
    assert res.exit_code == 0, res.output
    assert json.loads(path.read_text())["model"] == "gpt-oss-120b"
    assert "backup:" in res.output
    entry = load_registry()["harnesses"][0]
    assert entry["name"] == "claude-code" and entry["enabled"] is True

    res = runner.invoke(cli, ["harnesses", "undo", "--yes"])
    assert res.exit_code == 0, res.output
    assert path.read_bytes() == ORIGINAL
    res = runner.invoke(cli, ["harnesses", "undo", "--yes"])
    assert "Nothing to undo" in res.output


def test_swap_incompatible_exits_1(runner, cached):
    res = runner.invoke(cli, ["harnesses", "swap", "--harness", "claude-code", "--backend", "alcf",
                              "--cluster", "metis", "--model", "llama-8b", "--yes"])
    assert res.exit_code == 1
    assert not (Path.home() / ".claude" / "settings.json").exists()


def test_sync_dry_run_and_up_to_date(runner, cached):
    res = runner.invoke(cli, ["harnesses", "sync", "--dry-run"])
    assert "No enabled harnesses" in res.output
    (Path.home() / ".claude").mkdir()  # makes claude-code "installed" regardless of the host
    res = runner.invoke(cli, ["harnesses", "scan", "--yes"])
    assert "claude-code" in res.output
    res = runner.invoke(cli, ["harnesses", "sync", "--yes"])
    assert res.exit_code == 0, res.output
    assert "up to date" in res.output


def test_not_implemented_friendly(runner):
    res = runner.invoke(cli, ["proxy", "start"])
    assert res.exit_code == 2
    assert "proxy start` is not implemented yet" in res.output
    assert "Traceback" not in res.output
    for args in (["doctor"], [], ["recommend"]):
        res = runner.invoke(cli, args)
        assert res.exit_code == 2 and "not implemented yet" in res.output, args
