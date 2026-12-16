from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from finance_app.config import (
    get_settings,
    normalize_earnings_primary,
    normalize_price_primary,
)
from finance_app.db import list_known_symbols, list_uoa_signals
from finance_app.ingest.fred import DEFAULT_SERIES
from finance_app.ingest.prices_tiingo import tiingo_configured
from finance_app.universe import load_sp500
from finance_app.metrics.historical import (
    compute_historical_analytics,
    summarize_tick_microstructure,
)
from finance_app.metrics.live_options import (
    compute_cumulative_volume_curve,
    compute_hourly_profile,
)
from finance_app.metrics.option_strategies import (
    strategies_scan,
    strategy_detail,
    generate_strategies,
)
from finance_app.metrics.options import iv_history_payload, options_contract_payload, options_payload
from finance_app.metrics.peers import compute_peer_comparison
from finance_app.ingest.alpaca import (
    fetch_alpaca_news,
    fetch_corporate_actions,
    fetch_market_movers,
    fetch_option_intraday_bars,
    fetch_option_trades,
    fetch_stock_auctions,
    fetch_stock_daily_bars,
    fetch_stock_intraday_bars,
    fetch_stock_ticks,
    get_paper_account,
    get_paper_orders,
    get_paper_positions,
    submit_paper_order,
)
from finance_app.services_live import live_scanner
from finance_app.services import (
    bootstrap_macro,
    earnings_calendar_payload,
    filings_payload,
    fundamentals_payload,
    macro_payload,
    mcap_delta_payload,
    multiples_history_payload,
    screen_payload,
    screen_refresh_payload,
    screen_sectors_payload,
    short_interest_payload,
    symbol_history,
    symbol_metrics,
    symbol_rolling,
    symbol_technicals,
    symbol_tiingo_context,
    valuation_history_payload,
)

router = APIRouter()


def _parse_price_source(price_source: Optional[str]) -> Optional[str]:
    if price_source is None or str(price_source).strip() == "":
        return None
    raw = str(price_source).strip().lower()
    if raw not in ("tiingo", "yfinance", "finnhub"):
        raise HTTPException(
            status_code=400,
            detail="price_source must be 'tiingo', 'yfinance', or 'finnhub'",
        )
    return normalize_price_primary(price_source)


def _parse_earnings_source(earnings_source: Optional[str]) -> Optional[str]:
    if earnings_source is None or str(earnings_source).strip() == "":
        return None
    raw = str(earnings_source).strip().lower()
    if raw not in ("fmp", "yfinance", "finnhub"):
        raise HTTPException(
            status_code=400,
            detail="earnings_source must be 'fmp', 'yfinance', or 'finnhub'",
        )
    settings = get_settings()
    return normalize_earnings_primary(
        raw,
        fmp_configured=settings.fmp_configured,
        finnhub_configured=settings.finnhub_configured,
    )


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/config")
def get_app_config() -> dict:
    """Deploy defaults the UI can seed from (no secrets)."""
    settings = get_settings()
    return {
        "price_primary": settings.price_primary_normalized,
        "tiingo_configured": tiingo_configured(),
        "finnhub_configured": settings.finnhub_configured,
        "finnhub_ohlcv": settings.finnhub_ohlcv_enabled,
        "earnings_primary": settings.earnings_primary_normalized,
        "fmp_configured": settings.fmp_configured,
    }


@router.get("/symbols/search")
def search_symbols(
    q: str = Query("", description="Ticker or company name prefix/substring"),
    limit: int = Query(10, ge=1, le=25),
) -> dict:
    """Fast local autocomplete over S&P 500 universe + cached symbols."""
    query = q.strip().upper()
    universe = load_sp500()
    by_ticker: dict[str, dict] = {
        str(item["ticker"]).upper(): {
            "ticker": str(item["ticker"]).upper(),
            "name": item.get("name") or "",
            "sector": item.get("sector") or "",
        }
        for item in universe
        if item.get("ticker")
    }
    try:
        for sym in list_known_symbols():
            s = sym.upper()
            if s not in by_ticker:
                by_ticker[s] = {"ticker": s, "name": "", "sector": ""}
    except Exception:
        pass

    if not query:
        items = list(by_ticker.values())[:limit]
        return {"query": q, "results": items}

    prefix_ticker: list[dict] = []
    substr_ticker: list[dict] = []
    substr_name: list[dict] = []
    for item in by_ticker.values():
        t = item["ticker"]
        n = item["name"].upper()
        if t.startswith(query):
            prefix_ticker.append(item)
        elif query in t:
            substr_ticker.append(item)
        elif query in n:
            substr_name.append(item)

    prefix_ticker.sort(key=lambda x: x["ticker"])
    substr_ticker.sort(key=lambda x: x["ticker"])
    substr_name.sort(key=lambda x: x["ticker"])
    results = (prefix_ticker + substr_ticker + substr_name)[:limit]
    return {"query": q, "results": results}


