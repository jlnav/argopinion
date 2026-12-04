"""Click CLI — `argopinion`, the headless mirror of the NiceGUI dashboard.

README is the spec. Command overview (maps to dashboard tabs where noted):

    argopinion                       → launch dashboard (http://127.0.0.1:7777) [not implemented yet]
    argopinion start                 → same as above [not implemented yet]
    argopinion status                → health-check all backends + harnesses
    argopinion doctor                → diagnose auth / proxy / settings.json issues [not implemented yet]

    argopinion connect argo|asksage|alcf|all [--cluster]   → Connect tab (Connect All)
    argopinion secret get PROVIDER   → print stored credentials
    argopinion proxy start|stop|status                     → LiteLLM toggle [not implemented yet]

    argopinion models list [--sort ...] [--free-only] [--all] [--include-non-tools] [--refresh]
                                     → Models tab (catalog table; --refresh forces refresh)
    argopinion models compare ID...  → Models tab (side-by-side compare)
    argopinion models check-new      → Models tab / Sync Center ("N new models available")

    argopinion harnesses scan        → Harnesses tab (Scan for Harnesses)
    argopinion harnesses check       → Harnesses tab (Check for Updates, preview diff)
    argopinion harnesses sync [--dry-run] [--test] [--prune]
                                     → Harnesses tab (Sync All, +Test After Sync)
    argopinion harnesses swap --harness H --backend B --model M [--cluster C]
                                     → Harnesses tab (Active Harness Switcher → Apply)
    argopinion harnesses undo        → Harnesses tab (Undo last Sync/Swap)

    argopinion recommend [--role R --task T --budget B]    → Recommend tab (wizard) [not implemented yet]
    argopinion recommend chat "..."                        → Recommend tab (Ask AI) [not implemented yet]

All commands dispatch into services/* so the UI reuses the same code paths —
no logic lives here beyond formatting. The not-implemented-yet commands raise a
stub NotImplementedError, which the root group turns into a friendly
"not implemented yet" message (exit code 2). Any other NotImplementedError
prints "error: <msg>" and exits 1 instead of crashing with a traceback.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any, NoReturn

import click

from . import config, providers
from . import harnesses as hreg
from .config import DEFAULT_HOST, DEFAULT_PORT
from .harnesses.base import Selection
from .services import discovery, propagate
from .utils import secrets

SORT_CHOICES = ["strongest", "cheapest", "most-expensive"]
BACKENDS = ["argo", "asksage", "alcf"]
CLUSTERS = ["sophia", "minerva", "tara", "metis"]


# ------------------------------------------------------------ plumbing -----

class _StubNotImplementedError(NotImplementedError):
    """Raised by built-in stub commands that are documented but not built yet.

    Kept distinct from plain NotImplementedError so the root group can give the
    stub-only "not implemented yet" treatment (exit 2) while real adapter errors
    surface as "error: <msg>" with exit 1.
    """


def _not_implemented(ctx: click.Context) -> None:
    click.echo(f"`{ctx.command_path}` is not implemented yet", err=True)
    raise click.exceptions.Exit(2)


def _not_implemented_or_fail(ctx: click.Context, exc: NotImplementedError) -> None:
    if isinstance(exc, _StubNotImplementedError):
        _not_implemented(ctx)
    click.echo(f"error: {exc or exc.__class__.__name__}", err=True)
    raise click.exceptions.Exit(1)


class FriendlyCommand(click.Command):
    """Stub NotImplementedError → "not implemented yet" (exit 2); other ones → "error: ..." (exit 1)."""

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except NotImplementedError as e:
            _not_implemented_or_fail(ctx, e)


class FriendlyGroup(click.Group):
    """Root/sub group class: children inherit FriendlyCommand / FriendlyGroup."""

    command_class = FriendlyCommand
    group_class = type  # subgroups use FriendlyGroup too

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except NotImplementedError as e:
            _not_implemented_or_fail(ctx, e)


def _fail(msg: str, code: int = 1) -> NoReturn:
    click.echo(f"✗ {msg}", err=True)
    raise click.exceptions.Exit(code)


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        widths = [max(w, len(c)) for w, c in zip(widths, row, strict=True)]
    lines = ["  ".join(c.ljust(w) for c, w in zip(r, widths, strict=True)).rstrip()
             for r in [headers, ["-" * w for w in widths], *rows]]
    return "\n".join(lines)


def _short(text: str | None, n: int = 70) -> str:
    if not text:
        return ""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _launch(host: str, port: int, reload: bool) -> None:
    from .app import run

    try:
        run(host=host, port=port, reload=reload)
    except NotImplementedError:
        # The dashboard itself is a documented stub (app.py raises bare NotImplementedError).
        raise _StubNotImplementedError from None


@click.group(cls=FriendlyGroup, invoke_without_command=True)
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


def _status_badge(st: Any) -> str:
    if st.reachable and st.authenticated:
        return "● ok  "
    if st.reachable:
        return "◐ auth"
    return "○ down"


@cli.command()
def status():
    """Health-check every backend + harness; one line each (reachable? authenticated? models?)."""
    statuses = discovery.status_all()
    if not statuses:
        click.echo("No providers enabled. Run `argopinion connect all`.")
        return
    width = max(len(s.provider) for s in statuses)
    for st in statuses:
        line = f"{_status_badge(st)}  {st.provider.ljust(width)}  {st.models_count:>4} models"
        if st.error:
            line += f"  {_short(st.error)}"
        click.echo(line.rstrip())


@cli.command()
def doctor():
    """Diagnose: provider auth, proxy liveness, harness config parse errors, stale cache."""
    raise _StubNotImplementedError  # → services.doctor.run_checks()


# ---------------------------------------------------------------- connect ---

@cli.group()
def connect():
    """Connect tab — store/validate provider credentials."""


def _cluster_option(f):
    return click.option("--cluster", default=None, type=click.Choice(CLUSTERS),
                        help="ALCF cluster (default: all known clusters).")(f)


def _enable_provider(settings: config.Settings, name: str) -> None:
    if name not in settings.enabled_providers:
        settings.enabled_providers.append(name)


def _do_connect_argo(username: str | None) -> bool:
    if not username:
        username = click.prompt("ANL username", default=os.environ.get("USER") or None)
    username = (username or "").strip()
    if not username:
        click.echo("✗ argo: username is required", err=True)
        return False
    prov = providers.ArgoProvider(username=username)
    ok: bool | None
    try:
        ok = prov.validate_key()
    except providers.ProviderError as e:
        ok = None if e.kind == "unreachable" else False
    if ok is False:
        # validate_key folds "unreachable" into False; distinguish via status().
        st = prov.status()
        if not st.reachable:
            ok = None
    if ok is False:
        click.echo(f"✗ argo: username {username!r} was rejected by the Argo gateway", err=True)
        return False
    if ok is None:
        click.echo("⚠ argo: gateway unreachable — are you on VPN/on-site? Saving username anyway.", err=True)
    settings = config.load_settings()
    settings.argo_username = username
    _enable_provider(settings, "argo")
    config.save_settings(settings)
    click.echo(f"✓ argo: connected as {username}" if ok else f"✓ argo: saved username {username}")
    return True


def _do_connect_asksage(key: str | None) -> bool:
    if not key:
        key = click.prompt("AskSage API key", hide_input=True)
    key = (key or "").strip()
    if not key:
        click.echo("✗ asksage: API key is required", err=True)
        return False
    try:
        ok = providers.AskSageProvider(api_key=key).validate_key(key)
    except providers.ProviderError as e:
        click.echo(f"✗ asksage: could not validate key ({_short(str(e))}); key not saved", err=True)
        return False
    if not ok:
        click.echo("✗ asksage: API key rejected", err=True)
        return False
    secrets.set_key("asksage", key)
    settings = config.load_settings()
    _enable_provider(settings, "asksage")
    config.save_settings(settings)
    click.echo("✓ asksage: key validated and stored in the keychain")
    return True


def _do_connect_alcf(cluster: str | None) -> bool:
    token = secrets.resolve_token("alcf")
    if not token:
        click.echo(
            "✗ alcf: no ALCF inference token found.\n"
            "  Install the helper:  pip install alcf-tokens\n"
            "  Then log in:        alcf-tokens login inference   (verify with `alcf-tokens test-token inference`)",
            err=True,
        )
        return False
    clusters = [cluster] if cluster else list(config.DEFAULT_ALCF_CLUSTERS)
    try:
        ok = providers.AlcfProvider(api_key=token, clusters=clusters).validate_key(token)
    except providers.ProviderError as e:
        ok = None
        click.echo(f"⚠ alcf: could not reach ALCF ({_short(str(e))}); saving clusters anyway.", err=True)
    if ok is False:
        click.echo("✗ alcf: token rejected (run `alcf-tokens login inference`)", err=True)
        return False
    # The token itself is never stored — alcf_tokens manages refresh.
    settings = config.load_settings()
    settings.alcf_clusters = clusters
    _enable_provider(settings, "alcf")
    config.save_settings(settings)
    click.echo(f"✓ alcf: connected ({', '.join(clusters)})")
    return True


@connect.command("argo")
@click.option("--username", default=None, help="ANL username (default: prompt, suggesting $USER).")
def connect_argo(username: str | None):
    """Argo gateway (ANL). Auth = `Bearer <ANL username>` (not secret; stored in config.toml)."""
    if not _do_connect_argo(username):
        raise click.exceptions.Exit(1)


@connect.command("asksage")
@click.option("--key", default=None, help="AskSage API key (default: hidden prompt).")
def connect_asksage(key: str | None):
    """AskSage (free, limited tokens) — single key shared by OpenAI + Anthropic protocols."""
    if not _do_connect_asksage(key):
        raise click.exceptions.Exit(1)


@connect.command("alcf")
@_cluster_option
def connect_alcf(cluster: str | None):
    """ALCF inference (free, weaker models, unlimited tokens). Token via alcf-tokens."""
    if not _do_connect_alcf(cluster):
        raise click.exceptions.Exit(1)


@connect.command("all")
@_cluster_option
def connect_all(cluster: str | None):
    """README 'Connect All' — walk through Argo → AskSage → ALCF, then refresh the catalog."""
    results: dict[str, bool] = {}
    steps = (
        ("argo", lambda: _do_connect_argo(None)),
        ("asksage", lambda: _do_connect_asksage(None)),
        ("alcf", lambda: _do_connect_alcf(cluster)),
    )
    for name, step in steps:
        try:
            results[name] = step()
        except click.Abort:
            raise
        except Exception as e:  # noqa: BLE001 - keep going with the other providers
            click.echo(f"✗ {name}: {_short(str(e)) or e.__class__.__name__}", err=True)
            results[name] = False
    click.echo("")
    click.echo("Summary: " + "  ".join(f"{'✓' if ok else '✗'} {n}" for n, ok in results.items()))
    if any(results.values()):
        try:
            catalog, _ = discovery.refresh_all(force=True)
            click.echo(f"Catalog refreshed: {len(catalog.all_models())} models.")
        except Exception as e:  # noqa: BLE001
            click.echo(f"⚠ catalog refresh failed: {_short(str(e))}", err=True)
    if not all(results.values()):
        raise click.exceptions.Exit(1)


# ------------------------------------------------------------------ secret --

@cli.group(hidden=True)
def secret():
    """print stored credentials"""


@secret.command("get")
@click.argument("provider", type=click.Choice(BACKENDS))
def secret_get(provider: str):
    """Print the credential for PROVIDER on stdout (nothing else)."""
    token = secrets.resolve_token(provider)  # type: ignore[arg-type]
    if not token:
        click.echo(f"no credential for {provider}; run `argopinion connect {provider}`", err=True)
        raise click.exceptions.Exit(1)
    click.echo(token)
# ------------------------------------------------------------------ proxy ---

@cli.group()
def proxy():
    """LiteLLM translation proxy (localhost:4000) — serves non-Anthropic models to Claude Code et al."""


@proxy.command("start")
def proxy_start():
    """Start the LiteLLM sidecar on localhost:4000 (config generated from connected backends)."""
    raise _StubNotImplementedError  # → services.proxy.start()


@proxy.command("stop")
def proxy_stop():
    """Stop the LiteLLM sidecar."""
    raise _StubNotImplementedError  # → services.proxy.stop()


@proxy.command("status")
def proxy_status():
    """Is the proxy up? Which models does it route? Last port/health probe."""
    raise _StubNotImplementedError  # → services.proxy.status()


# ------------------------------------------------------------------ models --

def _catalog_stale(catalog: Any) -> bool:
    """True when the cached catalog is missing, empty, or older than CATALOG_TTL_SECONDS."""
    if not catalog.all_models():
        return True
    refreshed = catalog.refreshed_at
    if refreshed is None:
        return True
    if refreshed.tzinfo is None:
        refreshed = refreshed.replace(tzinfo=UTC)
    return (datetime.now(UTC) - refreshed).total_seconds() >= config.CATALOG_TTL_SECONDS


def _catalog(refresh: bool = False):
    catalog = discovery.get_cached_catalog()
    if refresh or _catalog_stale(catalog):
        catalog, _ = discovery.refresh_all(force=refresh)
    return catalog


def _backend_label(m: Any) -> str:
    prov = m.provider or ""
    base = prov.split("-", 1)[0] if prov else ""
    if base == "alcf":
        cluster = m.cluster or (prov.split("-", 1)[1] if "-" in prov else None)
        return f"alcf/{cluster}" if cluster else "alcf"
    return prov


def _backend_of(m: Any) -> str:
    return (m.provider or "").split("-", 1)[0]


def _fmt_ctx(n: int | None) -> str:
    if not n:
        return "-"
    if n >= 1_000_000 and n % 1_000_000 == 0:
        return f"{n // 1_000_000}M"
    if n >= 1000:
        return f"{round(n / 1000)}k" if n % 1000 else f"{n // 1000}k"
    return str(n)


def _fmt_price(m: Any) -> str:
    pi, po = m.price_input_per_mtok, m.price_output_per_mtok
    if pi is None and po is None:
        return "free" if m.is_free else "-"

    def f(v: float | None) -> str:
        return "?" if v is None else f"${v:g}"

    return f"{f(pi)}/{f(po)}"


def _flags(m: Any) -> str:
    return ("T" if m.supports_tools else "-") + ("V" if m.supports_vision else "-")


def _row(m: Any) -> list[str]:
    return [
        m.id,
        _backend_label(m),
        _fmt_ctx(m.context_length),
        _flags(m),
        _fmt_price(m),
        "-" if m.score is None else f"{m.score:g}",
        "✓" if m.metadata.get("anthropic_ok") else "",
    ]


_HEADERS = ["Model", "Backend", "Ctx", "T/V", "$in/$out", "BenchLM", "Anth"]


def _sort_models(items: list[Any], sort: str) -> list[Any]:
    def price(m: Any) -> float | None:
        if m.price_input_per_mtok is not None:
            return m.price_input_per_mtok
        return 0.0 if m.is_free else None

    key_fn, desc = {
        "strongest": (lambda m: m.score, True),
        "cheapest": (price, False),
        "most-expensive": (price, True),
    }[sort]
    present = [m for m in items if key_fn(m) is not None]
    missing = [m for m in items if key_fn(m) is None]
    present.sort(key=lambda m: (-key_fn(m) if desc else key_fn(m), m.id))
    missing.sort(key=lambda m: m.id)
    return present + missing


@cli.group()
def models():
    """Models tab — browse/compare the aggregated catalog."""


@models.command("list")
@click.option("--sort", type=click.Choice(SORT_CHOICES), default="strongest",
              help="Sort by strength or input price.")
@click.option("--free-only", is_flag=True, help="Restrict to free-tier models (AskSage/ALCF).")
@click.option("--backend", type=click.Choice(BACKENDS), default=None, help="Only this backend.")
@click.option("--all", "show_all", is_flag=True,
              help="Include non-recommended tools-capable models (hidden by default).")
@click.option("--include-non-tools", is_flag=True,
              help="Include non-tool-capable models; meaningful with --all.")
@click.option("--refresh", is_flag=True, help="Force a live refresh before listing.")
def models_list(sort: str, free_only: bool, backend: str | None, show_all: bool,
                include_non_tools: bool, refresh: bool):
    """Print the aggregated catalog (cached 15 min; use `models check-new` to refresh)."""
    catalog = _catalog(refresh)
    items = catalog.all_models()
    if not show_all:
        items = [m for m in items if m.recommended or m.recommended is None]
    if not include_non_tools:
        items = [m for m in items if m.supports_tools]
    if free_only:
        items = [m for m in items if m.is_free]
    if backend:
        items = [m for m in items if _backend_of(m) == backend]
    if not items:
        if catalog.all_models():
            click.echo("No models match the current filters; try --all --include-non-tools")
        else:
            click.echo("No models found. Run `argopinion connect all` or `argopinion models list --refresh`.")
        return
    click.echo(_table(_HEADERS, [_row(m) for m in _sort_models(items, sort)]))


@models.command("compare")
@click.argument("model_ids", nargs=-1, required=True)
def models_compare(model_ids: tuple[str, ...]):
    """Side-by-side: price / 1M tok, context, strength scores, ALCF cluster notes."""
    catalog = _catalog()
    found: list[Any] = []
    for mid in model_ids:
        matches = [m for m in catalog.all_models() if m.id == mid]
        if not matches:
            click.echo(f"⚠ model {mid!r} not found in catalog", err=True)
        found.extend(matches)
    if not found:
        raise click.exceptions.Exit(1)
    fields = [
        ("Backend", _backend_label),
        ("Name", lambda m: m.display_name or m.id),
        ("Context", lambda m: _fmt_ctx(m.context_length)),
        ("Tools", lambda m: "yes" if m.supports_tools else "no"),
        ("Vision", lambda m: "yes" if m.supports_vision else "no"),
        ("$in / 1M", lambda m: "-" if m.price_input_per_mtok is None else f"${m.price_input_per_mtok:g}"),
        ("$out / 1M", lambda m: "-" if m.price_output_per_mtok is None else f"${m.price_output_per_mtok:g}"),
        ("Free", lambda m: "yes" if m.is_free else "no"),
        ("BenchLM", lambda m: "-" if m.score is None else f"{m.score:g}"),
        ("Anthropic", lambda m: "yes" if m.metadata.get("anthropic_ok") else "no"),
    ]
    headers = ["", *[m.id for m in found]]
    rows = [[label, *[fn(m) for m in found]] for label, fn in fields]
    click.echo(_table(headers, rows))


@models.command("check-new")
def models_check_new():
    """Curl every connected backend; print what's New/Changed/Removed since last cache."""
    catalog, diff = discovery.refresh_all(force=True)
    click.echo(f"{len(diff.added)} new, {len(diff.changed)} changed, {len(diff.removed)} removed "
               f"({len(catalog.all_models())} models total)")
    for label, ids in (("+", diff.added), ("~", diff.changed), ("-", diff.removed)):
        for mid in ids:
            click.echo(f"  {label} {mid}")
    stale = [name for name, pc in catalog.providers.items() if pc.stale]
    for name in stale:
        pc = catalog.providers[name]
        err = pc.status.error if pc.status else None
        click.echo(f"⚠ {name}: refresh failed, showing last-known models"
                   + (f" ({_short(err)})" if err else ""), err=True)


