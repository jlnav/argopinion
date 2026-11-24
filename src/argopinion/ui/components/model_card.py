"""Pure helpers for the Models page — filtering, sorting, badges, formatting.

Everything in this module is free of NiceGUI imports so it can be unit-tested
without a UI runtime. The page (``argopinion.ui.pages.models``) wires these
helpers into ``ui.table`` / dialogs. Badge conventions:

- ★  recommended (``model.recommended``)
- 🛠 tools (``model.supports_tools``)
- 👁 vision (``model.supports_vision``)
- 💰 free tier (``model.is_free``)

Missing values are always rendered as ``—``; no data is ever invented.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from ...providers.base import ModelInfo
from ..format import (
    backend_color,
    backend_label,
    backend_of,
    catalog_model_label,
    human_context,
    money,
    provider_label,
    short_date,
)

MAX_COMPARE = 3
PAGE_SIZE = 25

SORT_OPTIONS: list[tuple[str, str]] = [
    ("strongest", "Strongest (AA score)"),
    ("newest", "Newest (release date)"),
    ("cheapest", "Cheapest (input $/1M)"),
    ("most-expensive", "Most expensive (input $/1M)"),
]

BACKEND_OPTIONS: list[tuple[str, str]] = [
    ("all", "All backends"),
    ("argo", "Argo"),
    ("asksage", "AskSage"),
    ("alcf", "ALCF"),
]


# ---------------------------------------------------------------- identity

def model_key(model: ModelInfo) -> str:
    """Stable, unique row key for a catalog entry (cluster/variant aware)."""
    return f"{model.provider or ''}|{model.cluster or ''}|{model.variant or ''}|{model.id}"


def backend_of_model(model: ModelInfo) -> str:
    return backend_of(model)


# ----------------------------------------------------------------- sorting

def input_price(model: ModelInfo) -> float | None:
    """Effective input price; free models with no listed price count as $0."""
    if model.price_input_per_mtok is not None:
        return model.price_input_per_mtok
    return 0.0 if model.is_free else None


def _timestamp(value: datetime | None) -> float | None:
    if value is None:
        return None
    if value.tzinfo is None:  # naive datetimes in cache are UTC
        value = value.replace(tzinfo=UTC)
    return value.timestamp()


def sort_models(models: list[ModelInfo], sort: str) -> list[ModelInfo]:
    """Sort models; missing keys always sort last, ties break by model id."""
    models = list(models)

    def key(m: ModelInfo) -> tuple:
        if sort == "newest":
            ts = _timestamp(m.created)
            return (ts is None, -(ts or 0.0), m.id)
        if sort == "cheapest":
            price = input_price(m)
            return (price is None, price if price is not None else 0.0, m.id)
        if sort == "most-expensive":
            price = input_price(m)
            return (price is None, -(price or 0.0), m.id)
        # "strongest" and unknown values fall back to AA score
        return (m.aa_score is None, -(m.aa_score or 0.0), m.id)

    return sorted(models, key=key)


# ----------------------------------------------------------------- filtering

def matches_query(model: ModelInfo, query: str) -> bool:
    """Case-insensitive substring match over id, display name, provider (and cluster)."""
    q = query.strip().lower()
    if not q:
        return True
    haystack = " ".join(
        part.lower()
        for part in (model.id, model.display_name or "", model.provider or "", model.cluster or "")
    )
    return q in haystack


def filter_models(
    models: list[ModelInfo],
    *,
    query: str = "",
    backend: str | None = None,
    show_all: bool = False,
    include_non_tools: bool = False,
    free_only: bool = False,
) -> list[ModelInfo]:
    """Apply the Models-page filters.

    Defaults mirror the CLI (``argopinion models list``): only recommended,
    tools-capable models are shown. ``show_all`` lifts the recommendation
    requirement, ``include_non_tools`` lifts the tool-capability requirement,
    ``free_only`` restricts to free-tier models.
    """
    items = list(models)
    if not show_all:
        items = [m for m in items if m.recommended]
    if not include_non_tools:
        items = [m for m in items if m.supports_tools]
    if free_only:
        items = [m for m in items if m.is_free]
    if backend and backend != "all":
        items = [m for m in items if backend_of(m) == backend]
    if query.strip():
        items = [m for m in items if matches_query(m, query)]
    return items


# ------------------------------------------------------------------- badges

def capability_badges(model: ModelInfo) -> list[tuple[str, str]]:
    """[(glyph, tooltip)] for the capabilities cell."""
    badges: list[tuple[str, str]] = []
    if model.supports_tools:
        badges.append(("🛠", "Tools: supports tool/function calling"))
    if model.supports_vision:
        badges.append(("👁", "Vision: supports image input"))
    if model.is_free:
        badges.append(("💰", "Free tier"))
    return badges


def capability_text(model: ModelInfo) -> str:
    badges = capability_badges(model)
    return " ".join(glyph for glyph, _ in badges) if badges else "—"


def capability_tooltip(model: ModelInfo) -> str:
    badges = capability_badges(model)
    if not badges:
        return "No tools, vision, or free tier"
    return " · ".join(f"{glyph} {tip.split(':', 1)[0]}" for glyph, tip in badges)


def aa_text(model: ModelInfo) -> str:
    return "—" if model.aa_score is None else f"{model.aa_score:g}"


def price_text(value: float | None, *, is_free: bool = False) -> str:
    if value is None:
        return "free" if is_free else "—"
    return money(value)


def yes_no(value: bool | None) -> str:
    if value is None:
        return "—"
    return "yes" if value else "no"


# -------------------------------------------------------------------- rows

def table_row(model: ModelInfo) -> dict[str, str]:
    """Flat, string-only row dict for ui.table (no nested values)."""
    backend = backend_of(model)
    return {
        "key": model_key(model),
        "model": catalog_model_label(model),
        "backend": backend_label(backend),
        "backend_color": backend_color(backend),
        "context": human_context(model.context_length),
        "caps": capability_text(model),
        "caps_title": capability_tooltip(model),
        "price_in": price_text(model.price_input_per_mtok, is_free=model.is_free),
        "price_out": price_text(model.price_output_per_mtok, is_free=model.is_free),
        "aa": aa_text(model),
        "released": short_date(model.created),
        "rec": "★" if model.recommended else "",
        "rec_title": "Recommended pick" if model.recommended else "Not recommended",
    }


def compare_rows(models: list[ModelInfo]) -> list[tuple[str, list[str]]]:
    """(label, [value per model]) pairs for the side-by-side compare dialog."""

    def col(fn: Any) -> list[str]:
        return [fn(m) for m in models]

    return [
        ("Model", col(lambda m: m.id)),
        ("Display name", col(lambda m: m.display_name or "—")),
        ("Backend", col(lambda m: backend_label(backend_of(m)))),
        ("Provider", col(lambda m: m.provider or "—")),
        ("Cluster", col(lambda m: m.cluster or "—")),
        ("Variant", col(lambda m: m.variant or "—")),
        ("Context", col(lambda m: human_context(m.context_length))),
        ("Price in / 1M tok", col(lambda m: price_text(m.price_input_per_mtok, is_free=m.is_free))),
        ("Price out / 1M tok", col(lambda m: price_text(m.price_output_per_mtok, is_free=m.is_free))),
        ("Free tier", col(lambda m: yes_no(m.is_free))),
        ("AA score", col(aa_text)),
        ("Tools", col(lambda m: yes_no(m.supports_tools))),
        ("Vision", col(lambda m: yes_no(m.supports_vision))),
        ("Recommended", col(lambda m: "★ yes" if m.recommended else "no")),
        ("Released", col(lambda m: short_date(m.created))),
    ]


def detail_fields(model: ModelInfo) -> list[tuple[str, str]]:
    """(label, value) pairs for the detail dialog's field grid."""
    context = (
        f"{human_context(model.context_length)} ({model.context_length:,} tokens)"
        if model.context_length
        else "—"
    )
    provider = provider_label(model.provider)
    raw = model.provider or "unknown"
    if provider != raw:
        provider = f"{provider} ({raw})"
    return [
        ("Provider", provider),
        ("Backend", backend_label(backend_of(model))),
        ("Cluster", model.cluster or "—"),
        ("Variant", model.variant or "—"),
        ("Owned by", model.owned_by or "—"),
        ("Context", context),
        ("Tools", yes_no(model.supports_tools)),
        ("Vision", yes_no(model.supports_vision)),
        ("Streaming", yes_no(model.supports_streaming)),
        ("Price in / 1M tok", price_text(model.price_input_per_mtok, is_free=model.is_free)),
        ("Price out / 1M tok", price_text(model.price_output_per_mtok, is_free=model.is_free)),
        ("Free tier", yes_no(model.is_free)),
        ("AA score", aa_text(model)),
        ("Recommended", "★ yes" if model.recommended else "no"),
        ("Released", short_date(model.created)),
    ]


