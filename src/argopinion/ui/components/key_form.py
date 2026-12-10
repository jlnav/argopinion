"""Reusable key/secret entry components and small pure helpers.

Shared by the Connect page (and reusable elsewhere) so result rendering and
timestamp formatting stay consistent. Nothing here stores secrets: values are
only ever handed to ``services.connect`` helpers, never logged or echoed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from nicegui import ui

from ..format import status_color, status_label

if TYPE_CHECKING:
    from ...providers.base import ProviderStatus
    from ...services.connect import ConnectResult

__all__ = [
    "format_refresh",
    "password_input",
    "show_result",
    "status_chip",
]

_DOT_COLORS = {
    "positive": "#21ba45",
    "warning": "#f2c037",
    "negative": "#c10015",
}


def format_refresh(value: datetime | None) -> str:
    """Human-friendly UTC stamp for catalog refreshes; 'never' when unknown."""
    if value is None:
        return "never"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def status_chip(status: ProviderStatus | None) -> None:
    """Render a colored dot + reachability/auth label for a ProviderStatus."""
    if status is None:
        with ui.row().classes("items-center gap-1"):
            ui.icon("help_outline", size="xs").classes("text-grey-6")
            ui.label("not connected / unknown").classes("text-xs text-grey-7")
        return
    color = _DOT_COLORS[status_color(status)]
    with ui.row().classes("items-center gap-1"):
        ui.element("span").style(
            f"display:inline-block;width:9px;height:9px;border-radius:9999px;background:{color}"
        )
        ui.label(status_label(status)).classes("text-xs text-grey-8")


def password_input(label: str, *, placeholder: str = "") -> ui.input:
    """Password-mode input with a reveal toggle; never prefilled."""
    return ui.input(
        label,
        placeholder=placeholder,
        password=True,
        password_toggle_button=True,
    ).props("outlined dense")


def show_result(container: ui.element, result: ConnectResult) -> None:
    """Render connection feedback and catalog refresh guidance after a successful save."""
    ok = bool(getattr(result, "ok", False))
    message = str(getattr(result, "message", "unknown result"))
    color = "text-green-8" if ok else "text-red-8"
    icon = "check_circle" if ok else "error"
    container.clear()
    with container, ui.row().classes("items-center gap-2 no-wrap"):
        ui.icon(icon).classes(color)
        ui.label(message).classes(f"text-sm {color}")
    if ok:
        with container:
            ui.label("Open Models → Refresh to load the latest models into the catalog.").classes(
                "text-sm text-green-7"
            )