# -------------------------------------------------------------- harnesses ---

@cli.group()
def harnesses():
    """Harnesses tab — detect, preview, sync Claude Code / opencode / maki configs."""


@harnesses.command("scan")
@click.option("--yes", "-y", is_flag=True, help="Enable every newly detected harness without prompting.")
def harnesses_scan(yes: bool):
    """Detect installed harnesses via known config paths; add them to the registry (~/.argopinion/harnesses.toml)."""
    registry = hreg.load_registry()
    rows: list[list[str]] = []
    for st in hreg.detect_all():
        entry = hreg.registry_entry(registry, st.name)
        if entry is None and st.installed:
            enable = yes or click.confirm(f"Enable {st.name} for sync?", default=True)
            entry = hreg.upsert_entry(registry, st.name, enabled=enable, config_paths=st.config_paths)
        elif entry is not None:
            hreg.upsert_entry(registry, st.name, config_paths=st.config_paths)
        if st.error:
            state = "error"
        elif not st.installed:
            state = "not installed"
        else:
            state = "installed" + (" (config)" if st.config_exists else " (no config)")
        enabled = "yes" if entry and entry.get("enabled") else "no"
        path = str(st.config_paths[0]) if st.config_paths else ""
        rows.append([st.name, state, enabled, path, _short(st.error, 50)])
    hreg.save_registry(registry)
    click.echo(_table(["Harness", "Status", "Enabled", "Config", "Error"], rows))


