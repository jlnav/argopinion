# Argopinion

![Overview](docs/images/overview.png)

Easy model updates, swaps, and recommendations (soon) for ANL AI.

Connect and switch models and services without manually adjusting files or variables.
Easily sync harnesses (e.g. Claude Code) and compare cost/performance.

Manages settings for **[Claude Code](https://claude.com/product/claude-code), [OpenCode](https://opencode.ai/), [Pi](https://pi.dev/), and [Maki](https://maki.sh/)**. I'm very happy to add more.

Combines information, recommendations, and updates for ANL AI models from multiple backends:
**Argo, [AskSage](https://chat.asksage.anl.gov/), and [ALCF](https://docs.alcf.anl.gov/services/inference-endpoints/)** (clusters `sophia`, `metis`, `minerva`, `tara`).

## Installation

```bash
git clone https://github.com/jlnav/argopinion && cd argopinion
pip install -e .
```

Requires Python >= 3.11. Use `argopinion` or the alias `ao` (e.g. `ao status` ≡ `argopinion status`). Also
installs `alcf-tokens` for ALCF login.

## Quick Start:

### Start Argopinion

```bash
ao
NiceGUI ready to go on http://127.0.0.1:7777
```

Click or copy/paste the link into a browser. Click **CONNECT** on the left side.

### 1. Connect to an AI provider

![connect](docs/images/connect.png)

New users should start with **Argo**. Enter
your ANL username. Click CONNECT to save.

### 2. Connect Harnesses

![Harnesses](docs/images/harnesses.png)

Detects harnesses like Claude Code and OpenCode. Saves them
for syncing with the connected AI providers.

a. Click **HARNESSES** on the left side.

b. In the Sync Center, click **SCAN FOR HARNESSES**. click **SAVE**.

![Scan](docs/images/scan.png)

### 3. Sync Harnesses

![Sync](docs/images/sync.png)

> Backups of configuration files are **ALWAYS** made before adjusting.

In the Sync Center, click **SYNC ALL**.

There may be no updates, in which case **SYNC ALL** won't be selectable.

## CONNECT (AI Providers)

### Argo

> ANL's primary provider. Serves a large catalog of proprietary models. Must be on the ANL internal network.

Enter your ANL username. Click CONNECT.

### AskSage

> Limited usage for a smaller selection of proprietary models.

Follow the directions to enter your API key.

### ALCF Inference

> Practically unlimited usage for western open models. *Must re-authenticate every few days.*

In a terminal: `pip install alcf-tokens; alcf-tokens login inference`

Back on the webpage, click CONNECT.

## Browse Models

Click **Refresh** to load model info from connected services. Filter by free
and sort by benchmark score or price.

![models](docs/images/models.png)

## Backend Swap

**Primarily for Claude Code users**. Click **HARNESSES**, scroll down to
**Default Model Switcher**.

Choose your Harness to adjust. Select an alternative Backend to source
models from. Browse and select a compatible model.

Changes to your config file are previewed first, with the previous version
always backed up.

![swap](docs/images/swap.png)

## FAQ

### Why not use a proxy or router?

`argopinion` is primarily a *configuration, discovery, and curation* tool
for keeping your settings and models up-to-date. No routing or API translation.

For example, if you'd like to use OpenAI models with Claude Code, use
[LLM-Rosetta](https://github.com/Oaklight/llm-rosetta). Alternatively, use
`argopinion` if you'd like to discover and use other models that are *already
compatible* with Claude Code.

### Where are all the other models?

I manually curate the default list of models; that's where the `opinion` comes from!

The others can still be viewed on the Models Dashboard by toggling `Show all models`.

`argopinion` isn't *especially* intended for researchers or developers using older or
weaker models for reproducibility, benchmarking, or other relatively fine-grained
evaluative purposes.

### Why are AskSage models with non-zero pricing listed as "free"?

Their usage doesn't contribute to Argo per-token costs or limits. AskSage usage comes out of a *pre-paid* pool.

### Does Argopinion enable features, display logging or statistics, or fix rate-limits?

No, sorry!

<!--## HARNESSES-->

<!--## Advanced: Command-line interface

```bash
# 1. Connect the backends you have access to
argopinion connect argo                 # asks for your ANL username
argopinion connect asksage              # asks for an AskSage API key
alcf-tokens login inference             # ALCF: Globus login in your browser (once per token lifetime)
argopinion connect alcf                 # all clusters; or --cluster sophia|metis|minerva|tara

# 2. Check what you can use
argopinion status                       # one line per backend: reachable? authenticated? models?
argopinion models list --refresh        # recommended (★) and new (🆕) tool-capable models

# 3. Put those models into your coding tools
argopinion harnesses scan               # find installed harnesses, choose which to manage
argopinion harnesses sync               # preview diff → confirm → write (with backups)
argopinion harnesses swap --harness opencode --backend alcf --cluster minerva --model muse-spark-bf16
```

----->
<!--
## Usage — Dashboard

The dashboard has five tabs: Overview, Connect, Models, Harnesses, Recommend (stub). The **CLI mirror** block under each section is the headless equivalent.

### 1. Connect — One place for all backends

Solves: *"It's hard to connect to non-Argo free sources and know which account to use."*

| Control | What it does |
|---|---|
| **Argo → Connect** | Stores your ANL username (Argo authenticates by username). |
| **AskSage → Validate & Save** | Validates an API key and stores it in the OS keychain. One key covers both the OpenAI- and Anthropic-compatible AskSage endpoints. |
| **ALCF → Connect** | Uses the token from `alcf-tokens` (you run `alcf-tokens login inference` in a terminal first; the page shows the steps). A cluster dropdown picks one cluster or all of them. |
| **Connect All** | Walks through Argo → AskSage → ALCF. |

After saving a connection in the dashboard, open **Models → Refresh** to load its models into the catalog. Connecting does not refresh it automatically.

Backends at a glance: Argo (ANL gateway), AskSage (free, limited tokens), ALCF (free, unlimited tokens, models vary by cluster and some may be cold or offline).

CLI mirror:
```bash
argopinion connect argo
argopinion connect asksage
argopinion connect alcf [--cluster sophia|metis|minerva|tara]   # default: all clusters
argopinion connect all
argopinion secret get argo|asksage|alcf   # prints only the credential on stdout (safe for scripts / apiKeyHelper)
```

### 2. Models — Strongest models, without the research

Solves: *"Hard to know which models are strongest, or good on ALCF."*

A single **Model Catalog** table, aggregated from all connected backends:

- **Default view:** tool-capable models that are either **★ recommended** (curated) or **🆕 new arrivals**. A new arrival was discovered live but nobody has curated it yet. Toggles reveal non-recommended and non-tool models.
- **Sort:** `Strongest` (BenchLM score; models without a score sort last), `Cheapest`, `Most expensive`.
- **Filters:** search, backend, show all, include non-tool models, free models only.
- **Badges:** `★` recommended, `🆕` new arrival, `🛠` tools, `👁` vision, `💰` free tier.
- **Compare:** tick up to 3 models → side-by-side dialog (context, capabilities, score, price, Anthropic compatibility).
- **Details → ★ Recommend / Dismiss:** curates a model with one click. This writes `recommended` to the bundled `model_meta.json` and takes effect immediately; no code change is needed.

> **Prices:** In the Models dashboard and CLI, ALCF-hosted models are the on-prem exception: input and output are free, and price sorting treats them as zero regardless of BenchLM prices. For non-ALCF models, verified BenchLM reference prices are USD per million input/output tokens for the model (sometimes a base-model alias), not necessarily what a provider charges. A BenchLM zero may mean self-hosting before infrastructure costs, not free provider service. Missing prices show "—". Scores also come from BenchLM and are missing for many ALCF models; see `ATTRIBUTION.md`.

**Planned:** `Newest` sort, context-length filter, "Add Best" / "Add Selected → Harnesses", and per-column `(?)` tooltips.

CLI mirror:
```bash
argopinion models list                      # default: recommended + new-arrival, tool-capable models
argopinion models list --all                # also include non-recommended models
argopinion models list --all --include-non-tools   # everything (--include-non-tools only matters with --all)
argopinion models list --refresh            # force a live refresh (otherwise a 15-min cache, refreshed when stale)
argopinion models list --backend alcf       # one backend (argo | asksage | alcf)
argopinion models list --sort strongest|cheapest|most-expensive [--free-only]
argopinion models compare gpt-oss-120b <id2> <id3>
argopinion models check-new                 # live refresh; prints new / changed / removed since the last cache
```

### 3. Harnesses — Stop editing config files by hand

Solves: *"Hard to swap backends in Claude Code"* and *"Hard to keep all harness configs up to date."*

Supported harnesses and the files argopinion manages:

| Harness | Config | Notes |
|---|---|---|
| Claude Code (`claude-code`) | `~/.claude/settings.json` | Only one active model, so sync does nothing for it. Use swap. Only models marked Anthropic-`/v1/messages`-compatible (`anthropic_ok`) are allowed unless `--force`; backends with no Anthropic endpoint are always refused. |
| opencode | `~/.config/opencode/opencode.json` or `opencode.jsonc` | Uses the existing file (defaults to `.json`); fails if both exist. JSONC comments and trailing commas are accepted. |
| maki | `~/.config/maki/providers.toml` | |
| pi | `~/.pi/agent/models.json` (+ `settings.json` for the default) | Honors `PI_CODING_AGENT_DIR`. |

argopinion only ever writes **its own provider blocks** (`argo`, `asksage-openai`, `asksage-anthropic`, `alcf-inference-<cluster>`). Other providers in your config (openrouter, …) are never touched.

**A) Default Model Switcher** (top of tab)

Pick harness → backend → (ALCF cluster) → model, then **Preview** or **Apply**.

- The model list puts ★ recommended models first, then 🆕 new arrivals (marked "new arrival"). Curated `priority` in `model_meta.json` decides the preselected default (e.g. `muse-spark-bf16` on ALCF).
- Apply creates the provider block if needed, adds the model, and makes it the harness's default model.

**B) Sync Center** (bottom of tab)

The app keeps a registry of every harness it manages (`~/.argopinion/harnesses.toml`).

| Button | What it does |
|---|---|
| **Scan** | Finds installed harnesses; you choose which to manage. |
| **Check for Updates** | Dry run: shows the diff each harness would get, using the cached catalog. Refresh the catalog on the Models tab first for live data. |
| **Sync All** | Adds recommended, tool-capable models to each managed harness. Shows a preview diff → confirm → write. |
| **Test after sync** | Sends a tiny prompt through each updated harness's configured model and shows `✓ / ✗` with the reason. |
| **Undo Last Sync** | Restores every file written by the last sync/swap from its backup. |

What **sync** does:

- Adds missing ★ recommended + tool-capable models. 🆕 new arrivals are never added automatically; recommend them first or pick one with swap.
- **Creates** argopinion's provider blocks (and the config file, if it doesn't exist) when a backend has models to add, so a fresh install gets populated on the first sync.
- New OpenCode configs use the V1 `provider` format, compatible with V1 and V2; existing V2 `providers` maps retain their format. Configs containing both maps are rejected. Existing blocks are not migrated: sync or swap refuses an affected managed V1 block with V2 `package` or `settings`, with guidance for manual correction. New model entries include known vision and tool capabilities.
- When creating a new OpenCode config, sets an initial default among the models added: lowest priority first (missing priorities last), with provider and model IDs as tie-breakers. The preview shows the choice. Sync never changes the default in an existing config; use swap to choose another.
- Never removes anything unless you pass `--prune` (models the backend no longer offers) or `--prune-nonrecommended` (opencode, maki, pi).
- When nothing is written, it says **why**, per backend. Examples: "no models in the catalog — not connected, offline, or never refreshed", "none are recommended + tool-capable", "Argo username unknown". Running sync again when nothing changed leaves the files byte-identical.
- Every written file is backed up first to `<file>.bak.<timestamp>`.

