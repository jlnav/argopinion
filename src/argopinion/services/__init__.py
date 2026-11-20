"""Business logic — orchestrates providers + harnesses + cache.

Layout (all invoked by cli.py and ui/pages):
- discovery  — fan-out fetch, 15-min cache, new/removed/changed diff
- propagate  — preview/apply harness config writes, backup + undo
- recommend  — wizard + chat + cost calculator (Recommend tab)
- proxy      — LiteLLM sidecar on localhost:4000 (translation for non-Anthropic models)
- doctor     — `argopinion doctor` diagnostics
"""
