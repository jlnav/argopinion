from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from argopinion.data import meta
from argopinion.providers.base import ModelInfo


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGOPINION_HOME", str(tmp_path))


def _model(model_id: str, **kw) -> ModelInfo:
    provider = kw.pop("provider", "alcf")
    return ModelInfo(id=model_id, display_name=kw.pop("display_name", model_id), provider=provider, **kw)



def test_key_normalization():
    assert meta._key("openai/gpt-oss-120b") == meta._key("gpt-oss-120b") == "gptoss120b"
    assert meta._key("gpt_6_luna") == meta._key("GPT-6-luna") == "gpt6luna"


def test_bundled_seed_loads():
    m = meta.load_meta()
    assert m["gpt6luna"]["display_name"] == "GPT-6-luna"
    assert {"argo", "asksage"} <= set(m["gpt6luna"]["backends"])
    assert "gptoss120b" in m


def test_merge_fills_display_name_by_normalized_id():
    [m] = meta.merge_meta([_model("openai/gpt-oss-120b")])
    assert m.display_name == "GPT-OSS 120B"


def test_bundled_reference_prices_reach_dashboard():
    from argopinion.ui.components.model_card import table_row
    from argopinion.ui.format import money

    [model] = meta.merge_meta([_model("gpt-5", provider="asksage", is_free=True)])
    entry = meta.load_meta()[meta._key("gpt-5")]
    assert entry["price_in"] is not None and entry["price_out"] is not None
    row = table_row(model)
    assert row["price_in"] == money(entry["price_in"])
    assert row["price_out"] == money(entry["price_out"])


def test_price_provenance_is_field_and_backend_scoped(tmp_path, monkeypatch):
    source = meta._BENCHLM_PRICE_SOURCE
    entries = {"models": {
        "gpt-x": {"backends": ["argo"], "price_in": 0, "price_reference_source": source},
        "gptx": {"backends": ["argo"], "price_out": 4},
        "GPT_X": {"backends": ["asksage"], "price_in": 2, "price_out": 3},
    }}
    (tmp_path / "model_meta.json").write_text(json.dumps(entries))
    monkeypatch.setattr(meta.resources, "files", lambda package: tmp_path)
    argo = _model("gpt-x", provider="argo", price_output_per_mtok=8)
    sage = _model("gpt-x", provider="asksage")
    other = _model("gpt-x", provider="alcf", price_input_per_mtok=7, benchlm_input_verified=True)
    meta.merge_meta([argo, sage, other])
    assert (argo.benchlm_input_price, argo.benchlm_output_price) == (0, None)
    assert argo.price_output_per_mtok == 4
    assert (sage.benchlm_input_price, sage.benchlm_output_price) == (None, None)
    assert (sage.price_input_per_mtok, sage.price_output_per_mtok) == (2, 3)
    assert other.price_input_per_mtok == 7 and other.benchlm_input_price is None


@pytest.mark.parametrize("registry, marker, verified", [
    ({"benchlm": meta._BENCHLM_PRICE_SOURCE}, "benchlm", True),
    ({"benchlm": meta._BENCHLM_PRICE_SOURCE, "other": "ignored"}, "benchlm", True),
    (None, "benchlm", False),
    ({}, "benchlm", False),
    ([], "benchlm", False),
    ({"benchlm": "https://example.invalid/pricing.json"}, "benchlm", False),
    ({"benchlm": meta._BENCHLM_PRICE_SOURCE + "/"}, "benchlm", False),
    ({"benchlm": meta._BENCHLM_PRICE_SOURCE}, None, False),
    ({"benchlm": meta._BENCHLM_PRICE_SOURCE}, "other", False),
    ({"benchlm": meta._BENCHLM_PRICE_SOURCE}, ["benchlm"], False),
])
def test_compact_price_source_fails_closed(tmp_path, monkeypatch, registry, marker, verified):
    document = {"price_sources": registry, "models": {"gpt-x": {
        "price_in": 0, "price_out": 2, "price_source": marker,
        "price_reference_source": meta._BENCHLM_PRICE_SOURCE,
    }}}
    (tmp_path / "model_meta.json").write_text(json.dumps(document))
    monkeypatch.setattr(meta.resources, "files", lambda package: tmp_path)
    [model] = meta.merge_meta([_model("gpt-x", provider="argo")])
    assert (model.benchlm_input_verified, model.benchlm_output_verified) == (verified, verified)
    assert (model.price_input_per_mtok, model.price_output_per_mtok) == (0, 2)


