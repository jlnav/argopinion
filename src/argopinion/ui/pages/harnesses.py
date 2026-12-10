"""Harnesses page — Active Harness Switcher + Sync Center.

Section A (Switcher): point one harness at a backend + model.  [Preview] builds a
dry-run plan and shows the unified diff; [Apply] re-builds a fresh-hash plan in a
worker thread, confirms with the user, then applies it. For Claude Code, models
without ``metadata['anthropic_ok']`` are marked in the picker, flagged with a
warning, and refused by the adapter — there is deliberately no force option here.

Section B (Sync Center): registry list (enable/disable), Scan for new harnesses,
Preview Updates (dry-run diffs), Sync All (two opt-in prune switches, both off by
default) and Undo Last Sync. Sync All is enabled when a cached-catalog preview
with either prune option can change a config. Affected models are reported without
implying they are retained or removed; the diff shows the planned changes. Every mutating action
goes through a confirm dialog; writes record a timestamped ``.bak`` backup.

Nothing on this page hits the network at load time; test calls and catalog refresh
only happen on explicit user clicks.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from nicegui import run, ui

from ...data.catalog import Catalog
from ...harnesses import (
    adapter_names,
    detect_all,
    get_adapter,
    load_registry,
    registry_entry,
    save_registry,
    upsert_entry,
)
from ...harnesses.base import Selection, SyncResult, TestResult
from ...providers.alcf import ALCF_CLUSTERS
from ...services import discovery, propagate
from ...utils.secrets import alcf_token_stored
from ..components.harness_card import harness_card
from ..layout import frame

BACKEND_LABELS = {"argo": "Argo", "asksage": "AskSage", "alcf": "ALCF"}
CLUSTERS = tuple(ALCF_CLUSTERS)
logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- utils

def _fresh_catalog() -> Catalog:
    """Re-read the on-disk catalog cache (never the network)."""
    try:
        return discovery.get_cached_catalog()
    except Exception:  # noqa: BLE001 - a broken cache must not break the page
        return Catalog()


def _enabled_names() -> list[str] | None:
    try:
        return propagate.enabled_harnesses()
    except Exception as exc:  # noqa: BLE001 - e.g. malformed registry TOML
        ui.notify(f"Could not read harness registry: {exc}", type="negative", multi_line=True)
        return None


def _is_anthropic_ok(model: Any) -> bool:
    return bool((getattr(model, "metadata", None) or {}).get("anthropic_ok"))


def _backend_models(catalog: Catalog, backend: str, cluster: str | None) -> list:
    out = []
    for m in catalog.all_models():
        prov = m.provider or ""
        if backend == "alcf":
            if not (prov == "alcf" or prov.startswith("alcf-")):
                continue
            model_cluster = m.cluster or (prov.split("-", 1)[1] if prov.startswith("alcf-") else None)
            if model_cluster != cluster:
                continue
        elif prov.split("-", 1)[0] != backend:
            continue
        out.append(m)
    return out


def offered_models(models: list, harness: str, *, show_all: bool, keep: str | None = None) -> list:
    """Models worth offering for a harness.

    Default = (recommended OR uncurated new arrival) AND tool-capable — the same
    set `models list` and `overview` now show, plus the picker's secondary group.
    New arrivals (``recommended is None``) never become part of a harness's
    auto-sync (``is_syncable_model``) and are not eligible for default
    preselection; they only appear as a secondary, user-visible choice.
    Claude Code additionally needs the Anthropic messages API. ``keep`` (the
    harness's current model) is always included so the picker can show what is
    configured today.
    """
    def ok(m: Any) -> bool:
        if show_all:
            return True
        if m.recommended and m.supports_tools:
            return harness != "claude-code" or _is_anthropic_ok(m)
        if m.recommended is None and m.supports_tools:
            return harness != "claude-code" or _is_anthropic_ok(m)
        return False

    return [m for m in models if ok(m) or (keep is not None and m.id == keep)]


def _sort_models(models: list, harness: str) -> list:
    def _prio(m: Any) -> tuple[int, int]:
        v = getattr(m, "priority", None)
        return (v is None, v if v is not None else 0)

    def _rec_rank(m: Any) -> int:
        if m.recommended is True:
            return 0
        if m.recommended is None:
            return 1
        return 2

    if harness == "claude-code":
        return sorted(models, key=lambda m: (not _is_anthropic_ok(m), _rec_rank(m), not m.supports_tools, _prio(m), m.id))
    return sorted(models, key=lambda m: (_rec_rank(m), not m.supports_tools, _prio(m), m.id))


def _model_label(model: Any, harness: str) -> str:
    if model.recommended is True:
        prefix = "★ "
    elif model.recommended is None:
        prefix = "🆕 "
    else:
        prefix = ""
    tools = "tools" if model.supports_tools else "no tools"
    label = f"{prefix}{model.id} · {tools}"
    if model.recommended is None:
        label += " · new arrival"
    if harness == "claude-code" and not _is_anthropic_ok(model):
        label += " · ⚠ no Anthropic API"
    return label


def _adapter_current(name: str) -> Selection | None:
    try:
        return get_adapter(name).current()
    except Exception:  # noqa: BLE001 - current() is best-effort preselection
        return None


def _changed_line_count(diff: str) -> int:
    return sum(
        1 for line in diff.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


def _diff_block(diff: str) -> None:
    # Never truncate: the confirm dialog applies the full plan, so the preview
    # must show every line that would be written.
    with ui.scroll_area().classes("h-80 w-full border rounded"):
        ui.code(diff, language="diff").classes("w-full text-xs")


def _warning_lines(container, warnings: list[str], removed: list[str]) -> None:
    for warning in warnings:
        with container:
            ui.label(f"⚠ {warning}").classes("text-xs text-orange-9")
    for model_id in removed:
        with container:
            ui.label(f"⚠ {model_id} is outside the sync set; see the diff for planned changes").classes("text-xs text-orange-9")


def _note_lines(container, notes: list[str]) -> None:
    for note in notes or []:
        with container:
            ui.label(f"ℹ {note}").classes("text-xs text-blue-grey-8")


def _plan_summary_line(item) -> str:
    if item.error:
        return "error"
    if item.skipped:
        return "skipped — nothing to add" if getattr(item, "notes", None) else "skipped"
    if not item.diff:
        return "nothing to add" if getattr(item, "notes", None) else "up to date"
    changed = _changed_line_count(item.diff)
    return f"{changed} changed line{'s' if changed != 1 else ''}"


def _test_adapter(name: str) -> TestResult:
    return get_adapter(name).test_call()


async def _write_io_bound(operation: str, callback: Callable[..., Any], *args: Any) -> Any:
    def warn() -> None:
        message = (
            f"{operation} outcome is unknown: it may still be writing or may have written files. "
            "Wait for it to finish and check the files and harness registry before retrying."
        )
        logger.warning(message)
        try:
            ui.notify(message, type="warning", multi_line=True, timeout=0, close_button=True)
        except Exception:
            logger.debug("Could not notify client of unknown %s outcome", operation, exc_info=True)

    try:
        result = await run.io_bound(callback, *args)
    except asyncio.CancelledError:
        warn()
        raise
    if result is None:
        warn()
    return result


def _show_results_dialog(results: list[SyncResult], *, title: str, extra_errors: list[tuple[str, str]] | None = None) -> None:
    """Per-harness outcome list with backup paths and an optional test button."""
    testable = [r for r in results if r.updated]
    with ui.dialog() as dialog, ui.card().classes("w-full max-w-2xl"):
        ui.label(title).classes("text-lg font-semibold")
        for name, error in extra_errors or []:
            with ui.row().classes("items-start gap-2 w-full"):
                ui.icon("error", color="negative")
                with ui.column().classes("gap-0"):
                    ui.label(name).classes("font-semibold")
                    ui.label(error).classes("text-xs text-red-7 whitespace-pre-wrap")
        for result in results:
            with ui.row().classes("items-start gap-2 w-full"):
                if result.error:
                    ui.icon("error", color="negative")
                elif result.updated:
                    ui.icon("check_circle", color="positive")
                else:
                    ui.icon("remove_circle_outline", color="grey")
                with ui.column().classes("gap-0 min-w-0"):
                    ui.label(result.harness).classes("font-semibold")
                    if result.error:
                        ui.label(result.error).classes("text-xs text-red-7 whitespace-pre-wrap")
                    elif result.updated:
                        if result.written_path:
                            ui.label(f"written → {result.written_path}").classes("text-xs text-grey-8 font-mono break-all")
                        if result.backup_path:
                            ui.label(f"backup → {result.backup_path}").classes("text-xs text-grey-8 font-mono break-all")
                        else:
                            ui.label("new file (no previous backup needed)").classes("text-xs text-grey-7")
                    else:
                        ui.label("already up to date — nothing written").classes("text-xs text-grey-7")
        if not results and not extra_errors:
            ui.label("Nothing to apply.").classes("text-sm text-grey-7")

        test_out = ui.column().classes("w-full gap-1")
        with ui.row().classes("w-full items-center justify-end gap-2 pt-2"):
            if testable:
                test_names = [r.harness for r in testable]

                async def run_tests(btn: ui.button) -> None:
                    btn.disable()
                    for name in test_names:
                        with test_out:
                            placeholder = ui.row().classes("items-center gap-2")
                            with placeholder:
                                ui.spinner(size="sm")
                                ui.label(f"testing {name}…").classes("text-xs text-grey-7")
                        try:
                            res = await run.io_bound(_test_adapter, name)
                        except Exception as exc:  # noqa: BLE001 - test must never crash the dialog
                            placeholder.delete()
                            with test_out:
                                ui.label(f"✗ {name}: {exc}").classes("text-xs text-red-7")
                            continue
                        placeholder.delete()
                        if res is None:
                            btn.enable()
                            return
                        with test_out:
                            latency = f" {res.latency_ms:.0f} ms" if res.latency_ms is not None else ""
                            if res.ok:
                                lines = (res.detail or "").strip().splitlines()
                                detail = lines[0][:160] if lines else "ok"
                                ui.label(f"✓ {name}{latency} — {detail}").classes("text-xs text-green-8")
                            else:
                                ui.label(f"✗ {name}{latency} — {res.detail}").classes("text-xs text-red-7 whitespace-pre-wrap")

                test_btn = ui.button("Test after sync", icon="play_arrow").props("flat color=primary")
                test_btn.on_click(lambda: run_tests(test_btn))
            ui.button("Close", on_click=dialog.close).props("flat")
    dialog.open()


# --------------------------------------------------------------- section A

def _switcher_section(catalog: Catalog, refresh_holder: dict) -> None:
    with ui.card().classes("w-full"):
        ui.label("Default Model Switcher").classes("text-lg font-semibold")
        ui.label(
            "Point one harness at a backend + model. Changes are first previewed. Selected model also used to test connections."
        ).classes("text-sm text-grey-7")

        with ui.row().classes("w-full flex-wrap items-end gap-4"):
            harness_sel = ui.select(adapter_names(), value="claude-code", label="Harness").classes("w-44")
            backend_sel = ui.select(list(BACKEND_LABELS), value="argo", label="Backend").classes("w-40")
            cluster_sel = ui.select(list(CLUSTERS), value=CLUSTERS[0], label="Cluster").classes("w-40")
            model_sel = ui.select({}, label="Model", with_input=True).classes("grow min-w-64")
        show_all_sw = ui.switch("Show non-recommended / incompatible models", value=False)

        alcf_hint = ui.label(
            "ALCF is not authenticated on this machine — run `alcf-tokens login inference` in a terminal "
            "(then `alcf-tokens test-token inference` to verify), then reload this page. "
            "Applying a config now would produce a harness that fails at call time."
        ).classes("text-xs text-amber-9 bg-amber-1 px-3 py-2 rounded border border-amber-4 w-full")
        alcf_hint.set_visibility(False)

        warning = ui.label("").classes("text-sm text-orange-9")
        warning.set_visibility(False)
        if not catalog.all_models():
            ui.label("Cached catalog is empty — refresh the catalog from the header before applying.").classes(
                "text-sm text-orange-9"
            )
        ui.label(
            "Showing recommended + new arrivals (Claude Code: also Anthropic-API compatible). "
            "★ recommended · 🆕 new arrival · ⚠ = no Anthropic API · toggle below to show deprecated"
        ).classes("text-xs text-grey-6")

        def current_cluster() -> str | None:
            return cluster_sel.value if backend_sel.value == "alcf" else None

        def resolve_model(model_id: str | None):
            if not model_id:
                return None
            return next(
                (m for m in _backend_models(catalog, backend_sel.value, current_cluster()) if m.id == model_id),
                None,
            )

        def update_warning() -> None:
            show = False
            if harness_sel.value == "claude-code" and model_sel.value:
                model = resolve_model(model_sel.value)
                if model is None or not _is_anthropic_ok(model):
                    warning.set_text(
                        f"⚠ {model_sel.value} does not support the Anthropic messages API "
                        "(anthropic_ok missing in catalog). Claude Code will refuse it."
                    )
                    show = True
            warning.set_visibility(show)

        def refresh_models(keep: str | None = None) -> None:
            harness = harness_sel.value
            pool = _backend_models(catalog, backend_sel.value, current_cluster())
            current = _adapter_current(harness)
            keep_id = current.model if current and current.backend == backend_sel.value else None
            models = _sort_models(offered_models(pool, harness, show_all=show_all_sw.value, keep=keep_id), harness)
            options = {m.id: _model_label(m, harness) for m in models}
            wanted = keep if keep is not None else model_sel.value
            if wanted not in options:
                wanted = models[0].id if models else None
            model_sel.set_options(options, value=wanted)
            update_warning()

        def update_alcf_hint() -> None:
            alcf_hint.set_visibility(backend_sel.value == "alcf" and alcf_token_stored() is False)

        def on_backend_change() -> None:
            cluster_sel.set_visibility(backend_sel.value == "alcf")
            update_alcf_hint()
            refresh_models()

        def on_cluster_change() -> None:
            refresh_models()

        def on_harness_change() -> None:
            current = _adapter_current(harness_sel.value)
            if current and current.backend in BACKEND_LABELS:
                backend_sel.set_value(current.backend)  # fires on_backend_change → refresh
                cluster_sel.set_visibility(current.backend == "alcf")
                if current.backend == "alcf" and current.cluster in CLUSTERS:
                    cluster_sel.set_value(current.cluster)  # fires on_cluster_change → refresh
                refresh_models(keep=current.model or None)
            else:
                on_backend_change()

        update_alcf_hint()
        harness_sel.on_value_change(lambda _e: on_harness_change())
        backend_sel.on_value_change(lambda _e: on_backend_change())
        cluster_sel.on_value_change(lambda _e: on_cluster_change())
        model_sel.on_value_change(lambda _e: update_warning())
        show_all_sw.on_value_change(lambda _e: refresh_models())

        def selection() -> Selection | None:
            if not model_sel.value:
                return None
            return Selection(backend=backend_sel.value, model=model_sel.value, cluster=current_cluster())

        async def on_preview() -> None:
            sel = selection()
            if sel is None:
                ui.notify("Select a model first (is the catalog empty?)", type="warning")
                return
            harness = harness_sel.value
            plan = await run.io_bound(lambda: propagate.build_plan([harness], sel, catalog=_fresh_catalog()))
            if plan is None:
                return
            item = plan.items[0] if plan.items else None
            with ui.dialog() as dialog, ui.card().classes("w-full max-w-4xl"):
                ui.label(f"Preview — {harness}").classes("text-lg font-semibold")
                ui.label(f"{sel.backend}{'/' + sel.cluster if sel.cluster else ''} · {sel.model}").classes(
                    "text-xs text-grey-7"
                )
                if item is None:
                    ui.label("No plan produced.").classes("text-sm text-grey-7")
                elif item.error:
                    ui.label("Cannot be applied:").classes("text-sm font-semibold text-red-7")
                    ui.label(item.error).classes("text-xs text-red-7 whitespace-pre-wrap font-mono")
                elif item.skipped:
                    ui.label(item.skipped).classes("text-sm text-grey-8")
                    _note_lines(ui.column().classes("w-full gap-1"), item.notes)
                elif item.diff:
                    _diff_block(item.diff)
                    warn_box = ui.column().classes("w-full gap-1")
                    _warning_lines(warn_box, item.warnings, item.removed)
                    _note_lines(warn_box, item.notes)
                else:
                    ui.label(
                        "Nothing would change." if item.notes else "Already up to date — nothing would change."
                    ).classes("text-sm text-green-8")
                    warn_box = ui.column().classes("w-full gap-1")
                    _warning_lines(warn_box, item.warnings, item.removed)
                    _note_lines(warn_box, item.notes)
                with ui.row().classes("w-full justify-end"):
                    ui.button("Close", on_click=dialog.close).props("flat")
            dialog.open()

        async def on_apply() -> None:
            sel = selection()
            if sel is None:
                ui.notify("Select a model first (is the catalog empty?)", type="warning")
                return
            harness = harness_sel.value
            # First pass: build the plan to show the user exactly what will happen.
            plan = await run.io_bound(lambda: propagate.build_plan([harness], sel, catalog=_fresh_catalog()))
            if plan is None:
                return
            item = plan.items[0] if plan.items else None
            if item is None:
                ui.notify("No plan produced.", type="negative")
                return
            if item.error:
                with ui.dialog() as dialog, ui.card().classes("w-full max-w-lg"):
                    ui.label("Cannot apply").classes("text-lg font-semibold text-red-7")
                    ui.label(item.error).classes("text-sm text-red-7 whitespace-pre-wrap font-mono")
                    with ui.row().classes("w-full justify-end"):
                        ui.button("Close", on_click=dialog.close).props("flat")
                dialog.open()
                return
            if item.skipped:
                ui.notify(item.skipped, type="info")
                return
            if not item.diff:
                ui.notify(f"{harness} already points at {sel.model} — nothing to do.", type="info")
                return

            with ui.dialog() as dialog, ui.card().classes("w-full max-w-4xl"):
                ui.label(f"Apply to {harness}?").classes("text-lg font-semibold")
                ui.label(
                    f"{sel.backend}{'/' + sel.cluster if sel.cluster else ''} · {sel.model} — "
                    "a timestamped .bak backup is written before any change."
                ).classes("text-xs text-grey-7")
                _diff_block(item.diff)

                async def confirm() -> None:
                    dialog.close()
                    # Apply the very plan whose diff was shown: its recorded file hashes make
                    # apply() refuse (instead of writing something unseen) if a config changed meanwhile.
                    results = await _write_io_bound("Apply", propagate.apply, plan)
                    if results is None:
                        return
                    _show_results_dialog(results, title=f"Apply — {harness}")
                    refresh = refresh_holder.get("render")
                    if refresh is not None:
                        refresh()

                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button("Cancel", on_click=dialog.close).props("flat")
                    apply_btn = ui.button("Apply changes", icon="save", color="primary")
                    apply_btn.on_click(confirm)
            dialog.open()

        with ui.row().classes("gap-2"):
            ui.button("Preview", icon="visibility", on_click=on_preview).props("outline")
            ui.button("Apply", icon="save", color="primary", on_click=on_apply)

        cluster_sel.set_visibility(backend_sel.value == "alcf")
        on_harness_change()


# ---------------------------------------------------------- section B

def _sync_center_section(refresh_holder: dict) -> None:
    availability_generation = {"value": 0}

    def schedule_sync_check() -> None:
        availability_generation["value"] += 1
        generation = availability_generation["value"]
        sync_btn.disable()
        sync_status.set_text("Checking for sync changes…")

        async def check() -> None:
            if generation != availability_generation["value"]:
                return
            names = _enabled_names()
            if names is None:
                sync_status.set_text("Could not read the registry; fix it and use Preview Updates to recheck.")
                return
            if not names:
                sync_status.set_text("No enabled harnesses — enable some above or run Scan first.")
                return
            fresh = _fresh_catalog()
            try:
                plan = await run.io_bound(
                    lambda: propagate.build_plan(
                        names, catalog=fresh, prune=True, prune_nonrecommended=True, dry_run=True
                    )
                )
            except Exception as exc:  # noqa: BLE001
                if generation == availability_generation["value"]:
                    sync_status.set_text(f"Could not check sync changes: {exc}. Use Preview Updates to retry.")
                return
            if generation != availability_generation["value"]:
                return
            if plan is None:
                sync_status.set_text("Sync check interrupted. Use Preview Updates to recheck.")
                return
            errors = [item.name for item in plan.items if item.error]
            sync_btn.set_enabled(plan.has_changes)
            if errors:
                sync_status.set_text(f"Could not check {', '.join(errors)}; use Preview Updates for details.")
            elif plan.has_changes:
                sync_status.set_text("Changes are available, possibly with prune options enabled.")
            else:
                sync_status.set_text("No sync changes available. Use Preview Updates for details or to recheck.")

        ui.timer(0.01, check, once=True)

    def render_registry() -> None:
        schedule_sync_check()
        registry_box.clear()
        with registry_box:
            try:
                registry = load_registry()
            except ValueError as exc:
                ui.label(f"⚠ {exc}").classes("text-sm text-red-7 whitespace-pre-wrap")
                ui.label("Fix or remove the registry file, then rescan.").classes("text-xs text-grey-7")
                return
            entries = registry.get("harnesses", [])
            if not entries:
                with ui.card().classes("w-full items-center gap-2 p-6"):
                    ui.icon("sync_disabled", size="32px").classes("text-grey-5")
                    ui.label("No harnesses registered yet").classes("font-medium text-grey-8")
                    ui.label("Run a scan to detect installed harnesses, or add them from the CLI:").classes(
                        "text-sm text-grey-7"
                    )
                    ui.label("argopinion harnesses scan").classes("font-mono text-xs px-2 py-1 rounded border")
                return
            try:
                statuses = {s.name: s for s in detect_all()}
            except Exception:  # noqa: BLE001 - detection is best-effort for the dots
                statuses = {}

            def make_toggle(name: str):
                def toggle(value: bool) -> None:
                    try:
                        registry = load_registry()
                        entry = registry_entry(registry, name)
                        if entry is None:
                            upsert_entry(registry, name, enabled=value)
                        else:
                            entry["enabled"] = value
                        save_registry(registry)
                        schedule_sync_check()
                        ui.notify(f"{name} {'enabled' if value else 'disabled'}", type="positive")
                    except Exception as exc:  # noqa: BLE001
                        ui.notify(f"Could not update registry: {exc}", type="negative", multi_line=True)
                return toggle

            def make_test(name: str):
                async def do_test(btn: ui.button) -> None:
                    btn.disable()
                    try:
                        res = await run.io_bound(_test_adapter, name)
                    except Exception as exc:  # noqa: BLE001
                        ui.notify(f"{name}: test failed: {exc}", type="negative", multi_line=True)
                    else:
                        if res is None:
                            return
                        latency = f" {res.latency_ms:.0f} ms" if res.latency_ms is not None else ""
                        if res.ok:
                            lines = (res.detail or "").strip().splitlines()
                            detail = lines[0][:160] if lines else "ok"
                            ui.notify(f"✓ {name}{latency} — {detail}", type="positive", multi_line=True)
                        else:
                            ui.notify(f"✗ {name}{latency} — {res.detail}", type="negative", multi_line=True)
                    finally:
                        btn.enable()
                return do_test

            for entry in entries:
                name = entry.get("name") or "?"
                status = statuses.get(name)
                paths = entry.get("config_paths") or ([str(p) for p in status.config_paths] if status else [])
                harness_card(
                    name,
                    installed=(status.installed if status else None),
                    error=(status.error if status else None),
                    config_paths=paths,
                    last_sync=entry.get("last_sync"),
                    last_backup=entry.get("last_backup"),
                    enabled=bool(entry.get("enabled")),
                    on_toggle=make_toggle(name),
                    actions=partial(_registry_card_actions, name, make_test),
                )

    def _registry_card_actions(name: str, make_test: Callable[[str], Callable[[ui.button], Awaitable[None]]]) -> None:
        btn = ui.button("Test", icon="play_arrow").props("flat dense")
        btn.on_click(lambda: make_test(name)(btn))

    async def on_scan() -> None:
        btn = scan_btn
        btn.props("loading")
        try:
            statuses = await run.io_bound(detect_all)
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Scan failed: {exc}", type="negative")
            return
        finally:
            btn.props(remove="loading")
        if statuses is None:
            return
        try:
            registry = load_registry()
            existing = {e.get("name"): e for e in registry.get("harnesses", [])}
        except ValueError:
            existing = {}

        rows: dict[str, Any] = {}
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-2xl"):
            ui.label("Scan for Harnesses").classes("text-lg font-semibold")
            ui.label(
                "Detected installs on this machine."
            ).classes("text-s text-grey-7")
            ui.label("Config files are *always* backed up before modifying.").classes("text-s text-green-7")
            for st in statuses:
                entry = existing.get(st.name)
                default_on = bool(entry.get("enabled")) if entry else bool(st.installed)
                with ui.row().classes("w-full items-center gap-3 border-b py-2 no-wrap"):
                    cb = ui.checkbox(value=default_on)
                    cb.set_enabled(bool(st.installed) or entry is not None)
                    rows[st.name] = cb
                    with ui.column().classes("gap-0 min-w-0"):
                        ui.label(st.name).classes("font-medium")
                        if st.error:
                            ui.label(f"error: {st.error}").classes("text-xs text-red-7 whitespace-pre-wrap")
                        elif st.installed:
                            state = "installed" + (" (config present)" if st.config_exists else " (no config yet)")
                            ui.label(state).classes("text-xs text-grey-7")
                        else:
                            ui.label("not found").classes("text-xs text-grey-6")
                        if st.config_paths:
                            ui.label(str(st.config_paths[0])).classes("text-xs text-grey-6 font-mono truncate")
                        if entry is not None:
                            ui.label("already in registry — only enabled flag + paths will be updated").classes(
                                "text-xs text-blue-8"
                            )

            def save() -> None:
                try:
                    registry = load_registry()
                except ValueError as exc:
                    ui.notify(str(exc), type="negative", multi_line=True)
                    return
                changed = 0
                for name, cb in rows.items():
                    if cb.value:
                        st = next(s for s in statuses if s.name == name)
                        upsert_entry(registry, name, enabled=True, config_paths=st.config_paths)
                        changed += 1
                    else:
                        entry = registry_entry(registry, name)
                        if entry is not None and entry.get("enabled"):
                            entry["enabled"] = False
                            changed += 1
                try:
                    save_registry(registry)
                except Exception as exc:  # noqa: BLE001
                    ui.notify(f"Could not save registry: {exc}", type="negative", multi_line=True)
                    return
                dialog.close()
                ui.notify(f"Registry updated ({changed} entr{'y' if changed == 1 else 'ies'}).", type="positive")
                render_registry()

            with ui.row().classes("w-full justify-end gap-2 pt-2"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Save", icon="save", on_click=save).props("color=primary")
        dialog.open()

    async def on_check_updates() -> None:
        schedule_sync_check()
        names = _enabled_names()
        if names is None:
            return
        if not names:
            ui.notify("No enabled harnesses — enable some above or run Scan first.", type="info")
            return
        fresh = _fresh_catalog()
        plan = await run.io_bound(lambda: propagate.build_plan(names, catalog=fresh, dry_run=True))
        if plan is None:
            return
        currents: dict[str, Selection | None] = {}
        for item in plan.items:
            if item.adapter is not None:
                try:
                    currents[item.name] = item.adapter.current()
                except Exception:  # noqa: BLE001
                    currents[item.name] = None
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-4xl"):
            ui.label("Preview Updates").classes("text-lg font-semibold")
            ui.label("Dry run — nothing is written.").classes("text-xs text-grey-7")
            for item in plan.items:
                summary = _plan_summary_line(item)
                icon = "error" if item.error else ("remove_circle_outline" if item.skipped else ("check_circle" if not item.diff else "sync"))
                with ui.expansion(f"{item.name} — {summary}", icon=icon).classes("w-full"):
                    current = currents.get(item.name)
                    if current is not None:
                        where = f"{current.backend}{'/' + current.cluster if current.cluster else ''}"
                        ui.label(f"current: {where} · {current.model or '?'}").classes("text-xs text-grey-7")
                    if item.error:
                        ui.label(item.error).classes("text-xs text-red-7 whitespace-pre-wrap font-mono")
                    elif item.skipped:
                        ui.label(item.skipped).classes("text-xs text-grey-8")
                        _note_lines(ui.column().classes("w-full gap-1"), item.notes)
                    elif item.diff:
                        _diff_block(item.diff)
                        warn_box = ui.column().classes("w-full gap-1")
                        _warning_lines(warn_box, item.warnings, item.removed)
                        _note_lines(warn_box, item.notes)
                    else:
                        ui.label("✓ nothing to add" if item.notes else "✓ up to date").classes("text-sm text-green-8")
                        warn_box = ui.column().classes("w-full gap-1")
                        _warning_lines(warn_box, item.warnings, item.removed)
                        _note_lines(warn_box, item.notes)
            with ui.row().classes("w-full justify-end"):
                ui.button("Close", on_click=dialog.close).props("flat")
        dialog.open()

    async def on_sync_all() -> None:
        names = _enabled_names()
        if names is None:
            return
        if not names:
            ui.notify("No enabled harnesses — enable some above or run Scan first.", type="info")
            return
        fresh = _fresh_catalog()
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-3xl"):
            ui.label("Sync All").classes("text-lg font-semibold")
            ui.label(f"Enabled harnesses: {', '.join(names)}").classes("text-sm text-grey-8")
            prune_cb = ui.checkbox("prune models no longer offered", value=False)
            prune_nr_cb = ui.checkbox(
                "prune non-recommended/non-tool-capable managed models", value=False
            )
            ui.label("Preview (dry run) — updates when the prune options change:").classes(
                "text-xs uppercase text-grey-6 pt-2"
            )
            preview_box = ui.column().classes("w-full gap-2")
            gen = {"value": 0}
            shown: dict[str, Any] = {"plan": None}

            async def refresh_preview() -> None:
                gen["value"] += 1
                current = gen["value"]
                shown["plan"] = None
                apply_btn.disable()  # never allow applying a plan the user has not seen
                catalog_snapshot = fresh
                prune = prune_cb.value
                prune_nonrecommended = prune_nr_cb.value
                plan = await run.io_bound(
                    lambda: propagate.build_plan(
                        names,
                        catalog=catalog_snapshot,
                        prune=prune,
                        prune_nonrecommended=prune_nonrecommended,
                    )
                )
                if plan is None or current != gen["value"]:
                    return
                shown["plan"] = plan
                apply_btn.set_enabled(plan.has_changes)
                preview_box.clear()
                with preview_box:
                    for item in plan.items:
                        if item.error:
                            ui.label(f"✗ {item.name}: {item.error}").classes(
                                "text-xs text-red-7 whitespace-pre-wrap font-mono"
                            )
                        elif item.skipped:
                            ui.label(f"– {item.name}: {item.skipped}").classes("text-xs text-grey-7")
                            _note_lines(ui.column().classes("w-full gap-1"), item.notes)
                        elif item.diff:
                            with ui.expansion(
                                f"{item.name} — {_plan_summary_line(item)}", icon="sync"
                            ).classes("w-full"):
                                _diff_block(item.diff)
                            warn_box = ui.column().classes("w-full gap-1")
                            _warning_lines(warn_box, item.warnings, item.removed)
                            _note_lines(warn_box, item.notes)
                        else:
                            ui.label(
                                f"✓ {item.name}: {'nothing to add' if item.notes else 'up to date'}"
                            ).classes("text-xs text-green-8")
                            warn_box = ui.column().classes("w-full gap-1")
                            _warning_lines(warn_box, item.warnings, item.removed)
                            _note_lines(warn_box, item.notes)

            prune_cb.on_value_change(lambda _e: refresh_preview())
            prune_nr_cb.on_value_change(lambda _e: refresh_preview())

            ui.label(
                "Each written file is backed up first (<name>.bak.<timestamp>). After sync you can undo everything with “Undo Last Sync”."
            ).classes("text-xs text-grey-7")

            async def confirm() -> None:
                plan = shown["plan"]
                if plan is None:
                    ui.notify("Preview is still loading — try again in a moment.", type="warning")
                    return
                dialog.close()
                failed = [(item.name, item.error) for item in plan.items if item.error]
                results = await _write_io_bound("Sync", propagate.apply, plan)
                if results is None:
                    return
                _show_results_dialog(results, title="Sync results", extra_errors=failed)
                render_registry()

            with ui.row().classes("w-full justify-end gap-2 pt-2"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                apply_btn = ui.button("Sync now", icon="sync", color="primary")
                apply_btn.disable()
                apply_btn.on_click(confirm)
        dialog.open()
        await refresh_preview()

    async def on_undo() -> None:
        try:
            registry = await run.io_bound(load_registry)
        except Exception as exc:  # noqa: BLE001 - malformed registry
            ui.notify(f"Could not read registry: {exc}", type="negative", multi_line=True)
            return
        if registry is None:
            return
        history = [h for h in (registry.get("history") or []) if isinstance(h, dict) and h.get("harness")]
        if history:
            last_batch = history[-1].get("batch")
            names = [h.get("harness", "?") for h in history if h.get("batch") == last_batch]
        else:
            names = list(registry.get(propagate.BATCH_KEY) or [])
        if not names:
            ui.notify("Nothing to undo — no previous sync is recorded.", type="info")
            return
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-md"):
            ui.label("Undo last sync?").classes("text-lg font-semibold")
            ui.label(
                f"Restore the previous config for: {', '.join(names)}. "
                "A safety copy of the current files is kept before restoring."
            ).classes("text-sm text-grey-8")

            async def confirm() -> None:
                dialog.close()
                results = await _write_io_bound("Undo", propagate.undo_last_sync)
                if results is None:
                    return
                with ui.dialog() as result_dialog, ui.card().classes("w-full max-w-2xl"):
                    ui.label("Undo results").classes("text-lg font-semibold")
                    for name, path, message in results:
                        ok = path is not None
                        with ui.row().classes("items-start gap-2 w-full"):
                            ui.icon("check_circle" if ok else "error", color="positive" if ok else "negative")
                            with ui.column().classes("gap-0 min-w-0"):
                                ui.label(name).classes("font-semibold")
                                ui.label(message).classes("text-xs text-grey-8 whitespace-pre-wrap font-mono")
                    if not results:
                        ui.label("Nothing was restored.").classes("text-sm text-grey-7")
                    with ui.row().classes("w-full justify-end"):
                        ui.button("Close", on_click=result_dialog.close).props("flat")
                result_dialog.open()
                render_registry()

            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                undo_btn = ui.button("Restore backup", icon="undo", color="warning")
                undo_btn.on_click(confirm)
        dialog.open()

    with ui.card().classes("w-full"):
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            ui.label("Sync Center").classes("text-lg font-semibold")
            ui.space()
            scan_btn = ui.button("Scan for Harnesses", icon="manage_search", on_click=on_scan).props("flat")
            ui.button("Preview Updates", icon="difference", on_click=on_check_updates).props("flat")
            sync_btn = ui.button("Sync All", icon="sync", on_click=on_sync_all).props("flat color=primary")
            sync_btn.disable()
            ui.button("Undo Last Sync", icon="undo", on_click=on_undo).props("flat color=warning")
        ui.label(
            "Checked harnesses are included in Sync All; "
            "every write keeps a timestamped backup."
        ).classes("text-s text-grey-7")
        sync_status = ui.label("Checking for sync changes…").classes("text-xs text-grey-7")
        registry_box = ui.column().classes("w-full gap-3")

    refresh_holder["render"] = render_registry
    render_registry()


# ----------------------------------------------------------------- page

@ui.page("/harnesses")
def harnesses_page() -> None:
    catalog = _fresh_catalog()
    with frame("Harnesses", active="harnesses"):
        refresh_holder: dict = {}
        _sync_center_section(refresh_holder)
        _switcher_section(catalog, refresh_holder)
