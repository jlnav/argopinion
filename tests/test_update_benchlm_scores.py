"""Offline tests for the BenchLM metadata refresh."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "update_benchlm_scores.py"
SPEC = importlib.util.spec_from_file_location("update_benchlm_scores", SCRIPT)
refresh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(refresh)


def run_refresh(monkeypatch, tmp_path, meta, models, prices, *, write=True):
    meta_path = tmp_path / "meta.json"
    models_path = tmp_path / "models.json"
    prices_path = tmp_path / "pricing.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    models_path.write_text(json.dumps(models), encoding="utf-8")
    prices_path.write_text(json.dumps(prices), encoding="utf-8")
    monkeypatch.setattr(refresh, "META", meta_path)
    monkeypatch.setattr(refresh.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("network accessed"))
    args = ["refresh", "--snapshot", str(models_path), "--pricing-snapshot", str(prices_path)]
    if write:
        args.append("--write")
    monkeypatch.setattr("sys.argv", args)
    result = refresh.main()
    return result, json.loads(meta_path.read_text(encoding="utf-8")), meta_path


def test_reference_prices_independent_matching_and_preservation(monkeypatch, tmp_path, capsys):
    original = {
        "_schema": 1,
        "unrelated": {"preserve": True},
        "models": {
            "claudehaiku55": {"score": 1, "price_in": 5, "price_out": 6, "backends": ["argo"]},
            "org/Other.Model": {"score": 3, "price_in": 4, "price_out": 7},
            "gpt-image-2-com": {"score": 8, "price_in": 9, "price_out": 10},
            "no-row": {"price_in": 0.4, "price_out": 0.8},
            "gpt-5-5-thinking": {"score": 3, "price_in": 2, "price_out": 4},
            "missing-fields": {"price_in": 1, "price_out": 2},
        },
    }
    models = {"items": [{"slug": "claude-haiku-5-5", "displayScore": 42}]}
    prices = {"items": [
        {"slug": "claude-haiku-5-5", "inputPrice": 0, "outputPrice": 2.5},
        {"slug": "other-model", "inputPrice": None, "outputPrice": -1},
        {"slug": "gpt-image-2-com", "inputPrice": 99, "outputPrice": 99},
        {"slug": "gpt-5-5-thinking", "inputPrice": 99, "outputPrice": 99},
        {"slug": "missing-fields", "inputPrice": "free"},
    ]}
    result, meta, path = run_refresh(monkeypatch, tmp_path, original, models, prices)
    assert result == 0
    assert meta["unrelated"] == original["unrelated"]
    alias = meta["models"]["claudehaiku55"]
    assert (alias["score"], alias["price_in"], alias["price_out"]) == (42, 0, 2.5)
    assert meta["price_sources"] == {"benchlm": refresh.PRICING_URL}
    assert alias["price_source"] == "benchlm"
    assert alias["backends"] == ["argo"]
    assert meta["models"]["org/Other.Model"]["price_in"] is None
    assert meta["models"]["org/Other.Model"]["price_out"] is None
    assert meta["models"]["gpt-image-2-com"] == original["models"]["gpt-image-2-com"]
    assert meta["models"]["no-row"] == original["models"]["no-row"]
    assert meta["models"]["gpt-5-5-thinking"] == {"score": None, "price_in": None, "price_out": None}
    assert meta["models"]["missing-fields"]["price_in"] is None
    assert meta["models"]["missing-fields"]["price_out"] is None
    assert "not provider charges" in capsys.readouterr().out
    first = path.read_bytes()
    assert refresh.main() == 0
    assert path.read_bytes() == first


@pytest.mark.parametrize(
    ("alias", "slug"),
    [("gpto3", "o3"), ("gpto3mini", "o3-mini"), ("gpto4mini", "o4-mini")],
)
def test_argo_o_series_aliases_use_base_scores_and_prices(monkeypatch, tmp_path, alias, slug):
    original = {"models": {alias: {"score": 1, "price_in": 2, "price_out": 3}}}
    models = [{"slug": alias, "displayScore": 99}, {"slug": slug, "displayScore": 42}]
    prices = [
        {"slug": alias, "inputPrice": 99, "outputPrice": 99},
        {"slug": slug, "inputPrice": 0.5, "outputPrice": 1.5},
    ]
    result, meta, _ = run_refresh(monkeypatch, tmp_path, original, models, prices)
    assert result == 0
    assert meta["models"][alias] == {
        "score": 42,
        "price_in": 0.5,
        "price_out": 1.5,
        "price_source": "benchlm",
    }


def test_provenance_migration_and_explicit_precedence(monkeypatch, tmp_path):
    legacy = refresh.PRICING_URL
    entries = {
        "unmatched": {"price_reference_source": legacy, "price_in": 7},
        "unmatched-unmarked": {"price_in": 7},
        "unmatched-unknown": {"price_reference_source": "other", "price_in": 7},
        "matched-legacy": {"price_reference_source": legacy, "price_in": 7},
        "unmarked": {"price_in": 7},
        "unknown-legacy": {"price_reference_source": "other", "price_in": 7},
        "both-benchlm": {"price_source": "benchlm", "price_reference_source": legacy, "price_in": 7},
        "benchlm-other-legacy": {"price_source": "benchlm", "price_reference_source": "other", "price_in": 7},
        "other-new": {"price_source": "other", "price_reference_source": legacy, "price_in": 7},
        "null-new": {"price_source": None, "price_reference_source": legacy, "price_in": 7},
        "invalid-new": {"price_source": [], "price_reference_source": legacy, "price_in": 7},
    }
    prices = [{"slug": key, "inputPrice": 3, "outputPrice": 4} for key in entries
              if not key.startswith("unmatched")]
    original = {"price_sources": {"other": "other-url"}, "models": entries}
    result, meta, path = run_refresh(monkeypatch, tmp_path, original, [], prices)
    assert result == 0
    assert meta["price_sources"] == {"other": "other-url", "benchlm": legacy}
    assert meta["models"]["unmatched"] == {"price_source": "benchlm", "price_in": 7}
    for key in ("matched-legacy", "both-benchlm"):
        assert meta["models"][key] == {"price_source": "benchlm", "price_in": 3, "price_out": 4}
    assert meta["models"]["unmarked"] == {"price_source": "benchlm", "price_in": 3, "price_out": 4}
    assert meta["models"]["benchlm-other-legacy"] == {
        "price_source": "benchlm", "price_reference_source": "other", "price_in": 3, "price_out": 4,
    }
    for key in ("unmatched-unmarked", "unmatched-unknown", "unknown-legacy", "other-new", "null-new", "invalid-new"):
        assert meta["models"][key] == entries[key]
    first = path.read_bytes()
    assert refresh.main() == 0
    assert path.read_bytes() == first


@pytest.mark.parametrize("registry", [{"benchlm": "wrong-url"}, {"benchlm": None}, None, []])
@pytest.mark.parametrize("write", [False, True])
def test_conflicting_registry_fails_before_write(monkeypatch, tmp_path, capsys, registry, write):
    meta = {"price_sources": registry, "models": {"x": {"score": 1, "price_in": 2}}}
    result, actual, path = run_refresh(
        monkeypatch, tmp_path, meta, [{"slug": "x", "displayScore": 5}],
        [{"slug": "x", "inputPrice": 9}], write=write,
    )
    assert result == 2
    assert actual == meta
    assert path.read_text(encoding="utf-8") == json.dumps(meta)
    assert "price_sources" in capsys.readouterr().err


@pytest.mark.parametrize("invalid", [True, False, "0", -1, float("nan"), float("inf"), [], {}])
def test_invalid_prices(invalid):
    assert refresh.price_value(invalid) is None


def test_dry_run_never_writes(monkeypatch, tmp_path, capsys):
    meta = {"models": {"x": {"price_in": None},
                       "unmatched": {"price_reference_source": refresh.PRICING_URL}}}
    result, actual, _ = run_refresh(
        monkeypatch, tmp_path, meta, [], [{"slug": "x", "inputPrice": 2}], write=False
    )
    assert result == 0
    assert actual == meta
    assert "migrated BenchLM reference" in capsys.readouterr().out


@pytest.mark.parametrize("bad_prices", [{}, {"items": None}, [{"slug": "x"}, {"slug": "x"}], [42]])
def test_invalid_pricing_dump_does_not_write(monkeypatch, tmp_path, bad_prices):
    meta = {"models": {"x": {"score": 1, "price_in": 2}}}
    result, actual, _ = run_refresh(
        monkeypatch, tmp_path, meta, [{"slug": "x", "displayScore": 5}], bad_prices
    )
    assert result == 2
    assert actual == meta


def test_failed_pricing_fetch_does_not_write(monkeypatch, tmp_path):
    meta_path = tmp_path / "meta.json"
    models_path = tmp_path / "models.json"
    meta = {"models": {"x": {"score": 1}}}
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    models_path.write_text(json.dumps([{"slug": "x", "displayScore": 5}]), encoding="utf-8")
    monkeypatch.setattr(refresh, "META", meta_path)
    monkeypatch.setattr(refresh.urllib.request, "urlopen", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr("sys.argv", ["refresh", "--snapshot", str(models_path), "--write"])
    assert refresh.main() == 2
    assert json.loads(meta_path.read_text(encoding="utf-8")) == meta
