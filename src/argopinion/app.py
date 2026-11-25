"""NiceGUI entry point for the local dashboard."""

from __future__ import annotations

from .config import DEFAULT_HOST, DEFAULT_PORT


def create_app():
    """Register all pages for the NiceGUI ASGI app."""
    # Importing the page modules runs their @ui.page decorators.
    from .ui import pages  # noqa: F401


def run(*, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, reload: bool = False) -> None:
    """Launch the dashboard. Called by ``argopinion`` / ``argopinion start``."""
    from nicegui import ui

    if host not in ("127.0.0.1", "localhost", "::1"):
        import sys

        print(
            f"WARNING: binding to {host!r}. The dashboard has no authentication and can rewrite "
            "harness configs; anyone who can reach this port can use it.",
            file=sys.stderr,
        )
    create_app()
    ui.run(host=host, port=port, reload=reload, title="argopinion", show=False)