def _print_plan(plan: propagate.PropagationPlan) -> None:
    for item in plan.items:
        if item.error:
            click.echo(f"✗ {item.name}: {item.error}", err=True)
            continue
        if item.skipped:
            click.echo(f"- {item.name}: {item.skipped}")
            for note in item.notes:
                click.echo(f"  ℹ {note}")
            continue
        if item.diff:
            click.echo(item.diff.rstrip("\n"))
        elif item.notes:
            click.echo(f"✓ {item.name}: nothing to add")
        else:
            click.echo(f"✓ {item.name}: up to date")
        for note in item.notes:
            click.echo(f"  ℹ {note}")
        for mid in item.removed:
            click.echo(f"  ⚠ {item.name}: {mid} is outside the sync set (use --prune for missing models or --prune-nonrecommended for non-recommended/non-tool models)")
        for w in item.warnings:
            click.echo(f"  ⚠ {w}")


def _print_tests(names: list[str]) -> list[str]:
    """Run test_call for each name; return the list of names that failed."""
    failed: list[str] = []
    for name in names:
        try:
            res = hreg.get_adapter(name).test_call()
        except Exception as e:  # noqa: BLE001
            click.echo(f"✗ {name}: test failed: {_short(str(e))}", err=True)
            failed.append(name)
            continue
        lat = f" {res.latency_ms:.0f}ms" if res.latency_ms is not None else ""
        click.echo(f"{'✓' if res.ok else '✗'} {name}{lat}  {_short(res.detail)}")
        if not res.ok:
            failed.append(name)
    return failed