**Test after sync** reports upstream problems as failures; it doesn't hide them:

- a missing env var (e.g. `ALCF_INFERENCE_API_KEY` not set for maki or opencode)
- ALCF `404 endpoint_not_found` (a stale model id)
- ALCF `503 … not ready` or timeouts while a cluster cold-starts (common on `sophia`; retry later)

The OpenCode test checks supported credentials in its global config using argopinion's environment. It is not an end-to-end OpenCode invocation: OpenCode's own environment, saved credentials, or project settings may differ.

CLI mirror:
```bash
argopinion harnesses scan [--yes]
argopinion harnesses check                            # dry-run diff for every managed harness
argopinion harnesses sync --dry-run
argopinion harnesses sync --test                      # sync + test-call each
argopinion harnesses sync --prune                     # also remove models the backend no longer offers
argopinion harnesses sync --prune-nonrecommended      # also remove managed models that are not recommended/tool-capable
argopinion harnesses swap --harness claude-code --backend alcf --cluster sophia --model gpt-oss-120b [--test] [--force]
argopinion harnesses undo                             # restore previous configs from the last sync/swap's backups
```

### 4. Recommend — Personal, not just a table

> **Not implemented yet (stub).** `argopinion recommend` exits with "not implemented yet". This section is the design spec.

