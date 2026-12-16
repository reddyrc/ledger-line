from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

import httpx
import websockets

from finance_app.config import get_settings

logger = logging.getLogger(__name__)

ALPACA_DATA_BASE = "https://data.alpaca.markets"
ALPACA_STREAM_BASE = "wss://stream.data.alpaca.markets/v2"
ALPACA_OPTIONS_STREAM_BASE = "wss://stream.data.alpaca.markets/v1beta1"
ALPACA_PAPER_BASE = "https://paper-api.alpaca.markets"

_OCC_RE = re.compile(r"^([A-Z]{1,6})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")


@dataclass(frozen=True)
class OccContract:
    """Parsed OCC option contract identifier."""

    symbol: str
    underlying: str
    expiration: str
    option_type: str  # "call" | "put"
    strike: float


def parse_occ_symbol(occ: str) -> Optional[OccContract]:
    """Parse an OCC option symbol like SPY261218C00720000 into fields."""
    m = _OCC_RE.match((occ or "").strip().upper())
    if not m:
        return None
    underlying, yy, mm, dd, cp, strike_raw = m.groups()
    return OccContract(
        symbol=occ.strip().upper(),
        underlying=underlying,
        expiration=f"20{yy}-{mm}-{dd}",
        option_type="call" if cp == "C" else "put",
        strike=int(strike_raw) / 1000.0,
    )


def _auth_headers() -> dict[str, str]:
    settings = get_settings()
    return {
        "APCA-API-KEY-ID": settings.alpaca_api_key.strip(),
        "APCA-API-SECRET-KEY": settings.alpaca_api_secret.strip(),
    }


async def fetch_stock_snapshots(
    symbols: list[str],
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, dict[str, Any]]:
    """Fetch latest stock snapshots (quote, trade, dailyBar) from Alpaca."""
    settings = get_settings()
    if not settings.alpaca_configured or not symbols:
        return {}
    clean = [s.strip().upper() for s in symbols if s.strip()]
    if not clean:
        return {}

    params = {"symbols": ",".join(clean[:30]), "feed": settings.alpaca_feed}
    url = f"{ALPACA_DATA_BASE}/v2/stocks/snapshots"
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=10.0)
    try:
        resp = await http.get(url, params=params, headers=_auth_headers())
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}
    finally:
        if own_client:
            await http.aclose()


