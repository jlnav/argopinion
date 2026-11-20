# PROGRESS — argopinion (ANL AI model utility)

_Status snapshot: skeleton aligned to README spec. Functional wiring intentionally unimplemented (all entry points raise `NotImplementedError`). Last updated 2026-11-19._

## What is done

The package skeleton now matches the README spec structurally — every documented
command, tab, button, and config path exists as a declared entry point with a
spec-accurate docstring. Nothing is functionally implemented yet.

- `pyproject.toml`: added `[project.scripts] argopinion= "argopinion.cli:cli"` and a `keyring` dep — `pip install -e .` now actually installs the `argopinion` command the README advertises.
- `cli.py`: rewritten — bare `argopinion` launches the dashboard; added `status`, `doctor`, `connect argo|asksage|alcf|all [--cluster]`, `proxy start|stop|status`, `models list|compare|check-new`, `harnesses scan|check|sync [--dry-run|--test]|swap`, `recommend [--role/--task/--budget]` + `recommend chat`, mirroring the README 1:1.
- `app.py` / `config.py`: default port 7777; harness registry at `~/.argopinion/harnesses.toml`; catalog cache (15-min TTL), Artificial Analysis daily cache, `~/.config/argopinion/litellm.yaml`; XDG layout documented.
- `services/proxy.py` (new): LiteLLM sidecar on :4000 — the README's "Proxy: Off → On"
  toggle (generated config from connected backends; auto-restart on swap).
- `services/doctor.py` (new): `argopinion doctor` diagnostics (auth / proxy / harness configs / cache / keyring).
- `services/discovery.py`, `propagate.py`, `recommend.py`: spec docstrings (diff toasts, backup+undo, wizard + chat + cost calculator). `discovery` defines a real `CatalogDiff` dataclass.
- `providers/base.py`: `ModelInfo` gained `price_input/output_per_mtok`, `aa_score`, `is_free` — feeds the Newest/Strongest/Cheapest sort and the 🆕/👑/💰 badges.
- `harnesses/`: `Harness` protocol gained `test_call()` ("Test After Sync"); `HARNESS_ADAPTERS` registry + `load_registry`/`save_registry`; `~/.argopinion/harnesses.toml` (Opt-in per harness, backup tracking); `opencode`/`pi` kept (README only names Claude Code, but the skeleton shipped them). Safety rails documented: atomic writes + `.bak.<timestamp>` backups + `Undo Last Sync`.
- `ui/`: `layout.py` (shared chrome) + all 5 pages (overview, connect, models, harnesses, recommend) + components (`key_form`, `model_card`, `harness_card`) — docstringed to the spec: Overview CTA → Connect → Models → Harnesses; badges, side-by-side compare, "Add Best", switcher + sync center with undo, recommend wizard + Ask AI + cost calculator. All `@ui.page` wiring is TODO.
- `README.md`: untouched (spec of record).

## Decisions taken from the README literally

- CLI name: `argopinion`
- Default dashboard port: `7777`
- LiteLLM proxy port: `4000`
- Harness registry: `~/.argopinion/harnesses.toml`
- Same 5 tabs as the README (Overview, Connect, Models, Harnesses, Recommend)

## Verification

- `python3 -m compileall src` — clean.
- CLI imports; `--help` renders for root, `recommend`, and `harnesses swap` with all spec'd options (`--cluster {sophia,minerva,tara,metis}` required when `--backend=alcf`).
- No network calls are made anywhere; no secrets are read at import time.

## Known gaps / caveats

- **pixi environment is broken**: it reports the env moved from `…/anlargopinion/.pixi/envs/default` to `…/argopinion/.pixi/…`. Run `pixi install` to recreate before using `pixi run`. Verification used system `python3`.
- Nothing works yet — by design. Every command/page raises `NotImplementedError`.
- `README.md` still reads as a shippable product. When functionality lands, split it: user-facing README or `docs/spec.md` for the design with status annotations.
- `litellm` is an optional dependency — not yet declared in `pyproject.toml`; the UI must degrade gracefully with install instructions.
- Open questions from the spec still unanswered:
  1. Should `Sync All` be opt-in per harness (current: registry opt-in) or truly all by default?
  2. Which ALCF clusters/backends ship as first-class in the picker?
  3. Should the proxy auto-start on login, or only on explicit Apply/toggle?
  4. `claude-code` CLI name vs `claude-code` adapter id — confirm intended naming.
- Argo auth mechanism is unknown (`providers/argo.py` docstring: "likely user-based auth, not API key") — needs confirmation before Connect can ship.
- `test_call` semantics for "Test After Sync" are defined but no adapter implements one yet.

## Next steps (suggested order)

1. `pixi install`; add `litellm` as optional dep; add ruff/black config if desired.
2. `config.load_settings()`/`save_settings()` + secrets (keyring path + `secrets.env` fallback).
3. `discovery.refresh_all` — ALCF + AskSage fetch first (they're deterministic HTTP), Argo TBD after auth answer.
4. `ui/pages/connect.py` + key_form — smallest end-to-end slice (connect → status dot).
5. `harnesses/claude_code.py` detect/preview/sync/test_call — the "headline" feature.
6. Remaining pages + proxy lifecycle; then write real README/dev docs to replace the aspirational one.
