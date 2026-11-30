"""Interaction tests for the NiceGUI dashboard using NiceGUI's in-process user simulation.

No browser, no network, no extra plugins: anyio (already pulled in by NiceGUI) runs the async tests.
"""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from nicegui.testing.user_simulation import user_simulation

from argopinion import config
from argopinion.data.catalog import Catalog, ProviderCatalog, save_catalog
from argopinion.providers.base import ModelInfo, ProviderStatus

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _register_pages() -> None:
    """user_simulation resets NiceGUI's globals, so page routes must be re-registered."""
    from argopinion.ui import layout
    from argopinion.ui.pages import connect, harnesses, models, overview, recommend

    for module in (layout, overview, connect, models, harnesses, recommend):
        importlib.reload(module)


def _catalog() -> Catalog:
    now = datetime.now(UTC)
    argo = [
        ModelInfo("claudesonnet55", "Claude Sonnet 5.5", "argo", supports_tools=True, recommended=True,
                  metadata={"anthropic_ok": True}),
        ModelInfo("gpt6luna", "GPT-6 luna", "argo", supports_tools=True, recommended=True,
                  metadata={"anthropic_ok": False}),
        ModelInfo("gpt4o", "GPT-4o", "argo", supports_tools=True, recommended=False,
                  metadata={"anthropic_ok": False}),
        ModelInfo("ada002", "Ada embeddings", "argo", supports_tools=False, recommended=False),
    ]
    alcf = [ModelInfo("m/rec", "Rec", "alcf-sophia", cluster="sophia", supports_tools=True, recommended=True,
                      context_length=1_000_000, metadata={"anthropic_ok": True})]
    status = ProviderStatus(provider="argo", reachable=True, authenticated=True, models_count=4)
    return Catalog(
        providers={
            "argo": ProviderCatalog(status=status, models=argo, refreshed_at=now),
            "alcf": ProviderCatalog(status=ProviderStatus("alcf", True, True, models_count=1), models=alcf,
                                    refreshed_at=now),
        },
        refreshed_at=now,
    )


@pytest.fixture
def cached(isolated_home):
    cat = _catalog()
    save_catalog(cat)
    return cat


@pytest.fixture
def claude_home(isolated_home):
    path = isolated_home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"theme": "dark", "env": {"KEEP_ME": "1"}}), encoding="utf-8")
    return path


# ------------------------------------------------------------------ render


async def test_every_page_renders_with_empty_cache(isolated_home):
    async with user_simulation() as user:
        _register_pages()
        for path, text in [("/", "Overview"), ("/connect", "Connect all providers"),
                           ("/models", "No models saved yet"), ("/harnesses", "Default Model Switcher"),
                           ("/recommend", "not implemented")]:
            await user.open(path)
            await user.should_see(text)


async def test_overview_counts_match_models_default_view(cached):
    async with user_simulation() as user:
        _register_pages()
        await user.open("/")
        await user.should_see("3 recommended models out of 5 saved")


async def test_models_default_view_hides_non_recommended_and_non_tools(cached):
    from nicegui import ui

    async with user_simulation() as user:
        _register_pages()
        await user.open("/models")
        await user.should_see("Showing 3 of 5 models")
        (table,) = user.find(ui.table).elements
        ids = {row["model"] for row in table.rows}
        assert ids == {"claudesonnet55", "gpt6luna", "sophia/m/rec"}
        assert next(r for r in table.rows if r["model"] == "sophia/m/rec")["context"] == "1M"


# ------------------------------------------------------- harnesses switcher


def test_offered_models_default_is_recommended_tools(cached):
    from argopinion.ui.pages.harnesses import offered_models

    argo = [m for m in cached.all_models() if m.provider == "argo"]
    ids = {m.id for m in offered_models(argo, "opencode", show_all=False)}
    assert ids == {"claudesonnet55", "gpt6luna"}
    assert {m.id for m in offered_models(argo, "claude-code", show_all=False)} == {"claudesonnet55"}
    assert {m.id for m in offered_models(argo, "claude-code", show_all=True)} == {m.id for m in argo}


