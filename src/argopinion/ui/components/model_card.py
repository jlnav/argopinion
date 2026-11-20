"""Model card / table row — renders a ModelInfo on the Models page.

Renders: display name + provider badge (🟦 Argo / 🟨 AskSage / 🟩 ALCF),
context length (human, e.g. "128k"), capability icons (⚒ tools, 👁 vision,
$ streaming), price (in/out per 1M) or "free", aa_score (Strongest sort key),
release date; badges: 🆕 (<7d) · 👑 (top-3 AA in class) · 💰 free · ★ catalog-recommended.
Row click → detail drawer (metadata JSON, api_protocols chips, copy-curl button).

TODO: implement as a reusable row builder for ui.table (or expansion row).
Badges come from pure helper functions — keep them unit-testable without NiceGUI.
"""
