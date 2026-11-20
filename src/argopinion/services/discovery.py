"""Model discovery service — fan-out to all providers, normalize, cache, diff.

README spec (Connect tab + Models tab + Sync Center):
1. Load cached catalog (config.CATALOG_CACHE) and paint the UI instantly.
2. Fan out to every connected provider in parallel (ThreadPool); partial
   failures must not block others — failed providers keep last-known-good
   catalog entries flagged refreshed_at stale.
3. Persist merged catalog with timestamp; TTL 15 min (config.CATALOG_TTL_SECONDS)
   — `argopinion models check-new` forces a refresh regardless.
4. Compute diff vs previous snapshot (added / removed / changed) → powers the
   "N new models available" toast and Harnesses → Check for Updates preview.
5. Artificial Analysis (pricing + benchmark scores) is merged in from a
   daily-cached JSON (config.ARTIFICIAL_ANALYSIS_CACHE) so the Models tab can
   sort by strongest/cheapest offline.

UI entry points: Models page refresh button, `argopinion models check-new`,
post-Connect auto-refresh.

TODO:
- ThreadPool fan-out; per-provider timeout (5s); never let one provider raise into another
- normalize + dedupe (AskSage serves the same models on both protocols — dedupe by id, keep both variants in metadata)
- diff() → CatalogDiff { added, removed, changed } for toasts/previews
- refresh_all(force=False) sync + refresh_all_async() for NiceGUI background tasks
- honor CATALOG_TTL_SECONDS unless force=True
"""

from __future__ import annotations

from ..data.catalog import Catalog, CatalogDiff, diff_catalogs as _diff_catalogs


def refresh_all(*, force: bool = False) -> Catalog:
    """Fetch from all connected providers, merge, persist, return new Catalog. TODO."""
    raise NotImplementedError


def get_cached_catalog() -> Catalog:
    """Load CATALOG_CACHE without hitting the network (instant first paint). TODO."""
    raise NotImplementedError


def diff_catalogs(old: Catalog | None, new: Catalog) -> CatalogDiff:
    """Diff snapshots using the catalog's canonical comparison."""
    return _diff_catalogs(old, new)


def status_all():
    """One ProviderStatus per provider — powers `argopinion status` and header dots. TODO."""
    raise NotImplementedError
