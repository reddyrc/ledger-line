"""Historical valuation series: PE, PB, PS, market cap from OHLCV + EDGAR."""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd

from finance_app.db import (
    load_earnings_events,
    load_fundamentals,
    load_ohlcv,
    upsert_earnings_events,
)
from finance_app.ingest.edgar import ingest_fundamentals
from finance_app.metrics.multiples_history import history_bounds, method_note, multiples_from_prices
from finance_app.ingest.earnings import (
    earnings_frame_to_rows,
    fetch_earnings_events_with_fallback,
)

FILING_FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A"}

# Index proxies used for post-earnings benchmark returns:
# SPY = S&P 500, DIA = Dow Jones Industrial Average, QQQ = Nasdaq-100.
INDEX_BENCHMARKS = ("SPY", "DIA", "QQQ")


def compute_valuation_history(
    ticker: str,
    start: Optional[str] = None,
    end: Optional[str] = None,
    refresh: bool = False,
    refresh_earnings: bool = False,
    earnings_primary: Optional[str] = None,
    basis: str = "release",
) -> dict[str, Any]:
    """
    Daily PE / PB / PS / market-cap series plus the EPS/post-earnings list.

    Multiples come from `multiples_history` (TTM via year-to-date math, first-reported
    figures, split-adjusted). `basis` says when a quarter's figures start counting:
    "release" (trading day after the earnings release; no look-ahead) or "period"
    (its quarter-end date).
    """
    ticker = ticker.upper()
    existing = load_fundamentals(ticker)
    data_refreshed = refresh or existing.empty
    if refresh_earnings or data_refreshed:
        try:
            ingest_fundamentals(ticker)
        except Exception:
            pass  # the EPS list below just uses what is cached

    full = load_ohlcv(ticker)
    if full.empty:
        return {
            "symbol": ticker,
            "error": "No price data available",
            "summary": {},
            "series": [],
            "earnings": [],
        }

    fund = load_fundamentals(ticker, concepts=["EPS"])

    report_events = load_earnings_events(ticker)
    if data_refreshed or refresh_earnings:
        try:
            fetched_events, _source = fetch_earnings_events_with_fallback(
                ticker, earnings_primary=earnings_primary
            )
            rows = earnings_frame_to_rows(fetched_events)
            if rows:
                upsert_earnings_events(ticker, rows)
                report_events = load_earnings_events(ticker)
        except Exception:
            # Earnings returns remain unavailable rather than using a false date.
            pass

    win_start, win_end = history_bounds(full, start, end)
    mult = multiples_from_prices(ticker, full, win_start, win_end, basis=basis)
    if mult.get("error"):
        return {
            "symbol": ticker,
            "error": mult["error"],
            "summary": {},
            "series": [],
            "earnings": [],
        }

    prices_full = full.copy()
    prices_full["date"] = pd.to_datetime(prices_full["date"])
    prices_full = prices_full.sort_values("date")
    full_col = (
        "adj_close"
        if "adj_close" in prices_full.columns and prices_full["adj_close"].notna().any()
        else "close"
    )
    prices_full["price"] = prices_full[full_col].astype(float)

    benchmark_prices = _benchmark_price_frames(ticker)
    earnings = (
        _earnings_series(
            fund,
            prices=prices_full[["date", "price"]],
            report_events=report_events,
            start=start,
            end=end,
            benchmark_prices=benchmark_prices,
        )
        if not fund.empty
        else []
    )
    earnings = _with_q4_eps(earnings, mult.get("reports") or [])

    merged = pd.DataFrame(mult["rows"])
    if merged.empty or merged[["pe", "pb", "ps", "market_cap"]].isna().all().all():
        warning = next(iter(mult.get("warnings") or []), "No fundamental data available")
        return {
            "symbol": ticker,
            "error": warning,
            "summary": {},
            "series": [],
            "earnings": earnings,
        }
    merged["date"] = pd.to_datetime(merged["date"])
    merged = merged.rename(columns={"close": "price"})

    series_rows: list[dict[str, Any]] = [
        {
            "date": r["date"].strftime("%Y-%m-%d"),
            "price": _round(r["price"]),
            "pe": _round(r["pe"]),
            "pb": _round(r["pb"]),
            "ps": _round(r["ps"]),
            "market_cap": _round(r["market_cap"]),
        }
        for _, r in merged.iterrows()
    ]

    return {
        "symbol": ticker,
        "basis": basis,
        "summary": _summary_stats(merged),
        "series": series_rows,
        "earnings": earnings,
        "benchmarks": list(benchmark_prices.keys()),
        "warnings": mult.get("warnings", []),
        "disclaimer": method_note(basis)
        + " Market cap uses diluted weighted-average shares (net income ÷ EPS when "
        "only per-class counts are filed).",
    }


