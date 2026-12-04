# AGENTS.md — argopinion contributor notes

This is a **tentative draft** — treat it as onboarding for new coding-agent sessions. Prefer the code over this doc when they disagree.

## What argopinion is

Combines ANL AI models from **Argo, AskSage, ALCF** (sophia/metis/minerva/tara clusters) into one CLI + NiceGUI dashboard. Implemented slice: `connect`, `status`, `models`, `harnesses` (claude-code + opencode + maki), `secret get`. Stubs: `recommend`, `doctor`, `proxy`/`LiteLLM`. See `README.md` (spec) and `PROGRESS.md` (slice status).

## Quick start

```bash
pixi install -e dev
pixi run -e dev test                 # no network; all tests pass offline
pixi run -e dev lint                 # ruff check src tests
pixi run -e dev argopinion status
pixi run -e dev argopinion models list [--refresh] [--backend alcf] [--all] [--include-non-tools]
pixi run -e dev argopinion harnesses scan|check|sync|swap|undo
pixi run -e dev argopinion start     # dashboard http://127.0.0.1:7777 (Recommend tab still stub)
```

- Entry points: `argopinion` and alias `ao`. Requires Python ≥ 3.11.
- Pixi env was relocated once — if `pixi install` misbehaves: `rm -rf .pixi/envs && pixi install -e dev`.
- Never bypass pixi for tested commands (tests/lint/run): `pixi run -e dev …`. use the default model for subagents.

## Repo layout

| Path | Role |
|------|------|
| `src/argopinion/providers/` | Argo, AskSage (openai+anthropic, dedupe), ALCF (4 clusters via `AlcfProvider`), `endpoints.py` (SSoT for base URLs/env vars/opencode+maki ids), `_http.py` (`ProviderError.kind`) |
| `src/argopinion/data/catalog.py` | `Catalog`/`ProviderCatalog` (to_dict/from_dict, diff on provider+cluster+id) |
| `src/argopinion/data/model_meta.json` + `meta.py` | Curated metadata merged into provider `ModelInfo` (display_name, prices, `score`, `recommended`, `priority`). Backends-scoped via `backends: [...]`. `priority` (int, lower = earlier in harness picker; optional). |
| `src/argopinion/services/discovery.py` | Fan-out to providers, 15-min TTL, stale fallback (`stale=True`), `merge_meta` on save + re-enriched on `get_cached_catalog()` read (idempotent — safe to surface meta updates without network refresh; old caches lack `priority` until next read). |
| `src/argopinion/harnesses/` | `base.py` (`Selection`/`SyncResult`/`TestResult`, `is_syncable_model = recommended ∧ tools`, `JsonHarnessBase` + `atomic_write`+`.bak.<ts>` backups, byte-identical when unchanged, preserves inline-list formatting), `claude_code.py` (`~/.claude/settings.json`, `apiKeyHelper = argopinion secret get <backend>`, blocks non-Anthropic unless `--force`), `opencode.py` (JSONC → JSON, honors `providers`/`provider` key + trailing commas; adds only recommended+tool-capable models, never touches unmanaged providers), `maki.py` (`~/.config/maki/providers.toml`, managed slugs = `Endpoint.opencode_id`; sync adds missing recommended+tool-capable only; swap sets `default_model` and clears elsewhere; unmanaged providers untouched; prune opt-in) |
| `src/argopinion/services/propagate.py` | Plan/apply/undo orchestrator; registry `harnesses.toml` records `last_backup` + `last_sync_batch` |
| `src/argopinion/services/probe.py` | `probe_anthropic|openai|responses` (never raises for HTTP/auth, never echoes token; see Probes) |
| `src/argopinion/ui/pages/` | `overview` (snapshot counts from `model_card.filter_models` — same default view as Models), `models` (table/compare/detail; `model_card.py` owns sorting/filtering), `harnesses` (Switcher + Sync Center), `connect`, `layout`/`components` |
| `src/argopinion/config.py` | Paths + `Settings` (XDG + `ARGOPINION_HOME`; dashboard 7777, LiteLLM 4000) |

## State & secrets

- XDG (unless `ARGOPINION_HOME` set): `~/.config/argopinion/` (settings + LiteLLM config), `~/.cache/argopinion/catalog.json` (benchmark scores ship bundled in `model_meta.json`; no external score fetch), `~/.local/state/argopinion/` (logs/journal), `~/.argopinion/harnesses.toml` (managed-harness registry, enabled list, backup journal).
- Tests set `HOME`+`ARGOPINION_HOME` to a temp dir and stub `keyring` (see `tests/conftest.py`). Never write real secrets in tests — `tests/test_harness_maki.py` uses an isolated home and monkeypatches `resolve_token`.
- Provider secrets: OS keychain (`keyring`) for argo/asksage; ALCF token via `alcf-tokens` (`resolve_token("alcf")`). `argopinion secret get <backend>` is what Claude Code's `apiKeyHelper` invokes — it re-resolves live (ALCF is short-lived on purpose).

