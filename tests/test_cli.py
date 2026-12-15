import json
from datetime import UTC, datetime, timedelta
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
                  supports_tools=True, recommended=True, price_input_per_mtok=2.5, price_output_per_mtok=10.0, score=60,
                  created=datetime(2024, 5, 13), benchlm_input_verified=True, benchlm_output_verified=True),
        ModelInfo(id="claudeopus4", display_name="Opus", provider="argo", supports_tools=True, recommended=True,
                  price_input_per_mtok=15.0, price_output_per_mtok=75.0, score=70, metadata={"anthropic_ok": True},
                  benchlm_input_verified=True, benchlm_output_verified=True),
        ModelInfo(id="gpt-oss-120b", display_name="GPT OSS", provider="alcf", cluster="sophia",
                  supports_tools=True, recommended=True, context_length=131072, is_free=True, created=datetime(2025, 8, 5),
                  metadata={"anthropic_ok": True}),
        ModelInfo(id="llama-8b", display_name="Llama", provider="alcf", cluster="metis", is_free=True, recommended=False),
    ]
    return Catalog(providers={
        "argo": ProviderCatalog(models=models[:2]),
        "alcf": ProviderCatalog(models=models[2:]),
    })


@pytest.fixture
def cached(monkeypatch, catalog):
    catalog.refreshed_at = datetime.now(UTC)  # fresh cache: no network refresh expected
    monkeypatch.setattr(cli_mod.discovery, "get_cached_catalog", lambda: catalog)

    def no_refresh(**kw):
        raise AssertionError("network refresh not expected")

    monkeypatch.setattr(cli_mod.discovery, "refresh_all", no_refresh)
    return catalog


def _model_order(output: str) -> list[str]:
    lines = output.strip().splitlines()[3:]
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

    res = runner.invoke(cli, ["models", "list", "--sort", "cheapest", "--all", "--include-non-tools"])
    order = _model_order(res.output)
    assert order == ["gpt-oss-120b", "llama-8b", "gpt-4o", "claudeopus4"]

    res = runner.invoke(cli, ["models", "list", "--sort", "most-expensive"])
    assert _model_order(res.output) == ["claudeopus4", "gpt-4o", "gpt-oss-120b"]


def test_models_list_free_only_and_backend(runner, cached):
    res = runner.invoke(cli, ["models", "list", "--free-only", "--all", "--include-non-tools"])
    assert sorted(_model_order(res.output)) == ["gpt-oss-120b", "llama-8b"]
    assert "Free tier" in res.output
    assert "$0.00/$0.00" in res.output
    res = runner.invoke(cli, ["models", "list", "--backend", "argo"])
    assert sorted(_model_order(res.output)) == ["claudeopus4", "gpt-4o"]


def test_models_list_hides_non_tool_models_by_default(runner, cached):
    res = runner.invoke(cli, ["models", "list"])
    assert "llama-8b" not in res.output
    assert "gpt-4o" in res.output
    res = runner.invoke(cli, ["models", "list", "--include-non-tools"])
    assert "llama-8b" not in res.output
    res = runner.invoke(cli, ["models", "list", "--all", "--include-non-tools"])
    assert "llama-8b" in res.output


def test_models_list_hides_non_recommended_by_default(runner, cached, catalog):
    catalog.providers["alcf"].models.append(
        ModelInfo(id="not-rec", display_name="NotRec", provider="alcf", supports_tools=True, recommended=False)
    )
    res = runner.invoke(cli, ["models", "list"])
    assert "not-rec" not in res.output
    res = runner.invoke(cli, ["models", "list", "--all"])
    assert "not-rec" in res.output
    assert "llama-8b" not in res.output
    res = runner.invoke(cli, ["models", "list", "--all", "--include-non-tools"])
    assert "llama-8b" in res.output and "not-rec" in res.output


def test_models_compare(runner, cached):
    res = runner.invoke(cli, ["models", "compare", "gpt-4o", "gpt-oss-120b", "missing"])
    assert res.exit_code == 0
    assert "gpt-4o" in res.output and "gpt-oss-120b" in res.output
    assert "missing" in res.output  # warning (stderr is mixed in by CliRunner)


