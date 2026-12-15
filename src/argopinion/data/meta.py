"""Static model metadata (bundled ``model_meta.json``).

- ``load_meta()``     → {normalized key: meta dict} from the bundled file.
- ``merge_meta(ms)``  → merges bundled meta into provider-supplied ``ModelInfo``s; meta is the
  source of truth for its own fields, matched per normalized id scoped to the model's backend.
- BenchLM price provenance is recomputed per price field on every merge, never inherited from cache.
  Compact source markers require a matching root registry; legacy URLs remain supported.

Benchmark scores in the bundled file come from BenchLM (https://benchlm.ai), licensed
CC BY-NC 4.0 ("Data from BenchLM.ai")``.
"""
from __future__ import annotations

import json
import math
import re
from importlib import resources
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..providers.base import ModelInfo

_META_FIELDS = ("display_name", "price_in", "price_out", "score", "context_length", "recommended", "priority",
                "price_reference_source", "price_source")
_BENCHLM_PRICE_SOURCE = "https://benchlm.ai/data/pricing.json"

_UNSET = object()  # sentinel: distinguishes 'absent' from explicit null in merge_meta

def _meta_value(entry: dict, key: str, convert):
    """Absent → _UNSET; explicit null → None (caller clears); non-numeric → _UNSET; else converted."""
    if key not in entry:
        return _UNSET
    raw = entry[key]
    if raw is None:
        return None
    value = convert(raw)
    return _UNSET if value is None else value



def _key(model_id: str) -> str:
    """Normalize an id for matching: drop ``org/`` prefix, lowercase, keep only [a-z0-9]."""
    return re.sub(r"[^a-z0-9]", "", model_id.lower().split("/")[-1])


normalize_id = _key


def _backend_of(provider: Any) -> str | None:
    """Backend id from a ModelInfo ``provider`` (``alcf-sophia`` → ``alcf``)."""
    if not provider:
        return None
    head = str(provider).split("-", 1)[0].strip().lower()
    return head or None


def _to_float(value: Any) -> float | None:
    """Best-effort float conversion; non-numeric / non-finite values → None."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _to_int(value: Any) -> int | None:
    f = _to_float(value)
    return int(f) if f is not None else None


def _load_bundled() -> dict[str, list[dict[str, Any]]]:
    """Bundled metadata as ``{normalized key: [entries]}``.

    Entries sharing a normalized key but naming different backends are kept separate
    so backend-scoped lookups can disambiguate them (e.g. ``gpt-6.1-sol`` for asksage
    vs ``gpt61sol`` for argo). Entries without a ``backends`` list are universal.
    """
    raw = json.loads(resources.files(__package__).joinpath("model_meta.json").read_text("utf-8"))
    out: dict[str, list[dict[str, Any]]] = {}
    sources = raw.get("price_sources")
    registry_valid = isinstance(sources, dict) and sources.get("benchlm") == _BENCHLM_PRICE_SOURCE
    for model_id, entry in (raw.get("models") or {}).items():
        if not isinstance(entry, dict):
            continue
        rec = {f: entry[f] for f in _META_FIELDS if f in entry}
        if "price_source" in entry:
            rec["_resolved_price_source"] = (
                _BENCHLM_PRICE_SOURCE if registry_valid and entry["price_source"] == "benchlm" else None
            )
        backends: list[str] = []
        for b in entry.get("backends") or []:
            b = str(b).strip().lower()
            if b and b not in backends:
                backends.append(b)
        rec["backends"] = backends
        out.setdefault(_key(model_id), []).append(rec)
    return out


def _price_source(entry: dict[str, Any]) -> Any:
    """Resolve provenance without falling back to legacy when a compact marker is present."""
    if "price_source" in entry:
        return entry.get("_resolved_price_source")
    return entry.get("price_reference_source")


def _merge_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Collapse same-key entries into one (first non-null wins; any truthy ``recommended`` wins; lowest ``priority`` wins)."""
    merged: dict[str, Any] = {"backends": []}
    for e in entries:
        for b in e.get("backends") or []:
            if b not in merged["backends"]:
                merged["backends"].append(b)
    for f in _META_FIELDS:
        present = [e[f] for e in entries if f in e]
        if not present:
            continue
        vals = [v for v in present if v is not None]
        if f == "recommended":
            merged[f] = any(bool(v) for v in vals) if vals else None
        elif f == "priority":
            priorities = [n for v in vals if (n := _to_int(v)) is not None]
            merged[f] = min(priorities) if priorities else (vals[0] if vals else None)
        else:
            merged[f] = vals[0] if vals else None
            if f in ("price_in", "price_out"):
                selected = next(e for e in entries if f in e and e[f] == merged[f])
                merged[f"_{f}_source"] = _price_source(selected)
    return merged




def load_meta() -> dict[str, dict[str, Any]]:
    """Bundled metadata keyed by normalized id.

    Entries sharing a normalized key are merged here (first non-null wins); use
    :func:`merge_meta` for backend-scoped lookups.
    """
    return {k: _merge_entries(v) for k, v in _load_bundled().items()}


