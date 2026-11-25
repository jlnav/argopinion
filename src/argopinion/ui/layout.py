"""Shared NiceGUI chrome: header, nav drawer, footer, theme."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager

from nicegui import run, ui

from .. import __version__
from ..services import discovery
from .format import status_color, status_label

NAV_ITEMS = (
    ("Overview", "/"),
    ("Connect", "/connect"),
    ("Models", "/models"),
    ("Harnesses", "/harnesses"),
    ("Recommend", "/recommend"),
)


def _cached_statuses() -> list:
    try:
        catalog = discovery.get_cached_catalog()
    except Exception:  # noqa: BLE001 - chrome must not break the page
        return []
    return [pc.status for pc in catalog.providers.values() if pc.status is not None]


def _status_dot(status) -> None:
    color = {
        "positive": "#21ba45",
        "warning": "#f2c037",
        "negative": "#c10015",
    }[status_color(status)]
    with ui.element("span").classes("inline-flex items-center gap-1"):
        ui.element("span").style(f"display:inline-block;width:9px;height:9px;border-radius:9999px;background:{color}")
        ui.label(status.provider).classes("text-xs text-white")
        with ui.tooltip():
            ui.label(status_label(status) + (f" — {status.error}" if getattr(status, "error", None) else ""))


@contextmanager
def frame(title: str, *, active: str = "") -> Iterator[None]:
    """Yield a page body wrapped in shared header/nav/footer."""
    ui.dark_mode(value=None)
    ui.page_title(f"{title} · argopinion")

    with ui.header(elevated=True).classes("items-center justify-between px-4 py-2"):
        with ui.row().classes("items-center gap-3"):
            ui.label("argopinion").classes("text-xl font-bold text-white")
            ui.label("ANL model picking, without the research").classes("text-xs text-blue-1")
        with ui.row().classes("items-center gap-3"):
            for status in _cached_statuses():
                _status_dot(status)

            async def refresh() -> None:
                button.props("loading")
                try:
                    _, diff = await run.io_bound(discovery.refresh_all, force=True)
                    parts = []
                    if diff.added:
                        parts.append(f"{len(diff.added)} added")
                    if diff.removed:
                        parts.append(f"{len(diff.removed)} removed")
                    if diff.changed:
                        parts.append(f"{len(diff.changed)} changed")
                    ui.notify("Catalog refreshed" + (f" ({', '.join(parts)})" if parts else " (no changes)"),
                              type="positive")
                    await asyncio.sleep(1.2)  # let the toast be read before the page re-renders
                    ui.navigate.reload()
                except Exception as exc:  # noqa: BLE001 - refresh should never crash the page
                    ui.notify(f"Refresh failed: {exc}", type="negative", multi_line=True)
                finally:
                    button.props(remove="loading")

            button = ui.button(icon="refresh", on_click=refresh).props("flat dense round color=white")
            with ui.tooltip():
                ui.label("Refresh catalog")

    with ui.left_drawer(top_corner=True, bottom_corner=True).classes("p-3"):
        ui.label("ANL AI").classes("text-xs uppercase tracking-wide text-grey-6 px-2")
        for label, path in NAV_ITEMS:
            key = label.lower()
            icon = {
                "overview": "dashboard",
                "connect": "key",
                "models": "table_chart",
                "harnesses": "sync_alt",
                "recommend": "auto_awesome",
            }[key]
            active_item = key == active
            ui.button(
                label,
                icon=icon,
                on_click=lambda path=path: ui.navigate.to(path),
            ).props("unelevated color=primary align=left" if active_item else "flat align=left").classes(
                "w-full justify-start rounded px-2 py-2"
            )

    with ui.footer().classes("justify-between px-4 py-2 text-xs text-white opacity-80"):
        ui.label(f"argopinion {__version__}")
        ui.label("Tokens stay in your keychain · harness configs are backed up before writing")

    with ui.column().classes("w-full max-w-7xl mx-auto p-4 gap-4"):
        ui.label(title).classes("text-2xl font-bold")
        yield ui.column().classes("w-full gap-4")
