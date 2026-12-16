"""Shared HTTP helpers: pooled httpx.Client + transient retry with backoff."""

from __future__ import annotations

import random
import threading
import time
from typing import Any, Optional

import httpx

_REAL_HTTPX_CLIENT = httpx.Client
_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: Optional[httpx.Client] = None

_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


def get_shared_client(timeout: float = 30.0) -> httpx.Client:
    """Return a process-wide pooled httpx.Client for connection reuse."""
    global _SHARED_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
            _SHARED_CLIENT = _REAL_HTTPX_CLIENT(
                timeout=timeout,
                trust_env=False,
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
            )
        return _SHARED_CLIENT


def _retry_delay(attempt: int, resp: Optional[httpx.Response] = None) -> float:
    if resp is not None:
        ra = resp.headers.get("Retry-After")
        if ra:
            try:
                return min(max(float(ra), 0.1), 10.0)
            except ValueError:
                pass
    base = 0.4 * (2**attempt)
    return base + random.uniform(0.0, 0.25)


def get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    max_retries: int = 2,
    retry_statuses: frozenset[int] = _RETRY_STATUSES,
    timeout: Optional[httpx.Timeout | float] = None,
) -> httpx.Response:
    """GET with exponential backoff + jitter on 429/5xx and transport errors.

    Pass ``retry_statuses`` without 429 for providers whose limit is hourly or daily,
    where waiting a few seconds can't help.
    """
    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            if timeout is None:
                resp = client.get(url, params=params, headers=headers)
            else:
                resp = client.get(url, params=params, headers=headers, timeout=timeout)
            if resp.status_code not in retry_statuses or attempt == max_retries:
                return resp
            time.sleep(_retry_delay(attempt, resp))
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt == max_retries:
                raise
            time.sleep(_retry_delay(attempt))
    assert last_exc is not None
    raise last_exc