@router.get("/symbols/{symbol}/history")
def get_history(
    symbol: str,
    start: Optional[str] = Query(None, description="YYYY-MM-DD"),
    end: Optional[str] = Query(None, description="YYYY-MM-DD"),
    refresh: bool = Query(False, description="Force re-fetch from free price sources"),
    price_source: Optional[str] = Query(
        None, description="Override PRICE_PRIMARY: tiingo | yfinance"
    ),
) -> dict:
    return symbol_history(
        symbol,
        start=start,
        end=end,
        force_refresh=refresh,
        price_primary=_parse_price_source(price_source),
    )


@router.get("/symbols/{symbol}/metrics")
def get_metrics(
    symbol: str,
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
    benchmark: Optional[str] = Query(None, description="Benchmark ticker, default SPY"),
    refresh: bool = False,
    price_source: Optional[str] = Query(
        None, description="Override PRICE_PRIMARY: tiingo | yfinance"
    ),
) -> dict:
    result = symbol_metrics(
        symbol,
        start=start,
        end=end,
        benchmark=benchmark,
        force_refresh=refresh,
        price_primary=_parse_price_source(price_source),
    )
    if result.get("error"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/symbols/{symbol}/filings")
def get_filings(
    symbol: str,
    refresh: bool = Query(False, description="Bypass 6h SEC filings cache"),
) -> dict:
    return filings_payload(symbol, force_refresh=refresh)


@router.get("/symbols/{symbol}/context")
def get_symbol_context(
    symbol: str,
    refresh: bool = Query(False, description="Bypass context cache"),
    news_limit: int = Query(8, ge=1, le=25),
    price_source: Optional[str] = Query(
        None, description="Override PRICE_PRIMARY: tiingo | yfinance | finnhub"
    ),
) -> dict:
    """Ticker meta + recent news (Tiingo or Finnhub depending on preference/keys)."""
    return symbol_tiingo_context(
        symbol,
        news_limit=news_limit,
        force_refresh=refresh,
        price_primary=_parse_price_source(price_source),
    )


@router.get("/symbols/{symbol}/technicals")
def get_technicals(
    symbol: str,
    start: Optional[str] = None,
    end: Optional[str] = None,
    refresh: bool = False,
    price_source: Optional[str] = Query(
        None, description="Override PRICE_PRIMARY: tiingo | yfinance"
    ),
) -> dict:
    result = symbol_technicals(
        symbol,
        start=start,
        end=end,
        force_refresh=refresh,
        price_primary=_parse_price_source(price_source),
    )
    if result.get("error"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/symbols/{symbol}/filings")
def get_filings(
    symbol: str,
    refresh: bool = Query(False, description="Bypass 6h SEC filings cache"),
) -> dict:
    return filings_payload(symbol, force_refresh=refresh)


@router.get("/symbols/{symbol}/rolling")
def get_rolling(
    symbol: str,
    start: Optional[str] = None,
    end: Optional[str] = None,
    window: int = Query(63, ge=5, le=504),
    refresh: bool = False,
    price_source: Optional[str] = Query(
        None, description="Override PRICE_PRIMARY: tiingo | yfinance"
    ),
) -> dict:
    return symbol_rolling(
        symbol,
        start=start,
        end=end,
        window=window,
        force_refresh=refresh,
        price_primary=_parse_price_source(price_source),
    )


@router.get("/symbols/{symbol}/fundamentals")
def get_fundamentals(
    symbol: str,
    refresh: bool = Query(False, description="Re-pull SEC EDGAR companyfacts"),
) -> dict:
    result = fundamentals_payload(symbol, refresh=refresh)
    if result.get("error") and not result.get("raw"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/symbols/{symbol}/valuation-history")
def get_valuation_history(
    symbol: str,
    start: Optional[str] = Query(None, description="YYYY-MM-DD"),
    end: Optional[str] = Query(None, description="YYYY-MM-DD"),
    refresh: bool = Query(
        False, description="Re-fetch prices and SEC EDGAR companyfacts"
    ),
    earnings_source: Optional[str] = Query(
        None, description="Override EARNINGS_PRIMARY: fmp | yfinance"
    ),
    basis: str = Query(
        "release",
        pattern="^(release|period)$",
        description="When a quarter counts: release = after its earnings release "
        "(no look-ahead); period = from its quarter-end date",
    ),
) -> dict:
    result = valuation_history_payload(
        symbol,
        start=start,
        end=end,
        force_refresh=refresh,
        earnings_primary=_parse_earnings_source(earnings_source),
        basis=basis,
    )
    if result.get("error") and not result.get("series"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/symbols/{symbol}/multiples")
def get_multiples_history(
    symbol: str,
    start: str = Query(..., description="YYYY-MM-DD"),
    end: Optional[str] = Query(None, description="YYYY-MM-DD (default: today)"),
    basis: str = Query(
        "release",
        pattern="^(release|period)$",
        description="When a quarter counts: release = after its earnings release "
        "(no look-ahead); period = from its quarter-end date",
    ),
    refresh: bool = Query(False, description="Re-fetch prices"),
) -> dict:
    """Daily price with P/E, P/S, P/B and P/FCF."""
    from datetime import date

    try:
        start_d = date.fromisoformat(start)
        end_d = date.fromisoformat(end) if end else date.today()
    except ValueError:
        raise HTTPException(status_code=400, detail="Dates must look like 2026-01-31")
    if start_d >= end_d:
        raise HTTPException(status_code=400, detail="start must be before end")
    result = multiples_history_payload(
        symbol, start_d.isoformat(), end_d.isoformat(), basis=basis, force_refresh=refresh
    )
    if result.get("error") and not result.get("rows"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/symbols/{symbol}/short-interest")
def get_short_interest(
    symbol: str,
    start: Optional[str] = Query(None, description="YYYY-MM-DD"),
    end: Optional[str] = Query(None, description="YYYY-MM-DD"),
    refresh: bool = Query(False, description="Force re-fetch from FINRA"),
) -> dict:
    result = short_interest_payload(
        symbol, start=start, end=end, force_refresh=refresh
    )
    if result.get("error") and not result.get("series") and not result.get("latest"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/symbols/{symbol}/peers")
def get_peers(
    symbol: str,
    limit: int = Query(12, ge=3, le=40, description="Nearest same-industry peers by market cap"),
    extra: Optional[str] = Query(
        None, description="Comma-separated user-added peer tickers (maximum 10)"
    ),
    refresh: bool = Query(False, description="Bypass 15-minute peer cache"),
) -> dict:
    extras = extra.split(",") if extra else []
    return compute_peer_comparison(
        symbol,
        limit=limit,
        extra_symbols=extras,
        force_refresh=refresh,
    )


@router.get("/symbols/{symbol}/options")
def get_options(
    symbol: str,
    expiration: Optional[str] = Query(None, description="YYYY-MM-DD; defaults to nearest"),
    refresh: bool = Query(False, description="Bypass 5-minute options chain cache"),
) -> dict:
    return options_payload(
        symbol, expiration=expiration, full_chain=False, force_refresh=refresh
    )


@router.get("/symbols/{symbol}/options/chain")
def get_options_chain(
    symbol: str,
    expiration: Optional[str] = Query(None, description="YYYY-MM-DD; defaults to nearest"),
    refresh: bool = Query(False, description="Bypass 5-minute options chain cache"),
) -> dict:
    return options_payload(
        symbol, expiration=expiration, full_chain=True, force_refresh=refresh
    )


@router.get("/symbols/{symbol}/options/contract")
def get_options_contract(
    symbol: str,
    contract: str = Query(..., description="OCC option contract symbol"),
    period: str = Query("3mo", description="History window: 1mo, 3mo, 6mo, 1y, ytd, max"),
    side: Optional[str] = Query(None),
    strike: Optional[float] = Query(None),
    day_low: Optional[float] = Query(None),
    day_high: Optional[float] = Query(None),
    refresh: bool = Query(False),
) -> dict:
    return options_contract_payload(
        symbol,
        contract,
        period=period,
        side=side,
        strike=strike,
        day_low=day_low,
        day_high=day_high,
        force_refresh=refresh,
    )


@router.get("/symbols/{symbol}/options/strategies")
def get_option_strategies(
    symbol: str,
    expiration: Optional[str] = Query(None, description="YYYY-MM-DD; defaults to nearest"),
    limit: int = Query(20, ge=1, le=50),
    refresh: bool = Query(False),
    min_oi: Optional[float] = Query(None, description="Min open interest on every leg"),
    min_volume: Optional[float] = Query(None, description="Min volume on every leg"),
    max_spread_pct: Optional[float] = Query(
        None, description="Max (ask-bid)/mid across legs"
    ),
) -> dict:
    return generate_strategies(
        symbol,
        expiration=expiration,
        limit=limit,
        force_refresh=refresh,
        min_oi=min_oi,
        min_volume=min_volume,
        max_spread_pct=max_spread_pct,
    )


@router.get("/symbols/{symbol}/options/strategies/{idea_id}")
def get_option_strategy_detail(
    symbol: str,
    idea_id: str,
    expiration: Optional[str] = Query(None),
    refresh: bool = Query(False),
) -> dict:
    result = strategy_detail(
        symbol, idea_id, expiration=expiration, force_refresh=refresh
    )
    if result.get("error") and not result.get("idea"):
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/symbols/{symbol}/options/uoa")
def get_options_uoa(
    symbol: str,
    expiration: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=50),
    refresh: bool = Query(False),
) -> dict:
    chain = options_payload(
        symbol, expiration=expiration, full_chain=True, force_refresh=refresh
    )
    from finance_app.metrics.options import compute_uoa

    rows = chain.get("uoa") or compute_uoa(
        chain.get("calls") or [],
        chain.get("puts") or [],
        expiration=chain.get("expiration"),
        limit=limit,
    )
    return {
        "symbol": symbol.upper(),
        "expiration": chain.get("expiration"),
        "rows": rows[:limit],
        "freshness": chain.get("freshness"),
        "disclaimer": (
            "Heuristic volume/OI vs chain median from delayed Yahoo quotes — "
            "not confirmed block trades."
        ),
    }


@router.get("/symbols/{symbol}/options/iv-history")
def get_options_iv_history(
    symbol: str,
    start: Optional[str] = Query(None, description="YYYY-MM-DD"),
    end: Optional[str] = Query(None, description="YYYY-MM-DD"),
    expiration: Optional[str] = Query(
        None, description="Pin to one expiration; default nearest-DTE daily series"
    ),
) -> dict:
    return iv_history_payload(
        symbol, start=start, end=end, expiration=expiration
    )


@router.get("/strategies/scan")
def scan_strategies(
    symbols: Optional[str] = Query(
        None, description="Comma-separated tickers (max 15); default liquid watchlist"
    ),
    expiration: Optional[str] = Query(
        "nearest", description="nearest or YYYY-MM-DD"
    ),
    limit_per_symbol: int = Query(5, ge=1, le=15),
    refresh: bool = Query(False),
    min_oi: Optional[float] = Query(None),
    min_volume: Optional[float] = Query(None),
    max_spread_pct: Optional[float] = Query(None),
) -> dict:
    tickers = [s.strip() for s in symbols.split(",")] if symbols else None
    return strategies_scan(
        tickers,
        expiration=expiration,
        limit_per_symbol=limit_per_symbol,
        force_refresh=refresh,
        min_oi=min_oi,
        min_volume=min_volume,
        max_spread_pct=max_spread_pct,
    )


@router.get("/earnings/calendar")
def get_earnings_calendar(
    start: Optional[str] = Query(None, description="YYYY-MM-DD"),
    end: Optional[str] = Query(None, description="YYYY-MM-DD"),
    symbols: Optional[str] = Query(
        None, description="Comma-separated tickers; default liquid watchlist"
    ),
    refresh: bool = Query(
        False, description="Refresh earnings for listed symbols from preferred provider"
    ),
    earnings_source: Optional[str] = Query(
        None, description="Override EARNINGS_PRIMARY: fmp | yfinance"
    ),
) -> dict:
    tickers = [s.strip() for s in symbols.split(",") if s.strip()] if symbols else None
    return earnings_calendar_payload(
        start=start,
        end=end,
        symbols=tickers,
        refresh=refresh,
        earnings_primary=_parse_earnings_source(earnings_source),
    )


@router.get("/mcap-delta")
def get_mcap_delta(
    symbols: str = Query(..., description="Comma-separated tickers (max 15)"),
    start: Optional[str] = Query(None, description="YYYY-MM-DD"),
    end: Optional[str] = Query(None, description="YYYY-MM-DD"),
    refresh: bool = Query(
        False, description="Re-fetch prices and SEC EDGAR companyfacts"
    ),
    price_source: Optional[str] = Query(
        None, description="Override PRICE_PRIMARY: tiingo | yfinance"
    ),
    basis: str = Query(
        "release",
        pattern="^(release|period)$",
        description="When a quarter counts: release = after its earnings release "
        "(no look-ahead); period = from its quarter-end date",
    ),
) -> dict:
    tickers = [s.strip() for s in symbols.split(",") if s.strip()]
    if not tickers:
        raise HTTPException(status_code=400, detail="symbols is required")
    return mcap_delta_payload(
        symbols=tickers,
        start=start,
        end=end,
        force_refresh=refresh,
        price_primary=_parse_price_source(price_source),
        basis=basis,
    )


@router.get("/screen")
def get_screen(
    q: Optional[str] = Query(None, description="Ticker or name search"),
    sector: Optional[str] = Query(None),
    pe_min: Optional[float] = None,
    pe_max: Optional[float] = None,
    pb_min: Optional[float] = None,
    pb_max: Optional[float] = None,
    ps_min: Optional[float] = None,
    ps_max: Optional[float] = None,
    roe_min: Optional[float] = None,
    roe_max: Optional[float] = None,
    market_cap_min: Optional[float] = None,
    market_cap_max: Optional[float] = None,
    momentum_3m_min: Optional[float] = None,
    momentum_3m_max: Optional[float] = None,
    momentum_12m_min: Optional[float] = None,
    momentum_12m_max: Optional[float] = None,
    vol_ann_min: Optional[float] = None,
    vol_ann_max: Optional[float] = None,
    max_drawdown_1y_min: Optional[float] = None,
    max_drawdown_1y_max: Optional[float] = None,
    sort: str = Query("momentum_12m"),
    order: str = Query("desc"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    return screen_payload(
        q=q,
        sector=sector,
        pe_min=pe_min,
        pe_max=pe_max,
        pb_min=pb_min,
        pb_max=pb_max,
        ps_min=ps_min,
        ps_max=ps_max,
        roe_min=roe_min,
        roe_max=roe_max,
        market_cap_min=market_cap_min,
        market_cap_max=market_cap_max,
        momentum_3m_min=momentum_3m_min,
        momentum_3m_max=momentum_3m_max,
        momentum_12m_min=momentum_12m_min,
        momentum_12m_max=momentum_12m_max,
        vol_ann_min=vol_ann_min,
        vol_ann_max=vol_ann_max,
        max_drawdown_1y_min=max_drawdown_1y_min,
        max_drawdown_1y_max=max_drawdown_1y_max,
        sort=sort,
        order=order,
        limit=limit,
        offset=offset,
    )


@router.get("/screen/sectors")
def get_screen_sectors() -> dict:
    return screen_sectors_payload()


@router.post("/screen/refresh")
def post_screen_refresh(
    limit: Optional[int] = Query(
        None, description="Process only N tickers (for partial/dev runs)"
    ),
    offset: int = Query(0, ge=0),
    sleep: float = Query(0.25, ge=0, le=5),
    skip_fundamentals: bool = Query(False),
    price_source: Optional[str] = Query(
        "yfinance",
        description="Price source for the refresh: yfinance (default, keeps Tiingo's "
        "hourly allowance for page views) | tiingo | finnhub",
    ),
    missing_only: bool = Query(
        False, description="Only tickers without a good snapshot yet (offset/limit apply to those)"
    ),
) -> dict:
    """Rebuild screener snapshots. Can take a long time for full S&P 500."""
    return screen_refresh_payload(
        limit=limit,
        offset=offset,
        sleep_s=sleep,
        skip_fundamentals=skip_fundamentals,
        price_primary=_parse_price_source(price_source),
        missing_only=missing_only,
    )


@router.get("/macro")
def list_macro_series() -> dict:
    return {"series": DEFAULT_SERIES}


@router.get("/macro/{series_id}")
def get_macro(
    series_id: str,
    start: Optional[str] = None,
    end: Optional[str] = None,
    refresh: bool = False,
) -> dict:
    return macro_payload(series_id.upper(), start=start, end=end, force_refresh=refresh)


@router.post("/macro/bootstrap")
def post_bootstrap_macro() -> dict:
    """Ingest the default FRED series set into the local cache."""
    counts = bootstrap_macro()
    return {"ingested": counts}


class WatchlistUpdate(BaseModel):
    symbols: list[str]


class PaperOrderRequest(BaseModel):
    symbol: str
    qty: int = 1
    side: str = "buy"
    order_type: str = "market"
    time_in_force: str = "day"
    limit_price: Optional[float] = None


@router.get("/live/status")
def get_live_status() -> dict:
    """Return current live scanner state, watchlist, quotes, UOA, and arbitrage hits."""
    return live_scanner.status_payload()


@router.post("/live/watchlist")
async def post_live_watchlist(body: WatchlistUpdate) -> dict:
    """Update the active live scanner watchlist and run an immediate scan."""
    live_scanner.set_watchlist(body.symbols)
    return await live_scanner.run_scan()


@router.post("/live/scan")
async def post_live_scan() -> dict:
    """Trigger an immediate options UOA & arbitrage scan for the active watchlist."""
    return await live_scanner.run_scan()


@router.get("/live/paper/account")
async def get_live_paper_account() -> dict:
    """Return Alpaca Paper Trading account summary, open positions, and recent orders."""
    import asyncio

    import httpx

    try:
        account, positions, orders = await asyncio.gather(
            get_paper_account(),
            get_paper_positions(),
            get_paper_orders(limit=15),
        )
        return {
            "account": account,
            "positions": positions,
            "orders": orders,
        }
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Alpaca Paper API error: {exc.response.text}",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/live/paper/order")
async def post_live_paper_order(body: PaperOrderRequest) -> dict:
    """Submit a paper order to Alpaca Paper Trading."""
    import httpx

    try:
        order = await submit_paper_order(
            symbol=body.symbol,
            qty=max(1, body.qty),
            side=body.side,
            order_type=body.order_type,
            time_in_force=body.time_in_force,
            limit_price=body.limit_price,
        )
        return {"order": order}
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Alpaca Paper order failed: {exc.response.text}",
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/movers")
async def get_live_movers(top: int = Query(10, ge=1, le=25)) -> dict:
    """Return top gainers, losers, and most active stocks from Alpaca."""
    try:
        return await fetch_market_movers(top=top)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/news")
async def get_live_news(
    symbols: Optional[str] = Query(None, description="Comma-separated tickers"),
    limit: int = Query(20, ge=1, le=50),
) -> dict:
    """Return recent Alpaca news articles for the requested or active watchlist symbols."""
    sym_list = (
        [s.strip().upper() for s in symbols.split(",") if s.strip()]
        if symbols
        else list(live_scanner.watchlist)
    )
    try:
        articles = await fetch_alpaca_news(sym_list, limit=limit)
        return {"symbols": sym_list, "articles": articles}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/bars/stock/{symbol}")
async def get_live_stock_bars(
    symbol: str,
    timeframe: str = Query("5Min"),
    limit: int = Query(78, ge=1, le=500),
) -> dict:
    """Return intraday stock bars from Alpaca."""
    try:
        bars = await fetch_stock_intraday_bars(symbol, timeframe=timeframe, limit=limit)
        return {"symbol": symbol.upper(), "timeframe": timeframe, "bars": bars}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/bars/option/{contract}")
async def get_live_option_bars(
    contract: str,
    timeframe: str = Query("5Min"),
    limit: int = Query(78, ge=1, le=500),
) -> dict:
    """Return intraday option contract bars from Alpaca."""
    try:
        bars = await fetch_option_intraday_bars(
            contract, timeframe=timeframe, limit=limit
        )
        return {"contract": contract.upper(), "timeframe": timeframe, "bars": bars}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/trades/option/{contract}")
async def get_live_option_trades(
    contract: str,
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    """Return recent trade-by-trade prints and block-vs-retail summary for an option contract."""
    try:
        return await fetch_option_trades(contract, limit=limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/corporate-actions")
async def get_live_corporate_actions(
    symbols: Optional[str] = Query(None, description="Comma-separated tickers"),
    limit: int = Query(30, ge=1, le=100),
) -> dict:
    """Return upcoming & recent dividends, splits, and mergers from Alpaca."""
    sym_list = (
        [s.strip().upper() for s in symbols.split(",") if s.strip()]
        if symbols
        else list(live_scanner.watchlist)
    )
    try:
        actions = await fetch_corporate_actions(sym_list, limit=limit)
        return {"symbols": sym_list, "actions": actions}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/signals")
def get_live_signals(limit: int = Query(50, ge=1, le=200)) -> dict:
    """Return logged UOA signals and their +15m/+1h/+1d accountability win rates."""
    return list_uoa_signals(limit=limit)


@router.get("/live/auctions")
async def get_live_auctions(
    symbols: Optional[str] = Query(None, description="Comma-separated tickers"),
    limit: int = Query(30, ge=1, le=100),
) -> dict:
    """Return recent opening & closing stock auction prints from Alpaca."""
    sym_list = (
        [s.strip().upper() for s in symbols.split(",") if s.strip()]
        if symbols
        else list(live_scanner.watchlist)
    )
    try:
        rows = await fetch_stock_auctions(sym_list, limit=limit)
        return {"symbols": sym_list, "rows": rows}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/profile/{symbol}")
async def get_live_hourly_profile(
    symbol: str,
    days: int = Query(180, ge=10, le=365),
) -> dict:
    """Return hour-of-day (ET) volatility, return, and volume profile from Alpaca 1h bars."""
    try:
        bars = await fetch_stock_intraday_bars(
            symbol, timeframe="1Hour", limit=1000, days=days
        )
        profile = compute_hourly_profile(bars)
        return {"symbol": symbol.upper(), "days": days, **profile}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/volume-curve/{symbol}")
async def get_live_volume_curve(
    symbol: str,
    days: int = Query(21, ge=3, le=60),
) -> dict:
    """Return 5-minute cumulative volume curve (today vs historical average)."""
    try:
        bars = await fetch_stock_intraday_bars(
            symbol, timeframe="5Min", limit=1000, days=days
        )
        curve = compute_cumulative_volume_curve(bars)
        return {"symbol": symbol.upper(), "days": days, **curve}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/historical/{symbol}")
async def get_live_historical_analytics(
    symbol: str,
    years: int = Query(5, ge=1, le=10),
    benchmark: str = Query("SPY"),
    start: Optional[str] = Query(None),
    end: Optional[str] = Query(None),
) -> dict:
    """Return multi-year equity/drawdown curve, monthly seasonality heatmap, weekday stats, and return distribution."""
    import asyncio

    sym = symbol.strip().upper()
    bench = benchmark.strip().upper()
    try:
        if bench and bench != sym:
            bars, bench_bars = await asyncio.gather(
                fetch_stock_daily_bars(sym, years=years, start=start, end=end),
                fetch_stock_daily_bars(bench, years=years, start=start, end=end),
            )
        else:
            bars = await fetch_stock_daily_bars(sym, years=years, start=start, end=end)
            bench_bars = []
        analytics = compute_historical_analytics(bars, benchmark_bars=bench_bars)
        return {"symbol": sym, "benchmark": bench, "years": years, **analytics}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/live/ticks/{symbol}")
async def get_live_stock_ticks(
    symbol: str,
    limit: int = Query(300, ge=20, le=1000),
    date: Optional[str] = Query(None),
    start_time: Optional[str] = Query(None),
    end_time: Optional[str] = Query(None),
    min_size: int = Query(1, ge=1, le=10000),
) -> dict:
    """Return tick-by-tick trades, NBBO quotes, and microstructure stats from Alpaca."""
    sym = symbol.strip().upper()
    try:
        raw = await fetch_stock_ticks(
            sym,
            limit=limit,
            date_str=date,
            start_time=start_time,
            end_time=end_time,
        )
        stats = summarize_tick_microstructure(
            raw["trades"], raw["quotes"], min_size=min_size
        )
        return {"symbol": sym, **stats}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.websocket("/live/ws")
async def live_scanner_ws(websocket: WebSocket) -> None:
    """Stream real-time equity quotes and periodic options UOA/arbitrage updates."""
    await live_scanner.connect(websocket)
    try:
        while True:
            msg = await websocket.receive_json()
            if isinstance(msg, dict):
                action = msg.get("action")
                if action == "set_watchlist" and isinstance(msg.get("symbols"), list):
                    live_scanner.set_watchlist([str(s) for s in msg["symbols"]])
                    await live_scanner.run_scan()
                elif action == "scan":
                    await live_scanner.run_scan()
    except WebSocketDisconnect:
        await live_scanner.disconnect(websocket)
    except Exception:
        await live_scanner.disconnect(websocket)