def test_reference_prices_in_list_and_compare(runner, cached):
    free = cached.providers["alcf"].models[0]
    paid = cached.providers["argo"].models[0]
    paid.price_input_per_mtok = 0.00001
    paid.price_output_per_mtok = None

    for args in (["models", "list"], ["models", "compare", paid.id, free.id]):
        res = runner.invoke(cli, args)
        assert res.exit_code == 0, res.output
        assert "may differ from provider charges" in res.output
        assert "Free tier" in res.output
        assert "$0.00001" in res.output
        assert "-" in res.output
    assert cli_mod._fmt_price(free) == "$0.00/$0.00"
    assert cli_mod._fmt_price(paid) == "$0.00001/-"


def test_reference_price_sort_alcf_free(runner, cached):
    cached.providers["argo"].models[0].price_input_per_mtok = 0.0
    cached.providers["argo"].models[1].price_input_per_mtok = 0.00001
    for sort, expected in (
        ("cheapest", ["gpt-4o", "gpt-oss-120b", "claudeopus4"]),
        ("most-expensive", ["claudeopus4", "gpt-4o", "gpt-oss-120b"]),
    ):
        res = runner.invoke(cli, ["models", "list", "--sort", sort])
        assert res.exit_code == 0, res.output
        assert _model_order(res.output) == expected


def test_unverified_prices_hidden_and_sort_last(runner, cached):
    model = cached.providers["argo"].models[0]
    model.price_input_per_mtok = 0.000001
    model.price_output_per_mtok = 9999
    model.benchlm_input_verified = model.benchlm_output_verified = False
    for sort in ("cheapest", "most-expensive"):
        res = runner.invoke(cli, ["models", "list", "--sort", sort])
        assert res.exit_code == 0, res.output
        assert _model_order(res.output)[-1] == model.id
        assert "$0.000001" not in res.output and "$9999" not in res.output
    res = runner.invoke(cli, ["models", "compare", model.id])
    assert res.exit_code == 0, res.output
    assert "$0.000001" not in res.output and "$9999" not in res.output


@pytest.mark.parametrize("provider,cluster,backend", [
    ("alcf", None, None),
    *[("alcf", cluster, None) for cluster in ("sophia", "metis", "minerva", "tara")],
    *[(f"alcf-{cluster}", None, None) for cluster in ("sophia", "metis", "minerva", "tara")],
    *[(f"alcf-inference-{cluster}", None, None) for cluster in ("sophia", "metis", "minerva", "tara")],
    ("argo", None, "alcf"),
])
@pytest.mark.parametrize("known_price", [False, True])
def test_alcf_free_in_list_and_compare(runner, cached, provider, cluster, backend, known_price):
    model = cached.providers["alcf"].models[0]
    model.provider, model.cluster, model.is_free = provider, cluster, False
    model.backend = backend
    model.price_input_per_mtok = 12.0 if known_price else None
    model.price_output_per_mtok = 34.0 if known_price else None
    model.benchlm_input_verified = model.benchlm_output_verified = known_price

    res = runner.invoke(cli, ["models", "list", "--free-only", "--backend", "alcf"])
    assert res.exit_code == 0, res.output
    assert model.id in res.output and "$0.00/$0.00" in res.output
    assert cli_mod._row(model)[5] == "yes"
    res = runner.invoke(cli, ["models", "compare", model.id])
    assert res.exit_code == 0, res.output
    for line in res.output.splitlines():
        if line.startswith(("input / 1M", "output / 1M")):
            assert "$0.00" in line
        if line.startswith("Free tier"):
            assert "yes" in line
    assert "$12.00" not in res.output and "$34.00" not in res.output
    assert model.is_free is False and model.price_input_per_mtok == (12.0 if known_price else None)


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
    assert "alcf-tokens login inference" in res.output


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


