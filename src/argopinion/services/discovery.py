"""Model discovery service — fan-out to all providers, normalize, cache, diff.

1. ``get_cached_catalog()`` loads the cached catalog without network access.
2. ``refresh_all(force=False)`` honours ``CATALOG_TTL_SECONDS``; otherwise fans
   out ``list_models()`` to every enabled provider in parallel with a
   per-provider timeout. A failed provider keeps its last-known-good models,
   flagged ``stale=True``. Models are then enriched via ``merge_meta`` (after a
   best-effort Artificial Analysis refresh), persisted, and diffed against the
   previous snapshot.
3. ``status_all()`` returns one ``ProviderStatus`` per enabled provider (plus
   per-cluster entries for ALCF), probed in parallel.
"""

from __future__ import annotations

import contextlib
import logging
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

from .. import config
from ..data.catalog import Catalog, CatalogDiff, ProviderCatalog, load_catalog, save_catalog
from ..data.catalog import diff_catalogs as _diff_catalogs
from ..data.meta import merge_meta, refresh_artificial_analysis
from ..providers.base import ModelInfo, ProviderStatus

PROVIDER_TIMEOUT_SECONDS = 30.0


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime | None) -> datetime | None:
    """Treat naive (legacy cache) datetimes as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _err(exc: BaseException) -> str:
    return f"{exc.__class__.__name__}: {exc}"


def build_providers(settings: config.Settings | None = None) -> dict[str, Any]:
    """Instantiate enabled providers keyed by name (monkeypatch target in tests)."""
    from ..providers import AlcfProvider, ArgoProvider, AskSageProvider

    settings = settings or config.load_settings()
    providers: dict[str, Any] = {}
    for name in settings.enabled_providers:
        if name == "argo":
            providers[name] = ArgoProvider(username=settings.argo_username)
        elif name == "asksage":
            providers[name] = AskSageProvider()
        elif name == "alcf":
            providers[name] = AlcfProvider(clusters=list(settings.alcf_clusters))
    return providers


def get_cached_catalog() -> Catalog:
    """Load the catalog cache without hitting the network (empty if missing/corrupt)."""
    try:
        catalog = load_catalog()
    except Exception:  # noqa: BLE001 - a corrupt cache must not break first paint
        catalog = None
    if catalog is None:
        return Catalog()
    # The cached catalog was already merged with meta at save time. merge_meta is
    # (and must remain) idempotent — safe to apply repeatedly, since it is becoming
    # meta-authoritative — so re-applying it on read just surfaces meta updates
    # without a network refresh. Never let a meta bug break the cached path.
    try:
        merge_meta(catalog.all_models())
    except Exception:
        logger.warning('merge_meta failed on cached path', exc_info=True)
    return catalog


def diff_catalogs(old: Catalog | None, new: Catalog) -> CatalogDiff:
    """Diff snapshots using the catalog's canonical comparison."""
    return _diff_catalogs(old, new)


def _is_fresh(catalog: Catalog) -> bool:
    refreshed = _aware(catalog.refreshed_at)
    if refreshed is None or not catalog.providers:
        return False
    age = (_now() - refreshed).total_seconds()
    return 0 <= age < config.CATALOG_TTL_SECONDS


