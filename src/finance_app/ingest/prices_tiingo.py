"""Tiingo EOD prices, ticker meta, and news ingest."""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

import httpx
import pandas as pd

from finance_app.config import get_settings
from finance_app.ingest.http import (
    _REAL_HTTPX_CLIENT,
    _RETRY_STATUSES,
    get_shared_client,
    get_with_retry,
)

TIINGO_DAILY = "https://api.tiingo.com/tiingo/daily"
TIINGO_NEWS = "https://api.tiingo.com/tiingo/news"

EMPTY_OHLCV = pd.DataFrame(
    columns=["date", "open", "high", "low", "close", "adj_close", "volume"]
)


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Token {api_key}",
    }


def _api_key() -> str:
    return (get_settings().tiingo_api_key or "").strip()


def tiingo_configured() -> bool:
    return bool(_api_key())


# Tiingo's limits are per hour and per day (the free plan allows 50 requests an hour),
# so once it says the allowance is used up, retrying soon only makes pages wait.
# Skip Tiingo for a while and let callers fall back to the next price source.
LIMIT_COOLDOWN_S = 15 * 60
_NO_429 = _RETRY_STATUSES - {429}
# A healthy Tiingo answer, even decades of daily bars, comes back in a few seconds.
# Over its limit it can stall instead of refusing, so don't wait long for it.
REQUEST_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_cooldown_lock = threading.Lock()
_cooldown_until = 0.0


def tiingo_limited() -> bool:
    """True while Tiingo is skipped after it reported its request limit."""
    return time.monotonic() < _cooldown_until


def tiingo_available() -> bool:
    return tiingo_configured() and not tiingo_limited()


def _start_cooldown() -> None:
    global _cooldown_until
    with _cooldown_lock:
        _cooldown_until = time.monotonic() + LIMIT_COOLDOWN_S


def reset_tiingo_cooldown() -> None:
    global _cooldown_until
    with _cooldown_lock:
        _cooldown_until = 0.0


def _over_limit(resp: httpx.Response) -> bool:
    if resp.status_code == 429:
        return True
    if resp.status_code != 200:
        return False
    text = resp.text if isinstance(resp.text, str) else ""
    head = text[:300].lower().lstrip()
    if "request allocation" in head:  # "You have run over your hourly request allocation"
        return True
    return not head.startswith(("[", "{")) and ("limit" in head or "allocation" in head)


