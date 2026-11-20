"""Click CLI — `argopinion`, the headless mirror of the NiceGUI dashboard.

README is the spec. Every command below maps to a dashboard button/tab:

    argopinion                       → launch dashboard (http://127.0.0.1:7777)
    argopinion status                → health-check all backends + harnesses
    argopinion doctor                → diagnose auth / proxy / settings.json issues

    argopinion connect argo|asksage|alcf|all [--cluster]   → Connect tab (Connect All)
    argopinion proxy start|stop|status                     → Connect tab (LiteLLM toggle, localhost:4000)

    argopinion models list [--sort ...] [--free-only]      → Models tab (catalog table)
    argopinion models compare ID...                        → Models tab (side-by-side compare)
    argopinion models check-new                            → Models tab / Sync Center ("N new models available")

    argopinion harnesses scan                              → Harnesses tab (Scan for Harnesses)
    argopinion harnesses check                             → Harnesses tab (Check for Updates, preview diff)
    argopinion harnesses sync [--dry-run] [--test]         → Harnesses tab (Sync All, +Test After Sync)
    argopinion harnesses swap --harness H --backend B --model M [--cluster C]
                                                       → Harnesses tab (Active Harness Switcher → Apply)

    argopinion recommend [--role R --task T --budget B]    → Recommend tab (wizard)
    argopinion recommend chat "..."                        → Recommend tab (Ask AI)

All commands dispatch into services/* so the UI reuses the same code paths —
no logic lives here. Every subcommand is currently a stub raising
NotImplementedError.
"""

from __future__ import annotations

import click

from .config import DEFAULT_HOST, DEFAULT_PORT

SORT_CHOICES = ["newest", "strongest", "cheapest", "most-expensive"]


def _launch(host: str, port: int, reload: bool) -> None:
    from .app import run

    run(host=host, port=port, reload=reload)


@click.group(invoke_without_command=True)
@click.option("--host", default=DEFAULT_HOST, help="Bind host for the dashboard.")
@click.option("--port", default=DEFAULT_PORT, type=int, help="Dashboard port (README: 7777).")
@click.option("--reload", is_flag=True, help="NiceGUI auto-reload (dev).")
@click.pass_context
def cli(ctx: click.Context, host: str, port: int, reload: bool):
    """argopinion — ANL AI model utility. Bare `argopinion` opens the dashboard."""
    if ctx.invoked_subcommand is None:
        _launch(host, port, reload)


@cli.command()
@click.option("--host", default=DEFAULT_HOST)
@click.option("--port", default=DEFAULT_PORT, type=int)
@click.option("--reload", is_flag=True)
def start(host: str, port: int, reload: bool):
    """Launch the NiceGUI dashboard (README: http://127.0.0.1:7777)."""
    _launch(host, port, reload)


@cli.command()
def status():
    """Health-check every backend + harness; one line each (reachable? authenticated? models?)."""
    raise NotImplementedError  # → services.discovery.status_all()


@cli.command()
def doctor():
    """Diagnose: provider auth, proxy liveness, harness config parse errors, stale cache."""
    raise NotImplementedError  # → services.doctor.run_checks()


# ---------------------------------------------------------------- connect ---

@cli.group()
def connect():
    """Connect tab — store/validate provider credentials."""


def _cluster_option(f):
    return click.option("--cluster", default=None, type=click.Choice(["sophia", "minerva", "tara", "metis"]),
                        help="ALCF cluster (default: all known clusters).")(f)


@connect.command("argo")
def connect_argo():
    """Argo gateway (ANL). Auth mechanism TBD — see providers/argo.py."""
    raise NotImplementedError


@connect.command("asksage")
def connect_asksage():
    """AskSage (free, limited tokens) — single key shared by OpenAI + Anthropic protocols."""
    raise NotImplementedError


@connect.command("alcf")
@_cluster_option
def connect_alcf(cluster: str | None):
    """ALCF inference (free, weaker models, unlimited tokens). Token via alcf-tokens."""
    raise NotImplementedError


@connect.command("all")
@_cluster_option
def connect_all(cluster: str | None):
    """README 'Connect All' — walk through Argo → AskSage → ALCF, then refresh the catalog."""
    raise NotImplementedError


# ------------------------------------------------------------------ proxy ---

@cli.group()
def proxy():
    """LiteLLM translation proxy (localhost:4000) — serves non-Anthropic models to Claude Code et al."""