def _print_results(results: list[Any]) -> list[str]:
    synced: list[str] = []
    for res in results:
        if res.error:
            click.echo(f"✗ {res.harness}: {res.error}", err=True)
        elif res.updated:
            synced.append(res.harness)
            where = f" → {res.written_path}" if res.written_path else ""
            backup = f" (backup: {res.backup_path})" if res.backup_path else " (new file)"
            click.echo(f"✓ {res.harness}: written{where}{backup}")
    return synced


@harnesses.command("check")
def harnesses_check():
    """Preview: diff current config vs. latest models — no writes. (README: 'Check for Updates')"""
    names = propagate.enabled_harnesses()
    if not names:
        click.echo("No enabled harnesses. Run `argopinion harnesses scan`.")
        return
    plan = propagate.build_plan(names, catalog=_catalog(), dry_run=True)
    for item in plan.items:
        cur = None
        if item.adapter is not None:
            try:
                cur = item.adapter.current()
            except Exception:  # noqa: BLE001
                cur = None
        if cur:
            where = f"{cur.backend}/{cur.cluster}" if cur.cluster else cur.backend
            click.echo(f"{item.name}: current = {where} · {cur.model or '?'}")
        else:
            click.echo(f"{item.name}: current = (not managed by a known backend)")
    _print_plan(plan)