## Providers & catalog — what actually bites

- **Argo `/models` lies:** `id` is display label, `internal_id` is the model id; `created` is identical for every model (the response time) → always discarded. `argo.py` does the remapping + uniform-`created` detection.
- **Endpoint SSoT:** `providers/endpoints.py` — single truth for `openai_base` / `anthropic_base` / `opencode_base` / `maki id` / `auth_style` / `env_var`. ALCF clusters: `sophia/vllm/v1`, `minerva/api/v1`, etc. AskSage has two variants (`server/openai/v1`, `server/anthropic`); ALCF `sophia` is the only vLLM cluster (Triton/DINOv3/SAM3 extras filtered); others are `api/v1` with `messages`/`responses`/`chat_completions`.
- **ALCF `/models` is cluster-scoped** (`/resource_server/{cluster}/models` → `capabilities.api_protocols` → `anthropic_ok` requires `messages`). `AlcfClusterProvider` + `AlcfProvider` fan out; `tara` historically had ID mismatches (`nemotron-35-super-v1` vs `-vl`), `sophia` cold starts return `503 internal_endpoint_error: online but not ready to receive tasks` or 90s read-timeouts (`gemma-4-26B-A4B-it`, `gemma-4-E4B-it` during this session).
- **Model identity for diffs:** `provider + cluster + id` (`data/catalog.py:_model_key`). Changing a provider name or ALCF cluster string creates ghost add/removes.

## Bundled metadata & recommendation

- `data/model_meta.json` is curated (`recommended`, `display_name`, `context_length`, `price_in/out`, `score`, `priority`). `tools/update_benchlm_scores.py` refreshes `score` from BenchLM (`python tools/update_benchlm_scores.py`, dry-run default, `--write` applies; see `ATTRIBUTION.md`). `_META_FIELDS` enumerates what `meta.py` ingests; `_merge_entries` merges same-normalized-key collisions (first-non-null for most fields, `any(recommended)` truthy-wins, `min(priority)` for priority). Backend-scoped via `backends: []` (universal when absent).
- Meta merge semantics: absent key in a bundled entry → cached value kept; explicit `null` → cached value cleared (so withdrawn BenchLM scores and dropped prices propagate on next read); non-numeric like `"N/A"` → skipped. `tools/update_benchlm_scores.py --write` clears `score` to null when BenchLM reports `displayScore: null`, and `NEVER_MATCH` slugs are force-cleared.
- Maki “Test after sync” resolves credentials exactly the way maki itself does: inline `api_key`, else the variable named by `api_key_env` (must be set in maki's env — it does NOT read argopinion's keyring), else `resolve_token()`. Failures name the missing credential instead of silently probing with the wrong key.
- `recommended ∧ support_tools` = syncable (`is_syncable_model`). `--prune-nonrecommended` removes managed entries that fall out; otherwise they remain. `score` (BenchLM display score, CC BY-NC 4.0; see `ATTRIBUTION.md`) is null for some ALCF entries — do not assume it exists when ranking.
- `priority` (optional int, added 2026-11) breaks ties in the harness picker (`ui/pages/harnesses.py:_sort_models`) — lower = earlier. Curated for verified ALCF working defaults: `muse-spark-bf16` (1) → `inkling-2-small` (2) → `gemma-4-31B-it` (3), etc. Without it, picker falls back to alphabetical, which would preselect `gemma-4-26B-A4B-it` on Sophia (currently unservable). Changes take effect immediately — `get_cached_catalog()` re-runs `merge_meta` on read.

## Harnesses — the mental model

- **Sync (`render(None)` / `harnesses sync` / Sync All):** Adds missing recommended+tool-capable models to *already-existing* managed blocks only. Never creates a block, never sets `default_model`, never removes anything without `--prune` / `--prune-nonrecommended`. On a fresh install, first `sync` is a no-op — creation requires the switcher/swap.
- **Switch (`render(sel)` / `harnesses swap` / Default Model Switcher):** Validates model in catalog (unless `--force`), creates the provider block if missing, appends the model entry if needed, sets `default_model`, clears `default_model` from every other managed block (exactly one active), atomic write + `.bak.<ts>`. Preselection when no current model: `models[0]` from `_sort_models(offered_models(...))`.
- **Managed set:** Exactly `Endpoint.opencode_id` values (`argo`, `asksage-openai`, `asksage-anthropic`, `alcf-inference-{cluster}`) for maki; analogous keys for claude-code/opencode. Anything else (openrouter, telnyx, …) is never touched.
- **Warnings:** `check_warnings()` reports (a) managed models that are in the catalog but no longer recommended/tool-capable (needs `--prune-nonrecommended`), and (b) `default_model` not in catalog — or in catalog but not recommended/tool-capable. Use these *before* "Test after sync".
- **Formatting:** `opencode.json` JSONC (comments/trailing commas) and `maki` `providers.toml` `[[slug.models]]` inline arrays are preserved as much as feasible (`_INLINE_LIST_RE`, `tomli_w` inline output). If sync reports "already up to date", the file should be byte-identical.

