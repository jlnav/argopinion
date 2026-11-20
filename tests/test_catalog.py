from datetime import UTC, datetime

from argopinion.data.catalog import (
    Catalog,
    ProviderCatalog,
    diff_catalogs,
    load_catalog,
    save_catalog,
)
from argopinion.providers.base import ModelInfo, ProviderStatus


def _model(model_id: str, **kwargs) -> ModelInfo:
    return ModelInfo(id=model_id, display_name=model_id, provider="alcf", **kwargs)


def test_model_and_status_round_trip_with_unknown_fields():
    created = datetime(2026, 11, 20, 12, 30, tzinfo=UTC)
    model = _model("m1", created=created, metadata={"source": "test"})
    assert ModelInfo.from_dict({**model.to_dict(), "future_field": True}) == model
    assert ModelInfo.from_dict({"id": "m2", "display_name": "M2", "provider": "argo", "ignored": 1}) == ModelInfo(
        id="m2", display_name="M2", provider="argo"
    )
    status = ProviderStatus("alcf", True, True)
    assert ProviderStatus.from_dict({**status.to_dict(), "ignored": 1}) == status
    assert ProviderStatus.from_dict({"provider": "argo", "reachable": False, "authenticated": False}) == ProviderStatus(
        "argo", False, False
    )


def test_catalog_round_trip_and_atomic_persistence(tmp_path):
    timestamp = datetime(2026, 11, 20, 12, 30, tzinfo=UTC)
    catalog = Catalog(
        providers={
            "alcf": ProviderCatalog(
                status=ProviderStatus("alcf", True, True),
                models=[_model("m1", cluster="sophia", created=timestamp)],
                refreshed_at=timestamp,
                stale=True,
            )
        },
        refreshed_at=timestamp,
    )
    assert Catalog.from_dict({**catalog.to_dict(), "unknown": 42}) == catalog
    path = tmp_path / "nested" / "catalog.json"
    save_catalog(catalog, path)
    assert load_catalog(path) == catalog
    assert load_catalog(tmp_path / "missing.json") is None


def test_diff_added_removed_changed_and_old_none():
    old = Catalog(providers={"alcf": ProviderCatalog(models=[_model("removed"), _model("changed", context_length=100)])})
    new = Catalog(
        providers={
            "alcf": ProviderCatalog(
                models=[_model("added"), _model("changed", context_length=200), _model("clustered", cluster="sophia")]
            )
        }
    )
    diff = diff_catalogs(old, new)
    assert diff.added == ["alcf/sophia:clustered", "alcf:added"]
    assert diff.removed == ["alcf:removed"]
    assert diff.changed == ["alcf:changed"]
    assert diff_catalogs(None, new).added == ["alcf/sophia:clustered", "alcf:added", "alcf:changed"]
