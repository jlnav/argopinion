"""Static model metadata (bundled ``model_meta.json``) + optional Artificial Analysis overlay.

- ``load_meta()``     → {normalized key: meta dict}; bundled data overlaid with the AA cache.
- ``merge_meta(ms)``  → fills only ``None`` fields of provider-supplied ``ModelInfo``s.
- ``refresh_artificial_analysis()`` → daily refresh of the AA cache when ``ANLAI_AA_API_KEY`` is set.

AA Data API (v2, confirmed from https://artificialanalysis.ai/data-api/docs):
``GET /api/v2/language/models/free`` with ``x-api-key``; envelope ``{tier, pagination, data}``;
items carry ``slug``, ``name``, ``evaluations.artificial_analysis_intelligence_index`` and
``pricing.price_1m_input_tokens`` / ``price_1m_output_tokens``.
"""
from __future__ import annotations

import json
import logging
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
_META_FIELDS = ("display_name", "released", "price_in", "price_out", "aa_score", "context_length")


def _key(model_id: str) -> str:
    """Normalize an id for matching: drop ``org/`` prefix, lowercase, keep only [a-z0-9]."""
    return re.sub(r"[^a-z0-9]", "", model_id.lower().split("/")[-1])


normalize_id = _key


def _load_bundled() -> dict[str, dict[str, Any]]:
    raw = json.loads(resources.files(__package__).joinpath("model_meta.json").read_text("utf-8"))
    out: dict[str, dict[str, Any]] = {}
    for model_id, entry in (raw.get("models") or {}).items():
        k = _key(model_id)
        cur = out.setdefault(k, {"backends": []})
        for f in _META_FIELDS:
            if cur.get(f) is None and entry.get(f) is not None:
                cur[f] = entry[f]
        for b in entry.get("backends") or []:
            if b not in cur["backends"]:
                cur["backends"].append(b)
    return out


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
    """Bundled metadata keyed by normalized id, with non-null AA cache values overriding."""
    meta = _load_bundled()
    for k, aa in _load_aa_cache().items():
        if not isinstance(aa, dict):
            continue
        entry = meta.setdefault(_key(k), {"backends": []})
        for f in ("aa_score", "price_in", "price_out"):
            if aa.get(f) is not None:
                entry[f] = aa[f]
    return meta


def _parse_released(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def merge_meta(models: list[ModelInfo]) -> list[ModelInfo]:
    """Fill only missing (``None``) fields from static/AA metadata. Mutates and returns ``models``."""
    meta = load_meta()
    for m in models:
        entry = meta.get(_key(m.id))
        if not entry:
            continue
        if entry.get("display_name") and (not m.display_name or m.display_name == m.id):
            m.display_name = entry["display_name"]
        if m.context_length is None and entry.get("context_length") is not None:
            m.context_length = int(entry["context_length"])
        if m.price_input_per_mtok is None and entry.get("price_in") is not None:
            m.price_input_per_mtok = float(entry["price_in"])
        if m.price_output_per_mtok is None and entry.get("price_out") is not None:
            m.price_output_per_mtok = float(entry["price_out"])
        if m.aa_score is None and entry.get("aa_score") is not None:
            m.aa_score = float(entry["aa_score"])
        if m.created is None:
            m.created = _parse_released(entry.get("released"))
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
