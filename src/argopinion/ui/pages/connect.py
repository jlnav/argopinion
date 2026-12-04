"""Connect page — per-provider credential setup.

Network calls happen only inside button handlers, always via ``run.io_bound``.
Secrets (AskSage key, ALCF token) are never prefilled, logged, or echoed;
the ALCF token lives in alcf-tokens and is never handled here.
"""

from __future__ import annotations

import os

from nicegui import run, ui

from ... import config
from ...providers.alcf import ALCF_CLUSTERS
from ...services.connect import connect_alcf, connect_all, connect_argo, connect_asksage
from ..components.key_form import password_input, show_result
from ..layout import frame

CLUSTER_CHOICES = list(ALCF_CLUSTERS) or list(config.DEFAULT_ALCF_CLUSTERS)


def _load_settings() -> tuple[config.Settings, str | None]:
    try:
        return config.load_settings(), None
    except config.ConfigError as exc:
        return config.Settings(), f"Could not read settings ({exc}); showing defaults."


ALL_CLUSTERS = "all"


def _default_cluster(settings: config.Settings) -> str:
    """Preselect a single cluster only if that is all the user has configured."""
    configured = [c for c in settings.alcf_clusters if c in CLUSTER_CHOICES]
    return configured[0] if len(configured) == 1 else ALL_CLUSTERS


def _cluster_arg(value: str | None) -> str | None:
    """Map the select value to connect_alcf's argument (None = every known cluster)."""
    return None if not value or value == ALL_CLUSTERS else value


def _argo_card(settings: config.Settings) -> ui.input:
    with ui.card().classes("p-4 gap-2 w-full"):
        ui.label("Argo").classes("text-lg font-semibold")
        ui.label("ANL Argo gateway.").classes(
            "text-xs text-grey-7"
        )
        username = ui.input(
            "ANL username",
            value=settings.argo_username or os.environ.get("USER", ""),
        ).props("outlined dense")
        result_box = ui.column().classes("w-full")

        async def connect() -> None:
            result_box.clear()
            result = await run.io_bound(connect_argo, username.value or None)
            if result is None:
                return
            show_result(result_box, result)
            ui.notify(result.message, type="positive" if result.ok else "negative", multi_line=True)

        ui.button("Connect", icon="login", on_click=connect).props("color=primary")
    return username


def _asksage_card() -> ui.input:
    with ui.card().classes("p-4 gap-2 w-full"):
        ui.label("AskSage").classes("text-lg font-semibold")
        ui.label(
            "API key, stored securely. Never shown again after saving."
        ).classes("text-xs text-grey-7")
        with ui.row().classes("items-center gap-1"):
            ui.label("For an API key, go to").classes("text-xs text-grey-7")
            ui.link("chat.asksage.anl.gov", "https://chat.asksage.anl.gov/login", new_tab=True).classes("text-xs")
            ui.label("→ sign in, click your Account (bottom left), then Settings → API keys.").classes("text-xs text-grey-7")
        ui.label("Note the Org contact to request increased tokens, models, and other privileges.").classes("text-xs text-grey-7")
        key_input = password_input("AskSage API key", placeholder="Paste your key…")
        result_box = ui.column().classes("w-full")

        async def validate_and_save() -> None:
            result_box.clear()
            key = key_input.value or ""
            result = await run.io_bound(connect_asksage, key)
            if result is None:
                return
            show_result(result_box, result)
            ui.notify(
                "AskSage key validated and saved." if result.ok else result.message,
                type="positive" if result.ok else "negative",
                multi_line=True,
            )
            if result.ok:
                key_input.value = ""

        ui.button("Validate & Save", icon="verified", on_click=validate_and_save).props("color=primary")
    return key_input


