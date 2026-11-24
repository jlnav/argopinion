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


def test_catalog_from_dict_rejects_non_dict_root():
    for bad in (None, [], "nope", 42):
        try:
            Catalog.from_dict(bad)
        except ValueError as exc:
            assert "mapping" in str(exc)
        else:
            raise AssertionError(f"expected ValueError for root={bad!r}")


def test_provider_catalog_skips_non_dict_model_entries():
    pc = ProviderCatalog.from_dict({"models": ["junk", 42, None, {"id": "ok", "display_name": "ok", "provider": "alcf"}]})
    assert [m.id for m in pc.models] == ["ok"]
    assert ProviderCatalog.from_dict({"models": "not-a-list"}).models == []


def test_load_catalog_missing_models_key(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(
        '{"refreshed_at": null, "providers": {"argo": {"status": null, "stale": true}}}',
        encoding="utf-8",
    )
    catalog = load_catalog(path)
    assert catalog is not None
    assert catalog.providers["argo"].models == []
    assert catalog.providers["argo"].stale is True


def test_load_catalog_corrupt_json(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text("{not valid json", encoding="utf-8")
    try:
        load_catalog(path)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for corrupt JSON")


def test_diff_reports_recommended_display_name_and_anthropic_ok_changes():
    def build(**overrides):
        kwargs = {"recommended": False, "display_name": "Old Name", "metadata": {"anthropic_ok": False}}
        kwargs.update(overrides)
        return ModelInfo(id="m", provider="alcf", **kwargs)

    old = Catalog(providers={"alcf": ProviderCatalog(models=[build()])})

    def changed_with(**overrides):
        new = Catalog(providers={"alcf": ProviderCatalog(models=[build(**overrides)])})
        return diff_catalogs(old, new).changed

    assert changed_with(recommended=True) == ["alcf:m"]
    assert changed_with(display_name="New Name") == ["alcf:m"]
    assert changed_with(metadata={"anthropic_ok": True}) == ["alcf:m"]
    assert changed_with() == []
