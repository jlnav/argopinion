"""Overview page — the README's landing view ("Connect → Pick → Sync").

Layout:
- Provider status cards (one per backend): reachability, auth state, model
  count, last-refresh; [Connect] / [Details] shortcuts.
- "What's new" panel: catalog diff since last visit (added/removed models).
- Quick actions: [Connect All]  [Refresh Catalog]  [Sync Harnesses]
  — the 3-click happy path from the README ("Beginners: Connect All →
  Add Best → Apply to Claude Code").
- If no provider is authenticated: big call-to-action → /connect.
- "Recommended for you" teaser: top pick from services.recommend for role=unknown
  → links to /recommend.

TODO: @ui.page("/"), compose ui.components.*, call services.discovery/get_cached_catalog.
"""
