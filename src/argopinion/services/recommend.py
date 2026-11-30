"""Model recommendation service.

README spec (Recommend tab):
- Wizard inputs: role   ∈ {ai-developer, app-developer|scientist|student, not-a-developer}
                 task   ∈ {chat, code, agents|autonomous workflows, rag, vision, long-context}
                 budget ∈ {free-only, anl-budget, cheapest-capable}
- Output: ranked picks with a cost/benefit rationale string ("Use X on Argo for
  quality, Y on ALCF for unlimited free runs") and a price/perf estimate.
- "Ask AI" chat: free-form question grounded in the live catalog + bundled BenchLM
  Analysis data — e.g. "What's cheapest for 100k-token RAG?"
- Cost calculator: tokens/month slider → estimated $/month per candidate

Implementation notes:
- Rule-based first (heuristics e.g. "ALCF gpt-oss for code", "Argo Haiku for
  quick chat"), optionally LLM-assisted later via a connected backend.
- Pull candidates from the cached catalog (services.discovery.get_cached_catalog),
  never from the network on the hot path.
- Factor cost when provider pricing exists (ModelInfo.price_*), else budget=
  "anl-budget"/"free-only" semantics: prefer ALCF/AskSage.
"""

from __future__ import annotations


def recommend(*, role: str, task: str, constraints: dict | None = None) -> list[dict]:
    """Wizard entry point. Returns ranked recommendations:
    [{model_id, provider, why, est_cost_per_month, apply_hint}]. TODO.
    """
    raise NotImplementedError


def chat(question: str) -> str:
    """'Ask AI' box — answer grounded in catalog + bundled benchmark scores. TODO."""
    raise NotImplementedError


def estimate_cost(model_id: str, tokens_per_month: int) -> dict:
    """Cost calculator: $/month for a model at a token volume (uses price_* fields). TODO."""
    raise NotImplementedError
