from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from fastapi import WebSocket

from finance_app.config import get_settings
from finance_app.db import (
    get_repeat_flow_map,
    grade_uoa_signals,
    load_ohlcv,
    log_uoa_signals,
)
from finance_app.ingest.alpaca import (
    fetch_option_snapshots,
    fetch_stock_intraday_bars,
    fetch_stock_snapshots,
    run_equity_stream,
    run_news_stream,
    run_options_stream,
)
from finance_app.ingest.options_oi import get_open_interest_map
from finance_app.metrics.live_options import (
    SweepDetector,
    compute_gex_and_skew,
    compute_rvol_from_bars,
    compute_vol_edge,
    compute_wall_breakout_map,
    next_macro_catalyst,
    scan_arbitrage_from_snapshots,
    scan_uoa_from_snapshots,
)
from finance_app.metrics.options import next_earnings_info
from finance_app.services import filings_payload, short_interest_payload

logger = logging.getLogger(__name__)

DEFAULT_WATCHLIST = ["SPY", "QQQ", "NVDA", "AAPL", "TSLA"]
SCAN_INTERVAL_SEC = 8.0


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class LiveScannerManager:
    """Single-user real-time equity quote relay + options UOA & arbitrage scanner."""

    def __init__(self) -> None:
        self.watchlist: list[str] = list(DEFAULT_WATCHLIST)
        self.quotes: dict[str, dict[str, Any]] = {}
        self.uoa_hits: list[dict[str, Any]] = []
        self.arb_hits: list[dict[str, Any]] = []
        self.gex_by_symbol: dict[str, dict[str, Any]] = {}
        self.vol_edge_by_symbol: dict[str, dict[str, Any]] = {}
        self.sec_overlay_by_symbol: dict[str, dict[str, Any]] = {}
        self.rvol_by_symbol: dict[str, dict[str, Any]] = {}
        self.catalysts_by_symbol: dict[str, dict[str, Any]] = {}
        self.short_interest_by_symbol: dict[str, dict[str, Any]] = {}
        self._rvol_cache: dict[str, tuple[float, Optional[dict[str, Any]]]] = {}
        self._catalyst_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._short_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._sec_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.sweeps: deque[dict[str, Any]] = deque(maxlen=40)
        self.live_news: deque[dict[str, Any]] = deque(maxlen=30)
        self._active_contracts: list[str] = []
        self._opt_quotes: dict[str, tuple[float, float]] = {}
        self._sweep_detector = SweepDetector()
        self.stream_status: str = "idle"
        self.stream_error: Optional[str] = None
        self.last_scan_at: Optional[str] = None
        self.scanning: bool = False

        self._clients: set[WebSocket] = set()
        self._stop_event: Optional[asyncio.Event] = None
        self._stream_task: Optional[asyncio.Task[None]] = None
        self._opra_task: Optional[asyncio.Task[None]] = None
        self._news_task: Optional[asyncio.Task[None]] = None
        self._scan_task: Optional[asyncio.Task[None]] = None
        self._broadcast_task: Optional[asyncio.Task[None]] = None
        self._dirty = False
        self._scan_lock = asyncio.Lock()

    def status_payload(self) -> dict[str, Any]:
        settings = get_settings()
        return {
            "type": "state",
            "alpaca_configured": settings.alpaca_configured,
            "equity_feed": settings.alpaca_feed,
            "options_feed": settings.alpaca_options_feed,
            "stream_status": self.stream_status,
            "stream_error": self.stream_error,
            "scanning": self.scanning,
            "last_scan_at": self.last_scan_at,
            "watchlist": list(self.watchlist),
            "quotes": {s: self.quotes.get(s) for s in self.watchlist if s in self.quotes},
            "uoa_hits": self.uoa_hits,
            "arb_hits": self.arb_hits,
            "gex_by_symbol": {
                s: self.gex_by_symbol[s]
                for s in self.watchlist
                if s in self.gex_by_symbol
            },
            "vol_edge_by_symbol": {
                s: self.vol_edge_by_symbol[s]
                for s in self.watchlist
                if s in self.vol_edge_by_symbol
            },
            "sec_overlay_by_symbol": {
                s: self.sec_overlay_by_symbol[s]
                for s in self.watchlist
                if s in self.sec_overlay_by_symbol
            },
            "rvol_by_symbol": {
                s: self.rvol_by_symbol[s]
                for s in self.watchlist
                if s in self.rvol_by_symbol
            },
            "catalysts_by_symbol": {
                s: self.catalysts_by_symbol[s]
                for s in self.watchlist
                if s in self.catalysts_by_symbol
            },
            "short_interest_by_symbol": {
                s: self.short_interest_by_symbol[s]
                for s in self.watchlist
                if s in self.short_interest_by_symbol
            },
            "next_macro": next_macro_catalyst(),
            "sweeps": list(self.sweeps),
            "live_news": list(self.live_news),
        }

    def set_watchlist(self, symbols: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in symbols:
            sym = raw.strip().upper()
            if not sym or sym in seen or len(sym) > 8:
                continue
            seen.add(sym)
            cleaned.append(sym)
            if len(cleaned) >= 15:
                break
        self.watchlist = cleaned or list(DEFAULT_WATCHLIST)
        self._dirty = True
        return list(self.watchlist)

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        await self._ensure_running()
        await ws.send_json(self.status_payload())

    async def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
        if not self._clients:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self._stop_event:
            self._stop_event.set()
        for task in (
            self._stream_task,
            self._opra_task,
            self._news_task,
            self._scan_task,
            self._broadcast_task,
        ):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
        self._stream_task = None
        self._opra_task = None
        self._news_task = None
        self._scan_task = None
        self._broadcast_task = None
        self._stop_event = None
        if self.stream_status != "unconfigured":
            self.stream_status = "idle"

    async def _ensure_running(self) -> None:
        if self._stop_event is None:
            self._stop_event = asyncio.Event()
        if self._stream_task is None or self._stream_task.done():
            self._stream_task = asyncio.create_task(
                run_equity_stream(
                    lambda: list(self.watchlist),
                    self._on_stream_messages,
                    self._stop_event,
                    on_status=self._on_stream_status,
                )
            )
        if get_settings().alpaca_options_feed == "opra" and (
            self._opra_task is None or self._opra_task.done()
        ):
            self._opra_task = asyncio.create_task(
                run_options_stream(
                    lambda: list(self._active_contracts),
                    self._on_opra_messages,
                    self._stop_event,
                )
            )
        if self._news_task is None or self._news_task.done():
            self._news_task = asyncio.create_task(
                run_news_stream(self._on_news_articles, self._stop_event)
            )
        if self._scan_task is None or self._scan_task.done():
            self._scan_task = asyncio.create_task(self._scan_loop(self._stop_event))
        if self._broadcast_task is None or self._broadcast_task.done():
            self._broadcast_task = asyncio.create_task(
                self._broadcast_loop(self._stop_event)
            )

    async def _on_stream_status(self, status: str, err: Optional[str]) -> None:
        self.stream_status = status
        self.stream_error = err
        self._dirty = True

    async def _on_stream_messages(self, msgs: list[dict[str, Any]]) -> None:
        changed = False
        for m in msgs:
            kind = m.get("T")
            sym = (m.get("S") or "").upper()
            if not sym:
                continue
            entry = self.quotes.setdefault(sym, {"symbol": sym})
            if kind == "q":
                bid = float(m.get("bp") or 0.0)
                ask = float(m.get("ap") or 0.0)
                if bid > 0:
                    entry["bid"] = round(bid, 2)
                if ask > 0:
                    entry["ask"] = round(ask, 2)
                if bid > 0 and ask > 0:
                    entry["mid"] = round((bid + ask) / 2.0, 2)
                entry["bid_size"] = int(m.get("bs") or 0)
                entry["ask_size"] = int(m.get("as") or 0)
                entry["updated_at"] = m.get("t") or _iso_now()
                changed = True
            elif kind == "t":
                price = float(m.get("p") or 0.0)
                if price > 0:
                    entry["last"] = round(price, 2)
                sz = int(m.get("s") or 0)
                entry["last_size"] = sz
                if sz > 0:
                    entry["volume"] = int(entry.get("volume") or 0) + sz
                entry["updated_at"] = m.get("t") or _iso_now()
                changed = True
        if changed:
            self._dirty = True

    async def _on_news_articles(self, articles: list[dict[str, Any]]) -> None:
        for a in articles:
            self.live_news.appendleft(a)
        self._dirty = True

    async def _on_opra_messages(self, msgs: list[dict[str, Any]]) -> None:
        changed = False
        now_ts = time.time()
        for m in msgs:
            kind = m.get("T")
            sym = (m.get("S") or "").upper()
            if not sym:
                continue
            if kind == "q":
                bid = float(m.get("bp") or 0.0)
                ask = float(m.get("ap") or 0.0)
                if bid > 0 or ask > 0:
                    self._opt_quotes[sym] = (bid, ask)
            elif kind == "t":
                price = float(m.get("p") or 0.0)
                size = int(m.get("s") or 0)
                exch = str(m.get("x") or "")
                bid, ask = self._opt_quotes.get(sym, (0.0, 0.0))
                alert = self._sweep_detector.ingest_trade(
                    contract=sym,
                    price=price,
                    size=size,
                    exchange=exch,
                    ts_sec=now_ts,
                    bid=bid,
                    ask=ask,
                )
                if alert:
                    self.sweeps.appendleft(alert)
                    changed = True
        if changed:
            self._dirty = True

    async def _broadcast_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            await asyncio.sleep(0.4)
            if self._dirty and self._clients:
                self._dirty = False
                await self._broadcast_now()

    async def _broadcast_now(self) -> None:
        if not self._clients:
            return
        payload = self.status_payload()
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def _scan_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            t0 = time.monotonic()
            try:
                await self.run_scan()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Live options scan error: %s", exc)
            elapsed = time.monotonic() - t0
            wait_s = max(1.0, SCAN_INTERVAL_SEC - elapsed)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=wait_s)
            except asyncio.TimeoutError:
                pass

    async def run_scan(self) -> dict[str, Any]:
        """Fetch latest stock + option snapshots for the watchlist and run UOA + arb scans."""
        settings = get_settings()
        if not settings.alpaca_configured:
            self.stream_status = "unconfigured"
            self.stream_error = "ALPACA_API_KEY / ALPACA_API_SECRET not set"
            return self.status_payload()

        async with self._scan_lock:
            self.scanning = True
            self._dirty = True
            symbols = list(self.watchlist)
            all_uoa: list[dict[str, Any]] = []
            all_arb: list[dict[str, Any]] = []

            try:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    stock_snaps = await fetch_stock_snapshots(symbols, client=client)
                    for sym, snap in stock_snaps.items():
                        q = snap.get("latestQuote") or {}
                        t = snap.get("latestTrade") or {}
                        bar = snap.get("dailyBar") or {}
                        prev = snap.get("prevDailyBar") or {}
                        bid = float(q.get("bp") or 0.0)
                        ask = float(q.get("ap") or 0.0)
                        last = float(t.get("p") or bar.get("c") or 0.0)
                        prev_c = float(prev.get("c") or 0.0)
                        mid = (
                            round((bid + ask) / 2.0, 2)
                            if (bid > 0 and ask > 0)
                            else (round(last, 2) if last > 0 else None)
                        )
                        ref_px = last if last > 0 else (mid or 0.0)
                        chg_pct = (
                            round(((ref_px - prev_c) / prev_c) * 100.0, 2)
                            if (ref_px > 0 and prev_c > 0)
                            else None
                        )
                        entry = self.quotes.setdefault(sym, {"symbol": sym})
                        if bid > 0:
                            entry["bid"] = round(bid, 2)
                        if ask > 0:
                            entry["ask"] = round(ask, 2)
                        if last > 0:
                            entry["last"] = round(last, 2)
                        if mid is not None:
                            entry["mid"] = mid
                        if chg_pct is not None:
                            entry["change_pct"] = chg_pct
                        entry["volume"] = int(bar.get("v") or 0)
                        entry["updated_at"] = q.get("t") or t.get("t") or _iso_now()

                    async def _get_sec_overlay(sym: str) -> dict[str, Any]:
                        now_m = time.monotonic()
                        cached = self._sec_cache.get(sym)
                        if cached and (now_m - cached[0]) < 3600.0:
                            return cached[1]
                        try:
                            data = await asyncio.to_thread(filings_payload, sym)
                        except Exception:
                            return {"tags": [], "recent_8k": None, "insider_buys": 0, "insider_sells": 0}
                        filings = data.get("filings") or []
                        insider_txs = data.get("insider_transactions") or []
                        recent_8k = next(
                            (f for f in filings if str(f.get("form") or "").startswith("8-K")),
                            None,
                        )
                        buys = sum(
                            1
                            for tx in insider_txs
                            if str(tx.get("acq_disp") or "").upper() == "A"
                            and str(tx.get("code") or "").upper() == "P"
                        )
                        sells = sum(
                            1
                            for tx in insider_txs
                            if str(tx.get("acq_disp") or "").upper() == "D"
                            and str(tx.get("code") or "").upper() == "S"
                        )
                        tags: list[str] = []
                        if buys > 0:
                            tags.append(f"Form 4 Buy ({buys})")
                        if sells > 0:
                            tags.append(f"Form 4 Sell ({sells})")
                        if recent_8k and recent_8k.get("filing_date"):
                            tags.append(f"8-K {recent_8k['filing_date']}")
                        summary = {
                            "tags": tags,
                            "recent_8k": recent_8k,
                            "insider_buys": buys,
                            "insider_sells": sells,
                        }
                        self._sec_cache[sym] = (now_m, summary)
                        return summary

                    async def _get_closes(sym: str) -> list[float]:
                        try:
                            df = await asyncio.to_thread(load_ohlcv, sym)
                            if df is not None and not df.empty and "close" in df.columns:
                                return [float(x) for x in df["close"].dropna().tail(260).tolist()]
                        except Exception:
                            pass
                        return []

                    async def _get_rvol(sym: str) -> Optional[dict[str, Any]]:
                        now_m = time.monotonic()
                        cached = self._rvol_cache.get(sym)
                        if cached and (now_m - cached[0]) < 120.0:
                            return cached[1]
                        try:
                            bars = await fetch_stock_intraday_bars(
                                sym, timeframe="15Min", limit=1000, days=28
                            )
                            rv = compute_rvol_from_bars(bars)
                        except Exception:
                            rv = None
                        self._rvol_cache[sym] = (now_m, rv)
                        return rv

                    async def _get_catalyst(sym: str) -> dict[str, Any]:
                        now_m = time.monotonic()
                        cached = self._catalyst_cache.get(sym)
                        if cached and (now_m - cached[0]) < 3600.0:
                            return cached[1]
                        try:
                            info = await asyncio.to_thread(next_earnings_info, sym)
                        except Exception:
                            info = {"next_earnings": None, "days_to_earnings": None}
                        self._catalyst_cache[sym] = (now_m, info)
                        return info

                    async def _get_short(sym: str) -> dict[str, Any]:
                        now_m = time.monotonic()
                        cached = self._short_cache.get(sym)
                        if cached and (now_m - cached[0]) < 3600.0:
                            return cached[1]
                        out: dict[str, Any] = {
                            "short_pct_float": None,
                            "days_to_cover": None,
                        }
                        try:
                            si = await asyncio.to_thread(short_interest_payload, sym)
                            latest = si.get("latest") or {}
                            yahoo = si.get("yahoo") or {}
                            pct = latest.get("short_pct_float")
                            if pct is None:
                                pct = yahoo.get("short_pct_float")
                            dtc = latest.get("days_to_cover")
                            if dtc is None:
                                dtc = yahoo.get("short_ratio")
                            # Yahoo sometimes reports decimal (0.18) vs percent (18.0)
                            if pct is not None and float(pct) <= 1.0:
                                pct = round(float(pct) * 100.0, 2)
                            elif pct is not None:
                                pct = round(float(pct), 2)
                            out = {
                                "short_pct_float": pct,
                                "days_to_cover": round(float(dtc), 2) if dtc is not None else None,
                            }
                        except Exception:
                            pass
                        self._short_cache[sym] = (now_m, out)
                        return out

                    repeat_map = await asyncio.to_thread(get_repeat_flow_map, symbols)

                    async def _scan_one(
                        sym: str,
                    ) -> tuple[
                        str,
                        list[dict[str, Any]],
                        list[dict[str, Any]],
                        dict[str, Any],
                        Optional[dict[str, Any]],
                        dict[str, Any],
                        Optional[dict[str, Any]],
                        dict[str, Any],
                        dict[str, Any],
                        list[str],
                    ]:
                        q_entry = self.quotes.get(sym) or {}
                        spot = float(
                            q_entry.get("mid")
                            or q_entry.get("last")
                            or q_entry.get("bid")
                            or 0.0
                        )
                        spot_bid = float(q_entry.get("bid") or spot)
                        spot_ask = float(q_entry.get("ask") or spot)
                        opt_snaps, oi_map, closes, sec_info, rvol_info, cat_info, short_info = await asyncio.gather(
                            fetch_option_snapshots(
                                sym,
                                spot=spot if spot > 0 else None,
                                limit=100,
                                max_pages=1,
                                client=client,
                            ),
                            get_open_interest_map(sym),
                            _get_closes(sym),
                            _get_sec_overlay(sym),
                            _get_rvol(sym),
                            _get_catalyst(sym),
                            _get_short(sym),
                        )
                        uoa = scan_uoa_from_snapshots(
                            sym,
                            opt_snaps,
                            spot=spot if spot > 0 else None,
                            open_interest_map=oi_map,
                            limit=12,
                        )
                        sec_tags = sec_info.get("tags") or []
                        sf = short_info.get("short_pct_float")
                        dtc = short_info.get("days_to_cover")
                        high_short = (sf is not None and sf >= 15.0) or (dtc is not None and dtc >= 5.0)
                        for row in uoa:
                            row["sec_tags"] = sec_tags
                            rep = repeat_map.get(row["contract"])
                            if rep:
                                row["repeat_flow"] = rep
                                row["reasons"].append(
                                    f"Repeat Flow ({rep['days']}d / {rep['hits']}x)"
                                )
                            if high_short and row["type"] == "call" and row["side"] == "ask":
                                row["squeeze_candidate"] = True
                                row["reasons"].append("Gamma + Short Squeeze")
                        arb = scan_arbitrage_from_snapshots(
                            sym,
                            opt_snaps,
                            spot_bid=spot_bid,
                            spot_ask=spot_ask,
                            risk_free=settings.options_risk_free,
                            limit=10,
                        )
                        gex = compute_gex_and_skew(
                            sym,
                            opt_snaps,
                            spot=spot,
                            open_interest_map=oi_map,
                            risk_free=settings.options_risk_free,
                        )
                        vol_edge = compute_vol_edge(
                            sym,
                            opt_snaps,
                            spot=spot,
                            closes=closes,
                        )
                        wall_map = compute_wall_breakout_map(gex, vol_edge)
                        if wall_map is not None:
                            gex["wall_map"] = wall_map
                        contracts = list(opt_snaps.keys())[:40]
                        return sym, uoa, arb, gex, vol_edge, sec_info, rvol_info, cat_info, short_info, contracts

                    results = await asyncio.gather(
                        *[_scan_one(s) for s in symbols], return_exceptions=True
                    )
                    next_contracts: list[str] = []
                    for res in results:
                        if isinstance(res, Exception):
                            logger.warning("Option snapshot scan failed: %s", res)
                            continue
                        sym, uoa_rows, arb_rows, gex_data, vol_edge, sec_info, rvol_info, cat_info, short_info, contracts = res
                        all_uoa.extend(uoa_rows)
                        all_arb.extend(arb_rows)
                        self.gex_by_symbol[sym] = gex_data
                        if vol_edge is not None:
                            self.vol_edge_by_symbol[sym] = vol_edge
                        self.sec_overlay_by_symbol[sym] = sec_info
                        if rvol_info is not None:
                            self.rvol_by_symbol[sym] = rvol_info
                        self.catalysts_by_symbol[sym] = cat_info
                        self.short_interest_by_symbol[sym] = short_info
                        next_contracts.extend(contracts)
                    self._active_contracts = next_contracts[:200]

                all_uoa.sort(key=lambda r: (r["score"], r["notional"]), reverse=True)
                all_arb.sort(key=lambda r: r["edge_per_contract"], reverse=True)
                self.uoa_hits = all_uoa[:40]
                self.arb_hits = all_arb[:30]
                self.last_scan_at = _iso_now()

                try:
                    await asyncio.to_thread(log_uoa_signals, self.uoa_hits, self.quotes)
                    await asyncio.to_thread(grade_uoa_signals, self.quotes)
                except Exception as exc:
                    logger.debug("UOA signal log/grade skipped: %s", exc)
            finally:
                self.scanning = False
                self._dirty = True
                await self._broadcast_now()

            return self.status_payload()


live_scanner = LiveScannerManager()
