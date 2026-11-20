# PROGRESS — argopinion

_Status: **CLI vertical slice implemented** (2026-11-20). Dashboard/proxy/recommend/doctor still stubs (CLI prints "not implemented yet", exit 2)._

## Works now
```bash
pixi install -e dev
pixi run -e dev argopinion connect all            # argo username / AskSage key (keyring) / ALCF token (alcf-tokens)
pixi run -e dev argopinion status                 # ● ok / ◐ auth / ○ down per backend + ALCF cluster
pixi run -e dev argopinion models list --sort newest [--free-only] [--backend alcf]
pixi run -e dev argopinion models compare ID...
pixi run -e dev argopinion models check-new       # forced refresh + added/removed/changed
pixi run -e dev argopinion harnesses scan         # detect claude-code / opencode, opt in per harness
pixi run -e dev argopinion harnesses check        # diffs, no writes
pixi run -e dev argopinion harnesses sync [--dry-run] [--test] [--prune]
pixi run -e dev argopinion harnesses swap --harness claude-code --backend alcf --cluster sophia --model <id> [--test]
pixi run -e dev argopinion harnesses undo         # restore exact bytes from last sync's backups
```
Dev: `pixi run -e dev test` (147 tests, no network) · `pixi run -e dev lint`.

## Architecture (slice)
- `providers/` — `argo.py` (OpenAI-compat, `Bearer <ANL username>`, uses `internal_id` as model id), `asksage.py` (openai+anthropic variants, dedupe), `alcf.py` (4 clusters, `/models` capabilities → `anthropic_ok` when `messages` protocol). Shared: `_http.py` (`ProviderError.kind`), `endpoints.py` (single source of truth for base URLs / env vars / opencode ids).
- `services/discovery.py` — parallel fetch, 15-min cache, stale fallback, diff; `data/meta.py` + `data/model_meta.json` fill display names/prices/AA scores (optional AA refresh with `ANLAI_AA_API_KEY`).
- `harnesses/` — `JsonHarnessBase` (preview ≡ write, atomic + `.bak.<ts>` backups, preserves inline-list formatting, byte-identical when unchanged); `claude_code.py` (`~/.claude/settings.json` only; `apiKeyHelper = argopinion secret get <backend>`; blocks non-Anthropic models unless `--force`); `opencode.py` (honors `providers`/`provider` key, adds new models, never touches unmanaged providers, prune opt-in).
- `services/propagate.py` — plan/apply/undo; registry `harnesses.toml` records `last_backup` + `last_sync_batch`.
- `ARGOPINION_HOME` env relocates all state (used by tests).

## Caveats / known gaps
- opencode JSONC is rewritten as strict JSON (trailing commas/comments dropped; backup first).
- Claude Code swap to ALCF/AskSage relies on their Anthropic `/v1/messages` compat — untested live with Claude Code itself; use `--test` after swap.
- `secret get alcf` returns a short-lived token from `alcf_tokens`; Claude Code re-invokes `apiKeyHelper`, so it refreshes.
- Argo `/models` lacks release dates/context; `model_meta.json` seeds are mostly null — fill in prices/AA scores to make `--sort strongest/cheapest` meaningful.
- AskSage untested live (no key configured during development).
- `pi` adapter deferred (not registered).

## Next steps
1. Live-verify AskSage + `harnesses swap … --test` for each backend.
2. Populate `model_meta.json` (prices, AA scores, release dates).
3. Dashboard (NiceGUI) on top of the same services; LiteLLM proxy for non-Anthropic models in Claude Code.
4. `doctor`, `recommend`.