def test_compact_legacy_and_missing_source(tmp_path, monkeypatch):
    document = {"models": {
        "legacy": {"price_in": 1, "price_reference_source": meta._BENCHLM_PRICE_SOURCE},
        "compact": {"price_in": 5, "price_source": "benchlm"},
        "missing": {"price_in": 2},
        "wrong": {"price_in": 3, "price_reference_source": "https://example.invalid/pricing.json"},
    }}
    (tmp_path / "model_meta.json").write_text(json.dumps(document))
    monkeypatch.setattr(meta.resources, "files", lambda package: tmp_path)
    legacy, compact, missing, wrong = meta.merge_meta([_model(name, provider="argo")
                                                        for name in ("legacy", "compact", "missing", "wrong")])
    assert legacy.benchlm_input_price == 1
    assert compact.benchlm_input_price is None
    assert missing.benchlm_input_price is None
    assert wrong.benchlm_input_price is None


def test_compact_collision_provenance_tracks_each_selected_field(tmp_path, monkeypatch):
    document = {"price_sources": {"benchlm": meta._BENCHLM_PRICE_SOURCE}, "models": {
        "gpt-x": {"backends": ["argo"], "price_in": 1, "price_source": "invalid",
                  "price_reference_source": meta._BENCHLM_PRICE_SOURCE},
        "gptx": {"backends": ["argo"], "price_in": 1, "price_out": 2, "price_source": "benchlm"},
        "GPT_X": {"backends": ["asksage"], "price_in": 3, "price_source": "benchlm"},
        "gpt.x": {"price_in": 4, "price_source": "benchlm"},
    }}
    (tmp_path / "model_meta.json").write_text(json.dumps(document))
    monkeypatch.setattr(meta.resources, "files", lambda package: tmp_path)
    argo, sage, other = meta.merge_meta([_model("gpt-x", provider=p)
                                        for p in ("argo", "asksage", "alcf")])
    assert (argo.price_input_per_mtok, argo.benchlm_input_price, argo.benchlm_output_price) == (1, None, 2)
    assert sage.benchlm_input_price == 3
    assert other.benchlm_input_price == 4
    combined = meta.load_meta()["gptx"]
    assert combined["_price_in_source"] is None
    assert combined["_price_out_source"] == meta._BENCHLM_PRICE_SOURCE


def test_compact_cached_prices_revalidated_on_registry_change(tmp_path, monkeypatch, isolated_home):
    from argopinion.data.catalog import Catalog, ProviderCatalog, save_catalog
    from argopinion.services.discovery import get_cached_catalog

    document = {"price_sources": {"benchlm": meta._BENCHLM_PRICE_SOURCE}, "models": {
        "gpt-x": {"backends": ["argo"], "price_in": 1, "price_out": 2, "price_source": "benchlm"},
    }}
    path = tmp_path / "model_meta.json"
    path.write_text(json.dumps(document))
    monkeypatch.setattr(meta.resources, "files", lambda package: tmp_path)
    save_catalog(Catalog(providers={"argo": ProviderCatalog(models=[_model("gpt-x", provider="argo")])}))
    cached = get_cached_catalog().all_models()[0]
    assert (cached.benchlm_input_price, cached.benchlm_output_price) == (1, 2)
    save_catalog(Catalog(providers={"argo": ProviderCatalog(models=[cached], stale=True)}))
    document["price_sources"]["benchlm"] = "invalid"
    path.write_text(json.dumps(document))
    cached = get_cached_catalog().all_models()[0]
    assert (cached.price_input_per_mtok, cached.price_output_per_mtok) == (1, 2)
    assert (cached.benchlm_input_price, cached.benchlm_output_price) == (None, None)
    document["price_sources"]["benchlm"] = meta._BENCHLM_PRICE_SOURCE
    document["models"]["gpt-x"].update(price_in=None, price_out="N/A")
    path.write_text(json.dumps(document))
    cached = get_cached_catalog().all_models()[0]
    assert (cached.price_input_per_mtok, cached.price_output_per_mtok) == (None, 2)
    assert (cached.benchlm_input_price, cached.benchlm_output_price) == (None, None)


