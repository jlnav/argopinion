# argopinion

> **Status:** CLI slice implemented (`connect`, `status`, `models`, `harnesses` for Claude Code + opencode). Dashboard, LiteLLM proxy, recommend, and doctor are WIP — see `PROGRESS.md`. The rest of this README is the design spec.

An ANL AI/model guide and utility.

Combines information, recommendations, and updates for ANL AI models from multiple backends — **Argo, AskSage, and ALCF** — into one unified interface.

> **Goal:** Beginners can connect and use ANL models without knowing which backend to use. Power users can swap backends, sync harnesses, and optimize cost/performance in one click.

## Installation

```bash
git clone https://github.com/jlnav/argopinion && cd argopinion
pip install -e .
```

Requires Python >= 3.11.

## Quick Start

```bash
argopinion              # opens dashboard in browser (NiceGUI)
argopinion status       # CLI health-check of all backends + harnesses
argopinion doctor       # diagnose auth / proxy / settings.json issues
```

First launch walks you through **Connect → Pick → Sync** in < 60s.

---

## Usage — Dashboard

Run `argopinion` to open `http://localhost:7777`. The dashboard has 4 tabs. Each is a 1-click solution to a user story.

### 1. Connect — One place for all backends

Solves: *“It’s hard to connect to non-Argo free sources and know which account to use.”*

| Button | What it does |
|---|---|
| **Connect Argo / AskSage / ALCF / All** | OAuth/API-key flow in-app. No `.env` editing. Shows `● Connected / ○ Not connected / ⚠ Token expiring` |
| **ALCF Cluster Picker** | Dropdown: `sophia / polaris / ...` — remembers per-cluster model availability. `Test` button curls the endpoint and shows latency |
| **Proxy: Off → On** | Starts/stops the local LiteLLM translation proxy in background (needed for non-Anthropic models in Claude Code etc.). Managed automatically; manual toggle + port display + logs |

> Beginners just click **Connect All**. The app handles Argo vs. AskSage (free, limited tokens) vs. ALCF (free, weaker, unlimited) as unified inference sources with badges:
> `🟦 Argo · 🟨 AskSage · 🟩 ALCF` — you pick a model, not a backend.

CLI mirror:
```bash
argopinion connect argo
argopinion connect alcf --cluster sophia
argopinion connect all
argopinion proxy start|stop|status
```

### 2. Models — Newest / Strongest / Cheapest, without the research

Solves: *“Hard to know which models are newest, strongest, cheapest, or good on ALCF.”*

A single **Model Catalog** table, aggregated from all connected backends:

- **Sorts:** `Newest ▾ | Strongest | Cheapest | Most Expensive` — one click.
- **Filters:** Backend, context length, vision/tool-use, free-tier eligible.
- **Badges:** `★ Recommended`, `🆕 New (7d)`, `👑 Strongest in class`, `💰 Free` — driven by personal recommendation engine + Artificial Analysis charts (cached daily).
- **Compare:** Checkbox 2–3 models → **Compare side-by-side** drawer (price per 1M, latency, strengths, ALCF cluster notes).
- **(?) tooltips:** Every column has a `?` explaining e.g. “Strongest = highest Artificial Analysis coding score” vs. “Newest = backend release date”.

Key actions:

| Button | What it does |
|---|---|
| **Add Best** | One-click adds the top-recommended model per category (no decision paralysis). Respects your connected backends |
| **Add Selected → Harnesses** | Queues chosen models for the next Sync (see §3) |
| **Details → Recommend** | Jumps to Recommend tab pre-filled with model context |

CLI mirror:
```bash
argopinion models list --sort strongest --free-only
argopinion models compare gpt-4o claude-3.5-sonnet llama-3.1-405b
argopinion models check-new   # curls each backend, shows "3 new models available"
```

### 3. Harnesses — Stop editing `settings.json` by hand

Solves: *“Hard to swap backends in Claude Code”* and *“Hard to keep all harness configs up-to-date.”*

**A) Active Harness Switcher** (top of tab)

```
Active Harness: [Claude Code ▾]   Backend: [Argo ▾]   Model: [claude-3.5-sonnet (Argo) ▾]   [ Apply ✓ ]
                                   Proxy: auto-managed (LiteLLM) — non-Anthropic models translated transparently
```

