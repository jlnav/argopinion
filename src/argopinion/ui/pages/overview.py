"""Overview page — cached-provider status at a glance.

Provider cards show recommended and new tool-capable model counts from the cached
catalog, matching the Models page default filter. Render never makes network calls;
reaching the network happens only from the explicit "Refresh Catalog" button.
"""

from __future__ import annotations

from nicegui import run, ui

from ... import config
from ...data.catalog import Catalog, ProviderCatalog
from ...services import discovery
from ..components import model_card
from ..components.key_form import format_refresh, status_chip
from ..format import backend_label, backend_of, shorten
from ..layout import frame

PROVIDERS = ("argo", "asksage", "alcf")


def _load_settings() -> tuple[config.Settings, str | None]:
    try:
        return config.load_settings(), None
    except config.ConfigError as exc:
        return config.Settings(), f"Could not read settings ({exc}); showing defaults."


def _provider_card(name: str, pc: ProviderCatalog | None, recommended: int, new: int) -> None:
    status = pc.status if pc else None
    with ui.card().classes("p-4 gap-2 w-full"):
        with ui.row().classes("items-center justify-between w-full"):
            ui.label(backend_label(name)).classes("text-lg font-semibold")
            status_chip(status)
        if pc is not None:
            if recommended and new:
                ui.label(f"{recommended} recommended · {new} new").classes("text-sm")
            elif recommended:
                ui.label(f"{recommended} recommended").classes("text-sm")
            elif new:
                ui.label(f"{new} new").classes("text-sm")
        if status is None:
            ui.label("Not connected / unknown — no cached status. Connect to check.").classes(
                "text-sm text-grey-7"
            )
            _card_button("Connect", "key")
            return
        refreshed = pc.refreshed_at if pc else None
        ui.label(f"Last refresh: {format_refresh(refreshed)}").classes("text-xs text-grey-7")
        if pc and pc.stale:
            ui.label("Stale — showing last-known-good data; refresh to retry.").classes(
                "text-xs text-amber-8"
            )
        if status.error:
            with ui.label(f"Last error: {shorten(status.error, 140)}").classes("text-xs text-red-8 break-words w-full"):
                ui.tooltip(str(status.error))
        connected = status.reachable and status.authenticated
        if not connected:
            _card_button("Connect", "key")


def _card_button(label: str, icon: str) -> None:
    ui.button(label, icon=icon, on_click=lambda: ui.navigate.to("/connect")).props(
        "outline color=primary"
    )


def _any_authenticated(catalog: Catalog) -> bool:
    return any(
        pc.status is not None and pc.status.reachable and pc.status.authenticated
        for pc in catalog.providers.values()
    )


def _whats_new(catalog: Catalog) -> None:
    models = catalog.all_models()
    shown = model_card.filter_models(models)
    new_count = sum(1 for model in shown if model.recommended is None)
    if new_count:
        with ui.card().classes("p-4 gap-2 w-full"):
            ui.label("What's new").classes("text-lg font-semibold")
            if not models:
                ui.label(
                    "No saved catalog yet. Use Refresh Catalog to fetch models from your "
                    "connected providers."
                ).classes("text-sm text-grey-7")
                return
            rec_count = len(shown) - new_count
            ui.label(
                f"★ {rec_count} recommended · 🆕 {new_count} new; "
                f"last refresh {format_refresh(catalog.refreshed_at)}."
            ).classes("text-sm")


def _cta_card() -> None:
    with ui.card().classes("p-6 gap-2 w-full bg-blue-1 items-center"):
        ui.icon("key", size="lg").classes("text-blue-9")
        ui.label("No provider is connected yet").classes("text-lg font-semibold text-blue-10")
        ui.label(
            "Connect Argo, AskSage, or ALCF to populate your catalog. "
            "Argo uses your ANL username, AskSage uses an API key, and ALCF reads tokens from alcf-tokens."
        ).classes("text-sm text-blue-10 text-center")
        ui.button("Connect a provider", icon="key", on_click=lambda: ui.navigate.to("/connect")).props(
            "color=primary"
        )


def _recommend_teaser() -> None:
    with ui.card().classes("p-4 gap-2 w-full"):
        with ui.row().classes("items-center gap-2"):
            ui.icon("auto_awesome").classes("text-amber-8")
            ui.label("Recommended a model").classes("text-lg font-semibold")
        ui.label(
            "Not yet implemented. This panel will rank models from your cached catalog for your role, "
            "task, and budget."
        ).classes("text-sm text-grey-7")
        ui.button(
            "Go to Recommend", icon="arrow_forward", on_click=lambda: ui.navigate.to("/recommend")
        ).props("flat color=primary")


@ui.page("/")
def overview_page() -> None:
    catalog = discovery.get_cached_catalog()  # cached only — no network on render
    _, settings_error = _load_settings()
    with frame("Overview", active="overview"):
        if settings_error:
            ui.label(settings_error).classes("text-xs text-amber-8")

        if not _any_authenticated(catalog):
            _cta_card()

        shown = model_card.filter_models(catalog.all_models())
        with ui.grid(columns=3).classes("w-full gap-4"):
            for name in PROVIDERS:
                models = [model for model in shown if backend_of(model) == name]
                new_count = sum(1 for model in models if model.recommended is None)
                _provider_card(name, catalog.providers.get(name), len(models) - new_count, new_count)

        with ui.row().classes("gap-2 w-full"):
            async def refresh() -> None:
                button.props("loading")
                try:
                    result = await run.io_bound(discovery.refresh_all, force=True)
                    if result is None:
                        return
                    _, diff = result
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
                    ui.navigate.reload()
                except Exception as exc:  # noqa: BLE001 - refresh must not crash the page
                    ui.notify(f"Refresh failed: {exc}", type="negative", multi_line=True)
                finally:
                    button.props(remove="loading")

            button = ui.button("Refresh Catalog", icon="refresh", on_click=refresh).props("outline")
            ui.button(
                "Sync Harnesses", icon="sync_alt", on_click=lambda: ui.navigate.to("/harnesses")
            ).props("outline")

        _whats_new(catalog)
        _recommend_teaser()
