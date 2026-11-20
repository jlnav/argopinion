"""Recommend page — "personal, not just a table" (README §4).

Layout:
- Wizard (3 steps, single page):
  1. I am a…        [AI developer] [App developer / scientist / student] [Not a developer]
  2. My task is…    [Chat] [Code gen] [Agents / workflows] [RAG] [Vision] [Long-context]
  3. Budget         [Free only] [ANL budget] [Cheapest capable]
- Result card(s): top pick + runner-up. Each shows backend badge, why (cost/benefit
  bullet points), est. $/month at a default token volume (slider-adjustable),
  and [Apply to <harness>] → deep-link into Harnesses with backend+model preselected
- "Ask AI" expander: chat box; answers grounded in the live catalog + Artificial
  Analysis cache (services.recommend.chat) — e.g. "cheapest model that can do tool use"
- Cross-link: "Not sure yet? Compare in Models →"

TODO: @ui.page("/recommend"), services.recommend.recommend/chat/estimate_cost.
"""