def test_sort_models_prefers_priority_over_alphabetical():
    from argopinion.providers.base import ModelInfo
    from argopinion.ui.pages.harnesses import _sort_models

    a = ModelInfo("google/gemma-4-26B-A4B-it", "A", "alcf-sophia", cluster="sophia", supports_tools=True, recommended=True)
    b = ModelInfo("google/gemma-4-31B-it", "B", "alcf-sophia", cluster="sophia", supports_tools=True, recommended=True, priority=1)
    c = ModelInfo("openai/gpt-oss-120b", "C", "alcf-sophia", cluster="sophia", supports_tools=True, recommended=True, priority=2)
    # alphabetical would put A first; priority must put B then C first
    assert [_sort_models([a, b, c], "maki")[0].id for _ in [0]] == ["google/gemma-4-31B-it"]
    ids = [m.id for m in _sort_models([a, b, c], "maki")]
    assert ids == ["google/gemma-4-31B-it", "openai/gpt-oss-120b", "google/gemma-4-26B-A4B-it"]


def test_offered_models_always_keeps_the_currently_configured_model(cached):
    from argopinion.ui.pages.harnesses import offered_models

    argo = [m for m in cached.all_models() if m.provider == "argo"]
    ids = {m.id for m in offered_models(argo, "opencode", show_all=False, keep="gpt4o")}
    assert "gpt4o" in ids and "ada002" not in ids


# --------------------------------------------------- apply == what was shown


async def test_apply_writes_the_plan_that_was_confirmed(cached, claude_home, monkeypatch):
    """Regression: confirm used to rebuild a fresh plan, so a config edited between preview and
    confirm was silently overwritten. It must now refuse instead."""
    from argopinion.harnesses.base import Selection
    from argopinion.services import propagate

    sel = Selection(backend="argo", model="claudesonnet55")
    plan = propagate.build_plan(["claude-code"], sel, catalog=cached)
    assert plan.items[0].diff and plan.items[0].error is None

    claude_home.write_text(json.dumps({"theme": "light", "env": {"KEEP_ME": "2"}}), encoding="utf-8")
    results = propagate.apply(plan)

    assert results and results[0].error and "changed on disk" in results[0].error
    assert json.loads(claude_home.read_text())["theme"] == "light"  # untouched


# ----------------------------------------------------------------- connect


def test_cluster_arg_maps_all_to_none():
    from argopinion.ui.pages.connect import ALL_CLUSTERS, _cluster_arg, _default_cluster

    assert _cluster_arg(ALL_CLUSTERS) is None
    assert _cluster_arg(None) is None
    assert _cluster_arg("tara") == "tara"
    s = config.Settings()
    assert _default_cluster(s) == ALL_CLUSTERS  # default settings list every cluster
    s.alcf_clusters = ["metis"]
    assert _default_cluster(s) == "metis"


def test_connect_all_reuses_stored_asksage_key(isolated_home, monkeypatch):
    from argopinion.services import connect as svc
    from argopinion.utils import secrets

    secrets.set_key("asksage", "stored-key")
    seen = {}
    monkeypatch.setattr(svc, "connect_argo", lambda u=None: svc.ConnectResult("argo", True, "ok"))
    monkeypatch.setattr(svc, "connect_alcf", lambda c=None: svc.ConnectResult("alcf", True, "ok"))
    monkeypatch.setattr(svc, "connect_asksage",
                        lambda k: seen.setdefault("key", k) and svc.ConnectResult("asksage", True, "ok"))
    svc.connect_all(None, argo_username="u", asksage_key="")
    assert seen["key"] == "stored-key"


def test_connect_alcf_all_clusters_keeps_every_cluster(isolated_home, monkeypatch):
    from argopinion.services import connect as svc

    monkeypatch.setattr(svc.secrets, "resolve_token", lambda p: "tok")

    class _Prov:
        def __init__(self, **kw):
            pass

        def validate_key(self, token):
            return True

    monkeypatch.setattr(svc.alcf_provider, "AlcfProvider", _Prov)
    assert svc.connect_alcf(None).ok
    assert set(config.load_settings().alcf_clusters) == set(config.DEFAULT_ALCF_CLUSTERS)
    assert Path(config.config_file()).exists()
