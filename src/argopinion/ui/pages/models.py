"""Models page — browse, filter, and compare the aggregated model catalog.

Loads the cached catalog once per page load (never the network); the page-local
Refresh button (or the one in the header) re-fetches via ``discovery.refresh_all``
in a worker thread and rebuilds the table in place. ALCF on-prem models are free;
other prices are verified BenchLM references, not provider charges.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from nicegui import run, ui

from ...services import discovery
from ..components import model_card
from ..components.model_card import (
    BACKEND_OPTIONS,
    MAX_COMPARE,
    PAGE_SIZE,
    SORT_OPTIONS,
)
from ..format import PRICE_CAVEAT, catalog_model_label
from ..layout import frame

TABLE_COLUMNS = [
    {"name": "model", "label": "Model", "field": "model", "align": "left"},
    {"name": "backend", "label": "Backend", "field": "backend", "align": "center"},
    {"name": "context", "label": "Context", "field": "context", "align": "right"},
    {"name": "caps", "label": "Caps", "field": "caps", "align": "center"},
    {"name": "price_in", "label": "$ In /1M", "field": "price_in", "align": "right"},
    {"name": "price_out", "label": "$ Out /1M", "field": "price_out", "align": "right"},
    {"name": "score", "label": "BenchLM", "field": "score", "align": "right"},
    {"name": "rec", "label": "★", "field": "rec", "align": "center"},
]


def _fmt_refreshed(ts: datetime | None) -> str:
    if ts is None:
        return "unknown"
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _load_state(state: dict[str, Any], catalog: Any) -> None:
    models = catalog.all_models() if catalog is not None else []
    state["models"] = models
    state["by_key"] = {model_card.model_key(m): m for m in models}
    state["refreshed_at"] = getattr(catalog, "refreshed_at", None) if catalog is not None else None
    state["selected"] = {}


@ui.page("/models")
def models_page() -> None:
    with frame("Models", active="models"):
        state: dict[str, Any] = {
            "models": [],
            "by_key": {},
            "refreshed_at": None,
            "load_error": None,
            "query": "",
            "backend": "all",
            "sort": "strongest",
            "show_all": False,
            "include_non_tools": False,
            "free_only": False,
            "selected": {},  # row key -> row dict, insertion ordered
            "refresh_btn": None,
        }
        try:
            catalog = discovery.get_cached_catalog()
            _load_state(state, catalog)
        except Exception as exc:  # noqa: BLE001 - a broken cache must not break the page
            state["load_error"] = str(exc)
            _load_state(state, None)

        compare_dialog, compare_body = _build_compare_dialog()
        detail_dialog, detail_body = _build_detail_dialog()
        content = ui.column().classes("w-full gap-4")

        async def refresh() -> None:
            btn = state.get("refresh_btn")
            if btn is not None:
                btn.props("loading")
            try:
                result = await run.io_bound(discovery.refresh_all, force=True)
            except Exception as exc:  # noqa: BLE001 - surface, never crash the page
                ui.notify(f"Refresh failed: {exc}", type="negative", multi_line=True)
                return
            finally:
                if btn is not None:
                    btn.props(remove="loading")
            if result is None:
                return
            new_catalog, diff = result
            _load_state(state, new_catalog)
            parts = []
            if diff.added:
                parts.append(f"{len(diff.added)} added")
            if diff.removed:
                parts.append(f"{len(diff.removed)} removed")
            if diff.changed:
                parts.append(f"{len(diff.changed)} changed")
            ui.notify(
                "Catalog refreshed" + (f" ({', '.join(parts)})" if parts else " (no changes)"),
                type="positive",
            )
            rebuild()

        def rebuild() -> None:
            content.clear()
            with content:
                if state["models"]:
                    _render_browser(state, refresh, compare_dialog, detail_dialog, compare_body, detail_body)
                else:
                    _render_empty_state(state, refresh)

        rebuild()


RefreshFn = Callable[[], Awaitable[None]]


def _render_empty_state(state: dict[str, Any], refresh: RefreshFn) -> None:
    with ui.column().classes(
        "w-full items-center gap-3 rounded-lg border border-dashed border-grey-5 p-10 text-center"
    ):
        ui.icon("table_view", size="48px").classes("text-grey-5")
        ui.label("No models saved yet").classes("text-xl font-semibold")
        ui.label(
            "The local catalog is empty, so there is nothing to show yet. Fetch it once, then come back:"
        ).classes("text-grey-7")
        ui.code("argopinion models list --refresh", language="bash")
        ui.label("Or press the Refresh button in the top-right header — or this one:").classes("text-grey-7")
        ui.button("Refresh catalog now", icon="refresh", on_click=refresh).props("unelevated color=primary")
        if state.get("load_error"):
            ui.label(f"Last attempt failed: {state['load_error']}").classes("text-xs text-negative")


def _render_browser(
    state: dict[str, Any],
    refresh: RefreshFn,
    compare_dialog: ui.dialog,
    detail_dialog: ui.dialog,
    compare_body: ui.column,
    detail_body: ui.column,
) -> None:
    with ui.row().classes("w-full items-center justify-between gap-4 flex-wrap"):
        ui.label(
            f"{len(state['models'])} models saved · refreshed {_fmt_refreshed(state['refreshed_at'])}"
        ).classes("text-sm text-grey-7")
        refresh_btn = ui.button("Refresh", icon="refresh", on_click=refresh).props("flat dense no-caps")
        state["refresh_btn"] = refresh_btn

    with ui.row().classes("w-full items-end gap-4 flex-wrap"):
        search = (
            ui.input(placeholder="Search id, name, or provider…")
            .props("dense clearable debounce=200 outlined")
            .classes("w-72")
        )
        backend = ui.select(
            options=dict(BACKEND_OPTIONS), value=state["backend"], label="Backend"
        ).props("dense outlined").classes("w-44")
        sort = ui.select(
            options=dict(SORT_OPTIONS), value=state["sort"], label="Sort by"
        ).props("dense outlined").classes("w-60")
        show_all = ui.switch("Show all models (incl. non-recommended)", value=state["show_all"])
        include_non_tools = ui.switch(
            "Include non-tool models (only meaningful with 'Show all models')",
            value=state["include_non_tools"],
        )
        free_only = ui.checkbox("Free tier only", value=state["free_only"])

    columns = [dict(col) for col in TABLE_COLUMNS]
    table = ui.table(
        columns=columns,
        rows=[],
        row_key="key",
        selection="multiple",
        pagination=PAGE_SIZE,
    ).classes("w-full")
    table.add_slot(
        "body-cell-backend",
        '<q-td :props="props"><q-badge :color="props.row.backend_color" '
        ':title="\'Backend: \' + props.row.backend">{{ props.row.backend }}</q-badge></q-td>',
    )
    table.add_slot(
        "body-cell-caps",
        '<q-td :props="props"><span class="whitespace-nowrap" :title="props.row.caps_title">'
        "{{ props.row.caps }}</span></q-td>",
    )
    table.add_slot(
        "body-cell-rec",
        '<q-td :props="props"><span :title="props.row.rec_title">{{ props.row.rec }}</span></q-td>',
    )

    empty_hint = ui.label(
        "No models match the current filters — try clearing the search or enabling 'Show all models'."
    ).classes("text-sm text-grey-6")
    empty_hint.set_visibility(False)

    with ui.row().classes("w-full items-center justify-between gap-4 flex-wrap"):
        count_label = ui.label("").classes("text-sm text-grey-7")
        with ui.row().classes("items-center gap-3"):
            selected_label = ui.label(f"0/{MAX_COMPARE} selected").classes("text-sm text-grey-7")
            compare_btn = ui.button(f"Compare (0/{MAX_COMPARE})", icon="compare_arrows").props("unelevated")

    ui.label(
        "★ recommended · 🆕 new arrival (not yet curated) · 🛠 tools · 👁 vision · 💰 Free tier · "
        "BenchLM score = BenchLM.ai index (CC BY-NC 4.0, benchlm.ai) · "
        "click a row for details & curation. " + PRICE_CAVEAT
    ).classes("text-xs text-grey-6")

    def apply_filters() -> None:
        filtered = model_card.filter_models(
            state["models"],
            query=state["query"],
            backend=state["backend"],
            show_all=state["show_all"],
            include_non_tools=state["include_non_tools"],
            free_only=state["free_only"],
        )
        ordered = model_card.sort_models(filtered, state["sort"])
        rows = [model_card.table_row(m) for m in ordered]
        table.rows = rows
        table.pagination = {"rowsPerPage": PAGE_SIZE, "page": 1}
        # Keep only selections that are still visible.
        visible = {row["key"] for row in rows}
        pruned = {k: v for k, v in state["selected"].items() if k in visible}
        state["selected"] = pruned
        table.selected = list(pruned.values())
        count_label.set_text(f"Showing {len(rows)} of {len(state['models'])} models")
        _update_selection_ui(state, selected_label, compare_btn)
        empty_hint.set_visibility(not rows)

    def _on_search(event: Any) -> None:
        state["query"] = event.value or ""
        apply_filters()

    def _on_backend(event: Any) -> None:
        state["backend"] = event.value or "all"
        apply_filters()

    def _on_sort(event: Any) -> None:
        state["sort"] = event.value or "strongest"
        apply_filters()

    def _on_show_all(event: Any) -> None:
        state["show_all"] = bool(event.value)
        apply_filters()

    def _on_non_tools(event: Any) -> None:
        state["include_non_tools"] = bool(event.value)
        apply_filters()

    def _on_free_only(event: Any) -> None:
        state["free_only"] = bool(event.value)
        apply_filters()

    def _on_select(event: Any) -> None:
        selection = list(event.selection)
        if len(selection) > MAX_COMPARE:
            ui.notify(
                f"Select at most {MAX_COMPARE} models — keeping the first {MAX_COMPARE}.",
                type="warning",
            )
            selection = selection[:MAX_COMPARE]
            table.selected = selection
        state["selected"] = {row["key"]: row for row in selection}
        _update_selection_ui(state, selected_label, compare_btn)

    def _on_row_click(event: Any) -> None:
        row = event.args if isinstance(event.args, dict) else {}
        model = state["by_key"].get(row.get("key", ""))
        if model is not None:
            _open_detail(model, detail_body, detail_dialog, on_curated_change=apply_filters)

    def _open_compare() -> None:
        picked = list(state["selected"].values())[:MAX_COMPARE]
        models = [state["by_key"][row["key"]] for row in picked if row["key"] in state["by_key"]]
        if len(models) < 2:
            ui.notify("Select at least 2 models (checkboxes) to compare.", type="warning")
            return
        _fill_compare(compare_body, models)
        compare_dialog.open()

    search.on_value_change(_on_search)
    backend.on_value_change(_on_backend)
    sort.on_value_change(_on_sort)
    show_all.on_value_change(_on_show_all)
    include_non_tools.on_value_change(_on_non_tools)
    free_only.on_value_change(_on_free_only)
    table.on("row-click", _on_row_click, js_handler="(evt, row) => emit(row)")
    table.on_select(_on_select)
    compare_btn.on_click(_open_compare)

    apply_filters()


def _update_selection_ui(state: dict[str, Any], selected_label: ui.label, compare_btn: ui.button) -> None:
    n = len(state["selected"])
    selected_label.set_text(f"{n}/{MAX_COMPARE} selected")
    compare_btn.set_text(f"Compare ({n}/{MAX_COMPARE})")
    compare_btn.set_enabled(n >= 2)


def _build_compare_dialog():
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-full max-w-5xl max-h-[85vh] overflow-y-auto"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Compare models").classes("text-lg font-semibold")
            ui.button(icon="close", on_click=dialog.close).props("flat round dense")
        body = ui.column().classes("w-full gap-2")
        ui.button("Close", icon="close", on_click=dialog.close).props("outline").classes("self-end")
    return dialog, body


def _fill_compare(compare_body: ui.column, models: list[Any]) -> None:
    compare_body.clear()
    pairs = model_card.compare_rows(models)
    rows = [
        {"attribute": label, **{f"m{i}": value for i, value in enumerate(values)}}
        for label, values in pairs
    ]
    columns = [{"name": "attribute", "label": "", "field": "attribute", "align": "left"}] + [
        {"name": f"m{i}", "label": catalog_model_label(model), "field": f"m{i}", "align": "left"}
        for i, model in enumerate(models)
    ]
    with compare_body:
        ui.label(PRICE_CAVEAT).classes("text-xs text-grey-6")
        ui.table(columns=columns, rows=rows, row_key="attribute", pagination=None).classes("w-full")


def _build_detail_dialog():
    dialog = ui.dialog()
    with dialog, ui.card().classes("w-full max-w-3xl max-h-[85vh] overflow-y-auto"):
        body = ui.column().classes("w-full gap-3")
    return dialog, body


def _open_detail(
    model: Any,
    detail_body: ui.column,
    dialog: ui.dialog,
    *,
    on_curated_change: Any | None = None,
) -> None:
    detail_body.clear()
    with detail_body:
        with ui.row().classes("w-full items-start justify-between gap-4"):
            with ui.column().classes("gap-1"):
                ui.label(model.display_name or model.id).classes("text-lg font-semibold")
                ui.label(catalog_model_label(model)).classes("text-sm text-grey-7 font-mono")
                if model.recommended is True:
                    ui.badge("★ Recommended", color="amber").props("outline")
                elif model.recommended is None:
                    ui.badge("🆕 New arrival — not yet curated", color="blue").props("outline")
                else:
                    ui.badge("Not recommended", color="grey").props("outline")
            ui.button(icon="close", on_click=dialog.close).props("flat round dense")

        def _do_toggle(target: bool) -> None:
            try:
                from ...data.meta import set_curated_flag

                set_curated_flag(model.id, "recommended", target)
                model.recommended = target
                verb = "Recommended" if target else "Marked as not recommended"
                ui.notify(f"{verb}: {model.id} → model_meta.json updated. Refresh to re-sort.", type="positive")
                dialog.close()
                if on_curated_change:
                    try:
                        on_curated_change()
                    except Exception:  # noqa: BLE001, S110
                        pass
            except Exception as exc:  # noqa: BLE001
                ui.notify(f"Could not update curation: {exc}", type="negative", multi_line=True)

        with ui.row().classes("w-full gap-2 flex-wrap"):
            if model.recommended is True:
                ui.button("Remove recommendation", icon="block", on_click=lambda: _do_toggle(False)).props("outline color=grey")
                ui.label("Sets recommended=false — hides from default views until Show all.").classes("text-xs text-grey-6 self-center")
            elif model.recommended is None:
                ui.button("★ Recommend", icon="star", on_click=lambda: _do_toggle(True)).props("unelevated color=amber")
                ui.button("Dismiss", icon="visibility_off", on_click=lambda: _do_toggle(False)).props("outline color=grey")
                ui.label("Recommend keeps it curated; Dismiss hides it (recommended=false).").classes("text-xs text-grey-6 self-center")
            else:
                ui.button("★ Recommend", icon="star", on_click=lambda: _do_toggle(True)).props("unelevated color=amber")
                ui.label("Restores to recommended — shows in default views + harness sync.").classes("text-xs text-grey-6 self-center")

        ui.label(PRICE_CAVEAT).classes("text-xs text-grey-6")
        with ui.grid(columns=3).classes("w-full gap-x-6 gap-y-3"):
            for label, value in model_card.detail_fields(model):
                with ui.column().classes("gap-0"):
                    ui.label(label.upper()).classes("text-xs text-grey-6")
                    ui.label(value).classes("text-sm")

        ui.separator()
        ui.label("Metadata").classes("text-base font-semibold")
        if model.metadata:
            for key, value in sorted(model.metadata.items()):
                formatted = model_card.format_metadata_value(value)
                is_complex = isinstance(value, (dict, list, tuple))
                with ui.row().classes("w-full items-start gap-4 flex-nowrap"):
                    ui.label(str(key)).classes("w-44 shrink-0 font-mono text-xs text-grey-7 pt-1")
                    if is_complex:
                        ui.code(formatted, language="json").classes("grow")
                    else:
                        ui.label(formatted).classes("text-sm break-all")
        else:
            ui.label("No additional metadata cached for this model.").classes("text-sm text-grey-6")

        ui.separator()
        ui.label("Try it (curl)").classes("text-base font-semibold")
        ui.label(
            "Uses your own credentials via environment variables — no keys are read, shown, or sent by this page."
        ).classes("text-xs text-grey-6")
        ui.code(model_card.curl_example(model), language="bash").classes("w-full")
        ui.button("Close", icon="close", on_click=dialog.close).props("outline").classes("self-end")
    dialog.open()