def refresh_all(*, force: bool = False) -> tuple[Catalog, CatalogDiff]:
    """Refresh all enabled providers; return ``(catalog, diff_vs_previous)``."""
    old = get_cached_catalog()
    if not force and _is_fresh(old):
        return old, CatalogDiff()

    providers = build_providers()
    now = _now()
    new = Catalog(refreshed_at=now)
    any_success = False
    pool = ThreadPoolExecutor(max_workers=max(1, len(providers)))
    try:
        futures = {name: pool.submit(p.list_models) for name, p in providers.items()}
        for name, future in futures.items():
            try:
                models = list(future.result(timeout=PROVIDER_TIMEOUT_SECONDS))
            except FutureTimeoutError:
                new.providers[name] = _stale(old, name, f"timeout after {PROVIDER_TIMEOUT_SECONDS:g}s")
            except Exception as exc:  # noqa: BLE001 - one provider must not break others
                new.providers[name] = _stale(old, name, _err(exc))
            else:
                any_success = True
                new.providers[name] = ProviderCatalog(
                    status=ProviderStatus(
                        provider=name, reachable=True, authenticated=True, models_count=len(models)
                    ),
                    models=models,
                    refreshed_at=now,
                    stale=False,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if not any_success:
        # Every provider errored/timed out: keep the previous freshness timestamp
        # (or None) so _is_fresh() stays False and the next call retries instead of
        # serving a "fresh" but failed snapshot. The errors are still persisted in
        # the per-provider statuses so status displays them.
        new.refreshed_at = _aware(old.refreshed_at)

    with contextlib.suppress(Exception):  # documented never to raise; be defensive
        refresh_artificial_analysis()
    try:
        merge_meta(new.all_models())
    except Exception:
        logger.warning('merge_meta failed during refresh', exc_info=True)

    save_catalog(new)
    return new, diff_catalogs(old, new)


def _stale(old: Catalog, name: str, error: str) -> ProviderCatalog:
    prev = old.providers.get(name)
    models = list(prev.models) if prev is not None else []
    # Best-effort re-enrichment of carried-over models. merge_meta is idempotent,
    # but a meta bug must never break the stale fallback, so swallow failures.
    try:
        merge_meta(models)
    except Exception:
        logger.warning('merge_meta failed on stale fallback', exc_info=True)
    return ProviderCatalog(
        status=ProviderStatus(
            provider=name, reachable=False, authenticated=False, error=error, models_count=len(models)
        ),
        models=models,
        refreshed_at=_aware(prev.refreshed_at) if prev is not None else None,
        stale=True,
    )


def _safe_status(name: str, provider: Any) -> list[ProviderStatus]:
    try:
        statuses = [provider.status()]
    except Exception as exc:  # noqa: BLE001
        statuses = [ProviderStatus(provider=name, reachable=False, authenticated=False, error=_err(exc))]
    if name == "alcf" and hasattr(provider, "status_by_cluster"):
        try:
            per_cluster = provider.status_by_cluster()
        except Exception as exc:  # noqa: BLE001
            per_cluster = {}
            statuses[0].error = statuses[0].error or _err(exc)
        for cluster, st in per_cluster.items():
            st.provider = f"alcf-{cluster}"
            statuses.append(st)
    return statuses


def status_all() -> list[ProviderStatus]:
    """One ProviderStatus per provider (ALCF aggregate followed by per-cluster), in parallel."""
    providers = build_providers()
    if not providers:
        return []
    out: list[ProviderStatus] = []
    pool = ThreadPoolExecutor(max_workers=len(providers))
    try:
        futures = {name: pool.submit(_safe_status, name, p) for name, p in providers.items()}
        for name, future in futures.items():
            try:
                out.extend(future.result(timeout=PROVIDER_TIMEOUT_SECONDS))
            except FutureTimeoutError:
                out.append(ProviderStatus(provider=name, reachable=False, authenticated=False,
                                          error=f"timeout after {PROVIDER_TIMEOUT_SECONDS:g}s"))
            except Exception as exc:  # noqa: BLE001
                out.append(ProviderStatus(provider=name, reachable=False, authenticated=False, error=_err(exc)))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return out


def find_model(
    catalog: Catalog, model_id: str, backend: str | None = None, cluster: str | None = None
) -> ModelInfo | None:
    """Exact-id lookup, optionally restricted to a backend (catalog provider key) and ALCF cluster."""
    for name, pc in catalog.providers.items():
        for model in pc.models:
            if model.id != model_id:
                continue
            if backend is not None and backend not in (name, model.provider) and not (
                model.provider or ""
            ).startswith(f"{backend}-"):
                continue
            if cluster is not None and model.cluster != cluster:
                continue
            return model
    return None
