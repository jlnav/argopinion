"""Shared NiceGUI chrome: header, nav drawer, footer, theme.

Usage in each page:

    from argopinion.ui.layout import frame

    @ui.page("/")
    def overview():
        with frame("Overview"):
            ...

Frame provides:
- ANL branding + subtitle ("ANL AI — source of truth for models")
- Left nav: Overview | Connect | Models | Harnesses | Recommend
- Right header: last-refresh timestamp + Refresh button (forces catalog re-fetch)
  + one status dot per provider (● reachable+authenticated / ◐ reachable, bad auth / ○ down)
- Footer: version, tiny print ("keys stay in OS keychain — never sent to telemetry")

TODO: implement with ui.header / ui.left_drawer / ui.footer; pull status dots
from services.discovery.status_all() (cache 30s); Refresh triggers refresh_all(force=True).
"""

from __future__ import annotations

from contextlib import contextmanager


@contextmanager
def frame(title: str):
    """Yield a NiceGUI column wrapped in header/nav/footer. TODO."""
    # TODO: with ui.header(): ... ; with ui.left_drawer(): nav links; ui.column().classes("w-full p-4")
    yield
