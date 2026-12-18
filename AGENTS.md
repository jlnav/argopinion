# AGENTS.md — working in argopinion

Read this before you change code. If this file and the code disagree, **the code wins** — and fix this file in the same change.

## 1. What this project is (30 seconds)

`argopinion` (alias `ao`) is a CLI + NiceGUI dashboard for ANL/DOE staff. It does three things:

1. **Connect** to three AI backends: **Argo**, **AskSage**, **ALCF** (clusters `sophia`, `metis`, `minerva`, `tara`).
2. **Discover** which models each backend offers → one cached **catalog**.
3. **Write coding-tool configs** ("harnesses") so tools like opencode can use those models.

Harnesses: `claude-code`, `opencode`, `maki`, `pi`. Stubs (not implemented): `recommend`, `doctor`.

`README.md` is the **product spec** (what users should experience). `PROGRESS.md` is slice status.

## 2. Rules (always follow)

1. Run everything through pixi. Never call `pytest`/`ruff`/`python` directly.
   ```bash
   pixi install -e dev
   pixi run -e dev test     # offline, must pass before you finish
   pixi run -e dev lint     # ruff, must be clean before you finish
   ```
2. Tests never touch the network or the real home dir. Use the `isolated_home` fixture (`tests/conftest.py`).
3. Never write a real secret anywhere (code, tests, fixtures, logs, probe output).
4. Never touch a provider block that argopinion doesn't own (see §5 "Managed set").
5. Never invent model data (`score`, `price_in/out`, `context_length`). If you don't know it, use `null`. For non-ALCF models, dashboard and CLI pricing uses only BenchLM reference rates verified against current bundled provenance, independently of free-tier status; these are not necessarily provider charges. ALCF-hosted models are the on-prem exception: show free input and output pricing and use zero for price sorting.
6. Never hide an upstream failure. ALCF 503/404/timeouts should show up as failures, not get retried until they look green.
7. Don't commit or push unless the user asks.
8. Don't edit a user's real `~/.config/...` files without asking. Never clear ALCF tokens.
9. When behavior changes, update this file, the module docstring, and the tests **together**.

## 3. Before you build anything: check it against the spec

Earlier sessions shipped a bug this way. The harness `sync` only filled provider blocks that **already existed**. On a fresh config it wrote nothing and said "up to date". The code did it, an old version of this file called it "the mental model", and the tests asserted it. But `README.md` promises "First launch: **Connect → Pick → Sync** in < 60s". A real first user hit the bug.

So before you keep or add a behavior:

- **Ask what a brand-new user sees.** That's someone who just ran `argopinion connect`, has an empty or missing harness config, and has a cold cache.
- **Silent no-ops are bugs.** If an action can do nothing, it has to say *why* ("no ALCF models in catalog — run `models list --refresh`"), not "up to date".
- **A test that asserts current behavior is not proof the behavior is right.** If it disagrees with `README.md`, raise it with the user.
- **Don't treat descriptions in this file as requirements.** Words like "never", "intentionally" and "the mental model" describe what the code did when the line was written. Rules in §2 are requirements.

## 4. Where to change things

