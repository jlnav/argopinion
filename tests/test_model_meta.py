"""Data-integrity checks for the bundled ``model_meta.json``.

The bundled catalog is the curated source of truth merged into provider models.
These tests guard the invariants ``merge_meta`` relies on:

* every entry carries the required fields,
* backends are known and non-empty,
* no two entries that collide on the normalized key may share a backend while
  disagreeing on ``recommended`` — backend-scoped lookup can only disambiguate
  collisions when each (normalized key, backend) pair is unambiguous.
  Cross-backend differences in ``recommended`` (e.g. asksage vs argo curation of
  ``claude-opus-5-5`` vs ``claudeopus55``) are expected and allowed.
"""

from __future__ import annotations

import json
from datetime import datetime
from importlib import resources

from argopinion.data.meta import _BENCHLM_PRICE_SOURCE, _key

VALID_BACKENDS = {"argo", "asksage", "alcf"}
REQUIRED_FIELDS = (
    "display_name",
    "released",
    "price_in",
    "price_out",
    "score",
    "context_length",
    "recommended",
    "backends",
)
NUMERIC_FIELDS = ("price_in", "price_out", "score", "context_length", "priority")


def _document() -> dict:
    return json.loads(resources.files("argopinion.data").joinpath("model_meta.json").read_text("utf-8"))


def _models() -> dict:
    raw = _document()
    models = raw.get("models")
    assert isinstance(models, dict) and models, "model_meta.json must contain a non-empty 'models' object"
    return models


def test_price_provenance_registry_and_markers_are_valid():
    document = _document()
    sources = document.get("price_sources")
    if sources is not None:
        assert isinstance(sources, dict)
        assert sources.get("benchlm") == _BENCHLM_PRICE_SOURCE
    for model_id, entry in document["models"].items():
        if "price_source" in entry:
            assert entry["price_source"] == "benchlm", f"{model_id}: invalid compact price source"
            assert isinstance(sources, dict) and sources.get("benchlm") == _BENCHLM_PRICE_SOURCE
        if "price_reference_source" in entry:
            assert entry["price_reference_source"] == _BENCHLM_PRICE_SOURCE, f"{model_id}: invalid legacy source"


def test_all_entries_have_required_fields_and_valid_backends():
    for model_id, entry in _models().items():
        assert isinstance(entry, dict), f"{model_id}: entry must be an object"
        missing = [f for f in REQUIRED_FIELDS if f not in entry]
        assert not missing, f"{model_id}: missing fields {missing}"

        backends = entry["backends"]
        assert isinstance(backends, list) and backends, f"{model_id}: backends must be a non-empty list"
        assert all(isinstance(b, str) and b for b in backends), f"{model_id}: backends must be strings"
        unknown = set(backends) - VALID_BACKENDS
        assert not unknown, f"{model_id}: unknown backends {sorted(unknown)}"

        assert isinstance(entry["display_name"], str) and entry["display_name"].strip(), \
            f"{model_id}: display_name must be a non-empty string"

        recommended = entry["recommended"]
        assert recommended is None or isinstance(recommended, bool), \
            f"{model_id}: recommended must be a bool or null, got {recommended!r}"

        released = entry["released"]
        if released is not None:
            assert isinstance(released, str), f"{model_id}: released must be an ISO date string or null"
            datetime.fromisoformat(released)  # raises ValueError on malformed dates

        for f in NUMERIC_FIELDS:
            v = entry.get(f)
            assert v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)), \
                f"{model_id}: {f} must be a number or null, got {v!r}"


def test_no_normalized_key_collisions_with_conflicting_recommended():
    """Colliding entries must not share a backend while disagreeing on ``recommended``.

    ``merge_meta`` resolves normalized-key collisions by backend; a same-backend,
    same-key pair with different ``recommended`` values would be unresolvable.
    """
    per_pair: dict[tuple[str, str], dict[str, object]] = {}
    for model_id, entry in _models().items():
        for backend in entry.get("backends") or []:
            per_pair.setdefault((_key(model_id), backend), {})[model_id] = entry.get("recommended")
    conflicts = {
        f"{key}/{backend}": vals
        for (key, backend), vals in per_pair.items()
        if len({v for v in vals.values() if v is not None}) > 1
    }
    assert not conflicts, f"backend-scoped recommended conflicts: {conflicts}"


def test_cross_backend_collisions_are_disambiguated_by_backends():
    """Entries sharing a normalized key with conflicting ``recommended`` must have disjoint backends."""
    groups: dict[str, list[tuple[str, dict]]] = {}
    for model_id, entry in _models().items():
        groups.setdefault(_key(model_id), []).append((model_id, entry))
    for key, entries in groups.items():
        for i, (id_a, entry_a) in enumerate(entries):
            for id_b, entry_b in entries[i + 1:]:
                rec_a, rec_b = entry_a.get("recommended"), entry_b.get("recommended")
                if rec_a is None or rec_b is None or rec_a == rec_b:
                    continue
                shared = set(entry_a.get("backends") or []) & set(entry_b.get("backends") or [])
                assert not shared, (
                    f"normalized key {key!r}: {id_a!r} and {id_b!r} conflict on recommended "
                    f"({rec_a} vs {rec_b}) and share backends {sorted(shared)}"
                )