async def fetch_option_snapshots(
    underlying: str,
    *,
    spot: Optional[float] = None,
    limit: int = 100,
    max_pages: int = 2,
    client: Optional[httpx.AsyncClient] = None,
) -> dict[str, dict[str, Any]]:
    """Fetch option chain snapshots for an underlying symbol from Alpaca."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return {}

    sym = underlying.strip().upper()
    params: dict[str, Any] = {
        "limit": min(max(limit, 1), 1000),
        "feed": settings.alpaca_options_feed,
    }
    if spot and spot > 0:
        params["strike_price_gte"] = round(spot * 0.85, 2)
        params["strike_price_lte"] = round(spot * 1.15, 2)

    url = f"{ALPACA_DATA_BASE}/v1beta1/options/snapshots/{sym}"
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=12.0)
    snapshots: dict[str, dict[str, Any]] = {}
    try:
        page_token: Optional[str] = None
        for _ in range(max_pages):
            req_params = dict(params)
            if page_token:
                req_params["page_token"] = page_token
            resp = await http.get(url, params=req_params, headers=_auth_headers())
            resp.raise_for_status()
            payload = resp.json()
            batch = payload.get("snapshots") or {}
            if isinstance(batch, dict):
                snapshots.update(batch)
            page_token = payload.get("next_page_token")
            if not page_token:
                break
        return snapshots
    finally:
        if own_client:
            await http.aclose()


async def run_equity_stream(
    get_symbols: Callable[[], list[str]],
    on_messages: Callable[[list[dict[str, Any]]], Awaitable[None]],
    stop_event: asyncio.Event,
    *,
    on_status: Optional[Callable[[str, Optional[str]], Awaitable[None]]] = None,
) -> None:
    """
    Maintain a resilient upstream Alpaca equity WebSocket connection.
    Reconnects with backoff until stop_event is set.
    """
    settings = get_settings()
    if not settings.alpaca_configured:
        if on_status:
            await on_status("unconfigured", "ALPACA_API_KEY / ALPACA_API_SECRET not set")
        return

    url = f"{ALPACA_STREAM_BASE}/{settings.alpaca_feed}"
    backoff = 1.0

    while not stop_event.is_set():
        subscribed: set[str] = set()
        try:
            if on_status:
                await on_status("connecting", None)
            async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                await asyncio.wait_for(ws.recv(), timeout=10.0)
                await ws.send(
                    json.dumps(
                        {
                            "action": "auth",
                            "key": settings.alpaca_api_key.strip(),
                            "secret": settings.alpaca_api_secret.strip(),
                        }
                    )
                )
                auth_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                auth_msgs = json.loads(auth_raw)
                if not any(
                    m.get("T") == "success" and m.get("msg") == "authenticated"
                    for m in (auth_msgs if isinstance(auth_msgs, list) else [])
                ):
                    msg = f"Alpaca auth failed: {auth_raw}"
                    logger.warning(msg)
                    if on_status:
                        await on_status("error", msg)
                    await asyncio.sleep(min(backoff, 30.0))
                    backoff = min(backoff * 2, 30.0)
                    continue

                backoff = 1.0
                if on_status:
                    await on_status("connected", None)

                target = set(s.upper() for s in get_symbols()[:30])
                if target:
                    await ws.send(
                        json.dumps(
                            {
                                "action": "subscribe",
                                "trades": sorted(target),
                                "quotes": sorted(target),
                            }
                        )
                    )
                    subscribed = target

                while not stop_event.is_set():
                    desired = set(s.upper() for s in get_symbols()[:30])
                    if desired != subscribed:
                        to_add = sorted(desired - subscribed)
                        to_rem = sorted(subscribed - desired)
                        if to_rem:
                            await ws.send(
                                json.dumps(
                                    {
                                        "action": "unsubscribe",
                                        "trades": to_rem,
                                        "quotes": to_rem,
                                    }
                                )
                            )
                        if to_add:
                            await ws.send(
                                json.dumps(
                                    {
                                        "action": "subscribe",
                                        "trades": to_add,
                                        "quotes": to_add,
                                    }
                                )
                            )
                        subscribed = desired

                    try:
                        msg_raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue

                    parsed = json.loads(msg_raw)
                    if isinstance(parsed, list) and parsed:
                        await on_messages(parsed)

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Alpaca stream error: %s", exc)
            if on_status:
                await on_status("reconnecting", str(exc))
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, 30.0)


async def run_options_stream(
    get_contracts: Callable[[], list[str]],
    on_messages: Callable[[list[dict[str, Any]]], Awaitable[None]],
    stop_event: asyncio.Event,
    *,
    on_status: Optional[Callable[[str, Optional[str]], Awaitable[None]]] = None,
) -> None:
    """
    Maintain an upstream Alpaca OPRA options WebSocket connection.
    Only active when ALPACA_OPTIONS_FEED=opra (Algo Trader Plus).
    """
    settings = get_settings()
    if not settings.alpaca_configured or settings.alpaca_options_feed != "opra":
        return

    url = f"{ALPACA_OPTIONS_STREAM_BASE}/opra"
    backoff = 1.0

    while not stop_event.is_set():
        subscribed: set[str] = set()
        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                await asyncio.wait_for(ws.recv(), timeout=10.0)
                await ws.send(
                    json.dumps(
                        {
                            "action": "auth",
                            "key": settings.alpaca_api_key.strip(),
                            "secret": settings.alpaca_api_secret.strip(),
                        }
                    )
                )
                auth_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                auth_msgs = json.loads(auth_raw)
                if not any(
                    m.get("T") == "success" and m.get("msg") == "authenticated"
                    for m in (auth_msgs if isinstance(auth_msgs, list) else [])
                ):
                    if on_status:
                        await on_status("opra_auth_error", auth_raw)
                    await asyncio.sleep(min(backoff, 30.0))
                    backoff = min(backoff * 2, 30.0)
                    continue

                backoff = 1.0
                if on_status:
                    await on_status("opra_connected", None)

                while not stop_event.is_set():
                    desired = set(c.upper() for c in get_contracts()[:200])
                    if desired != subscribed:
                        to_rem = sorted(subscribed - desired)
                        to_add = sorted(desired - subscribed)
                        if to_rem:
                            await ws.send(
                                json.dumps(
                                    {"action": "unsubscribe", "trades": to_rem, "quotes": to_rem}
                                )
                            )
                        if to_add:
                            await ws.send(
                                json.dumps(
                                    {"action": "subscribe", "trades": to_add, "quotes": to_add}
                                )
                            )
                        subscribed = desired

                    try:
                        msg_raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    parsed = json.loads(msg_raw)
                    if isinstance(parsed, list) and parsed:
                        await on_messages(parsed)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Alpaca OPRA stream error: %s", exc)
            if on_status:
                await on_status("opra_reconnecting", str(exc))
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, 30.0)


async def get_paper_account() -> dict[str, Any]:
    """Fetch Alpaca Paper Trading account summary."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(f"{ALPACA_PAPER_BASE}/v2/account", headers=_auth_headers())
        resp.raise_for_status()
        return resp.json()


