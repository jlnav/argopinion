from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from argopinion.data import meta
from argopinion.providers.base import ModelInfo


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ARGOPINION_HOME", str(tmp_path))
    monkeypatch.delenv(meta.AA_API_KEY_ENV, raising=False)


def _model(model_id: str, **kw) -> ModelInfo:
    provider = kw.pop("provider", "alcf")
    return ModelInfo(id=model_id, display_name=kw.pop("display_name", model_id), provider=provider, **kw)


def _write_aa_cache(data: dict) -> None:
    from argopinion.config import artificial_analysis_cache

    artificial_analysis_cache().write_text(json.dumps(data))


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


def test_merge_meta_is_source_of_truth_for_curated_fields(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"display_name": "Static", "context_length": 131072, "price_in": 9.0,
                        "price_out": 9.0, "aa_score": 9.0, "released": "2025-08-05",
                        "recommended": True, "backends": ["alcf"]}],
    })
    provided = datetime(2024, 1, 1, tzinfo=UTC)
    m = _model("gpt-oss-120b", display_name="Provider Name", context_length=1,
               price_input_per_mtok=0.1, price_output_per_mtok=0.2, aa_score=50.0,
               created=provided, recommended=False,
               supports_tools=True, supports_vision=True)
    meta.merge_meta([m])
    # curated meta wins for its own fields, even over provider-supplied values
    assert (m.display_name, m.context_length, m.price_input_per_mtok,
            m.price_output_per_mtok, m.aa_score) == ("Static", 131072, 9.0, 9.0, 9.0)
    assert m.created == provided
    assert m.recommended is True
    # provider-derived fields are kept from the provider
    assert m.supports_tools is True and m.supports_vision is True

    empty = _model("gpt-oss-120b")
    meta.merge_meta([empty])
    assert empty.display_name == "Static"
    assert empty.context_length == 131072
    assert empty.price_input_per_mtok == 9.0 and empty.price_output_per_mtok == 9.0
    assert empty.aa_score == 9.0
    assert empty.created is None
    assert empty.recommended is True


def test_aa_cache_overrides_bundled(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"display_name": "X", "price_in": 1.0, "price_out": 2.0, "aa_score": 10.0}],
    })
    _write_aa_cache({"gpt-oss-120b": {"aa_score": 61.5, "price_in": None, "price_out": 0.6}})
    entry = meta.load_meta()["gptoss120b"]
    assert entry["aa_score"] == 61.5
    assert entry["price_in"] == 1.0  # null in cache does not clobber
    assert entry["price_out"] == 0.6


def test_refresh_noop_without_key(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network must not be touched")

    import requests

    monkeypatch.setattr(requests, "get", boom)
    assert meta.refresh_artificial_analysis(force=True) is False


def test_refresh_writes_cache_and_swallows_errors(monkeypatch):
    import requests

    monkeypatch.setenv(meta.AA_API_KEY_ENV, "k")

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"tier": "free", "pagination": {"has_more": False}, "data": [
                {"slug": "gpt-oss-120b", "evaluations": {"artificial_analysis_intelligence_index": 58.0},
                 "pricing": {"price_1m_input_tokens": 0.15, "price_1m_output_tokens": 0.6}},
            ]}

    calls = []
    monkeypatch.setattr(requests, "get", lambda *a, **k: calls.append(k) or Resp())
    assert meta.refresh_artificial_analysis() is True
    assert calls[0]["headers"] == {"x-api-key": "k"}
    assert meta.load_meta()["gptoss120b"]["aa_score"] == 58.0
    # fresh cache → skipped
    assert meta.refresh_artificial_analysis() is False and len(calls) == 1

    def fail(*a, **k):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", fail)
    assert meta.refresh_artificial_analysis(force=True) is False


def test_backend_scoped_collision_regression():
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


def test_backend_scoped_lookup_ignores_other_backend_entries():
    sage = _model("gpt-6.1-sol", provider="asksage-anthropic")
    rg = _model("GPT-6.1-SOL", provider="argo")
    meta.merge_meta([sage, rg])
    assert sage.recommended is False
    assert sage.display_name == "gpt-6.1-sol"
    assert rg.recommended is True
    assert rg.display_name == "GPT-6.1-sol"


def test_meta_overrides_stale_cached_recommended():
    stale_argo = _model("gpt61sol", provider="argo", recommended=False)
    stale_asksage = _model("gpt-6.1-sol", provider="asksage", recommended=True)
    meta.merge_meta([stale_argo, stale_asksage])
    assert stale_argo.recommended is True
    assert stale_asksage.recommended is False


def test_non_numeric_aa_price_does_not_crash():
    _write_aa_cache({"gpt-oss-120b": {"aa_score": "N/A", "price_in": "N/A", "price_out": "free"}})
    m = _model("gpt-oss-120b", provider="alcf")
    meta.merge_meta([m])  # must not raise
    assert m.aa_score is None
    assert m.price_input_per_mtok is None
    assert m.price_output_per_mtok is None
    # provider-supplied values survive non-numeric meta
    keep = _model("gpt-oss-120b", provider="alcf", price_input_per_mtok=0.5, aa_score=42.0)
    meta.merge_meta([keep])
    assert keep.price_input_per_mtok == 0.5
    assert keep.aa_score == 42.0


def test_non_numeric_context_length_skipped(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": [{"context_length": "lots", "backends": ["alcf"]}],
    })
    m = _model("gpt-oss-120b", provider="alcf")
    meta.merge_meta([m])
    assert m.context_length is None


def test_released_metadata_no_longer_sets_model_created(monkeypatch):
    monkeypatch.setattr(meta, "_load_variants", lambda: {"gptx": [{"released": "2025-08-05", "backends": ["alcf"]}]})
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
