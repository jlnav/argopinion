"""Reusable harness status card — used by the Harnesses page (Sync Center).

Dumb component: it renders whatever it is given and reports toggle events.
All logic (registry reads/writes, sync, test calls) lives in the page.

Usage::

    card = harness_card(
        "claude-code",
        installed=True,
        config_paths=["~/.claude/settings.json"],
        last_sync="2026-11-18T12:00:00",
        last_backup="/Users/me/.claude/settings.json.bak.20261118-120000",
        enabled=True,
        on_toggle=lambda value: ...,          # page persists the registry change
        actions=lambda: ui.button("Test", ...),  # rendered into the footer slot
    )
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

from nicegui import ui

__all__ = ["harness_card"]


def _short_path(path: str, keep: int = 44) -> str:
    """Middle-truncate an absolute path so it fits on one line."""
    if len(path) <= keep:
        return path
    head = (keep - 1) // 2
    tail = keep - 1 - head
    return f"{path[:head]}…{path[-tail:]}"


def _dot_color(installed: bool | None, error: str | None) -> str:
    if error:
        return "#c10015"  # red
    if installed is None:
        return "#9e9e9e"  # grey — unknown
    return "#21ba45" if installed else "#9e9e9e"  # green / grey


def harness_card(
    name: str,
    *,
    installed: bool | None = None,
    error: str | None = None,
    config_paths: Sequence[str | Path] = (),
    last_sync: str | None = None,
    last_backup: str | None = None,
    enabled: bool | None = None,
    on_toggle: Callable[[bool], None] | None = None,
    actions: Callable[[], None] | None = None,
) -> ui.card:
    """Render one harness row-card.

    - ``installed``: True/False from detect(); ``None`` renders a grey dot (unknown).
    - ``enabled``: pass ``None`` to hide the checkbox entirely; otherwise it renders
      an "enabled" checkbox whose changes go to ``on_toggle``.
    - ``actions``: zero-arg callable invoked inside the footer slot for buttons.
    """
    paths = [str(p) for p in config_paths]

    with ui.card().classes("w-full gap-2") as card:
        # -- header: dot + name … enabled checkbox ---
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            ui.element("span").style(
                f"display:inline-block;width:10px;height:10px;border-radius:9999px;"
                f"background:{_dot_color(installed, error)};flex:0 0 auto"
            )
            ui.label(name).classes("text-base font-semibold")
            if error:
                ui.badge("error", color="negative").props("outline")
            ui.space()
            if enabled is not None:
                checkbox = ui.checkbox("enabled", value=enabled)
                if on_toggle is not None:
                    checkbox.on_value_change(lambda e: on_toggle(bool(e.value)))

        # -- config paths ---
        if paths:
            for raw in paths:
                with ui.row().classes("items-center gap-1 no-wrap"):
                    ui.icon("description", size="16px").classes("text-grey-6")
                    label = ui.label(_short_path(raw)).classes("text-xs text-grey-8 font-mono")
                    with label, ui.tooltip():
                        ui.label(raw)
                    ui.button(
                        icon="content_copy",
                        on_click=lambda p=raw: ui.run_javascript(f"navigator.clipboard.writeText({json.dumps(p)})"),
                    ).props("flat dense round size=sm").tooltip("Copy path")
        else:
            ui.label("no config path known").classes("text-xs text-grey-6")

        # -- meta line: last sync + backup ---
        sync_text = last_sync or "never"
        with ui.row().classes("items-center gap-2 no-wrap"):
            ui.icon("history", size="16px").classes("text-grey-6")
            ui.label(f"last sync: {sync_text}").classes("text-xs text-grey-7")
            if last_backup:
                ui.label(f"· backup: {_short_path(str(last_backup), 36)}").classes(
                    "text-xs text-grey-7 font-mono"
                ).tooltip(str(last_backup))

        if error:
            ui.label(f"⚠ {error}").classes("text-xs text-red-7")

        # -- footer slot for page-provided buttons ---
        if actions is not None:
            with ui.row().classes("items-center gap-2 pt-1"):
                actions()

    return card
