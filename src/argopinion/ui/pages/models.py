"""Models page — "Newest / Strongest / Cheapest, without the research" (README §2).

Layout:
- Toolbar: search box | filter chips (backend, context ≥ X, tool-use, vision, free-tier)
  | sort selector [Newest ▾ | Strongest | Cheapest | Most Expensive] | [Refresh] [Check New]
- Table of the aggregated catalog (services.discovery.get_cached_catalog):
    Model | Backend | Ctx | Tools/Vision | $/1M (in/out) | AA # | Released | badges
  Badges: 🆕 (<7d) · 👑 (top Strongest) · 💰 (free tier) · ★ Recommended (services.recommend)
- Every column header has a (?) tooltip (Artificial Analysis = benchmark composite;
  Newest = backend-reported release date; Cheapest = list price in/out pair; …)
- Row click → side drawer: full metadata (api_protocols, reasoning, vLLM extras for
  ALCF/Sophia), copy-paste curl example (key redacted → pulled from secrets at send time)
- Checkbox up to 3 rows → [Compare] → side-by-side drawer (price, context, strengths,
  ALCF cluster availability)
- [Add Best] → pick top-1 per connected-backend category and apply to selected harness(s)
  (short-circuits to Harnesses page with selection pre-filled)
- [Add Selected → Harnesses] → same destination with checked models
- Data cached 15 min; [Check New] forces refresh_all(force=True) and toasts the diff
  ("3 new models, 1 retired").

TODO: @ui.page("/models"), reuse ui.components.model_card, formulas per AA methodology.
"""
