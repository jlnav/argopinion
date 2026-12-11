"""Small test calls used by harness `test_call()` ("Test After Sync").

Probes never raise for HTTP/auth problems and redact tokens before truncating details.
Probes can refuse redirects when credentials must stay at the configured endpoint.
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
    if not isinstance(data, dict):
        return ""
    for choice in data.get("choices") or []:
        msg = choice.get("message") if isinstance(choice, dict) else None
        if isinstance(msg, dict):
            content = msg.get("content")
            if isinstance(content, str) and content.strip():
                return content
            # OpenAI-compatible gateways sometimes return content as a list of parts.
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip():
                        return str(part["text"])
    return ""


def _responses_text(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        for block in item.get("content") or []:
            if isinstance(block, dict) and block.get("type") in ("output_text", "text"):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    return text
    return ""


def _responses_failure(data: Any, token: str | None) -> str | None:
    if not isinstance(data, dict):
        return "unexpected non-object response body"
    status = data.get("status")
    if status in ("failed", "incomplete", "cancelled"):
        details = data.get("incomplete_details") or data.get("error")
        reason = ""
        if isinstance(details, dict):
            reason = str(details.get("reason") or details.get("message") or details.get("code") or "")
        elif details:
            reason = str(details)
        reason = _redact(reason, token)
        return f"response status={status}" + (f" ({reason[:120]})" if reason else "")
    return None


def _ok_detail(text: str, token: str | None) -> str:
    return _redact(text or "ok", token).strip()[:_DETAIL_MAX] or "ok"


def probe_anthropic(
    base: str,
    token: str | None,
    model: str,
    *,
    auth_style: AuthStyle = "bearer",
    harness: str = "",
    backend: str | None = None,
    timeout: float = 20,
    allow_redirects: bool = True,
) -> TestResult:
    """POST {base}/v1/messages with a small output limit."""
    url = f"{base.rstrip('/')}/v1/messages"
    body = {"model": model, "max_tokens": 64, "messages": [{"role": "user", "content": "Reply with pong."}]}
    headers = {"anthropic-version": "2023-06-01"}
    if token and auth_style == "x-api-key":
        headers["x-api-key"] = token
    # bearer/username → Authorization: Bearer <token>; x-api-key also sends Bearer for gateways.
    try:
        data, latency = post_json(url, body, token=token, headers=headers, timeout=timeout, allow_redirects=allow_redirects)
    except ProviderError as e:
        return TestResult(harness, False, detail=_redact(str(e), token), backend=backend, model=model)
    text = _anthropic_text(data)
    if not text.strip():
        reason = data.get("stop_reason") if isinstance(data, dict) else None
        if reason == "max_tokens":
            return TestResult(harness, True, latency_ms=latency, detail="request accepted (no text before max_tokens)",
                              backend=backend, model=model)
        detail = f"empty response (stop_reason={reason})" if reason else "empty response"
        return TestResult(harness, False, detail=_redact(detail, token), backend=backend, model=model)
    return TestResult(harness, True, latency_ms=latency, detail=_ok_detail(text, token),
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
    allow_redirects: bool = True,
) -> TestResult:
    """POST {base}/chat/completions with a small output limit."""
    url = f"{base.rstrip('/')}/chat/completions"
    body = {"model": model, "max_tokens": 64, "messages": [{"role": "user", "content": "Reply with pong."}]}
    headers = {"x-api-key": token} if token and auth_style == "x-api-key" else None
    try:
        data, latency = post_json(url, body, token=token, headers=headers, timeout=timeout, allow_redirects=allow_redirects)
    except ProviderError as e:
        message = str(e).lower()
        if e.status_code != 400 or "max_tokens" not in message or "max_completion_tokens" not in message:
            return TestResult(harness, False, detail=_redact(str(e), token), backend=backend, model=model)
        body["max_completion_tokens"] = body.pop("max_tokens")
        try:
            data, latency = post_json(url, body, token=token, headers=headers, timeout=timeout, allow_redirects=allow_redirects)
        except ProviderError as retry_error:
            return TestResult(harness, False, detail=_redact(str(retry_error), token), backend=backend, model=model)
    text = _openai_text(data)
    if not text.strip():
        finish = None
        if isinstance(data, dict):
            for choice in data.get("choices") or []:
                if isinstance(choice, dict) and choice.get("finish_reason"):
                    finish = choice["finish_reason"]
                    break
        if finish == "length":
            return TestResult(harness, True, latency_ms=latency, detail="request accepted (no text before length limit)",
                              backend=backend, model=model)
        detail = f"empty completion (finish_reason={finish})" if finish else "empty completion"
        return TestResult(harness, False, detail=_redact(detail, token), backend=backend, model=model)
    return TestResult(harness, True, latency_ms=latency, detail=_ok_detail(text, token),
                      backend=backend, model=model)


def probe_responses(
    base: str,
    token: str | None,
    model: str,
    *,
    auth_style: AuthStyle = "bearer",
    harness: str = "",
    backend: str | None = None,
    timeout: float = 20,
    allow_redirects: bool = True,
) -> TestResult:
    """POST {base}/responses with a small output limit."""
    url = f"{base.rstrip('/')}/responses"
    body = {"model": model, "max_output_tokens": 64, "input": "Reply with pong."}
    headers = {"x-api-key": token} if token and auth_style == "x-api-key" else None
    try:
        data, latency = post_json(url, body, token=token, headers=headers, timeout=timeout, allow_redirects=allow_redirects)
    except ProviderError as e:
        return TestResult(harness, False, detail=_redact(str(e), token), backend=backend, model=model)
    text = _responses_text(data)
    if text.strip():
        # Truncation (status=incomplete with partial text) still proves the model is
        # reachable and the credential works — only report failure when there is nothing.
        return TestResult(harness, True, latency_ms=latency, detail=_ok_detail(text, token),
                          backend=backend, model=model)
    failure = _responses_failure(data, token) or "response contained no output text"
    return TestResult(harness, False, detail=_redact(failure, token), backend=backend, model=model)