@proxy.command("start")
def proxy_start():
    """Start the LiteLLM sidecar on localhost:4000 (config generated from connected backends)."""
    raise NotImplementedError  # → services.proxy.start()


@proxy.command("stop")
def proxy_stop():
    """Stop the LiteLLM sidecar."""
    raise NotImplementedError  # → services.proxy.stop()


@proxy.command("status")
def proxy_status():
    """Is the proxy up? Which models does it route? Last port/health probe."""
    raise NotImplementedError  # → services.proxy.status()


# ------------------------------------------------------------------ models --

@cli.group()
def models():
    """Models tab — browse/compare the aggregated catalog."""


@models.command("list")
@click.option("--sort", type=click.Choice(SORT_CHOICES), default="strongest",
              help="README catalog sorts: newest | strongest | cheapest | most-expensive.")
@click.option("--free-only", is_flag=True, help="Restrict to free-tier models (AskSage/ALCF).")
def models_list(sort: str, free_only: bool):
    """Print the aggregated catalog (cached 15 min; use `models check-new` to refresh)."""
    raise NotImplementedError


@models.command("compare")
@click.argument("model_ids", nargs=-1, required=True)
def models_compare(model_ids: tuple[str, ...]):
    """Side-by-side: price / 1M tok, context, strength scores, ALCF cluster notes."""
    raise NotImplementedError


@models.command("check-new")
def models_check_new():
    """Curl every connected backend; print what's New/Changed/Removed since last cache."""
    raise NotImplementedError  # → services.discovery.refresh_all() + diff


# -------------------------------------------------------------- harnesses ---

@cli.group()
def harnesses():
    """Harnesses tab — detect, preview, sync Claude Code / opencode / pi configs."""


@harnesses.command("scan")
def harnesses_scan():
    """Detect installed harnesses via known config paths; add them to the registry (~/.argopinion/harnesses.toml)."""
    raise NotImplementedError


@harnesses.command("check")
def harnesses_check():
    """Preview: diff current config vs. latest models — no writes. (README: 'Check for Updates')"""
    raise NotImplementedError


@harnesses.command("sync")
@click.option("--dry-run", is_flag=True, help="Print unified diff without writing.")
@click.option("--test", "run_test", is_flag=True, help="After syncing, test-call each updated harness.")
def harnesses_sync(dry_run: bool, run_test: bool):
    """Sync all opted-in harnesses to latest models. Atomic writes + .bak backups. --test per README."""
    raise NotImplementedError


@harnesses.command("swap")
@click.option("--harness", required=True, type=click.Choice(["claude-code", "opencode", "pi"]))
@click.option("--backend", required=True, type=click.Choice(["argo", "asksage", "alcf"]))
@click.option("--model", "model_id", required=True, help="Model id, e.g. gpt-oss-120b")
@click.option("--cluster", default=None, type=click.Choice(["sophia", "minerva", "tara", "metis"]),
              help="ALCF cluster (required when --backend=alcf).")
def harnesses_swap(harness: str, backend: str, model_id: str, cluster: str | None):
    """Active Harness Switcher — point one harness at backend+model (auto-restarts proxy if needed)."""
    raise NotImplementedError


# --------------------------------------------------------------- recommend --

@cli.group(invoke_without_command=True)
@click.option("--role", type=click.Choice(["ai-developer", "app-developer", "not-a-developer"]))
@click.option("--task", type=click.Choice(["chat", "code", "agents", "rag", "vision", "long-context"]))
@click.option("--budget", type=click.Choice(["free-only", "anl-budget", "cheapest-capable"]))
@click.pass_context
def recommend(ctx: click.Context, role: str | None, task: str | None, budget: str | None):
    """Recommend tab — wizard: role + task + budget → ranked picks with cost/benefit rationale."""
    if ctx.invoked_subcommand is None:
        # README flow: wizard → ranked recommendations
        raise NotImplementedError  # → services.recommend.recommend(...)


@recommend.command("chat")
@click.argument("question", nargs=-1, required=True)
def recommend_chat(question: tuple[str, ...]):
    """Ask AI — free-form recommendation grounded in the live catalog + Artificial Analysis data."""
    raise NotImplementedError  # → services.recommend.chat(" ".join(question))


if __name__ == "__main__":
    cli()