| You want to… | Edit | Then also update |
|---|---|---|
| Add or rename a backend URL, env var, harness provider id | `providers/endpoints.py` (single source of truth) | `tests/test_http_endpoints.py` |
| Change ALCF cluster list | `config.py:DEFAULT_ALCF_CLUSTERS` | README tables, `backends` in `model_meta.json` |
| Recommend / un-recommend / reorder a model | `data/model_meta.json` (`recommended`, `priority`). **No code change.** | nothing (applied on next catalog read) |
| Add a metadata field | `data/meta.py:_META_FIELDS` | `tests/test_model_meta.py` (`REQUIRED_FIELDS`/`NUMERIC_FIELDS`), `tests/test_meta.py` |
| Refresh benchmark scores and reference prices | `pixi run -e dev benchlm-scores` (dry-run); `--write` applies both. Use `--snapshot` and `--pricing-snapshot` for offline input | see `ATTRIBUTION.md` (CC BY-NC 4.0) |
| Change what a harness writes | `harnesses/<name>.py` → `render()` | `tests/test_harness_<name>.py` |
| Add a new harness | new `harnesses/<name>.py`, add class to `HARNESS_ADAPTERS` in `harnesses/__init__.py` | new test file modeled on `test_harness_maki.py` |
| Change which models are "syncable" | `harnesses/base.py:is_syncable_model` | **ask the user first**: it's the trust boundary |
| Harness picker order / preselection | `ui/pages/harnesses.py:_sort_models`, `offered_models` | `tests/test_ui_pages.py` |
| Models table default filter | `ui/components/model_card.py:filter_models` | `ui/pages/overview.py` provider and aggregate recommended/new counts **and** `cli.py` `models list` (all three must match) |
| Live test-call ("Test after sync") | `services/probe.py`, each harness's `test_call()` | `tests/test_probe.py` |
| Secrets / ALCF login detection | `utils/secrets.py` (`resolve_token`, `alcf_token_stored`) | `tests/test_secrets.py` |
| Sync/undo orchestration, backups journal | `services/propagate.py` | `tests/test_propagate.py`, `tests/test_harness_registry.py` |

Find a symbol fast: `grep -rn "def is_syncable_model" src`.

## 5. Harnesses: how sync and swap work

Each harness adapter implements `render(sel, catalog) -> dict` (the new config) and inherits `sync()`/`preview()` (diff, atomic write, `<file>.bak.<timestamp>` backup).