def test_sync_dry_run_and_up_to_date(runner, cached, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda *_a, **_k: None)  # only what we create counts as installed
    res = runner.invoke(cli, ["harnesses", "sync", "--dry-run"])
    assert "No enabled harnesses" in res.output
    (Path.home() / ".claude").mkdir()  # makes claude-code "installed" regardless of the host
    res = runner.invoke(cli, ["harnesses", "scan", "--yes"])
    assert "claude-code" in res.output
    res = runner.invoke(cli, ["harnesses", "sync", "--yes"])
    assert res.exit_code == 0, res.output
    assert "up to date" in res.output


def test_bare_invocation_launches_dashboard(runner, monkeypatch):
    calls = []
    monkeypatch.setattr(cli_mod, "_launch", lambda host, port, reload: calls.append((host, port, reload)))
    res = runner.invoke(cli, ["--port", "7999"])
    assert res.exit_code == 0
    assert calls == [(cli_mod.DEFAULT_HOST, 7999, False)]


# ------------------------------------------------------------ TTL / caching

def _spy_refresh(monkeypatch, catalog, spy):
    def fake_refresh(**kw):
        spy["calls"].append(kw)
        catalog.refreshed_at = datetime.now(UTC)
        return catalog, None

    monkeypatch.setattr(cli_mod.discovery, "get_cached_catalog", lambda: catalog)
    monkeypatch.setattr(cli_mod.discovery, "refresh_all", fake_refresh)


def test_models_list_uses_fresh_cache_without_refresh(runner, monkeypatch, catalog):
    catalog.refreshed_at = datetime.now(UTC)
    spy = {"calls": []}
    _spy_refresh(monkeypatch, catalog, spy)
    res = runner.invoke(cli, ["models", "list"])
    assert res.exit_code == 0, res.output
    assert spy["calls"] == []


def test_models_list_refreshes_stale_cache(runner, monkeypatch, catalog):
    catalog.refreshed_at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=16)
    spy = {"calls": []}
    _spy_refresh(monkeypatch, catalog, spy)
    res = runner.invoke(cli, ["models", "list"])
    assert res.exit_code == 0, res.output
    assert spy["calls"] == [{"force": False}]


def test_models_list_refreshes_when_cache_never_refreshed(runner, monkeypatch, catalog):
    catalog.refreshed_at = None
    spy = {"calls": []}
    _spy_refresh(monkeypatch, catalog, spy)
    res = runner.invoke(cli, ["models", "list"])
    assert res.exit_code == 0, res.output
    assert spy["calls"] == [{"force": False}]


def test_models_list_refresh_flag_forces_refresh(runner, monkeypatch, catalog):
    catalog.refreshed_at = datetime.now(UTC)
    spy = {"calls": []}
    _spy_refresh(monkeypatch, catalog, spy)
    res = runner.invoke(cli, ["models", "list", "--refresh"])
    assert res.exit_code == 0, res.output
    assert spy["calls"] == [{"force": True}]


def test_models_compare_uses_ttl_cache(runner, monkeypatch, catalog):
    catalog.refreshed_at = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=16)
    spy = {"calls": []}
    _spy_refresh(monkeypatch, catalog, spy)
    res = runner.invoke(cli, ["models", "compare", "gpt-4o"])
    assert res.exit_code == 0, res.output
    assert spy["calls"] == [{"force": False}]


# ------------------------------------------------------- exit codes (sync)

def _error_plan(name="claude-code", error="boom"):
    from argopinion.services.propagate import HarnessPlan, PropagationPlan

    return PropagationPlan(items=[HarnessPlan(name=name, adapter=None, error=error)])


def _diff_plan(name="claude-code", diff="--- a\n+++ b\n"):
    from argopinion.services.propagate import HarnessPlan, PropagationPlan

    return PropagationPlan(items=[HarnessPlan(name=name, adapter=object(), diff=diff)])


def _enable(monkeypatch, names):
    monkeypatch.setattr(cli_mod.propagate, "enabled_harnesses", lambda: list(names))


