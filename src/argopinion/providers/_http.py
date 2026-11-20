"""Tiny HTTP helpers shared by providers and probes (requests, short timeouts)."""

from __future__ import annotations

import time
from typing import Any, Literal

import requests

ErrorKind = Literal["unreachable", "auth", "http", "parse"]


class ProviderError(Exception):
    def __init__(self, kind: ErrorKind, message: str, status_code: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code


def _headers(token: str | None, headers: dict | None) -> dict:
    h = {"Accept": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    if headers:
        h.update(headers)
    return h


def _handle(resp: requests.Response) -> Any:
    if resp.status_code in (401, 403):
        raise ProviderError("auth", f"HTTP {resp.status_code} from {resp.url}", resp.status_code)
    if resp.status_code >= 400:
        body = resp.text[:200] if resp.text else ""
        raise ProviderError("http", f"HTTP {resp.status_code} from {resp.url}: {body}", resp.status_code)
    try:
        return resp.json()
    except ValueError as e:
        raise ProviderError("parse", f"Invalid JSON from {resp.url}: {e}", resp.status_code) from e


def get_json(url: str, *, token: str | None = None, headers: dict | None = None, timeout: float = 5) -> Any:
    try:
        resp = requests.get(url, headers=_headers(token, headers), timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError("unreachable", f"{url}: {e.__class__.__name__}: {e}") from e
    return _handle(resp)


def post_json(
    url: str,
    body: dict,
    *,
    token: str | None = None,
    headers: dict | None = None,
    timeout: float = 20,
) -> tuple[Any, float]:
    """POST JSON; returns (json, latency_ms)."""
    h = _headers(token, headers)
    h["Content-Type"] = "application/json"
    start = time.perf_counter()
    try:
        resp = requests.post(url, json=body, headers=h, timeout=timeout)
    except requests.RequestException as e:
        raise ProviderError("unreachable", f"{url}: {e.__class__.__name__}: {e}") from e
    latency = (time.perf_counter() - start) * 1000
    return _handle(resp), latency
