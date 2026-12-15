"""Interaction tests for the NiceGUI dashboard using NiceGUI's in-process user simulation.

No browser, no network, no extra plugins: anyio (already pulled in by NiceGUI) runs the async tests.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
from nicegui.testing.user_simulation import user_simulation

from argopinion import config
from argopinion.data.catalog import Catalog, ProviderCatalog, save_catalog
from argopinion.providers import ProviderError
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


async def _wait_for_enabled(button, enabled: bool) -> None:
    for _ in range(200):
        if button.enabled == enabled:
            return
        await asyncio.sleep(0.01)
    assert button.enabled == enabled


@pytest.fixture
def claude_home(isolated_home):
    path = isolated_home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"theme": "dark", "env": {"KEEP_ME": "1"}}), encoding="utf-8")
    return path


# ------------------------------------------------------------------ render


@pytest.mark.parametrize("provider", ["argo", "asksage", "alcf"])
@pytest.mark.parametrize("outcome", ["success", "unreachable", "failure", "cancelled"])
async def test_connect_refresh_guidance(isolated_home, monkeypatch, provider, outcome):
    from nicegui import run, ui

    from argopinion.services.connect import ConnectResult

    async with user_simulation() as user:
        _register_pages()
        await user.open("/connect")
        called = asyncio.Event()

        async def connect_result(*args, **kwargs):
            called.set()
            if outcome == "cancelled":
                return None
            return ConnectResult(provider, outcome != "failure", "connection result", reachable=outcome == "success")

        monkeypatch.setattr(run, "io_bound", connect_result)
        if provider == "asksage":
            user.find(kind=ui.button, content="Validate & Save").click()
        else:
            target = user.find(kind=ui.button, content="Connect")
            target.elements = {button for button in target.elements if button.props.get("icon") == (
                "login" if provider == "argo" else "dns"
            )}
            assert len(target.elements) == 1
            target.click()
        await asyncio.wait_for(called.wait(), timeout=1)
        if outcome in ("success", "unreachable"):
            await user.should_see("Open Models → Refresh to load the latest models into the catalog.")
        else:
            if outcome == "failure":
                await user.should_see("connection result")
            await user.should_not_see("Open Models → Refresh to load the latest models into the catalog.")


async def test_every_page_renders_with_empty_cache(isolated_home):
    async with user_simulation() as user:
        _register_pages()
        for path, text in [("/", "Overview"),
                           ("/models", "No models saved yet"), ("/harnesses", "Default Model Switcher"),
                           ("/recommend", "not implemented")]:
            await user.open(path)
            await user.should_see(text)


@pytest.mark.parametrize(
    ("path", "button"),
    [
        ("/", "Refresh Catalog"),
        ("/models", "Refresh"),
        ("/connect", "Validate & Save"),
        ("/harnesses", "Scan"),
        ("/harnesses", "Undo Last Sync"),
    ],
)
async def test_cancelled_io_does_not_report_success_or_fail(cached, monkeypatch, path, button):
    from nicegui import run, ui

    async with user_simulation() as user:
        _register_pages()
        await user.open(path)
        called = asyncio.Event()
        notifications = []

        async def cancelled(*args, **kwargs):
            called.set()

        monkeypatch.setattr(run, "io_bound", cancelled)
        monkeypatch.setattr(ui, "notify", lambda *args, **kwargs: notifications.append(args))
        target = user.find(kind=ui.button, content=button)
        target.click()
        await asyncio.wait_for(called.wait(), timeout=1)
        await asyncio.sleep(0)
        assert not notifications
        assert all("loading" not in element.props for element in target.elements)
        if button == "Preview":
            await user.should_not_see("Preview — claude-code")


@pytest.mark.parametrize(
    ("action", "confirmation", "operation"),
    [("Apply", "Apply changes", "Apply"), ("Sync All", "Sync now", "Sync"),
     ("Undo Last Sync", "Restore backup", "Undo")],
)
async def test_cancelled_harness_write_warns_unknown_outcome(cached, claude_home, monkeypatch, action,
                                                     confirmation, operation):
    from nicegui import run, ui

    from argopinion.services import propagate

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_enabled_names", lambda: ["claude-code"])
        plan = propagate.PropagationPlan([propagate.HarnessPlan("claude-code", None, diff="+ change")])
        monkeypatch.setattr(propagate, "build_plan", lambda *args, **kwargs: plan)
        monkeypatch.setattr(harnesses, "load_registry", lambda: {"history": [{"harness": "claude-code"}]})
        calls = []
        notifications = []

        async def interrupted(callback, *args, **kwargs):
            if callback in (propagate.apply, propagate.undo_last_sync):
                calls.append(callback)
                return None
            return callback(*args, **kwargs)

        monkeypatch.setattr(run, "io_bound", interrupted)
        monkeypatch.setattr(ui, "notify", lambda message, **kwargs: notifications.append((message, kwargs)))
        await user.open("/harnesses")
        if action == "Sync All":
            (sync_button,) = user.find(kind=ui.button, content=action).elements
            await _wait_for_enabled(sync_button, True)
        user.find(kind=ui.button, content=action).click()
        await user.should_see(confirmation)
        user.find(kind=ui.button, content=confirmation).click()
        for _ in range(20):
            if notifications:
                break
            await asyncio.sleep(0.01)
        assert len(calls) == 1
        assert len(notifications) == 1
        message, kwargs = notifications[0]
        assert operation in message and "outcome is unknown" in message and "may still be writing" in message
        assert "registry before retrying" in message
        assert kwargs["type"] == "warning"
        await user.should_not_see("Sync results")
        await user.should_not_see("Undo results")


async def test_cancelled_write_worker_can_finish_after_warning(cached, monkeypatch, tmp_path, caplog):
    from nicegui import ui

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    output = tmp_path / "worker-output"
    notifications = []

    def worker():
        started.set()
        try:
            if release.wait(timeout=5):
                output.write_text("written")
        finally:
            finished.set()
        return []

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        await user.open("/harnesses")
        monkeypatch.setattr(ui, "notify", lambda message, **kwargs: notifications.append(message))
        with user.client:
            task = asyncio.create_task(harnesses._write_io_bound("Sync", worker))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            assert await task is None  # NiceGUI 2/3 swallows cancellation
            assert notifications and "outcome is unknown" in notifications[0]
            assert "outcome is unknown" in caplog.text
            assert not output.exists()
        finally:
            release.set()
            assert await asyncio.to_thread(finished.wait, 2)
        assert output.read_text() == "written"


async def test_write_io_bound_reraises_cancel_and_accepts_empty_results(cached, monkeypatch):
    from nicegui import run, ui

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        await user.open("/harnesses")
        notifications = []
        monkeypatch.setattr(ui, "notify", lambda message, **kwargs: notifications.append(message))

        async def cancelled(*args, **kwargs):
            raise asyncio.CancelledError

        monkeypatch.setattr(run, "io_bound", cancelled)
        with user.client, pytest.raises(asyncio.CancelledError):
            await harnesses._write_io_bound("Undo", list)
        assert len(notifications) == 1 and "Undo outcome is unknown" in notifications[0]

        async def empty(*args, **kwargs):
            return []

        monkeypatch.setattr(run, "io_bound", empty)
        with user.client:
            assert await harnesses._write_io_bound("Undo", list) == []
        assert len(notifications) == 1

        def disconnected(*args, **kwargs):
            raise RuntimeError("client gone")

        async def interrupted(*args, **kwargs):
            return None

        monkeypatch.setattr(ui, "notify", disconnected)
        monkeypatch.setattr(run, "io_bound", interrupted)
        with user.client:
            assert await harnesses._write_io_bound("Undo", list) is None


async def test_sync_all_disabled_when_no_changes(cached, isolated_home, monkeypatch):
    from nicegui import ui

    from argopinion.harnesses import save_registry
    from argopinion.services import propagate

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(isolated_home / "pi"))
    save_registry({"harnesses": [{"name": "pi", "enabled": True}]})
    cached.providers = {}
    checked = threading.Event()
    calls = []
    build_plan = propagate.build_plan

    def record_plan(*args, **kwargs):
        plan = build_plan(*args, **kwargs)
        calls.append((kwargs, plan.has_changes))
        checked.set()
        return plan

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_fresh_catalog", lambda: cached)
        monkeypatch.setattr(propagate, "build_plan", record_plan)
        await user.open("/harnesses")
        assert await asyncio.to_thread(checked.wait, 2), "availability check did not run"
        await asyncio.sleep(0.05)
        (button,) = user.find(kind=ui.button, content="Sync All").elements
        assert not button.enabled
        assert any(kwargs.get("prune") and kwargs.get("prune_nonrecommended")
                   and kwargs.get("dry_run") and not changes for kwargs, changes in calls)


@pytest.mark.parametrize("old_changes", [True, False])
async def test_sync_all_availability_ignores_stale_generation(cached, isolated_home, monkeypatch, old_changes):
    from nicegui import run, ui

    from argopinion.harnesses import save_registry
    from argopinion.services.propagate import HarnessPlan, PropagationPlan

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(isolated_home / "pi"))
    save_registry({"harnesses": [{"name": "pi", "enabled": True}]})
    pending = []
    started = asyncio.Event()
    old_returned = asyncio.Event()

    async def controlled_io(callback, *args):
        future = asyncio.get_running_loop().create_future()
        pending.append(future)
        started.set()
        result = await future
        if future is pending[0]:
            old_returned.set()
        return result

    def plan(changes):
        return PropagationPlan([HarnessPlan("pi", None, diff="+ change" if changes else "")])

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_fresh_catalog", lambda: cached)
        monkeypatch.setattr(run, "io_bound", controlled_io)
        await user.open("/harnesses")
        await asyncio.wait_for(started.wait(), 2)
        started.clear()
        (button,) = user.find(kind=ui.button, content="Sync All").elements
        assert not button.enabled

        user.find(kind=ui.checkbox, content="enabled").click()
        await user.should_see("No enabled harnesses — enable some above or run Scan first.")
        user.find(kind=ui.checkbox, content="enabled").click()
        await asyncio.wait_for(started.wait(), 2)
        assert len(pending) == 2
        pending[1].set_result(plan(not old_changes))
        expected_status = ("No sync changes available" if old_changes else "Changes are available")
        await user.should_see(expected_status)
        assert button.enabled is not old_changes

        pending[0].set_result(plan(old_changes))
        await asyncio.wait_for(old_returned.wait(), 2)
        assert button.enabled is not old_changes
        await user.should_see(expected_status)


@pytest.mark.parametrize("failure", ["exception", "plan_error"])
async def test_sync_all_availability_failure_explains_preview(cached, isolated_home, monkeypatch, failure):
    from nicegui import ui

    from argopinion.harnesses import save_registry
    from argopinion.services import propagate

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(isolated_home / "pi"))
    save_registry({"harnesses": [{"name": "pi", "enabled": True}]})

    def failed_plan(*args, **kwargs):
        if failure == "exception" and kwargs.get("prune"):
            raise RuntimeError("availability failed")
        return propagate.PropagationPlan([propagate.HarnessPlan("pi", None, error="bad config")])

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_fresh_catalog", lambda: cached)
        monkeypatch.setattr(propagate, "build_plan", failed_plan)
        await user.open("/harnesses")
        message = ("Could not check sync changes: availability failed" if failure == "exception"
                   else "Could not check pi; use Preview Updates for details.")
        await user.should_see(message)
        (button,) = user.find(kind=ui.button, content="Sync All").elements
        assert not button.enabled
        user.find(kind=ui.button, content="Preview Updates").click()
        await user.should_see("bad config")
        assert not button.enabled


@pytest.mark.parametrize("action", ["toggle", "sync"])
async def test_sync_all_updates_on_registry_toggle_and_sync(cached, isolated_home, monkeypatch, action):
    from nicegui import ui

    from argopinion.harnesses import load_registry, save_registry

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(isolated_home / "pi"))
    save_registry({"harnesses": [{"name": "pi", "enabled": True}]})
    cached.providers = {"alcf": cached.providers["alcf"]}
    models_path = isolated_home / "pi" / "models.json"

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_fresh_catalog", lambda: cached)
        await user.open("/harnesses")
        (button,) = user.find(kind=ui.button, content="Sync All").elements
        await _wait_for_enabled(button, True)
        assert not models_path.exists()

        if action == "toggle":
            user.find(kind=ui.checkbox, content="enabled").click()
            await _wait_for_enabled(button, False)
            assert not load_registry()["harnesses"][0]["enabled"]
            user.find(kind=ui.checkbox, content="enabled").click()
            await _wait_for_enabled(button, True)
            assert load_registry()["harnesses"][0]["enabled"]
        else:
            user.find(kind=ui.button, content="Sync All").click()
            await user.should_see("Sync now")
            (confirm,) = user.find(kind=ui.button, content="Sync now").elements
            await _wait_for_enabled(confirm, True)
            user.find(kind=ui.button, content="Sync now").click()
            await user.should_see("Sync results")
            assert models_path.exists()
            await _wait_for_enabled(button, False)


async def test_sync_all_pi_prune_nonrecommended(cached, isolated_home, monkeypatch):
    from nicegui import ui

    from argopinion.harnesses import save_registry
    from argopinion.services import propagate

    checked = threading.Event()
    calls = []
    build_plan = propagate.build_plan

    def record_plan(*args, **kwargs):
        plan = build_plan(*args, **kwargs)
        calls.append((kwargs, plan.has_changes))
        checked.set()
        return plan

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(isolated_home / "pi"))
    models_path = isolated_home / "pi" / "models.json"
    models_path.parent.mkdir()
    initial = {
        "providers": {
            "argo": {"models": [{"id": "claudesonnet55"}, {"id": "gpt4o"}]},
            "unmanaged": {"models": [{"id": "keep"}]},
        },
    }
    models_path.write_text(json.dumps(initial), encoding="utf-8")
    save_registry({"harnesses": [{"name": "pi", "enabled": True}]})
    cached.providers = {"argo": cached.providers["argo"]}
    cached.providers["argo"].models = [m for m in cached.providers["argo"].models
                                        if m.id in {"claudesonnet55", "gpt4o"}]

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_fresh_catalog", lambda: cached)
        monkeypatch.setattr(propagate, "build_plan", record_plan)
        await user.open("/harnesses")
        assert await asyncio.to_thread(checked.wait, 2), "availability check did not run"
        assert any(kwargs.get("prune") and kwargs.get("prune_nonrecommended")
                   and kwargs.get("dry_run") and changes for kwargs, changes in calls)
        (sync_button,) = user.find(kind=ui.button, content="Sync All").elements
        await _wait_for_enabled(sync_button, True)
        user.find(kind=ui.button, content="Sync All").click()
        await user.should_see("pi: nothing to add")
        (button,) = user.find(kind=ui.button, content="Sync now").elements
        assert not button.enabled
        assert json.loads(models_path.read_text(encoding="utf-8")) == initial

        user.find(kind=ui.checkbox, content="prune non-recommended/non-tool-capable managed models").click()
        for _ in range(100):
            if button.enabled:
                break
            await asyncio.sleep(0.01)
        assert button.enabled, "pruning should enable Sync now after the preview updates"
        await user.should_see("argo/gpt4o is outside the sync set; see the diff for planned changes")
        await user.should_not_see("argo/gpt4o is no longer offered")
        assert json.loads(models_path.read_text(encoding="utf-8")) == initial
        user.find(kind=ui.button, content="Sync now").click()
        await user.should_see("Sync results")
        result = json.loads(models_path.read_text(encoding="utf-8"))
        assert result["providers"]["argo"]["models"] == [{"id": "claudesonnet55"}]
        assert result["providers"]["unmanaged"] == initial["providers"]["unmanaged"]
        await _wait_for_enabled(sync_button, False)


async def test_sync_all_pi_prune_missing_model(cached, isolated_home, monkeypatch):
    from nicegui import ui

    from argopinion.harnesses import save_registry

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(isolated_home / "pi"))
    models_path = isolated_home / "pi" / "models.json"
    models_path.parent.mkdir()
    initial = {
        "providers": {
            "argo": {"models": [{"id": "claudesonnet55"}, {"id": "missing-model"}]},
            "unmanaged": {"models": [{"id": "keep"}]},
        },
    }
    models_path.write_text(json.dumps(initial), encoding="utf-8")
    save_registry({"harnesses": [{"name": "pi", "enabled": True}]})
    cached.providers = {"argo": cached.providers["argo"]}
    cached.providers["argo"].models = [m for m in cached.providers["argo"].models if m.id == "claudesonnet55"]

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_fresh_catalog", lambda: cached)
        await user.open("/harnesses")
        (sync_button,) = user.find(kind=ui.button, content="Sync All").elements
        await _wait_for_enabled(sync_button, True)
        await user.should_see("Changes are available, possibly with prune options enabled.")
        user.find(kind=ui.button, content="Sync All").click()
        await user.should_see("pi: nothing to add")
        (confirm,) = user.find(kind=ui.button, content="Sync now").elements
        assert not confirm.enabled
        assert json.loads(models_path.read_text(encoding="utf-8")) == initial

        user.find(kind=ui.checkbox, content="prune models no longer offered").click()
        await _wait_for_enabled(confirm, True)
        await user.should_see("argo/missing-model is outside the sync set; see the diff for planned changes")
        assert json.loads(models_path.read_text(encoding="utf-8")) == initial
        user.find(kind=ui.button, content="Sync now").click()
        await user.should_see("Sync results")
        result = json.loads(models_path.read_text(encoding="utf-8"))
        assert result["providers"]["argo"]["models"] == [{"id": "claudesonnet55"}]
        assert result["providers"]["unmanaged"] == initial["providers"]["unmanaged"]
        await _wait_for_enabled(sync_button, False)


async def test_cancelled_sync_preview_cannot_apply(cached, isolated_home, monkeypatch):
    from nicegui import run, ui

    from argopinion.harnesses import save_registry

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(isolated_home / "pi"))
    save_registry({"harnesses": [{"name": "pi", "enabled": True}]})
    cached.providers = {"alcf": cached.providers["alcf"]}
    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        monkeypatch.setattr(harnesses, "_fresh_catalog", lambda: cached)
        await user.open("/harnesses")
        (sync_button,) = user.find(kind=ui.button, content="Sync All").elements
        await _wait_for_enabled(sync_button, True)
        called = asyncio.Event()

        async def cancelled(*args, **kwargs):
            called.set()

        monkeypatch.setattr(run, "io_bound", cancelled)
        user.find(kind=ui.button, content="Sync All").click()
        await asyncio.wait_for(called.wait(), timeout=1)
        await asyncio.sleep(0)
        (button,) = user.find(kind=ui.button, content="Sync now").elements
        assert not button.enabled


@pytest.mark.parametrize("cancelled", [True, False])
async def test_sync_test_handles_cancel_and_whitespace_detail(cached, monkeypatch, cancelled):
    from nicegui import run, ui

    from argopinion.harnesses.base import SyncResult, TestResult

    async with user_simulation() as user:
        _register_pages()
        from argopinion.ui.pages import harnesses

        await user.open("/harnesses")
        with user.client:
            harnesses._show_results_dialog([SyncResult("claude-code", True)], title="Sync results")
        called = asyncio.Event()

        async def probe(*args, **kwargs):
            called.set()
            return None if cancelled else TestResult("claude-code", True, detail="  \n  ")

        monkeypatch.setattr(run, "io_bound", probe)
        user.find(kind=ui.button, content="Test after sync").click()
        await asyncio.wait_for(called.wait(), timeout=1)
        await asyncio.sleep(0)
        await user.should_not_see("testing claude-code")
        if cancelled:
            (button,) = user.find(kind=ui.button, content="Test after sync").elements
            assert button.enabled
        else:
            await user.should_see("✓ claude-code — ok")


@pytest.fixture
def overview_counts_catalog(isolated_home):
    now = datetime.now(UTC)
    argo_models = [
        ModelInfo("argo-rec-1", "Argo rec 1", "argo", supports_tools=True, recommended=True),
        ModelInfo("argo-rec-2", "Argo rec 2", "argo", supports_tools=True, recommended=True),
        ModelInfo("argo-new", "Argo new", "argo", supports_tools=True),
        ModelInfo("argo-excluded", "Argo excluded", "argo", supports_tools=True, recommended=False),
        ModelInfo("argo-no-tools-rec", "Argo no tools rec", "argo", recommended=True),
        ModelInfo("argo-no-tools-new", "Argo no tools new", "argo"),
        ModelInfo("ask-rec", "Ask rec", "asksage-openai", supports_tools=True, recommended=True),
    ]
    asksage_models = [
        ModelInfo("ask-new-1", "Ask new 1", "asksage-openai", supports_tools=True),
        ModelInfo("ask-new-2", "Ask new 2", "asksage-anthropic", supports_tools=True),
        ModelInfo("ask-excluded", "Ask excluded", "asksage", supports_tools=True, recommended=False),
    ]
    alcf_models = [
        ModelInfo("sophia-rec", "Sophia rec", "alcf-sophia", cluster="sophia", supports_tools=True,
                  recommended=True),
        ModelInfo("minerva-rec", "Minerva rec", "alcf-minerva", cluster="minerva", supports_tools=True,
                  recommended=True),
        ModelInfo("tara-rec", "Tara rec", "alcf-tara", cluster="tara", supports_tools=True, recommended=True),
        ModelInfo("sophia-new", "Sophia new", "alcf-sophia", cluster="sophia", supports_tools=True),
        ModelInfo("metis-no-tools", "Metis no tools", "alcf-metis", cluster="metis", recommended=True),
    ]
    catalog = Catalog(
        providers={
            "argo": ProviderCatalog(ProviderStatus("argo", True, True, models_count=99), argo_models, now),
            "asksage": ProviderCatalog(status=None, models=asksage_models, refreshed_at=now),
            "alcf": ProviderCatalog(ProviderStatus("alcf", True, True, models_count=99), alcf_models, now),
        },
        refreshed_at=now,
    )
    save_catalog(catalog)
    return catalog


def _overview_card_labels(user, title, *, provider=False):
    from nicegui import ui

    cards = []
    for label in user.find(kind=ui.label).elements:
        if label.text != title:
            continue
        card = next(parent for parent in label.ancestors() if isinstance(parent, ui.card))
        if provider and not isinstance(card.parent_slot.parent, ui.grid):
            continue
        cards.append(card)
    (card,) = cards
    return [element.text for element in card.descendants() if isinstance(element, ui.label)]


@pytest.mark.parametrize(("title", "counts"), [
    ("Argo", "2 recommended · 1 new"),
    ("AskSage", "1 recommended · 2 new"),
    ("ALCF", "3 recommended · 1 new"),
])
async def test_overview_provider_counts(overview_counts_catalog, title, counts):
    async with user_simulation() as user:
        _register_pages()
        await user.open("/")
        labels = _overview_card_labels(user, title, provider=True)
        assert counts in labels
        if title == "AskSage":
            assert any("no cached status" in text for text in labels)


async def test_overview_aggregate_summary_without_saved_totals(overview_counts_catalog):
    import re

    async with user_simulation() as user:
        _register_pages()
        await user.open("/")
        summary = " ".join(_overview_card_labels(user, "What's new"))
        assert re.search(r"\b6\s+recommended\b", summary)
        assert re.search(r"\b4\s+new\b", summary)
        assert "saved" not in summary.lower()


async def test_overview_has_no_models_saved_labels(overview_counts_catalog):
    from nicegui import ui

    async with user_simulation() as user:
        _register_pages()
        await user.open("/")
        assert all("Models saved:" not in label.text for label in user.find(kind=ui.label).elements)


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


async def test_models_free_filter_includes_stale_alcf(cached):
    from nicegui import ui

    async with user_simulation() as user:
        _register_pages()
        await user.open("/models")
        user.find(kind=ui.checkbox, content="Free tier only").click()
        await user.should_see("Showing 1 of 5 models")
        (table,) = user.find(ui.table).elements
        (row,) = table.rows
        assert row["model"] == "sophia/m/rec"
        assert row["price_in"] == row["price_out"] == "free"
        assert "💰" in row["caps"]


async def test_models_compare_and_detail_reference_caveat(cached):
    from nicegui import ui

    async with user_simulation() as user:
        _register_pages()
        await user.open("/models")
        from argopinion.ui.pages import models

        with next(iter(user.find(ui.table).elements)):
            compare_dialog, compare_body = models._build_compare_dialog()
            detail_dialog, detail_body = models._build_detail_dialog()
        model = ModelInfo("free", "Free", "alcf", is_free=True)
        models._fill_compare(compare_body, [model])
        models._open_detail(model, detail_body, detail_dialog)
        labels = [label.text for label in user.find(kind=ui.label).elements]
        assert "INPUT / 1M TOK" in labels
        assert "FREE TIER" in labels
        compare_dialog.close()
        detail_dialog.close()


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


@pytest.mark.parametrize("kind,ok", [("unreachable", True), ("http", False), ("parse", False), ("auth", False)])
def test_connect_alcf_validation_errors(isolated_home, monkeypatch, kind, ok):
    from argopinion.services import connect as svc

    monkeypatch.setattr(svc.secrets, "resolve_token", lambda p: "tok")

    def fail(*args):
        raise ProviderError(kind, "validation failed")

    monkeypatch.setattr(svc.alcf_provider.AlcfProvider, "validate_key", fail)
    result = svc.connect_alcf("sophia")
    assert result.ok is ok
    assert result.reachable is (False if ok else None)
    assert (config.load_settings().alcf_clusters == ["sophia"]) is ok


@pytest.mark.parametrize("kind,ok", [("unreachable", True), ("http", False), ("auth", False)])
def test_connect_argo_validation_errors(isolated_home, monkeypatch, kind, ok):
    from argopinion.services import connect as svc

    def fail(*args):
        raise ProviderError(kind, "validation failed")

    monkeypatch.setattr(svc.argo_provider.ArgoProvider, "validate_key", fail)
    result = svc.connect_argo("user")
    assert result.ok is ok
    assert result.reachable is (False if ok else None)
    assert config.load_settings().argo_username == ("user" if ok else None)