Solves: *"Personal recommendations so users don't need to compare everything themselves."*

A short wizard + optional chat:

1. **I am a…** `[AI Developer] [App Developer / Scientist / Student] [Not a developer]` — changes weighting (cost vs. coding strength vs. autonomy).
2. **My task is…** `[Chat] [Code gen] [Agents / autonomous workflows] [RAG] [Vision]` + **Budget:** `[Free only] [ANL budget] [Cheapest capable]`
3. → **Recommendation Card:** "Use X on Argo for quality, Y on ALCF for unlimited free runs" with **Why?** cost/benefit breakdown and **Apply to Claude Code** button directly.

Extras:
- **Ask AI:** Chat box grounded in the live catalog + bundled benchmark scores — e.g. "What's best for 100k-token RAG?"
- **Cost Calculator:** Slider for tokens/month → estimated $ across backends (needs provider-specific pricing first).

CLI mirror — **not implemented yet (stub)**:
```bash
argopinion recommend --role ai-developer --task agents --budget free-only
argopinion recommend chat "best ALCF model for code review?"
```

---

## How it fits together

```
[Connect] → [Models: browse / compare / ★ curate] → [Harnesses: Sync All or Switch default → Test after sync]
                              ↕
                  [Recommend wizard] — Planned
```

- Beginners: `argopinion` → **Connect All** → **Harnesses → Sync All** (or pick a default in the Switcher) → **Test after sync**.
- Power users: sort/compare, curate ★/🆕 models, pick an ALCF cluster, sync several harnesses at once, verify with test calls, undo if needed.