async def get_paper_positions() -> list[dict[str, Any]]:
    """Fetch open Alpaca Paper Trading positions."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(f"{ALPACA_PAPER_BASE}/v2/positions", headers=_auth_headers())
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []


async def get_paper_orders(limit: int = 20) -> list[dict[str, Any]]:
    """Fetch recent Alpaca Paper Trading orders."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{ALPACA_PAPER_BASE}/v2/orders",
            params={"status": "all", "limit": limit},
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []


async def submit_paper_order(
    *,
    symbol: str,
    qty: int,
    side: str,
    order_type: str = "market",
    time_in_force: str = "day",
    limit_price: Optional[float] = None,
) -> dict[str, Any]:
    """Submit a paper order (equity or OCC option contract) to Alpaca Paper Trading."""
    payload: dict[str, Any] = {
        "symbol": symbol.strip().upper(),
        "qty": str(qty),
        "side": side.strip().lower(),
        "type": order_type.strip().lower(),
        "time_in_force": time_in_force.strip().lower(),
    }
    if payload["type"] == "limit" and limit_price is not None:
        payload["limit_price"] = str(round(limit_price, 2))
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.post(
            f"{ALPACA_PAPER_BASE}/v2/orders",
            json=payload,
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        return resp.json()


async def fetch_market_movers(top: int = 10) -> dict[str, list[dict[str, Any]]]:
    """Fetch top gainers, losers, and most active stocks from Alpaca Screener."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return {"gainers": [], "losers": [], "most_actives": []}

    n = min(max(top, 1), 25)
    async with httpx.AsyncClient(timeout=10.0) as client:
        movers_req = client.get(
            f"{ALPACA_DATA_BASE}/v1beta1/screener/stocks/movers",
            params={"top": n},
            headers=_auth_headers(),
        )
        actives_req = client.get(
            f"{ALPACA_DATA_BASE}/v1beta1/screener/stocks/most-actives",
            params={"by": "volume", "top": n},
            headers=_auth_headers(),
        )
        movers_res, actives_res = await asyncio.gather(
            movers_req, actives_req, return_exceptions=True
        )

    gainers: list[dict[str, Any]] = []
    losers: list[dict[str, Any]] = []
    most_actives: list[dict[str, Any]] = []

    if isinstance(movers_res, httpx.Response) and movers_res.is_success:
        m_data = movers_res.json()
        gainers = list(m_data.get("gainers") or [])
        losers = list(m_data.get("losers") or [])
    if isinstance(actives_res, httpx.Response) and actives_res.is_success:
        a_data = actives_res.json()
        most_actives = list(a_data.get("most_actives") or [])

    return {"gainers": gainers, "losers": losers, "most_actives": most_actives}


async def fetch_alpaca_news(
    symbols: list[str],
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Fetch recent news articles for the given symbols from Alpaca News API."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return []
    clean = [s.strip().upper() for s in symbols if s.strip()]
    params: dict[str, Any] = {"limit": min(max(limit, 1), 50), "sort": "desc"}
    if clean:
        params["symbols"] = ",".join(clean[:15])
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{ALPACA_DATA_BASE}/v1beta1/news",
            params=params,
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        raw = data.get("news") or []
        return [
            {
                "id": item.get("id"),
                "headline": item.get("headline"),
                "summary": item.get("summary"),
                "author": item.get("author"),
                "source": item.get("source"),
                "url": item.get("url"),
                "symbols": item.get("symbols") or [],
                "created_at": item.get("created_at"),
            }
            for item in raw
            if isinstance(item, dict)
        ]


async def fetch_stock_intraday_bars(
    symbol: str,
    *,
    timeframe: str = "5Min",
    limit: int = 78,
    days: int = 5,
) -> list[dict[str, Any]]:
    """Fetch recent intraday OHLCV + VWAP bars for a stock from Alpaca."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return []
    sym = symbol.strip().upper()
    start = (datetime.now(timezone.utc) - timedelta(days=max(1, days))).isoformat()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{ALPACA_DATA_BASE}/v2/stocks/{sym}/bars",
            params={
                "timeframe": timeframe,
                "start": start,
                "limit": min(max(limit, 1), 1000),
                "feed": settings.alpaca_feed,
                "sort": "desc",
            },
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        bars = list((resp.json() or {}).get("bars") or [])
        bars.reverse()
        return bars


async def fetch_stock_daily_bars(
    symbol: str,
    *,
    years: int = 9,
    start: Optional[str] = None,
    end: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Fetch up to 9+ years of split-adjusted daily bars for a stock from Alpaca."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return []
    sym = symbol.strip().upper()
    start_str = (
        start.strip()
        if start and start.strip()
        else (datetime.now(timezone.utc) - timedelta(days=365 * max(1, min(years, 12)))).date().isoformat()
    )
    params: dict[str, Any] = {
        "timeframe": "1Day",
        "start": start_str,
        "limit": 10000,
        "adjustment": "split",
        "feed": settings.alpaca_feed,
        "sort": "asc",
    }
    if end and end.strip():
        params["end"] = end.strip()
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"{ALPACA_DATA_BASE}/v2/stocks/{sym}/bars",
            params=params,
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        return list((resp.json() or {}).get("bars") or [])


async def fetch_stock_ticks(
    symbol: str,
    *,
    limit: int = 300,
    date_str: Optional[str] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch historical tick-by-tick trades and NBBO quotes for a stock."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return {"trades": [], "quotes": []}
    sym = symbol.strip().upper()
    n = min(max(limit, 10), 1000)

    if date_str and date_str.strip():
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        st_hhmm = (start_time or "09:30").strip()
        en_hhmm = (end_time or "16:00").strip()
        try:
            d_clean = date_str.strip()[:10]
            dt_s = datetime.fromisoformat(f"{d_clean}T{st_hhmm}:00").replace(tzinfo=et)
            dt_e = datetime.fromisoformat(f"{d_clean}T{en_hhmm}:00").replace(tzinfo=et)
            start_iso = dt_s.astimezone(timezone.utc).isoformat()
            end_iso: Optional[str] = dt_e.astimezone(timezone.utc).isoformat()
        except ValueError:
            start_iso = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
            end_iso = None
    else:
        start_iso = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        end_iso = None

    has_date = bool(date_str and date_str.strip())
    params: dict[str, Any] = {
        "start": start_iso,
        "limit": n,
        "feed": settings.alpaca_feed,
        "sort": "asc" if has_date else "desc",
    }
    if end_iso:
        params["end"] = end_iso
    async with httpx.AsyncClient(timeout=12.0) as client:
        t_req = client.get(
            f"{ALPACA_DATA_BASE}/v2/stocks/{sym}/trades",
            params=params,
            headers=_auth_headers(),
        )
        q_req = client.get(
            f"{ALPACA_DATA_BASE}/v2/stocks/{sym}/quotes",
            params=params,
            headers=_auth_headers(),
        )
        t_res, q_res = await asyncio.gather(t_req, q_req, return_exceptions=True)

    trades: list[dict[str, Any]] = []
    quotes: list[dict[str, Any]] = []
    if isinstance(t_res, httpx.Response) and t_res.is_success:
        trades = list((t_res.json() or {}).get("trades") or [])
    if isinstance(q_res, httpx.Response) and q_res.is_success:
        quotes = list((q_res.json() or {}).get("quotes") or [])

    return {"trades": trades, "quotes": quotes}


async def fetch_option_intraday_bars(
    contract: str,
    *,
    timeframe: str = "5Min",
    limit: int = 78,
) -> list[dict[str, Any]]:
    """Fetch recent intraday OHLCV + VWAP bars for an OCC option contract."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return []
    occ = contract.strip().upper()
    start = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{ALPACA_DATA_BASE}/v1beta1/options/bars",
            params={
                "symbols": occ,
                "timeframe": timeframe,
                "start": start,
                "limit": min(max(limit, 1), 1000),
                "sort": "desc",
            },
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        bars_map = (resp.json() or {}).get("bars") or {}
        bars = list(bars_map.get(occ) or [])
        bars.reverse()
        return bars


def normalize_corporate_actions(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten Alpaca v1/corporate-actions grouped response into a sorted list."""
    ca_root = payload.get("corporate_actions") or payload or {}
    if not isinstance(ca_root, dict):
        return []

    rows: list[dict[str, Any]] = []
    for kind, items in ca_root.items():
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            sym = item.get("symbol") or item.get("initiating_symbol") or item.get("acquiring_symbol")
            ex_date = item.get("ex_date") or item.get("process_date") or item.get("payable_date")
            rate = item.get("rate")
            new_rate = item.get("new_rate")
            old_rate = item.get("old_rate")
            detail = ""
            if rate is not None:
                detail = f"${rate}" if "dividend" in kind else str(rate)
            elif new_rate is not None and old_rate is not None:
                detail = f"{new_rate}:{old_rate}"
            rows.append(
                {
                    "kind": kind.replace("_", " "),
                    "symbol": sym,
                    "ex_date": ex_date,
                    "payable_date": item.get("payable_date"),
                    "record_date": item.get("record_date"),
                    "detail": detail,
                }
            )
    rows.sort(key=lambda r: str(r.get("ex_date") or ""), reverse=True)
    return rows


async def fetch_corporate_actions(
    symbols: list[str],
    *,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Fetch upcoming & recent corporate actions (dividends, splits, mergers) from Alpaca."""
    settings = get_settings()
    if not settings.alpaca_configured or not symbols:
        return []
    clean = [s.strip().upper() for s in symbols if s.strip()]
    if not clean:
        return []
    start = (datetime.now(timezone.utc) - timedelta(days=30)).date().isoformat()
    end = (datetime.now(timezone.utc) + timedelta(days=60)).date().isoformat()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{ALPACA_DATA_BASE}/v1/corporate-actions",
            params={
                "symbols": ",".join(clean[:15]),
                "start": start,
                "end": end,
                "limit": min(max(limit, 1), 100),
            },
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        return normalize_corporate_actions(resp.json())


def summarize_option_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize whether option volume came from large blocks or small retail lots."""
    if not trades:
        return {
            "total_prints": 0,
            "total_contracts": 0,
            "max_single_print": 0,
            "block_prints_25plus": 0,
            "block_share_pct": 0.0,
        }
    sizes = [int(t.get("s") or 0) for t in trades]
    total_contracts = sum(sizes)
    block_contracts = sum(s for s in sizes if s >= 25)
    return {
        "total_prints": len(trades),
        "total_contracts": total_contracts,
        "max_single_print": max(sizes) if sizes else 0,
        "block_prints_25plus": sum(1 for s in sizes if s >= 25),
        "block_share_pct": (
            round((block_contracts / total_contracts) * 100.0, 1)
            if total_contracts > 0
            else 0.0
        ),
    }


async def fetch_option_trades(
    contract: str,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Fetch recent trade-by-trade prints for an OCC option contract."""
    settings = get_settings()
    occ = contract.strip().upper()
    if not settings.alpaca_configured or not occ:
        return {"contract": occ, "trades": [], "summary": summarize_option_trades([])}

    start = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{ALPACA_DATA_BASE}/v1beta1/options/trades",
            params={
                "symbols": occ,
                "start": start,
                "limit": min(max(limit, 1), 200),
                "sort": "desc",
            },
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        trades_map = (resp.json() or {}).get("trades") or {}
        trades = list(trades_map.get(occ) or [])
        return {
            "contract": occ,
            "trades": trades,
            "summary": summarize_option_trades(trades),
        }


async def run_news_stream(
    on_articles: Callable[[list[dict[str, Any]]], Awaitable[None]],
    stop_event: asyncio.Event,
) -> None:
    """Maintain a resilient upstream Alpaca News WebSocket stream."""
    settings = get_settings()
    if not settings.alpaca_configured:
        return

    url = f"{ALPACA_OPTIONS_STREAM_BASE}/news"
    backoff = 1.0

    while not stop_event.is_set():
        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                await asyncio.wait_for(ws.recv(), timeout=10.0)
                await ws.send(
                    json.dumps(
                        {
                            "action": "auth",
                            "key": settings.alpaca_api_key.strip(),
                            "secret": settings.alpaca_api_secret.strip(),
                        }
                    )
                )
                auth_raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                auth_msgs = json.loads(auth_raw)
                if not any(
                    m.get("T") == "success" and m.get("msg") == "authenticated"
                    for m in (auth_msgs if isinstance(auth_msgs, list) else [])
                ):
                    await asyncio.sleep(min(backoff, 30.0))
                    backoff = min(backoff * 2, 30.0)
                    continue

                backoff = 1.0
                await ws.send(json.dumps({"action": "subscribe", "news": ["*"]}))

                while not stop_event.is_set():
                    try:
                        msg_raw = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    except asyncio.TimeoutError:
                        continue
                    parsed = json.loads(msg_raw)
                    if isinstance(parsed, list):
                        articles = [
                            {
                                "id": m.get("id"),
                                "headline": m.get("headline"),
                                "summary": m.get("summary"),
                                "author": m.get("author"),
                                "source": m.get("source"),
                                "url": m.get("url"),
                                "symbols": m.get("symbols") or [],
                                "created_at": m.get("created_at"),
                            }
                            for m in parsed
                            if isinstance(m, dict) and m.get("T") == "n"
                        ]
                        if articles:
                            await on_articles(articles)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Alpaca News stream error: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, 30.0)


def normalize_stock_auctions(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten Alpaca v2/stocks/auctions response into open/close auction rows."""
    auctions_map = payload.get("auctions") or {}
    if not isinstance(auctions_map, dict):
        return []

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, float, int, str]] = set()
    for sym, days in auctions_map.items():
        if not isinstance(days, list):
            continue
        for day in days:
            if not isinstance(day, dict):
                continue
            d_str = str(day.get("d") or "")
            for key, label in (("c", "close"), ("o", "open")):
                prints = day.get(key) or []
                if not isinstance(prints, list):
                    continue
                for pr in prints:
                    if not isinstance(pr, dict):
                        continue
                    px = float(pr.get("p") or 0.0)
                    sz = int(pr.get("s") or 0)
                    if px <= 0 or sz <= 0:
                        continue
                    exch = str(pr.get("x") or "—")
                    dedupe_key = (str(sym).upper(), d_str, label, round(px, 2), sz, exch)
                    if dedupe_key in seen:
                        continue
                    seen.add(dedupe_key)
                    rows.append(
                        {
                            "symbol": str(sym).upper(),
                            "date": d_str,
                            "session": label,
                            "price": round(px, 2),
                            "size": sz,
                            "notional": round(px * sz, 2),
                            "exchange": exch,
                            "condition": pr.get("c") or "—",
                            "timestamp": pr.get("t"),
                        }
                    )
    rows.sort(key=lambda r: (r["date"], r["session"] == "close", r["notional"]), reverse=True)
    return rows


async def fetch_stock_auctions(
    symbols: list[str],
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Fetch opening & closing auction prints for the given symbols from Alpaca."""
    settings = get_settings()
    if not settings.alpaca_configured or not symbols:
        return []
    clean = [s.strip().upper() for s in symbols if s.strip()]
    if not clean:
        return []
    start = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{ALPACA_DATA_BASE}/v2/stocks/auctions",
            params={
                "symbols": ",".join(clean[:15]),
                "start": start,
                "limit": min(max(limit, 1), 100),
                "sort": "desc",
            },
            headers=_auth_headers(),
        )
        resp.raise_for_status()
        return normalize_stock_auctions(resp.json())