def _select_entry(entries: list[dict[str, Any]] | None, backend: str | None) -> dict[str, Any] | None:
    """Pick the entry matching ``backend``; universal (backend-less) entries are the fallback.

    Entries whose ``backends`` include ``backend`` win; otherwise entries without any
    ``backends`` are used; otherwise there is no match. Same-backend duplicates are merged.
    """
    if not entries:
        return None
    specific = [e for e in entries if backend and backend in (e.get("backends") or [])]
    chosen = specific if specific else [e for e in entries if not e.get("backends")]
    if not chosen:
        return None
    return chosen[0] if len(chosen) == 1 else _merge_entries(chosen)


def merge_meta(models: list[ModelInfo]) -> list[ModelInfo]:
    """Merge curated metadata into provider-supplied ``ModelInfo``s. Mutates and returns ``models``.

    The bundled meta is the source of truth for its own fields — ``display_name``,
    ``context_length``, ``price_in``/``price_out``, ``score``, ``recommended`` and ``priority`` —
    so meta values override provider values whenever present (meta is
    curated). Provider-derived fields (``supports_tools``, ``supports_vision`` and anything
    not carried by meta) are kept from the provider. Lookup is by normalized id scoped to
    the model's backend (``provider`` prefix, e.g. ``asksage-openai`` → ``asksage``); entries
    without ``backends`` are treated as universal.

    Field semantics: an absent key leaves the model untouched; an explicit ``null``
    clears the field (so withdrawn Benchmark values and dropped prices propagate to
    cached catalogs instead of lingering); a non-numeric value such as ``"N/A"`` is
    skipped (not fatal). BenchLM provenance is set only for valid prices supplied
    by the selected, source-annotated entry, and is reset even when no entry matches.
    """
    for m in models:
        m.benchlm_input_verified = False
        m.benchlm_output_verified = False
    variants = _load_bundled()
    for m in models:
        entry = _select_entry(variants.get(_key(m.id)), _backend_of(m.provider))
        if not entry:
            continue
        display_name = entry.get("display_name")
        if isinstance(display_name, str) and display_name.strip():
            m.display_name = display_name
        context_length = _meta_value(entry, "context_length", _to_int)
        if context_length is not _UNSET:
            m.context_length = context_length
        price_in = _meta_value(entry, "price_in", _to_float)
        if price_in is not _UNSET:
            m.price_input_per_mtok = price_in
            m.benchlm_input_verified = (
                price_in is not None
                and entry.get("_price_in_source", _price_source(entry)) == _BENCHLM_PRICE_SOURCE
            )
        price_out = _meta_value(entry, "price_out", _to_float)
        if price_out is not _UNSET:
            m.price_output_per_mtok = price_out
            m.benchlm_output_verified = (
                price_out is not None
                and entry.get("_price_out_source", _price_source(entry)) == _BENCHLM_PRICE_SOURCE
            )
        score = _meta_value(entry, "score", _to_float)
        if score is not _UNSET:
            m.score = score
        if "recommended" in entry:
            raw = entry["recommended"]
            m.recommended = None if raw is None else bool(raw)
        priority = _meta_value(entry, "priority", _to_int)
        if priority is not _UNSET:
            m.priority = priority
    return models


def _meta_file_path() -> Any:
    from pathlib import Path

    return Path(__file__).with_name("model_meta.json")


def set_curated_flag(model_id: str, field: str, value: Any) -> Any:
    """Update one curated field for *model_id* in the bundled model_meta.json.

    The file is read, patched, and atomically rewritten.  ``field`` must be one
    of ``_META_FIELDS``.  For a new key the minimal entry (display_name +
    backends) is synthesised from the live catalog when possible; otherwise a
    bare entry is created.  Returns the path written.
    """
    if field not in _META_FIELDS:
        raise ValueError(f"Unknown curated field {field!r}; expected one of {sorted(_META_FIELDS)}")
    path = _meta_file_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    models = data.get("models")
    if not isinstance(models, dict):
        models = {}
        data["models"] = models
    entry = models.get(model_id)
    if not isinstance(entry, dict):
        entry = {}
        models[model_id] = entry
        try:
            from ..services.discovery import find_model, get_cached_catalog

            cat = get_cached_catalog()
            hit = find_model(cat, model_id)
            if hit is not None:
                backend = _backend_of(hit.provider)
                if backend:
                    entry.setdefault("backends", [backend])
                if hit.display_name and "display_name" not in entry:
                    entry["display_name"] = hit.display_name
                if hit.context_length and "context_length" not in entry:
                    entry["context_length"] = hit.context_length
        except Exception:  # noqa: BLE001, S110
            pass
        entry.setdefault("backends", [])
        entry.setdefault("display_name", model_id)
        for req in ("released", "price_in", "price_out", "score", "context_length", "recommended"):
            entry.setdefault(req, None)
    entry[field] = value
    entry.setdefault("backends", [])
    entry.setdefault("released", None)
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return path