## Notes

- **State:** settings in `~/.config/argopinion/`, catalog cache in `~/.cache/argopinion/catalog.json`, logs in `~/.local/state/argopinion/`, harness registry in `~/.argopinion/harnesses.toml`. If `ARGOPINION_HOME` is set, all of these live under it instead.
- **Secrets:** Argo/AskSage in the OS keychain (`keyring`). ALCF tokens are owned by `alcf-tokens` and are never copied anywhere.
- **Catalog refresh:** cached for 15 minutes. If a backend is unreachable, its last known models are kept and marked stale. Harness writes always go through preview + backup.
- **Curation:** `src/argopinion/data/model_meta.json` holds `recommended`, `priority`, display names, scores, and reference prices. Editing it (or using ★ Recommend / Dismiss) takes effect on the next catalog read.
- **BenchLM scores and reference prices:** bundled in `model_meta.json` under CC BY-NC 4.0; see `ATTRIBUTION.md`. Run `pixi run -e dev benchlm-scores` for a dry run; pass `--write` to apply both scores and prices. For offline input, provide both `--snapshot <models.json>` and `--pricing-snapshot <pricing.json>`.

## User Stories → Features Map

| Pain | Feature | Status |
|---|---|---|
| Swap Claude Code backends manually | **Harnesses → Default Model Switcher → Apply** / `harnesses swap` |
| Keep all harness configs current | **Harnesses → Check for Updates → Sync All → Test after sync + Undo** | ✓ |
| Use AskSage/ALCF alongside Argo | **Connect → Connect All**, unified catalog with backend + free badges | ✓ |
| Know strongest models + ALCF "good" models | **Models → Sort/Compare + ★/🆕 badges + curated priority** | ✓ (reference prices when available; "Newest" planned) |
| Don't want to compare manually | **Add Best** + **Recommend wizard/chat/cost calculator** | Planned |

----->