def test_sync_plan_error_exits_1(runner, monkeypatch, cached):
    _enable(monkeypatch, ["claude-code"])
    monkeypatch.setattr(cli_mod.propagate, "build_plan", lambda *a, **kw: _error_plan())
    res = runner.invoke(cli, ["harnesses", "sync", "--yes"])
    assert res.exit_code == 1
    assert "boom" in res.output


def test_sync_plan_error_exits_1_even_on_dry_run(runner, monkeypatch, cached):
    _enable(monkeypatch, ["claude-code"])
    monkeypatch.setattr(cli_mod.propagate, "build_plan", lambda *a, **kw: _error_plan())
    res = runner.invoke(cli, ["harnesses", "sync", "--dry-run"])
    assert res.exit_code == 1


def test_sync_apply_error_exits_1(runner, monkeypatch, cached):
    from argopinion.harnesses.base import SyncResult

    _enable(monkeypatch, ["claude-code"])
    monkeypatch.setattr(cli_mod.propagate, "build_plan", lambda *a, **kw: _diff_plan())
    monkeypatch.setattr(cli_mod.propagate, "apply",
                        lambda plan: [SyncResult("claude-code", updated=False, error="disk full")])
    res = runner.invoke(cli, ["harnesses", "sync", "--yes"])
    assert res.exit_code == 1
    assert "disk full" in res.output


def test_sync_test_failure_exits_1(runner, monkeypatch, cached):
    from argopinion.harnesses.base import SyncResult, TestResult

    class _Adapter:
        def test_call(self):
            return TestResult("claude-code", ok=False, detail="nope")

    _enable(monkeypatch, ["claude-code"])
    monkeypatch.setattr(cli_mod.propagate, "build_plan", lambda *a, **kw: _diff_plan())
    monkeypatch.setattr(cli_mod.propagate, "apply",
                        lambda plan: [SyncResult("claude-code", updated=True, written_path=Path("~/.claude/settings.json").expanduser())])
    monkeypatch.setattr(cli_mod.hreg, "get_adapter", lambda name: _Adapter())
    res = runner.invoke(cli, ["harnesses", "sync", "--yes", "--test"])
    assert res.exit_code == 1
    assert "✗" in res.output


def test_sync_test_success_exits_0(runner, monkeypatch, cached):
    from argopinion.harnesses.base import SyncResult, TestResult

    class _Adapter:
        def test_call(self):
            return TestResult("claude-code", ok=True, latency_ms=12.0, detail="pong")

    _enable(monkeypatch, ["claude-code"])
    monkeypatch.setattr(cli_mod.propagate, "build_plan", lambda *a, **kw: _diff_plan())
    monkeypatch.setattr(cli_mod.propagate, "apply",
                        lambda plan: [SyncResult("claude-code", updated=True, written_path=Path("~/.claude/settings.json").expanduser())])
    monkeypatch.setattr(cli_mod.hreg, "get_adapter", lambda name: _Adapter())
    res = runner.invoke(cli, ["harnesses", "sync", "--yes", "--test"])
    assert res.exit_code == 0, res.output


# ---------------------------------------------------- exit codes (swap/undo)

def test_swap_apply_error_exits_1(runner, monkeypatch, cached):
    from argopinion.harnesses.base import SyncResult

    monkeypatch.setattr(cli_mod.propagate, "build_plan", lambda *a, **kw: _diff_plan())
    monkeypatch.setattr(cli_mod.propagate, "apply",
                        lambda plan: [SyncResult("claude-code", updated=False, error="read-only fs")])
    res = runner.invoke(cli, ["harnesses", "swap", "--harness", "claude-code", "--backend", "argo",
                              "--model", "gpt-4o", "--yes"])
    assert res.exit_code == 1
    assert "read-only fs" in res.output


