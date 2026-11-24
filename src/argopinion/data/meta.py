"""Static model metadata (bundled ``model_meta.json``) + optional Artificial Analysis overlay.

- ``load_meta()``     → {normalized key: meta dict}; bundled data overlaid with the AA cache.
- ``merge_meta(ms)``  → merges curated meta into provider-supplied ``ModelInfo``s; meta is the
  source of truth for its own fields, matched per normalized id scoped to the model's backend.
- ``refresh_artificial_analysis()`` → daily refresh of the AA cache when ``ANLAI_AA_API_KEY`` is set.

AA Data API (v2, confirmed from https://artificialanalysis.ai/data-api/docs):
``GET /api/v2/language/models/free`` with ``x-api-key``; envelope ``{tier, pagination, data}``;
items carry ``slug``, ``name``, ``evaluations.artificial_analysis_intelligence_index`` and
``pricing.price_1m_input_tokens`` / ``price_1m_output_tokens``.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import time
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests

if TYPE_CHECKING:
    from ..providers.base import ModelInfo

log = logging.getLogger(__name__)

AA_API_KEY_ENV = "ANLAI_AA_API_KEY"
AA_MODELS_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
_AA_MAX_PAGES = 50
_META_FIELDS = ("display_name", "released", "price_in", "price_out", "aa_score", "context_length", "recommended")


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
    except (TypeError, ValueError):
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
    for model_id, entry in (raw.get("models") or {}).items():
        if not isinstance(entry, dict):
            continue
        rec = {f: entry.get(f) for f in _META_FIELDS}
        backends: list[str] = []
        for b in entry.get("backends") or []:
            b = str(b).strip().lower()
            if b and b not in backends:
                backends.append(b)
        rec["backends"] = backends
        out.setdefault(_key(model_id), []).append(rec)
    return out


def _merge_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Collapse same-key entries into one (first non-null wins; any truthy ``recommended`` wins)."""
    merged: dict[str, Any] = {"backends": []}
    for e in entries:
        for b in e.get("backends") or []:
            if b not in merged["backends"]:
                merged["backends"].append(b)
    for f in _META_FIELDS:
        if f == "recommended":
            vals = [e.get("recommended") for e in entries if e.get("recommended") is not None]
            merged[f] = any(bool(v) for v in vals) if vals else None
        else:
            merged[f] = next((e.get(f) for e in entries if e.get(f) is not None), None)
    return merged


def _load_variants() -> dict[str, list[dict[str, Any]]]:
    """Bundled entries overlaid with the AA cache (non-null AA values win for aa_score/prices)."""
    variants = _load_bundled()
    for k, aa in _load_aa_cache().items():
        if not isinstance(aa, dict):
            continue
        overlay = {f: aa[f] for f in ("aa_score", "price_in", "price_out") if aa.get(f) is not None}
        if not overlay:
            continue
        entries = variants.get(_key(k))
        if entries is None:
            variants[_key(k)] = [{**{f: None for f in _META_FIELDS}, **overlay, "backends": []}]
        else:
            for e in entries:
                e.update(overlay)
    return variants


def _aa_cache_path() -> Path:
    from ..config import artificial_analysis_cache

    return artificial_analysis_cache()


def _load_aa_cache() -> dict[str, dict[str, Any]]:
    try:
        path = _aa_cache_path()
        if not path.exists():
            return {}
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_meta() -> dict[str, dict[str, Any]]:
    """Bundled metadata keyed by normalized id, with non-null AA cache values overriding.

    Entries sharing a normalized key are merged here (first non-null wins); use
    :func:`merge_meta` for backend-scoped lookups.
    """
    return {k: _merge_entries(v) for k, v in _load_variants().items()}


def _parse_released(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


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

    The bundled/AA meta is the source of truth for its own fields — ``display_name``,
    ``context_length``, ``price_in``/``price_out``, ``aa_score``, ``released`` (→ ``created``)
    and ``recommended`` — so meta values override provider values whenever present (meta is
    curated). Provider-derived fields (``supports_tools``, ``supports_vision`` and anything
    not carried by meta) are kept from the provider. Lookup is by normalized id scoped to
    the model's backend (``provider`` prefix, e.g. ``asksage-openai`` → ``asksage``); entries
    without ``backends`` are treated as universal. Numeric conversions are skipped (not fatal)
    on non-numeric meta values such as ``"N/A"``.
    """
    variants = _load_variants()
    for m in models:
        entry = _select_entry(variants.get(_key(m.id)), _backend_of(m.provider))
        if not entry:
            continue
        display_name = entry.get("display_name")
        if isinstance(display_name, str) and display_name.strip():
            m.display_name = display_name
        context_length = _to_int(entry.get("context_length"))
        if context_length is not None:
            m.context_length = context_length
        price_in = _to_float(entry.get("price_in"))
        if price_in is not None:
            m.price_input_per_mtok = price_in
        price_out = _to_float(entry.get("price_out"))
        if price_out is not None:
            m.price_output_per_mtok = price_out
        aa_score = _to_float(entry.get("aa_score"))
        if aa_score is not None:
            m.aa_score = aa_score
        released = _parse_released(entry.get("released"))
        if released is not None:
            m.created = released
        if entry.get("recommended") is not None:
            m.recommended = bool(entry["recommended"])
    return models


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _parse_aa_item(item: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    ident = item.get("slug") or item.get("name")
    if not ident:
        return None
    evals = item.get("evaluations") or {}
    pricing = item.get("pricing") or {}
    return _key(str(ident)), {
        "aa_score": evals.get("artificial_analysis_intelligence_index"),
        "price_in": pricing.get("price_1m_input_tokens"),
        "price_out": pricing.get("price_1m_output_tokens"),
    }


def refresh_artificial_analysis(force: bool = False) -> bool:
    """Refresh the AA cache (≤ once per TTL). Returns True if the cache was rewritten; never raises."""
    api_key = os.environ.get(AA_API_KEY_ENV)
    if not api_key:
        return False
    try:
        from ..config import ARTIFICIAL_ANALYSIS_TTL_SECONDS

        path = _aa_cache_path()
        if not force and path.exists() and time.time() - path.stat().st_mtime < ARTIFICIAL_ANALYSIS_TTL_SECONDS:
            return False

        out: dict[str, dict[str, Any]] = {}
        page = 1
        while page <= _AA_MAX_PAGES:
            resp = requests.get(AA_MODELS_URL, headers={"x-api-key": api_key}, params={"page": page}, timeout=20)
            resp.raise_for_status()
            body = resp.json()
            for item in body.get("data") or []:
                parsed = _parse_aa_item(item) if isinstance(item, dict) else None
                if parsed:
                    out[parsed[0]] = parsed[1]
            if not (body.get("pagination") or {}).get("has_more"):
                break
            page += 1
        if not out:
            return False
        _atomic_write_json(path, out)
        return True
    except (requests.RequestException, OSError, ValueError, TypeError, AttributeError) as exc:
        # network/HTTP/JSON/FS errors: keep last-known-good cache
        log.warning("Artificial Analysis refresh failed: %s", exc)
        return False
