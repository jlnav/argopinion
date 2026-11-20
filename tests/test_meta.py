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
    return ModelInfo(id=model_id, display_name=kw.pop("display_name", model_id), provider="alcf", **kw)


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


def test_merge_does_not_overwrite_provider_values(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": {"display_name": "Static", "context_length": 1, "price_in": 9.0,
                       "price_out": 9.0, "aa_score": 9.0, "released": "2025-08-05"},
    })
    provided = datetime(2024, 1, 1, tzinfo=UTC)
    m = _model("gpt-oss-120b", display_name="Provider Name", context_length=131072,
               price_input_per_mtok=0.1, price_output_per_mtok=0.2, aa_score=50.0, created=provided)
    meta.merge_meta([m])
    assert (m.display_name, m.context_length, m.price_input_per_mtok,
            m.price_output_per_mtok, m.aa_score, m.created) == (
        "Provider Name", 131072, 0.1, 0.2, 50.0, provided)

    empty = _model("gpt-oss-120b")
    meta.merge_meta([empty])
    assert empty.display_name == "Static"
    assert empty.context_length == 1
    assert empty.price_input_per_mtok == 9.0 and empty.price_output_per_mtok == 9.0
    assert empty.aa_score == 9.0
    assert empty.created == datetime(2025, 8, 5, tzinfo=UTC)


def test_aa_cache_overrides_bundled(monkeypatch):
    monkeypatch.setattr(meta, "_load_bundled", lambda: {
        "gptoss120b": {"display_name": "X", "price_in": 1.0, "price_out": 2.0, "aa_score": 10.0},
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
