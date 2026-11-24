"""Recommend tab — honest placeholder until the recommender ships."""

from nicegui import ui

from ..layout import frame

_STEPS = (
    ("1", "Your role", "AI developer, app developer / scientist, student, non-developer"),
    ("2", "Your task", "Chat, code, agents, RAG, vision, long-context"),
    ("3", "Your budget", "Free-only, ANL budget, or cheapest-capable"),
)


@ui.page("/recommend")
def recommend_page() -> None:
    with frame("Recommend", active="recommend"):
        with ui.card().classes("w-full p-4 gap-2"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("auto_awesome").classes("text-grey-5")
                ui.label("Recommendations are not implemented yet").classes("text-lg font-bold")
            ui.label(
                "Soon this tab will ask three quick questions — your role, your task, and your "
                "budget — then rank models across Argo, AskSage, and ALCF with the cost reasoning "
                "spelled out (e.g. which pick is free-but-limited, which costs less per token at "
                "your volume). No fake picks are shown until the real recommender lands."
            ).classes("text-sm text-grey-8")

        with ui.row().classes("w-full gap-3 opacity-60"):
            for num, title, detail in _STEPS:
                with ui.card().classes("flex-1 p-3 items-center text-center"):
                    ui.badge(num).props("color=grey")
                    ui.label(title).classes("font-semibold")
                    ui.label(detail).classes("text-xs text-grey-7")
        ui.label("Wizard preview — inputs are disabled until the recommender ships.").classes(
            "text-xs text-grey-6 italic"
        )

        ui.label("In the meantime").classes("text-md font-semibold pt-2")
        with ui.row().classes("gap-2"):
            ui.button("Browse models", icon="table_chart",
                      on_click=lambda: ui.navigate.to("/models")).props("outline color=primary")
            ui.button("Sync harnesses", icon="sync_alt",
                      on_click=lambda: ui.navigate.to("/harnesses")).props("outline color=primary")