@harnesses.command("sync")
@click.option("--dry-run", is_flag=True, help="Print unified diff without writing.")
@click.option("--test", "run_test", is_flag=True, help="After syncing, test-call each updated harness.")
@click.option("--prune", is_flag=True, help="Remove models no longer offered by their backend (opencode/maki).")
@click.option("--prune-nonrecommended", is_flag=True, help="Remove managed models that are not recommended and tool-capable (opencode/maki).")
@click.option("--yes", "-y", is_flag=True, help="Do not ask for confirmation.")
def harnesses_sync(dry_run: bool, run_test: bool, prune: bool, prune_nonrecommended: bool, yes: bool):
    """Sync all opted-in harnesses to latest models. Atomic writes + .bak backups. --test per README."""
    names = propagate.enabled_harnesses()
    if not names:
        click.echo("No enabled harnesses. Run `argopinion harnesses scan`.")
        return
    plan = propagate.build_plan(names, catalog=_catalog(), prune=prune, prune_nonrecommended=prune_nonrecommended, dry_run=dry_run)
    _print_plan(plan)
    if any(item.error for item in plan.items):
        raise click.exceptions.Exit(1)
    if not plan.has_changes:
        if any(item.notes for item in plan.items):
            click.echo("Nothing written — see ℹ notes above for why.")
        else:
            click.echo("Everything up to date.")
        return
    if dry_run:
        click.echo("(dry run — nothing written)")
        return
    if not yes and not click.confirm("Apply these changes?", default=True):
        click.echo("Aborted; nothing written.")
        return
    results = propagate.apply(plan)
    synced = _print_results(results)
    failed = any(res.error for res in results)
    if run_test and _print_tests(synced):
        failed = True
    if failed:
        raise click.exceptions.Exit(1)


