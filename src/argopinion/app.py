"""NiceGUI entry point.

Spec: `argopinion` (or `argopinion start`) launches the dashboard at
http://127.0.0.1:7777 (see cli.py / config.DEFAULT_PORT).

Structure:
- one @ui.page per tab: Overview (/), Connect (/connect), Models (/models),
  Harnesses (/harnesses), Recommend (/recommend) — see ui/pages/*.
- shared chrome (header, nav drawer, status dots, footer) lives in ui/layout.py::frame()
- pages are thin: they bind UI widgets to services/* (discovery, propagate,
  recommend, proxy) — no business logic in ui/.
- first launch runs the Connect → Pick → Sync flow (<60s budget from README);
  if no providers are authenticated, Overview CTA "Connect All" deep-links to /connect.
"""

from __future__ import annotations

from .config import DEFAULT_HOST, DEFAULT_PORT


def create_app():
    """Build and return the NiceGUI app.

    TODO:
    - register ui/pages modules as @ui.page routes
    - mount frame() chrome (header w/ last-refresh + provider status dots + Refresh button)
    - kick off initial catalog refresh as a background task (non-blocking; skeleton shows cached data)
    """
    raise NotImplementedError


def run(*, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, reload: bool = False):
    """Launch the dashboard. Called by `argopinion` / `argopinion start`."""
    app = create_app()
    # app.run(host=host, port=port, reload=reload)  # once create_app() is implemented
    raise NotImplementedError