def test_swap_test_failure_exits_1(runner, monkeypatch, cached):
    from argopinion.harnesses.base import SyncResult, TestResult

    class _Adapter:
        def test_call(self):
            return TestResult("claude-code", ok=False, detail="nope")

    monkeypatch.setattr(cli_mod.propagate, "build_plan", lambda *a, **kw: _diff_plan())
    monkeypatch.setattr(cli_mod.propagate, "apply",
                        lambda plan: [SyncResult("claude-code", updated=True)])
    monkeypatch.setattr(cli_mod.hreg, "get_adapter", lambda name: _Adapter())
    res = runner.invoke(cli, ["harnesses", "swap", "--harness", "claude-code", "--backend", "argo",
                              "--model", "gpt-4o", "--yes", "--test"])
    assert res.exit_code == 1


def test_undo_failure_exits_1(runner, monkeypatch):
    monkeypatch.setattr(cli_mod.hreg, "load_registry", lambda: {"last_sync_batch": ["claude-code"]})
    monkeypatch.setattr(cli_mod.propagate, "undo_last_sync",
                        lambda: [("claude-code", None, "backup /tmp/x is missing; nothing restored")])
    res = runner.invoke(cli, ["harnesses", "undo", "--yes"])
    assert res.exit_code == 1
    assert "backup" in res.output


def test_undo_success_exits_0(runner, monkeypatch, tmp_path):
    monkeypatch.setattr(cli_mod.hreg, "load_registry", lambda: {"last_sync_batch": ["claude-code"]})
    monkeypatch.setattr(cli_mod.propagate, "undo_last_sync",
                        lambda: [("claude-code", tmp_path / "settings.json", "restored")])
    res = runner.invoke(cli, ["harnesses", "undo", "--yes"])
    assert res.exit_code == 0


# ------------------------------------------------------------ help & errors

def test_harnesses_help_mentions_maki(runner):
    res = runner.invoke(cli, ["harnesses", "--help"])
    assert res.exit_code == 0
    assert "maki" in res.output


def test_secret_help_text(runner):
    res = runner.invoke(cli, ["secret", "--help"])
    assert "print stored credentials" in res.output


def test_models_list_help_texts(runner):
    res = runner.invoke(cli, ["models", "list", "--help"])
    flat = " ".join(res.output.split())  # click wraps long help texts
    assert "non-recommended tools-capable models" in flat
    assert "meaningful with --all" in flat


def test_models_list_empty_filtered_message(runner, monkeypatch, catalog):
    # Catalog has models, but none recommended → filters empty the list.
    for m in catalog.all_models():
        m.recommended = False
    catalog.refreshed_at = datetime.now(UTC)
    monkeypatch.setattr(cli_mod.discovery, "get_cached_catalog", lambda: catalog)
    res = runner.invoke(cli, ["models", "list"])
    assert res.exit_code == 0, res.output
    assert "No models match the current filters" in res.output
    assert "--all --include-non-tools" in res.output


def test_models_list_empty_catalog_message(runner, monkeypatch):
    empty = Catalog()
    monkeypatch.setattr(cli_mod.discovery, "get_cached_catalog", lambda: empty)
    monkeypatch.setattr(cli_mod.discovery, "refresh_all", lambda **kw: (empty, None))
    res = runner.invoke(cli, ["models", "list"])
    assert res.exit_code == 0, res.output
    assert "connect all" in res.output


def test_real_not_implemented_error_exits_1(runner, monkeypatch):
    def boom():
        raise NotImplementedError("adapter exploded")

    monkeypatch.setattr(cli_mod.discovery, "status_all", boom)
    res = runner.invoke(cli, ["status"])
    assert res.exit_code == 1
    assert "error: adapter exploded" in res.output
    assert "Traceback" not in res.output


def test_sync_passes_prune_nonrecommended_flag(runner, monkeypatch, cached):
    seen = {}

    def fake_build_plan(*args, **kwargs):
        seen.update(kwargs)
        return _error_plan(error="stop early")

    monkeypatch.setattr(cli_mod.propagate, "build_plan", fake_build_plan)
    _enable(monkeypatch, ["claude-code"])
    res = runner.invoke(cli, ["harnesses", "sync", "--prune-nonrecommended", "--yes"])
    assert res.exit_code == 1
    assert seen["prune_nonrecommended"] is True