def test_cached_price_markers_revalidated_on_every_read(monkeypatch, isolated_home):
    from argopinion.data.catalog import Catalog, ProviderCatalog, load_catalog, save_catalog
    from argopinion.services.discovery import get_cached_catalog

    entries = [{"backends": ["alcf"], "price_in": 1, "price_out": "N/A",
                "price_reference_source": meta._BENCHLM_PRICE_SOURCE}]
    monkeypatch.setattr(meta, "_load_bundled", lambda: {"gptx": entries})
    model = _model("gpt-x", price_input_per_mtok=10, price_output_per_mtok=20,
                   benchlm_input_verified=True, benchlm_output_verified=True)
    save_catalog(Catalog(providers={"alcf": ProviderCatalog(models=[model], stale=True)}))
    raw = load_catalog().all_models()[0]
    assert raw.benchlm_input_price is None and raw.benchlm_output_price is None
    cached = get_cached_catalog().all_models()[0]
    assert (cached.benchlm_input_price, cached.benchlm_output_price) == (1, None)
    assert cached.price_output_per_mtok == 20
    save_catalog(Catalog(providers={"alcf": ProviderCatalog(models=[cached], stale=True)}))
    entries[0].pop("price_in")
    cached = get_cached_catalog().all_models()[0]
    assert cached.price_input_per_mtok == 1 and cached.benchlm_input_price is None
    entries.clear()
    cached = get_cached_catalog().all_models()[0]
    assert cached.price_input_per_mtok == 1 and cached.benchlm_input_price is None


def test_merge_meta_is_source_of_truth_for_curated_fields(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"display_name": "Static", "context_length": 131072, "price_in": 9.0,
                        "price_out": 9.0, "score": 9.0, "released": "2025-08-05",
                        "recommended": True, "backends": ["alcf"]}],
    })
    provided = datetime(2024, 1, 1, tzinfo=UTC)
    m = _model("gpt-oss-120b", display_name="Provider Name", context_length=1,
               price_input_per_mtok=0.1, price_output_per_mtok=0.2, score=50.0,
               created=provided, recommended=False,
               supports_tools=True, supports_vision=True)
    meta.merge_meta([m])
    # curated meta wins for its own fields, even over provider-supplied values
    assert (m.display_name, m.context_length, m.price_input_per_mtok,
            m.price_output_per_mtok, m.score) == ("Static", 131072, 9.0, 9.0, 9.0)
    assert m.created == provided
    assert m.recommended is True
    # provider-derived fields are kept from the provider
    assert m.supports_tools is True and m.supports_vision is True

    empty = _model("gpt-oss-120b")
    meta.merge_meta([empty])
    assert empty.display_name == "Static"
    assert empty.context_length == 131072
    assert empty.price_input_per_mtok == 9.0 and empty.price_output_per_mtok == 9.0
    assert empty.score == 9.0
    assert empty.created is None
    assert empty.recommended is True


@pytest.fixture
def backend_scoped_meta(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gpt61sol": [
            {"display_name": "gpt-6.1-sol", "recommended": False, "backends": ["asksage"]},
            {"display_name": "GPT-6.1-sol", "recommended": True, "backends": ["argo"]},
        ],
        "claudeopus55": [
            {"recommended": False, "backends": ["asksage"]},
            {"recommended": True, "backends": ["argo"]},
        ],
    })


def test_backend_scoped_collision_regression(backend_scoped_meta):
    models = [
        _model("gpt-6.1-sol", provider="asksage"),
        _model("gpt61sol", provider="argo"),
        _model("claude-opus-5-5", provider="asksage"),
        _model("claudeopus55", provider="argo"),
    ]
    meta.merge_meta(models)
    sol_asksage, sol_argo, opus_asksage, opus_argo = models
    assert sol_asksage.recommended is False
    assert sol_argo.recommended is True
    assert opus_asksage.recommended is False
    assert opus_argo.recommended is True


def test_backend_scoped_lookup_ignores_other_backend_entries(backend_scoped_meta):
    sage = _model("gpt-6.1-sol", provider="asksage-anthropic")
    rg = _model("GPT-6.1-SOL", provider="argo")
    meta.merge_meta([sage, rg])
    assert sage.recommended is False
    assert sage.display_name == "gpt-6.1-sol"
    assert rg.recommended is True
    assert rg.display_name == "GPT-6.1-sol"


def test_meta_overrides_stale_cached_recommended(backend_scoped_meta):
    stale_argo = _model("gpt61sol", provider="argo", recommended=False)
    stale_asksage = _model("gpt-6.1-sol", provider="asksage", recommended=True)
    meta.merge_meta([stale_argo, stale_asksage])
    assert stale_argo.recommended is True
    assert stale_asksage.recommended is False


def test_non_numeric_price_fields_do_not_crash(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"score": "N/A", "price_in": "N/A", "price_out": "free", "backends": ["alcf"]}],
    })
    m = _model("gpt-oss-120b", provider="alcf")
    meta.merge_meta([m])  # must not raise
    assert m.score is None
    assert m.price_input_per_mtok is None
    assert m.price_output_per_mtok is None
    # provider-supplied values survive non-numeric meta
    keep = _model("gpt-oss-120b", provider="alcf", price_input_per_mtok=0.5, score=42.0)
    meta.merge_meta([keep])
    assert keep.price_input_per_mtok == 0.5
    assert keep.score == 42.0