- **Managed set.** The only provider blocks argopinion may write are `Endpoint.opencode_id` values: `argo`, `asksage-openai`, `asksage-anthropic`, `alcf-inference-<cluster>`. Anything else (`openrouter`, …) is never modified, reordered, or deleted.
- **Syncable model** = `recommended is True` **and** `supports_tools`. `recommended is None` means a "new arrival" (🆕). It shows in the UI and the picker, but sync never adds it automatically.
- **Sync** (`render(None)`, `harnesses sync`, UI "Sync All"):
  - For each endpoint that has models in the catalog: add any missing syncable models.
  - If the managed block doesn't exist yet and there are syncable models, **create it** (opencode, maki, pi). This is how a fresh config gets populated.
  - Skip endpoints with zero catalog models (not connected or offline). Don't treat that as "all removed".
  - Skip Argo when the username is unknown (`IncompatibleSelection`).
  - For a missing opencode config only, set an initial default from models added by sync: lowest priority first (missing last), then provider id and model id. The preview includes it. Never change or add a default in an existing config; other adapters never set one during sync.
  - Never delete unless `--prune` (gone from catalog) or `--prune-nonrecommended`. The planner passes both options to opencode, maki, and pi for CLI and UI sync.
  - Running it twice must not change the file (the bytes stay identical).
  - Sync All is enabled only if a cached-catalog dry-run with both prune options finds a change; this keeps prune-only work accessible. Preview Updates rechecks availability and explains errors or no-ops. The dialog still defaults both prune options off.
  - Affected models in previews may be missing or non-syncable and may be retained or pruned; inspect the diff for planned changes.
  - Every skipped endpoint records a reason in `adapter.last_notes` (`NOTE_NO_MODELS` / `NOTE_NO_SYNCABLE` / `NOTE_NO_USERNAME` in `harnesses/base.py`). `propagate.build_plan` turns these into `HarnessPlan.notes` with `format_sync_notes`, and the CLI and Sync Center show them as `ℹ` lines. If notes exist, the result says "nothing to add", never "up to date". A new adapter with a model list must fill `last_notes` too.
  - With no config file, sync creates one only when `render(None)` returns something non-empty. Otherwise the item is skipped and the notes explain why. `render(None)` must return `{}` for a missing file when it has nothing to add (don't write an empty `{"provider": {}}`).
  - `claude-code` sync is a no-op. It has no model list, only a selected model.
- **Swap** (`render(sel)`, `harnesses swap`, UI "Default Model Switcher"):
  - Model must be in the catalog unless `--force`.
  - Create the block if missing, add the model entry if missing, set the default.
  - maki: exactly one managed block has `default_model`; clear it from the others.
  - pi: the default lives in a second file. `preview()`/`sync()` cover `models.json` **and** `settings.json` (`defaultProvider`/`defaultModel`), each written only if changed, each with its own backup. A swap whose model entry already exists still updates the default; it says "nothing to do" only when both files already match. `config_paths` lists both, and `SyncResult.extra_writes` records the second write so Undo restores both (`propagate._record_sync` stores it as `extra` in the history entry). Sync-all never touches `settings.json`.
  - claude-code: blocks non-Anthropic-protocol models unless `--force`. Sets `apiKeyHelper = argopinion secret get <backend>`, never an inline key.
- **Secrets in configs** are references, never values: opencode `{env:VAR}`, maki `api_key_env = "VAR"`. Exception: Argo, whose "key" is the ANL username, not a secret.
- **Preview secrecy.** All harness preview and sync-result diffs redact literal authorization headers, including unrelated providers; JSON(C) masks them before diffing so escaped keys and reformatted values stay hidden. Existing assignment-style secret redaction remains in place. Maki masks sensitive TOML values before diffing. Actual config writes and backups retain existing credentials.
- **Formatting.** opencode targets the existing global `opencode.json` or `opencode.jsonc`, defaulting to `opencode.json` if neither exists. Both present, including dangling symlinks, is an error; a selected dangling symlink is also an error. Plans watch both names and undo refuses an ambiguous pair. Both formats accept JSONC and are rewritten as plain JSON only if something changed. It uses V1 `provider` (npm/options, model modalities) by default or V2 `providers` (native package/settings, model capabilities) when already present; both maps together are an error. Existing blocks are not migrated. Sync and swap refuse affected managed V1 blocks with V2 package/settings fields, with actionable errors; these blocks cannot be probed. New V1 model entries include attachment and tool_call flags when known; V2 entries include capabilities.tools when known. maki is TOML via `tomllib` + `tomli_w`.

## 6. Providers and catalog: known traps

- Dashboard provider connections do not refresh the catalog. Successful saves show inline guidance to use Models → Refresh, including when credentials were saved while unreachable; failures do not show it.

- **Argo `/models` is misleading.** `internal_id` is the real model id (`id` is a label). `created` is the same for every model, so it's discarded. `providers/argo.py` handles both.
- **ALCF is per-cluster.** `/resource_server/{cluster}/models`; protocols come from `capabilities.api_protocols`. Only `sophia` is vLLM (`sophia/vllm/v1`); the others use `<cluster>/api/v1`.
- **Model identity** = `provider + cluster + id` (`data/catalog.py:_model_key`). If you rename a provider or cluster string, every model shows up as removed and re-added.
- **Catalog cache:** `~/.cache/argopinion/catalog.json`, 15-min TTL (`config.CATALOG_TTL_SECONDS`). A failed provider keeps its last good models, marked `stale=True`.
- **Metadata merge** (`data/meta.py:merge_meta`) runs on refresh **and** on every cached read, so editing `model_meta.json` takes effect without a network call. Merge rules:
  - key absent in the bundled entry → keep the cached value
  - explicit `null` → clear the cached value
  - non-numeric junk like `"N/A"` → ignored
- **`priority`** (optional int, lower = first) decides the picker's preselected default. Without it, sorting is alphabetical, which can preselect a broken model. Current verified ALCF order starts with `muse-spark-bf16`. Check `model_meta.json` for the rest.
- **`score`** is often `null`. Never assume it exists when sorting or ranking.
- **Price provenance:** the source-registry format uses root-level `price_sources` to register price sources and per-entry `price_source` markers to identify them. BenchLM reference prices use the `benchlm` marker; do not duplicate the source URL in each model entry.
- **Pricing** in the Models dashboard and CLI treats ALCF-hosted models as free for both input and output: this on-prem exception also uses zero for price sorting, regardless of BenchLM reference prices. For non-ALCF models, verified BenchLM prices are reference USD per million input/output tokens for the model (sometimes a base-model alias), not necessarily provider charges. The dashboard renders zero prices as `free`; a BenchLM zero can mean self-hosting before infrastructure costs, not free provider service. The Argo `gpto3`, `gpto3mini`, and `gpto4mini` aliases use the `o3`, `o3-mini`, and `o4-mini` base slugs for both scores and prices.

## 7. Probes ("Test after sync")

- `services/probe.py`: `probe_openai` (`/chat/completions`), `probe_responses` (`/responses`), `probe_anthropic` (`/v1/messages`). They send a short prompt with a 64-token budget.
- Contract: **never raise**, **never include the token in `detail`**, return `TestResult(ok, latency_ms, detail)`. Redact tokens before truncating HTTP errors, success text, or failure reasons. An empty reply counts as a failure.
- AskSage OpenAI models reject `max_tokens`. `probe_openai` retries once with `max_completion_tokens`.
- opencode `test_call` reads the selected global `opencode.json` or `opencode.jsonc`'s supported explicit credentials, including `{env:VAR}` from argopinion's environment and Argo's Bearer header; it never falls back to argopinion's keyring or ALCF tokens. Missing variables, missing model entries, ambiguous or dangling global config paths, and unsupported configurations fail explicitly; only known endpoints are probed and redirects are refused. AskSage OpenAI uses the Responses probe for its V1 `@ai-sdk/openai` or V2 native Responses package. OpenCode's own environment, saved credentials and project overrides may differ, so this is not a full end-to-end OpenCode test.
- maki `test_call` resolves credentials the way **maki itself** would: inline `api_key` → env var named by `api_key_env` (if unset, report a failure naming the variable; do *not* fall back to the keyring) → `resolve_token()` only for legacy blocks.
- Upstream failures you can't fix: ALCF `404 endpoint_not_found` (stale model id), `503 … not ready` and long cold-start timeouts (often on `sophia`). Report them; don't paper over them.

## 8. State, secrets, tests

- Paths (XDG; everything moves under `ARGOPINION_HOME` if it's set):
  - settings: `~/.config/argopinion/`
  - catalog cache: `~/.cache/argopinion/`
  - logs: `~/.local/state/argopinion/`
  - harness registry + backup journal: `~/.argopinion/harnesses.toml`
- Secrets:
  - Argo and AskSage keys live in the OS keychain (`keyring`).
  - ALCF tokens come from `alcf-tokens` (`login`, `get-token`), are short-lived, and are resolved fresh each time via `resolve_token("alcf")`.
  - An IRI-only token does not count as logged in.
- Test pattern:
  ```python
  def test_x(isolated_home):            # sets HOME + ARGOPINION_HOME to tmp, stubs keyring
      path = isolated_home / ".config" / "opencode" / "opencode.json"
      ...write starting config...
      res = OpenCodeHarness().sync(None, catalog)   # build Catalog/ModelInfo by hand
      ...assert on file contents...
  ```
  Stub the network: monkeypatch `get_json` / `probe_*`, or use `responses`. Always include a **fresh/empty config** case for harness changes (see §3).

## 9. Style

- Python ≥ 3.11, ruff line length 110. Match the surrounding code. Don't add comments unless they explain a non-obvious *why*.
- Keep diffs small and focused. Don't reformat files you aren't changing.
- Finish with: `pixi run -e dev test` green, `pixi run -e dev lint` clean, and a short summary of what changed and what you could not verify.