def format_metadata_value(value: Any) -> str:
    """Render one metadata value readably; dicts/lists become pretty JSON."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, indent=2, sort_keys=True, default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def curl_example(model: ModelInfo) -> str:
    """Copy-pasteable curl call for the model.

    The Authorization header is intentionally a placeholder/env var — never a
    real credential.
    """
    backend = backend_of(model)
    env_var = "YOUR_API_KEY"
    base: str | None = None
    try:
        from ...providers.endpoints import endpoint_for

        endpoint = endpoint_for(backend, model.cluster) if backend == "alcf" else endpoint_for(backend)
        base = endpoint.openai_base
        env_var = endpoint.env_var or ("ARGO_USERNAME" if backend == "argo" else "YOUR_API_KEY")
    except Exception:  # noqa: BLE001 - fall back to a generic placeholder, never fail the dialog
        base = None
    url = f"{base.rstrip('/')}/chat/completions" if base else "<backend-base-url>/chat/completions"
    safe_id = model.id.replace('"', '\\"')
    payload = json.dumps({"model": safe_id, "messages": [{"role": "user", "content": "Hello!"}]})
    return (
        f'curl -sS "{url}" \\\n'
        f'  -H "Authorization: Bearer ${env_var}" \\\n'
        f'  -H "Content-Type: application/json" \\\n'
        f"  -d '{payload}'"
    )
