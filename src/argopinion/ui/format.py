"""NiceGUI-free formatting helpers for ALCF on-prem and BenchLM reference prices."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

PRICE_CAVEAT = (
    "ALCF on-prem models are free. Prices are in USD per 1M tokens and may differ from provider charges; "
)

BACKEND_LABELS = {
    "argo": "Argo",
    "asksage": "AskSage",
    "alcf": "ALCF",
}

BACKEND_COLORS = {
    "argo": "blue",
    "asksage": "red",
    "alcf": "green",
}


def is_alcf(model: Any) -> bool:
    """Recognize ALCF backend and provider identifiers, including cluster forms."""
    return any(
        str(getattr(model, field, "") or "").lower().split("-", 1)[0] == "alcf"
        for field in ("backend", "provider")
    )


def backend_of(model: Any) -> str:
    if is_alcf(model):
        return "alcf"
    provider = str(getattr(model, "provider", "") or "")
    return provider.split("-", 1)[0] if provider else "unknown"


def model_is_free(model: Any) -> bool:
    return is_alcf(model) or bool(getattr(model, "is_free", False))


def model_input_price(model: Any) -> float | None:
    return 0.0 if is_alcf(model) else model.benchlm_input_price


def model_output_price(model: Any) -> float | None:
    return 0.0 if is_alcf(model) else model.benchlm_output_price


def backend_label(backend: str | None) -> str:
    return BACKEND_LABELS.get((backend or "").lower(), backend or "Unknown")


def backend_color(backend: str | None) -> str:
    return BACKEND_COLORS.get((backend or "").lower(), "grey")


def provider_label(value: str | None) -> str:
    value = value or ""
    base = value.split("-", 1)[0]
    if value.startswith("alcf-"):
        return f"ALCF {value.split('-', 1)[1].capitalize()}"
    if value == "asksage-openai":
        return "AskSage (OpenAI)"
    if value == "asksage-anthropic":
        return "AskSage (Anthropic)"
    return BACKEND_LABELS.get(base.lower(), value or "Unknown")


def human_context(n: int | None) -> str:
    if not n:
        return "—"
    if n >= 1_000_000:
        return f"{round(n / 1_000_000, 1):g}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def shorten(text: str | None, n: int = 160) -> str:
    """Collapse whitespace and truncate long error text for cards."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def money(value: float | None) -> str:
    if value is None:
        return "—"
    whole, _, fraction = format(Decimal(str(value)), "f").partition(".")
    return f"${whole}.{fraction.rstrip('0').ljust(2, '0')}"


def short_date(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d")


def status_label(status: Any) -> str:
    if getattr(status, "reachable", False) and getattr(status, "authenticated", False):
        return "connected"
    if getattr(status, "reachable", False):
        return "auth needed"
    return "unreachable"


def status_color(status: Any) -> str:
    if getattr(status, "reachable", False) and getattr(status, "authenticated", False):
        return "positive"
    if getattr(status, "reachable", False):
        return "warning"
    return "negative"


def catalog_model_label(model: Any) -> str:
    cluster = getattr(model, "cluster", None)
    prefix = f"{cluster}/" if cluster else ""
    return f"{prefix}{getattr(model, 'id', '')}"


def capabilities(model: Any) -> str:
    parts = []
    if getattr(model, "supports_tools", False):
        parts.append("tools")
    if getattr(model, "supports_vision", False):
        parts.append("vision")
    return " · ".join(parts) or "—"