@harnesses.command("swap")
@click.option("--harness", required=True, type=click.Choice(hreg.adapter_names()))
@click.option("--backend", required=True, type=click.Choice(BACKENDS))
@click.option("--model", "model_id", required=True, help="Model id, e.g. gpt-oss-120b")
@click.option("--cluster", default=None, type=click.Choice(CLUSTERS),
              help="ALCF cluster (required when --backend=alcf).")
@click.option("--force", is_flag=True, help="Skip catalog/compatibility checks.")
@click.option("--test", "run_test", is_flag=True, help="Test-call the harness after switching.")
@click.option("--yes", "-y", is_flag=True, help="Do not ask for confirmation.")
def harnesses_swap(harness: str, backend: str, model_id: str, cluster: str | None,
                   force: bool, run_test: bool, yes: bool):
    """Active Harness Switcher — point one harness at backend+model."""
    if backend == "alcf" and not cluster:
        raise click.UsageError("--cluster is required when --backend=alcf")
    if backend != "alcf":
        cluster = None
    sel = Selection(backend=backend, model=model_id, cluster=cluster)
    plan = propagate.build_plan([harness], sel, catalog=_catalog(), force=force)
    item = plan.items[0]
    if item.error:
        _fail(f"{harness}: {item.error}")
    _print_plan(plan)
    apply_failed = False
    if not item.diff:
        click.echo(f"{harness} already points at {model_id}.")
    elif not yes and not click.confirm("Apply this change?", default=True):
        click.echo("Aborted; nothing written.")
        return
    else:
        results = propagate.apply(plan)
        _print_results(results)
        apply_failed = any(res.error for res in results)
    if not apply_failed:
        registry = hreg.load_registry()
        if hreg.registry_entry(registry, harness) is None:
            hreg.upsert_entry(registry, harness, enabled=True, config_paths=item.adapter.config_paths)
            hreg.save_registry(registry)
    if run_test and _print_tests([harness]):
        raise click.exceptions.Exit(1)
    if apply_failed:
        raise click.exceptions.Exit(1)


@harnesses.command("undo")
@click.option("--yes", "-y", is_flag=True, help="Do not ask for confirmation.")
def harnesses_undo(yes: bool):
    """Undo Last Sync — restore the previous config of every harness touched by the last sync/swap."""
    batch = hreg.load_registry().get(propagate.BATCH_KEY) or []
    if not batch:
        click.echo("Nothing to undo.")
        return
    if not yes and not click.confirm(f"Restore previous config for {', '.join(batch)}?", default=True):
        click.echo("Aborted.")
        return
    failures = 0
    for name, path, message in propagate.undo_last_sync():
        if path:
            click.echo(f"✓ {name}: {message}")
        else:
            failures += 1
            click.echo(f"✗ {name}: {message}", err=True)
    if failures:
        raise click.exceptions.Exit(1)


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
        raise _StubNotImplementedError  # → services.recommend.recommend(...)


@recommend.command("chat")
@click.argument("question", nargs=-1, required=True)
def recommend_chat(question: tuple[str, ...]):
    """Ask AI — free-form recommendation grounded in the live catalog + bundled benchmark scores."""
    raise _StubNotImplementedError  # → services.recommend.chat(" ".join(question))


if __name__ == "__main__":
    cli()
