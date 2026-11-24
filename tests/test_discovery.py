from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from argopinion.data.catalog import Catalog, ProviderCatalog, load_catalog, save_catalog
from argopinion.providers import ProviderError
from argopinion.providers.base import ModelInfo, ProviderStatus
from argopinion.services import discovery


def _m(model_id: str, provider: str, cluster: str | None = None) -> ModelInfo:
    return ModelInfo(id=model_id, display_name=model_id, provider=provider, cluster=cluster)


class FakeProvider:
    def __init__(self, name, models=None, error=None):
        self.name = name
        self.models = models or []
        self.error = error
        self.calls = 0

    def list_models(self):
        self.calls += 1
        if self.error:
            raise self.error
        return list(self.models)

    def status(self):
        if self.error:
            raise self.error
        return ProviderStatus(provider=self.name, reachable=True, authenticated=True, models_count=len(self.models))


class FakeAlcf(FakeProvider):
    def status_by_cluster(self):
        return {
            "sophia": ProviderStatus(provider="x", reachable=True, authenticated=True, models_count=2),
            "metis": ProviderStatus(provider="x", reachable=False, authenticated=False, error="down"),
        }


@pytest.fixture(autouse=True)
def _no_aa(monkeypatch):
    monkeypatch.setattr(discovery, "refresh_artificial_analysis", lambda force=False: False)


def _install(monkeypatch, providers):
    monkeypatch.setattr(discovery, "build_providers", lambda settings=None: providers)


def test_get_cached_catalog_empty():
    cat = discovery.get_cached_catalog()
    assert isinstance(cat, Catalog)
    assert cat.providers == {}


def test_refresh_saves_and_diffs(monkeypatch):
    argo = FakeProvider("argo", [_m("gpt4o", "argo")])
    _install(monkeypatch, {"argo": argo})
    cat, diff = discovery.refresh_all()
    assert diff.added == ["argo:gpt4o"]
    assert cat.providers["argo"].status.models_count == 1
    assert cat.refreshed_at.tzinfo is not None
    assert load_catalog().providers["argo"].models[0].id == "gpt4o"


def test_ttl_respected_and_force(monkeypatch):
    argo = FakeProvider("argo", [_m("gpt4o", "argo")])
    _install(monkeypatch, {"argo": argo})
    discovery.refresh_all()
    assert argo.calls == 1
    _, diff = discovery.refresh_all()
    assert argo.calls == 1
    assert (diff.added, diff.removed, diff.changed) == ([], [], [])
    argo.models = [_m("gpt5", "argo")]
    _, diff = discovery.refresh_all(force=True)
    assert argo.calls == 2
    assert diff.added == ["argo:gpt5"]
    assert diff.removed == ["argo:gpt4o"]


def test_ttl_expired_with_naive_cached_datetime(monkeypatch):
    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    save_catalog(Catalog(providers={"argo": ProviderCatalog(models=[_m("a", "argo")])}, refreshed_at=old))
    argo = FakeProvider("argo", [_m("a", "argo")])
    _install(monkeypatch, {"argo": argo})
    discovery.refresh_all()
    assert argo.calls == 1

    fresh = datetime.now(UTC).replace(tzinfo=None)
    save_catalog(Catalog(providers={"argo": ProviderCatalog(models=[_m("a", "argo")])}, refreshed_at=fresh))
    discovery.refresh_all()
    assert argo.calls == 1


def test_stale_fallback_keeps_old_models(monkeypatch):
    argo = FakeProvider("argo", [_m("gpt4o", "argo")])
    ask = FakeProvider("asksage", [_m("claude", "asksage")])
    _install(monkeypatch, {"argo": argo, "asksage": ask})
    discovery.refresh_all()

    ask.error = ProviderError("unreachable", "boom")
    argo.models.append(_m("o3", "argo"))
    cat, diff = discovery.refresh_all(force=True)
    pc = cat.providers["asksage"]
    assert pc.stale is True
    assert [m.id for m in pc.models] == ["claude"]
    assert pc.status.reachable is False and "boom" in pc.status.error
    assert cat.providers["argo"].stale is False
    assert diff.added == ["argo:o3"]
    assert diff.removed == []