def _with_q4_eps(
    earnings: list[dict[str, Any]], reports: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """10-Ks give EPS for the full year only; show the fourth quarter alone (FY − 9 months)."""
    q4 = {r["period_end"]: r["quarter_eps"] for r in reports if r.get("quarter_eps") is not None}
    out = []
    for e in earnings:
        annual = e.get("fp") == "FY" or str(e.get("form") or "").startswith("10-K")
        if annual and e.get("date") in q4:
            e = {**e, "eps": _round(q4[e["date"]]), "fp": "Q4"}
        out.append(e)
    return out


def _concept_frame(fund: pd.DataFrame, concept: str) -> pd.DataFrame:
    g = fund[fund["concept"] == concept].copy()
    cols = ["end_date", "value", "form", "fy", "fp", "filed"]
    empty = pd.DataFrame(columns=cols)
    if g.empty:
        return empty
    g["end_date"] = pd.to_datetime(g["end_date"])
    if "filed" not in g.columns:
        g["filed"] = None
    # Prefer standard filings
    g = g[g["form"].isin(FILING_FORMS) | g["form"].isna()]
    if g.empty:
        g = fund[fund["concept"] == concept].copy()
        g["end_date"] = pd.to_datetime(g["end_date"])
        if "filed" not in g.columns:
            g["filed"] = None
    g = g.sort_values(["end_date", "form"])
    g = g.drop_duplicates(subset=["end_date"], keep="last")
    for c in cols:
        if c not in g.columns:
            g[c] = None
    return g[cols].reset_index(drop=True)


def _forward_returns(
    prices: pd.DataFrame,
    event_date: pd.Timestamp,
) -> dict[str, Optional[float]]:
    """
    Return from last close before event_date to the Nth trading day after that
    baseline close. Horizons: 1d, 3d, 5d, 1m (21 trading days).
    """
    empty = {"ret_1d": None, "ret_3d": None, "ret_5d": None, "ret_1m": None}
    if prices is None or prices.empty or pd.isna(event_date):
        return empty
    px = prices.sort_values("date").reset_index(drop=True).copy()
    px["date"] = pd.to_datetime(px["date"]).dt.normalize()
    event_date = pd.Timestamp(event_date)
    event_day = event_date.normalize()

    # Yahoo timestamps are New York local time. Before-market reports use the
    # previous close; reports at noon or later use that day's close as baseline.
    if event_date.hour < 12:
        before = px[px["date"] < event_day]
    else:
        before = px[px["date"] <= event_day]
    if before.empty:
        return empty
    base_idx = int(before.index[-1])
    base_price = float(before.iloc[-1]["price"])
    if base_price == 0 or np.isnan(base_price):
        return empty

    def ret_at(n: int) -> Optional[float]:
        j = base_idx + n
        if j >= len(px):
            return None
        p = float(px.iloc[j]["price"])
        if np.isnan(p):
            return None
        return _round((p / base_price) - 1.0)

    return {
        "ret_1d": ret_at(1),
        "ret_3d": ret_at(3),
        "ret_5d": ret_at(5),
        "ret_1m": ret_at(21),
    }


def _benchmark_price_frames(ticker: str) -> dict[str, pd.DataFrame]:
    """
    Daily close series for each index proxy (SPY/DIA/QQQ) available locally.

    Reads only the local cache — the valuation history service prefetches
    these, so this avoids network calls inside metric computation.
    """
    frames: dict[str, pd.DataFrame] = {}
    for sym in INDEX_BENCHMARKS:
        if ticker.upper() == sym:
            continue
        try:
            bench = load_ohlcv(sym)
        except Exception:
            continue
        if bench is None or bench.empty:
            continue
        bench = bench.copy()
        bench["date"] = pd.to_datetime(bench["date"])
        bench = bench.sort_values("date")
        col = (
            "adj_close"
            if "adj_close" in bench.columns and bench["adj_close"].notna().any()
            else "close"
        )
        bench["price"] = bench[col].astype(float)
        frames[sym] = bench[["date", "price"]]
    return frames


def _earnings_series(
    fund: pd.DataFrame,
    prices: Optional[pd.DataFrame] = None,
    report_events: Optional[pd.DataFrame] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    benchmark_prices: Optional[dict[str, pd.DataFrame]] = None,
) -> list[dict[str, Any]]:
    eps = _concept_frame(fund, "EPS")
    if eps.empty:
        return []
    if start:
        eps = eps[eps["end_date"] >= pd.to_datetime(start)]
    if end:
        eps = eps[eps["end_date"] <= pd.to_datetime(end)]
    reports = (
        report_events.dropna(subset=["report_datetime"])
        .sort_values("report_datetime")
        .reset_index(drop=True)
        if report_events is not None and not report_events.empty
        else pd.DataFrame()
    )
    out = []
    for _, r in eps.iterrows():
        filed_raw = r.get("filed")
        filed_str = None
        if pd.notna(filed_raw) and str(filed_raw).strip():
            try:
                filed_str = pd.to_datetime(filed_raw).strftime("%Y-%m-%d")
            except (TypeError, ValueError):
                filed_str = None

        period_end = pd.Timestamp(r["end_date"])
        report_datetime = None
        if not reports.empty:
            candidates = reports[
                (reports["report_datetime"] > period_end)
                & (reports["report_datetime"] <= period_end + pd.Timedelta(days=120))
            ]
            if not candidates.empty:
                report_datetime = pd.Timestamp(candidates.iloc[0]["report_datetime"])

        rets = (
            _forward_returns(prices, report_datetime)
            if prices is not None and report_datetime is not None
            else {
            "ret_1d": None,
            "ret_3d": None,
            "ret_5d": None,
            "ret_1m": None,
            }
        )

        index_returns: dict[str, dict[str, Optional[float]]] = {}
        if benchmark_prices and report_datetime is not None:
            for sym, frame in benchmark_prices.items():
                index_returns[sym] = _forward_returns(frame, report_datetime)

        out.append(
            {
                "date": r["end_date"].strftime("%Y-%m-%d"),
                "eps": _round(float(r["value"])),
                "form": r["form"],
                "fy": int(r["fy"]) if pd.notna(r.get("fy")) else None,
                "fp": r["fp"] if pd.notna(r.get("fp")) else None,
                "filed": filed_str,
                "report_datetime": (
                    report_datetime.isoformat() if report_datetime is not None else None
                ),
                "report_date": (
                    report_datetime.strftime("%Y-%m-%d")
                    if report_datetime is not None
                    else None
                ),
                "anchor": "report_date" if report_datetime is not None else None,
                **rets,
                "index_returns": index_returns or None,
            }
        )
    return out


def _summary_stats(merged: pd.DataFrame) -> dict[str, Any]:
    def stats(col: str) -> dict[str, Optional[float]]:
        s = merged[col].replace([np.inf, -np.inf], np.nan).dropna()
        # Drop extreme PE outliers (>|500|) from avg/median for usability
        if col == "pe":
            s = s[(s > -500) & (s < 500)]
        if s.empty:
            return {"avg": None, "median": None, "latest": None, "count": 0}
        return {
            "avg": _round(float(s.mean())),
            "median": _round(float(s.median())),
            "latest": _round(float(s.iloc[-1])),
            "count": int(len(s)),
        }

    return {
        "pe": stats("pe"),
        "pb": stats("pb"),
        "ps": stats("ps"),
        "market_cap": stats("market_cap"),
        "bars": int(len(merged)),
        "start": merged["date"].min().strftime("%Y-%m-%d") if len(merged) else None,
        "end": merged["date"].max().strftime("%Y-%m-%d") if len(merged) else None,
    }


def _round(v: Any, nd: int = 6) -> Optional[float]:
    if v is None:
        return None
    try:
        fv = float(v)
        if np.isnan(fv) or np.isinf(fv):
            return None
        return round(fv, nd)
    except (TypeError, ValueError):
        return None