def test_non_numeric_context_length_skipped(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"context_length": "lots", "backends": ["alcf"]}],
    })
    m = _model("gpt-oss-120b", provider="alcf")
    meta.merge_meta([m])
    assert m.context_length is None


def test_released_metadata_no_longer_sets_model_created(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {"gptx": [{"released": "2025-08-05", "backends": ["alcf"]}]})
    m = _model("gptx", provider="alcf")
    assert m.created is None
    meta.merge_meta([m])
    assert m.created is None


def test_universal_entry_matches_any_backend(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptx": [{"display_name": "Universal", "recommended": True}],  # no backends → universal
    })
    m = _model("gpt-x", provider="asksage")
    meta.merge_meta([m])
    assert m.display_name == "Universal"
    assert m.recommended is True


def test_priority_merged_into_modelinfo(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "musesparkbf16": [{"display_name": "Muse Spark", "priority": 1, "backends": ["alcf"]}],
        "inkling2small": [{"display_name": "Inkling", "priority": 2, "backends": ["alcf"]}],
    })
    a = _model("muse-spark-bf16", provider="alcf")
    b = _model("inkling-2-small", provider="alcf")
    meta.merge_meta([a, b])
    assert a.priority == 1
    assert b.priority == 2


def test_priority_lowest_merged_wins(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [
            {"display_name": "Org", "priority": 9, "backends": ["alcf"]},
            {"display_name": "Alt", "priority": 2, "backends": ["alcf"]},
        ],
    })
    m = _model("gpt-oss-120b", provider="alcf")
    meta.merge_meta([m])
    assert m.priority == 2


def test_backend_specific_entry_preferred_over_universal(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptx": [{"display_name": "Universal", "recommended": False},
                 {"display_name": "ArgoOnly", "recommended": True, "backends": ["argo"]}],
    })
    argo = _model("gpt-x", provider="argo")
    sage = _model("gpt-x", provider="asksage")
    meta.merge_meta([argo, sage])
    assert (argo.display_name, argo.recommended) == ("ArgoOnly", True)
    assert (sage.display_name, sage.recommended) == ("Universal", False)


def test_merge_clears_cached_values_on_explicit_null(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"score": None, "price_in": None, "price_out": None,
                       "context_length": None, "priority": None,
                       "recommended": None, "backends": ["alcf"]}],
    })
    m = _model("gpt-oss-120b", provider="alcf", price_input_per_mtok=0.5,
               price_output_per_mtok=9.0, score=42.0, context_length=100,
               priority=3, recommended=True)
    meta.merge_meta([m])
    assert m.score is None
    assert m.price_input_per_mtok is None
    assert m.price_output_per_mtok is None
    assert m.context_length is None
    assert m.priority is None
    assert m.recommended is None


def test_merge_absent_keys_keep_cached_values(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"backends": ["alcf"]}],
    })
    m = _model("gpt-oss-120b", provider="alcf", price_input_per_mtok=0.5,
               score=42.0, context_length=100, priority=3, recommended=True)
    meta.merge_meta([m])
    assert m.score == 42.0
    assert m.price_input_per_mtok == 0.5
    assert m.context_length == 100
    assert m.priority == 3
    assert m.recommended is True


def test_bundled_absent_fields_preserved_with_collisions(tmp_path, monkeypatch):
    (tmp_path / "model_meta.json").write_text(
        '{"models": {"gpt-x": {"priority": "N/A"}, "gptx": {"priority": 2}}}'
    )
    monkeypatch.setattr(meta.resources, "files", lambda package: tmp_path)
    model = _model("gpt-x", score=42.0, recommended=True, priority=8)
    meta.merge_meta([model])
    assert model.score == 42.0
    assert model.recommended is True
    assert model.priority == 2


def test_colliding_invalid_or_null_priorities(monkeypatch):
    entries = [{"priority": "N/A"}, {"priority": None}]
    monkeypatch.setattr(meta, "_load_bundled", lambda: {"gptx": entries})
    model = _model("gpt-x", priority=8)
    meta.merge_meta([model])
    assert model.priority == 8
    entries[0]["priority"] = None
    meta.merge_meta([model])
    assert model.priority is None


def test_float_conversion_handles_overflow():
    assert meta._to_float(10**400) is None