## Probes — "Test after sync"

- Three helpers in `services/probe.py`: `probe_anthropic` (`POST {base}/v1/messages` + `anthropic-version: 2023-06-01`), `probe_openai` (`POST {base}/chat/completions`), `probe_responses` (`POST {base}/responses` with `max_output_tokens`). All: never raise, never leak token in `detail`, return `TestResult(ok, latency_ms, detail)`.
- **Compatibility shims added in-session:** AskSage OpenAI models (e.g. `gpt_6_luna`) reject `max_tokens` on `/chat/completions` — `probe_openai` retries once with `max_completion_tokens` on `400 max_tokens/max_completion_tokens`.
- **Empty = failure.** All three probes fail (`TestResult.ok=False`) when the response carries no usable text; `probe_responses` reports terminal `failed`/`incomplete` statuses (truncated-but-nonempty text still counts as reachable). Probes use a 64-token budget. Maki's `test_call` resolves credentials exactly as maki itself does: inline `api_key` → `api_key_env` variable (must be set in maki's own env; the keyring is NOT consulted) → `resolve_token()` fallback for legacy blocks. A missing `api_key_env` is reported as its own failure with the variable name — it does not fall back to the keyring, because maki itself wouldn't see it. Maki blocks configured with `protocol = "openai-responses"` are routed to `probe_responses` (the bare `opencode_id` check in `_protocol_for` is intentionally conservative).
- **What cannot be fixed locally:** ALCF `404 endpoint_not_found` (stale `default_model` IDs like `nemotron-3-ultra` on minerva) and `503 online but not ready` / cold-start 90s read-timeouts are upstream — probe surfaces them as `TestResult(ok=False)`; the harness adapter aggregates them into `maki — <slug>/<model>: HTTP <code> …` (never masking failures). The UI "Test after sync" uses 10 s timeout per block; cold ALCF endpoints may need 30 s on a retry.
- **User-visible truncation:** the harness tab's pre-probe `Sync results` dialog is intentionally short; `detail` in `TestResult` is capped (~200 chars) — full bodies live in logs if needed.

## UI

- NiceGUI on 7777; pages: `overview` (snapshot counts = filtered default view, `format_refresh` timestamps are UTC), `models` (same filtering as CLI; `sort_models` missing keys sort last), `harnesses` (Switcher + Sync Center with preview diff, confirm dialogs, `Undo Last Sync`), `connect` (per-provider + `connect all`; stores via `argopinion connect` flows), `recommend` (still stub).
- `overview` counts deliberately mirror `model_card.filter_models` defaults — keep them in sync.
- Harness dialogs: "Each written file is backed up first (<name>.bak.<timestamp>). After sync you can undo."

## Testing

- One harness test = one isolated home. Pattern: `isolated_home` fixture → write config under it → `MakiHarness()` / `ClaudeCodeHarness()` → assert on rendered JSON/TOML or `check_warnings`/`test_call`. Network is always monkeypatched (`responses` or stubbed `get_json`/`probe_*`); the only live-network tooling lives in `pixi run … argopinion` itself.
- When touching `model_meta.json` (`_META_FIELDS`, `REQUIRED_FIELDS`/`NUMERIC_FIELDS`), update `tests/test_model_meta.py` (schema + `priority` is optional) and `tests/test_meta.py` (merge semantics).
- When touching `ui/pages/harnesses.py:_sort_models` or `offered_models`, add a case in `tests/test_ui_pages.py` (see `test_sort_models_prefers_priority_over_alphabetical`).

## Conventions

- Ruff line length 110, py311 target (`pyproject.toml`). Commit messages are sparse; don't force-push or commit unless asked.
- `ALCF_CLUSTERS` is the cluster SSoT — keep in sync with docs tables and `model_meta.json` backends.
- Keep managed/unmanaged boundary strict — if it's not an `Endpoint.opencode_id`, don't write it.
- Curated state lives in `model_meta.json`: update `recommended` / `priority` there (via UI or direct edit) — no code change needed; changes take effect on next catalog load via `merge_meta`.