def _alcf_card(settings: config.Settings) -> ui.select:
    with ui.card().classes("p-4 gap-2 w-full"):
        ui.label("ALCF").classes("text-lg font-semibold")
        ui.label(
            "No token here. ALCF tokens are managed externally."
        ).classes("text-xs text-grey-7")
        cluster = ui.select(
            {ALL_CLUSTERS: "All clusters", **{c: c for c in CLUSTER_CHOICES}},
            value=_default_cluster(settings),
            label="Cluster",
        ).props("outlined dense").classes("w-48")
        result_box = ui.column().classes("w-full")

        async def connect() -> None:
            result_box.clear()
            result = await run.io_bound(connect_alcf, _cluster_arg(cluster.value))
            if result is None:
                return
            show_result(result_box, result)
            ui.notify(result.message, type="positive" if result.ok else "negative", multi_line=True)

        ui.button("Connect", icon="dns", on_click=connect).props("color=primary")
        with ui.column().classes("gap-0"):
            ui.label("Not connected? In a terminal:").classes("text-xs text-grey-7 font-medium")
            ui.label("1.  alcf-tokens login inference        # opens Globus in your browser").classes("text-xs text-grey-7 font-mono")
            ui.label("2.  alcf-tokens test-token inference   # verify").classes("text-xs text-grey-7 font-mono")
            ui.label("3.  come back here and click Connect").classes("text-xs text-grey-7")
    return cluster


def _proxy_placeholder() -> None:
    with ui.card().classes("p-4 gap-2 w-full"):
        with ui.row().classes("items-center gap-2"):
            proxy = ui.switch("LiteLLM proxy (localhost:4000)")
            proxy.disable()
            with ui.tooltip():
                ui.label("not implemented yet")
        ui.label(
            "Placeholder only — the proxy toggle is not implemented yet and does not start LiteLLM."
        ).classes("text-xs text-grey-7")


def _enabled_providers_card(settings: config.Settings, settings_error: str | None) -> None:
    with ui.card().classes("p-4 gap-2 w-full"):
        ui.label("Currently enabled providers").classes("text-lg font-semibold")
        if settings_error:
            ui.label(settings_error).classes("text-xs text-amber-8")
        enabled = settings.enabled_providers or []
        if enabled:
            with ui.row().classes("gap-2"):
                for name in enabled:
                    ui.label(name).classes(
                        "px-2 py-1 rounded text-xs font-medium bg-blue-1 text-blue-10"
                    )
        else:
            ui.label("None — nothing enabled in config yet.").classes("text-sm text-grey-7")



def _connect_all_card(argo: ui.input, asksage: ui.input, alcf: ui.select) -> None:
    with ui.card().classes("p-4 gap-2 w-full"):
        ui.label("Connect all providers").classes("text-lg font-semibold")
        ui.label(
            "Connects to each provider above."
        ).classes("text-xs text-grey-7")
        results_box = ui.column().classes("w-full gap-1")

        async def connect_everything() -> None:
            results_box.clear()
            results = await run.io_bound(
                connect_all,
                _cluster_arg(alcf.value),
                argo_username=argo.value or None,
                asksage_key=asksage.value or None,
            )
            if results is None:
                return
            with results_box:
                for name, result in results.items():
                    icon = "check_circle" if result.ok else "error"
                    color = "text-green-8" if result.ok else "text-red-8"
                    with ui.row().classes("items-center gap-2 no-wrap"):
                        ui.icon(icon).classes(color)
                        ui.label(f"{name}: {result.message}").classes(f"text-sm {color}")
            if results.get("asksage") and results["asksage"].ok:
                asksage.value = ""
            ok_count = sum(1 for r in results.values() if r.ok)
            if ok_count == len(results):
                ui.notify("All providers connected.", type="positive")
            else:
                ui.notify(
                    f"{ok_count}/{len(results)} providers connected — see details above.",
                    type="warning",
                    multi_line=True,
                )

        ui.button("Connect All", icon="key", on_click=connect_everything).props("color=primary")


@ui.page("/connect")
def connect_page() -> None:
    settings, settings_error = _load_settings()
    with frame("Connect", active="connect"):
        if settings_error:
            ui.label(settings_error).classes("text-xs text-amber-8")
        argo = _argo_card(settings)
        asksage = _asksage_card()
        alcf = _alcf_card(settings)
        _connect_all_card(argo, asksage, alcf)
        _proxy_placeholder()
        _enabled_providers_card(settings, settings_error)