def _get(
    url: str,
    key: str,
    *,
    params: Optional[dict[str, str]] = None,
    timeout: float = 30.0,
) -> Optional[httpx.Response]:
    """GET from Tiingo, or None while (or because) the request limit is reached.

    No retries: the caller falls back to another price source, which is quicker than
    waiting on Tiingo again.
    """
    if tiingo_limited():
        return None
    try:
        if httpx.Client is _REAL_HTTPX_CLIENT:
            resp = get_with_retry(
                get_shared_client(timeout), url, params=params, headers=_headers(key),
                retry_statuses=_NO_429, max_retries=0, timeout=REQUEST_TIMEOUT,
            )
        else:
            with httpx.Client(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
                resp = get_with_retry(
                    client, url, params=params, headers=_headers(key),
                    retry_statuses=_NO_429, max_retries=0,
                )
    except httpx.TimeoutException:
        _start_cooldown()
        return None
    if _over_limit(resp):
        _start_cooldown()
        return None
    return resp


# Tiingo returns only the latest bar when startDate is omitted.
_DEFAULT_OHLCV_START = "1970-01-01"


def fetch_tiingo_ohlcv(
    symbol: str,
    start: Optional[str] = None,
    end: Optional[str] = None,
    *,
    api_key: Optional[str] = None,
) -> pd.DataFrame:
    """
    Daily OHLCV from Tiingo EOD endpoint.
    Returns empty frame when key missing or request fails.
    """
    key = (api_key if api_key is not None else _api_key()).strip()
    if not key:
        return EMPTY_OHLCV.copy()

    symbol = symbol.upper()
    params: dict[str, str] = {
        "format": "json",
        # Required for history — no startDate ⇒ single latest bar only.
        "startDate": (start or _DEFAULT_OHLCV_START)[:10],
    }
    if end:
        params["endDate"] = end[:10]

    url = f"{TIINGO_DAILY}/{symbol}/prices"
    try:
        resp = _get(url, key, params=params, timeout=60.0)
        if resp is None or resp.status_code != 200:
            return EMPTY_OHLCV.copy()
        rows = resp.json()
    except (httpx.HTTPError, ValueError):
        return EMPTY_OHLCV.copy()

    if not isinstance(rows, list) or not rows:
        return EMPTY_OHLCV.copy()

    records = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        date_raw = r.get("date") or r.get("Date")
        if not date_raw:
            continue
        adj = r.get("adjClose", r.get("adj_close", r.get("close")))
        records.append(
            {
                "date": str(date_raw)[:10],
                "open": r.get("open"),
                "high": r.get("high"),
                "low": r.get("low"),
                "close": r.get("close"),
                "adj_close": adj if adj is not None else r.get("close"),
                "volume": r.get("volume"),
            }
        )
    if not records:
        return EMPTY_OHLCV.copy()

    df = pd.DataFrame(records)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
    for col in ("open", "high", "low", "close", "adj_close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df[["date", "open", "high", "low", "close", "adj_close", "volume"]]


def fetch_tiingo_meta(
    symbol: str,
    *,
    api_key: Optional[str] = None,
) -> dict[str, Any]:
    """Ticker metadata: name, exchange, description, start/end dates."""
    empty: dict[str, Any] = {
        "ticker": symbol.upper(),
        "name": None,
        "exchange": None,
        "description": None,
        "start_date": None,
        "end_date": None,
    }
    key = (api_key if api_key is not None else _api_key()).strip()
    if not key:
        return empty

    symbol = symbol.upper()
    try:
        resp = _get(f"{TIINGO_DAILY}/{symbol}", key)
        if resp is None or resp.status_code != 200:
            return empty
        data = resp.json()
    except (httpx.HTTPError, ValueError):
        return empty

    if not isinstance(data, dict):
        return empty

    start = data.get("startDate")
    end = data.get("endDate")
    return {
        "ticker": data.get("ticker") or symbol,
        "name": data.get("name"),
        "exchange": data.get("exchangeCode") or data.get("exchange"),
        "description": data.get("description"),
        "start_date": str(start)[:10] if start else None,
        "end_date": str(end)[:10] if end else None,
    }


def fetch_tiingo_news(
    symbol: str,
    *,
    limit: int = 8,
    api_key: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Recent news articles tagged with the ticker."""
    key = (api_key if api_key is not None else _api_key()).strip()
    if not key:
        return []

    symbol = symbol.upper()
    params = {
        "tickers": symbol,
        "limit": str(max(1, min(limit, 25))),
        "sortBy": "publishedDate",
    }
    try:
        resp = _get(TIINGO_NEWS, key, params=params)
        if resp is None or resp.status_code != 200:
            return []
        rows = resp.json()
    except (httpx.HTTPError, ValueError):
        return []

    if not isinstance(rows, list):
        return []

    out: list[dict[str, Any]] = []
    for r in rows[:limit]:
        if not isinstance(r, dict):
            continue
        published = r.get("publishedDate") or r.get("crawlDate")
        source = None
        src = r.get("source")
        if isinstance(src, str):
            source = src
        elif isinstance(r.get("tags"), list) and r["tags"]:
            source = str(r["tags"][0])
        out.append(
            {
                "title": r.get("title"),
                "url": r.get("url") or r.get("articleUrl"),
                "published": str(published)[:19] if published else None,
                "source": source,
                "description": r.get("description"),
            }
        )
    return out
