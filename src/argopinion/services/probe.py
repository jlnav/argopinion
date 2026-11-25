"""One-token test calls used by harness `test_call()` ("Test After Sync").

Both probes never raise for HTTP/auth problems and never echo the token.
"""

from __future__ import annotations

from typing import Any, Literal

from ..harnesses.base import TestResult
from ..providers._http import ProviderError, post_json

AuthStyle = Literal["bearer", "x-api-key", "username"]
_DETAIL_MAX = 200


def _redact(text: str, token: str | None) -> str:
    return text.replace(token, "***") if token else text


def _anthropic_text(data: Any) -> str:
    if isinstance(data, dict):
        for block in data.get("content") or []:
            if isinstance(block, dict) and block.get("type", "text") == "text" and block.get("text"):
                return str(block["text"])
    return ""


def _openai_text(data: Any) -> str:
    if isinstance(data, dict):
        for choice in data.get("choices") or []:
            msg = choice.get("message") if isinstance(choice, dict) else None
            if isinstance(msg, dict) and msg.get("content"):
                return str(msg["content"])
    return ""


def _ok_detail(text: str) -> str:
    return (text or "ok").strip()[:_DETAIL_MAX] or "ok"


def probe_anthropic(
    base: str,
    token: str | None,
    model: str,
    *,
    auth_style: AuthStyle = "bearer",
    harness: str = "",
    backend: str | None = None,
    timeout: float = 20,
) -> TestResult:
    """POST {base}/v1/messages with max_tokens=1."""
    url = f"{base.rstrip('/')}/v1/messages"
    body = {"model": model, "max_tokens": 16, "messages": [{"role": "user", "content": "Reply with pong."}]}
    headers = {"anthropic-version": "2023-06-01"}
    if token and auth_style == "x-api-key":
        headers["x-api-key"] = token
    # bearer/username → Authorization: Bearer <token>; x-api-key also sends Bearer for gateways.
    try:
        data, latency = post_json(url, body, token=token, headers=headers, timeout=timeout)
    except ProviderError as e:
        return TestResult(harness, False, detail=_redact(str(e), token), backend=backend, model=model)
    return TestResult(harness, True, latency_ms=latency, detail=_redact(_ok_detail(_anthropic_text(data)), token),
                      backend=backend, model=model)


def probe_openai(
    base: str,
    token: str | None,
    model: str,
    *,
    auth_style: AuthStyle = "bearer",
    harness: str = "",
    backend: str | None = None,
    timeout: float = 20,
) -> TestResult:
    """POST {base}/chat/completions with max_tokens=1."""
    url = f"{base.rstrip('/')}/chat/completions"
    body = {"model": model, "max_tokens": 16, "messages": [{"role": "user", "content": "Reply with pong."}]}
    headers = {"x-api-key": token} if token and auth_style == "x-api-key" else None
    try:
        data, latency = post_json(url, body, token=token, headers=headers, timeout=timeout)
    except ProviderError as e:
        return TestResult(harness, False, detail=_redact(str(e), token), backend=backend, model=model)
    return TestResult(harness, True, latency_ms=latency, detail=_redact(_ok_detail(_openai_text(data)), token),
                      backend=backend, model=model)