def test_stale_without_previous(monkeypatch):
    _install(monkeypatch, {"argo": FakeProvider("argo", error=RuntimeError("x"))})
    cat, _ = discovery.refresh_all()
    assert cat.providers["argo"].stale is True
    assert cat.providers["argo"].models == []


def test_status_all_with_alcf_clusters(monkeypatch):
    _install(monkeypatch, {
        "argo": FakeProvider("argo", [_m("a", "argo")]),
        "asksage": FakeProvider("asksage", error=RuntimeError("nope")),
        "alcf": FakeAlcf("alcf", [_m("b", "alcf-sophia", "sophia")]),
    })
    statuses = discovery.status_all()
    names = [s.provider for s in statuses]
    assert names == ["argo", "asksage", "alcf", "alcf-sophia", "alcf-metis"]
    by = {s.provider: s for s in statuses}
    assert by["asksage"].reachable is False and "nope" in by["asksage"].error
    assert by["alcf-metis"].error == "down"


def test_find_model():
    cat = Catalog(providers={
        "argo": ProviderCatalog(models=[_m("gpt4o", "argo")]),
        "alcf": ProviderCatalog(models=[_m("llama", "alcf-sophia", "sophia"), _m("llama", "alcf-metis", "metis")]),
    })
    assert discovery.find_model(cat, "gpt4o").provider == "argo"
    assert discovery.find_model(cat, "gpt4o", backend="alcf") is None
    assert discovery.find_model(cat, "llama", backend="alcf", cluster="metis").cluster == "metis"
    assert discovery.find_model(cat, "llama", cluster="tara") is None
    assert discovery.find_model(cat, "missing") is None


def test_get_cached_catalog_corrupt_cache_returns_empty(tmp_path):
    from argopinion import config

    cache = config.catalog_cache()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text("{not valid json", encoding="utf-8")
    cat = discovery.get_cached_catalog()
    assert isinstance(cat, Catalog)
    assert cat.providers == {}


def test_refresh_all_providers_failing_keeps_old_freshness(monkeypatch):
    old_time = datetime.now(UTC) - timedelta(hours=2)
    save_catalog(
        Catalog(
            providers={"argo": ProviderCatalog(models=[_m("gpt4o", "argo")], refreshed_at=old_time)},
            refreshed_at=old_time,
        )
    )
    argo = FakeProvider("argo", error=ProviderError("down", "boom"))
    _install(monkeypatch, {"argo": argo})
    cat, _diff = discovery.refresh_all()
    assert argo.calls == 1
    # Freshness must NOT be bumped to now: the snapshot is stale and must be retried.
    assert cat.refreshed_at == old_time
    assert cat.providers["argo"].stale is True
    assert "boom" in cat.providers["argo"].status.error
    # Saved cache carries the errors and the old timestamp too.
    cached = load_catalog()
    assert cached.refreshed_at == old_time
    assert "boom" in cached.providers["argo"].status.error
    # Next call retries instead of treating the failed snapshot as fresh.
    argo.error = None
    argo.models = [_m("gpt4o", "argo")]
    discovery.refresh_all()
    assert argo.calls == 2


def test_refresh_all_providers_failing_without_cache_stays_unfresh(monkeypatch):
    argo = FakeProvider("argo", error=RuntimeError("nope"))
    _install(monkeypatch, {"argo": argo})
    cat, _ = discovery.refresh_all()
    assert cat.refreshed_at is None
    assert cat.providers["argo"].stale is True
    # Not fresh, so a subsequent call retries rather than serving the failed snapshot.
    discovery.refresh_all()
    assert argo.calls == 2


def test_refresh_all_partial_failure_still_marks_fresh(monkeypatch):
    ok = FakeProvider("argo", [_m("gpt4o", "argo")])
    bad = FakeProvider("asksage", error=RuntimeError("boom"))
    _install(monkeypatch, {"argo": ok, "asksage": bad})
    cat, _ = discovery.refresh_all()
    # At least one provider succeeded, so the snapshot counts as freshly refreshed.
    assert cat.refreshed_at is not None
    assert cat.providers["asksage"].stale is True
    assert "boom" in cat.providers["asksage"].status.error
    _, _diff = discovery.refresh_all()
    assert ok.calls == 1 and bad.calls == 1  # TTL respected after a partially successful refresh