- Detected harnesses auto-listed: Claude Code, Open WebUI, Continue, etc. (from known `settings.json`/`config.json` paths).
- Changing Backend/Model and hitting **Apply** rewrites the correct config + restarts proxy if needed. No manual JSON.
- **Swap ALCF backend** is just another Backend option inside the same dropdown.

**B) Sync Center** (bottom of tab)

The app keeps a log of every harness/config path it manages (`~/.argopinion/harnesses.toml`).

| Button | What it does |
|---|---|
| **Scan for Harnesses** | Finds local harness configs; let user check/uncheck which to manage |
| **Check for Updates** | Curls each backend first, shows diff: `+ gpt-4.1 · ~ claude-3.5-new · - retired-model` *before* writing |
| **Sync All** | Updates all managed `settings.json` to latest models. Shows preview diff → confirm → write |
| **Test After Sync** | Auto-runs a tiny test prompt against each updated harness/backend, shows `✓ pass / ✗ fail` with logs |

Non-destructive by default: backups to `settings.json.bak.<timestamp>` + **Undo Last Sync**.

CLI mirror:
```bash
argopinion harnesses scan
argopinion harnesses check          # preview new/retired models
argopinion harnesses sync --dry-run
argopinion harnesses sync --test    # sync + test-call each
argopinion harnesses swap --harness claude-code --backend alcf --model llama-3.3-70b --cluster sophia
```

### 4. Recommend — Personal, not just a table

Solves: *“Personal recommendations so users don’t need to compare everything themselves.”*

A short wizard + optional chat:

1. **I am a…** `[AI Developer] [App Developer / Scientist / Student] [Not a developer]` — changes weighting (cost vs. coding strength vs. autonomy).
2. **My task is…** `[Chat] [Code gen] [Agents / autonomous workflows] [RAG] [Vision]` + **Budget:** `[Free only] [ANL budget] [Cheapest capable]`
3. → **Recommendation Card:** “Use X on Argo for quality, Y on ALCF for unlimited free runs” with **Why?** cost/benefit breakdown and **Apply to Claude Code** button directly.

Extras:
- **Ask AI:** Chat box grounded in the live catalog + Artificial Analysis data — e.g. “What’s cheapest for 100k-token RAG?”
- **Cost Calculator:** Slider for tokens/month → estimated $ across backends.

CLI mirror:
```bash
argopinion recommend --role ai-developer --task agents --budget free-only
argopinion recommend chat "best ALCF model for code review?"
```

---

## How it fits together

```
[Connect All] → [Models: Add Best / Compare] → [Harnesses: Apply or Sync All + Test]
                          ↕
                    [Recommend Wizard] — shortcuts the decision
```

- Beginners: `argopinion` → **Connect All** → **Add Best** → **Apply to Claude Code** — 3 clicks.
- Power users: Sort/compare, pick ALCF cluster, sync 5 harnesses at once, verify with test-calls.

## Notes

- **LiteLLM proxy** runs on `localhost:4000` by default, startable with a button or `argopinion proxy start`. No manual config; argopinion writes the proxy config from your connected backends.
- **New-model checks** are cached (15 min) and never overwrite without preview + backup.
- **Charts:** Artificial Analysis data fetched daily, available offline after first run.

## User Stories → Features Map

| Pain | Feature/Button |
|---|---|
| Swap Claude Code backends manually | **Harnesses → Active Harness Switcher → Apply** (proxy auto-handled) |
| Keep all `settings.json` current | **Harnesses → Check for Updates (preview) → Sync All → Test After Sync + Undo** |
| Use AskSage/ALCF alongside Argo | **Connect → Connect All** — unified catalog with free/badges + ALCF Cluster Picker |
| Know newest/strongest/cheapest + ALCF “good” models | **Models → Sort/Compare + Badges + (?) tooltips + ALCF cluster notes** |
| Don’t want to compare manually | **Add Best** + **Recommend wizard/chat/cost calculator** |

---

Questions / assumptions to confirm with you:
1. Should `Sync All` be opt-in per harness (current: checkboxes) or truly all by default?
- Answer: opt-in per harness with checkboxes
2. Which ALCF clusters/backends should be first-class in the picker?
- Sophia, Metis, Minerva, and Tara. So all of them. I can provide backend URLs.
3. Do you want `argopinion` to auto-start the proxy on login, or only on explicit Apply/proxy toggle?
- Only on explicit apply/proxy toggle.
