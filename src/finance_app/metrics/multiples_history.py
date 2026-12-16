"""Point-in-time valuation multiples: P/E, P/S, P/B and P/FCF.

Each day's multiple divides that day's (split-adjusted, not dividend-adjusted) close by
the fundamentals the market had actually seen by then:

* Facts come from SEC EDGAR ``companyfacts`` with their start/end dates, filing date and
  accession, so three-month and year-to-date figures for the same period end stay apart,
  and each value is the one *first* reported (later restatements are ignored).
* Trailing-twelve-month figures (EPS, revenue, free cash flow) are the latest fiscal year
  plus this year's year-to-date minus last year's year-to-date.
* A quarter starts counting on the first trading day after its earnings release
  (8-K Item 2.02, else the cached earnings calendar, else the 10-Q/10-K filing date). If the
  earnings calendar says the release came before the open, it counts the same day.
* Stock splits are applied to prices, EPS and share counts so everything is on one basis.
* Share count is the quarter's diluted weighted-average shares (net income ÷ EPS when only
  per-class counts are filed), so market cap (and P/S, P/B, P/FCF) is price × diluted shares.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from typing import Any, Callable, Optional

import pandas as pd

from finance_app.config import get_settings
from finance_app.db import load_earnings_events, load_ohlcv
from finance_app.ingest import get_or_fetch_ohlcv
from finance_app.ingest.edgar import _headers, fetch_ticker_cik_map
from finance_app.ingest.http import get_shared_client, get_with_retry

COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/{name}"
REPORT_FORMS = frozenset({"10-Q", "10-K", "10-Q/A", "10-K/A", "10-KT", "10-QT"})
RAW_CLOSE_SOURCES = frozenset({"tiingo"})  # sources whose `close` is not split-adjusted
DAY = dt.timedelta(days=1)

# name -> (us-gaap tags, unit, kind). Flows have a start date; instants don't.
CONCEPTS: dict[str, tuple[tuple[str, ...], str, str]] = {
    # Later tags only fill periods the earlier ones don't cover (same filing: first tag wins).
    # Some filers (MNST, WEC, VRSN in 2026) tag EPS only as continuing-operations EPS.
    "eps": (
        (
            "EarningsPerShareDiluted",
            "EarningsPerShareBasicAndDiluted",
            "IncomeLossFromContinuingOperationsPerDilutedShare",
        ),
        "USD/shares",
        "flow",
    ),
    "revenue": (
        (
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
            "SalesRevenueNet",
            "SalesRevenueGoodsNet",
            "RevenuesNetOfInterestExpense",  # banks
        ),
        "USD",
        "flow",
    ),
    "equity": (
        ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
        "USD",
        "instant",
    ),
    "ocf": (
        ("NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
        "USD",
        "flow",
    ),
    "capex": (("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"), "USD", "flow"),
    "net_income": (
        (
            "NetIncomeLoss",
            "NetIncomeLossAvailableToCommonStockholdersDiluted",
            "NetIncomeLossAvailableToCommonStockholdersBasic",
        ),
        "USD",
        "flow",
    ),
    # Used by the fundamentals panel's margins and ROIC (trailing twelve months).
    "gross_profit": (("GrossProfit",), "USD", "flow"),
    "operating_income": (("OperatingIncomeLoss",), "USD", "flow"),
    "income_tax": (("IncomeTaxExpenseBenefit",), "USD", "flow"),
    "pretax_income": (
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        ),
        "USD",
        "flow",
    ),
    "shares": (
        (
            "WeightedAverageNumberOfDilutedSharesOutstanding",
            "WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
            "WeightedAverageNumberOfSharesOutstandingBasic",
        ),
        "shares",
        "flow",
    ),
}

METRICS = ("pe", "ps", "pb", "pfcf")
TTM_EXTRAS = ("net_income", "gross_profit", "operating_income", "income_tax", "pretax_income")
# When a quarter's figures start counting: its earnings release, or its period end.
BASES = ("release", "period")
# Heavy filers (banks issuing structured notes) spread their filing index over hundreds of
# monthly pages; past this many, older quarters fall back to other release dates.
MAX_EXTRA_SUBMISSION_PAGES = 4

_SEC_TTL = 6 * 3600
_MAP_TTL = 24 * 3600
_cache: dict[str, tuple[float, Any]] = {}
_cache_lock = threading.Lock()


def _cached(key: str, ttl: float, fn: Callable[[], Any]) -> Any:
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def _sec_json(url: str) -> Optional[dict]:
    resp = get_with_retry(get_shared_client(60.0), url, headers=_headers("data.sec.gov"))
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


# --------------------------------------------------------------------------- SEC data


def cik_for(ticker: str) -> Optional[str]:
    mapping = _cached("cik-map", _MAP_TTL, lambda: fetch_ticker_cik_map(get_shared_client(30.0)))
    t = ticker.upper()
    return mapping.get(t) or mapping.get(t.replace(".", "-")) or mapping.get(t.replace("-", "."))


def extract_facts(companyfacts: dict) -> dict[str, dict[tuple[Optional[str], str], dict]]:
    """For each concept: first-reported facts keyed by (start, end); start is None for instants."""
    gaap = ((companyfacts or {}).get("facts") or {}).get("us-gaap") or {}
    out: dict[str, dict[tuple[Optional[str], str], dict]] = {}
    for name, (tags, unit, kind) in CONCEPTS.items():
        merged: dict[tuple[Optional[str], str], dict] = {}
        for tag in tags:
            for f in ((gaap.get(tag) or {}).get("units") or {}).get(unit) or []:
                if f.get("form") not in REPORT_FORMS or f.get("val") is None or not f.get("end"):
                    continue
                start = f.get("start") if kind == "flow" else None
                if kind == "flow" and not start:
                    continue
                key = (start, f["end"])
                if key not in merged or f["filed"] < merged[key]["filed"]:
                    merged[key] = {**f, "start": start, "tag": tag}
        out[name] = merged
    return out


def forget(symbol: str) -> None:
    """Drop cached SEC data and splits for one ticker so the next load re-downloads."""
    try:
        cik = cik_for(symbol)
    except Exception:
        cik = None
    with _cache_lock:
        for key in list(_cache):
            if (cik and cik in key) or key == f"splits:{symbol.upper()}":
                del _cache[key]


def fetch_facts(cik: str) -> dict[str, dict[tuple[Optional[str], str], dict]]:
    return _cached(
        f"facts:{cik}", _SEC_TTL, lambda: extract_facts(_sec_json(COMPANY_FACTS_URL.format(cik=cik.zfill(10))) or {})
    )


def fetch_release_dates(cik: str, since: dt.date) -> list[dt.date]:
    """Filing dates of 8-K Item 2.02 (results of operations) reports since `since`."""

    def load() -> list[dt.date]:
        sub = _sec_json(SUBMISSIONS_URL.format(name=f"CIK{cik.zfill(10)}.json")) or {}
        filings = sub.get("filings") or {}
        pages = [filings.get("recent") or {}]
        extra = [f["name"] for f in filings.get("files") or [] if str(f.get("filingTo") or "9999") >= since.isoformat()]
        if extra:
            with ThreadPoolExecutor(max_workers=4) as pool:
                more = pool.map(lambda n: _sec_json(SUBMISSIONS_URL.format(name=n)), extra[:MAX_EXTRA_SUBMISSION_PAGES])
                pages.extend(m for m in more if m)
        out: set[dt.date] = set()
        for page in pages:
            for form, filed, items in zip(page.get("form", []), page.get("filingDate", []), page.get("items", [])):
                if form in ("8-K", "8-K/A") and "2.02" in str(items or ""):
                    out.add(dt.date.fromisoformat(filed))
        return sorted(out)

    return _cached(f"rel:{cik}:{since.year}", _SEC_TTL, load)


# --------------------------------------------------------------------------- splits


def _snap_ratio(raw: float) -> Optional[float]:
    """Simplest split ratio (10, 3/2, 5/4, 1/10 ...) within 3% of `raw`, else None."""
    if raw <= 0:
        return None
    if raw < 1:
        inv = _snap_ratio(1 / raw)
        return 1 / inv if inv else None
    for den in (1, 2, 3, 4):
        num = round(raw * den)
        if num <= den or num > 200 * den:
            continue
        ratio = float(Fraction(num, den))
        if abs(ratio - raw) / raw <= 0.03:
            return ratio
    return None


def detect_splits(prices: pd.DataFrame) -> list[tuple[dt.date, float]]:
    """Find splits in a raw (unadjusted) close series using its split+dividend adjusted twin.

    close/adj_close only moves by a few percent on dividend days; a split moves it by the
    split ratio. Returns (first trading day on the new basis, ratio), e.g. 10.0 for 10-for-1.
    """
    df = prices.dropna(subset=["close", "adj_close"]).sort_values("date")
    df = df[(df["close"] > 0) & (df["adj_close"] > 0)]
    k = (df["close"] / df["adj_close"]).to_numpy()
    dates = pd.to_datetime(df["date"]).dt.date.to_numpy()
    out: list[tuple[dt.date, float]] = []
    for i in range(1, len(k)):
        step = k[i - 1] / k[i]
        if 0.85 <= step <= 1.18:
            continue
        ratio = _snap_ratio(step)
        if ratio:
            out.append((dates[i], ratio))
    return out


def yahoo_splits(ticker: str) -> list[tuple[dt.date, float]]:
    """Split history from yfinance (used when the cached closes are already split-adjusted)."""

    def load() -> list[tuple[dt.date, float]]:
        import yfinance as yf

        s = yf.Ticker(ticker).splits
        return [(pd.Timestamp(d).date(), float(r)) for d, r in s.items() if r and float(r) != 1.0]

    return _cached(f"splits:{ticker}", _MAP_TTL, load)


def factor_after(splits: list[tuple[dt.date, float]], day: dt.date) -> float:
    """How many of today's shares one share on `day` became (product of later splits)."""
    f = 1.0
    for d, r in splits:
        if d > day:
            f *= r
    return f


# --------------------------------------------------------------------------- fundamentals


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s[:10])


def _years_back(day: dt.date, n: int = 1) -> dt.date:
    try:
        return day.replace(year=day.year - n)
    except ValueError:  # Feb 29
        return day.replace(year=day.year - n, day=28)


class _Series:
    """First-reported facts for one concept, on today's share basis."""

    def __init__(self, facts: dict, splits: list[tuple[dt.date, float]], per_share: int = 0) -> None:
        # per_share: -1 divides by later splits (EPS), +1 multiplies (share counts), 0 leaves as is (USD)
        self.items = []
        for (s, e), f in facts.items():
            filed = _d(f["filed"])
            val = float(f["val"])
            if per_share:
                val = val * factor_after(splits, filed) ** per_share
            self.items.append(
                {"start": _d(s) if s else None, "end": _d(e), "val": val, "filed": filed,
                 "accn": f.get("accn"), "fy": f.get("fy"), "fp": f.get("fp"), "form": f.get("form")}
            )

    def find(self, end: dt.date, lo: int, hi: int, start: Optional[dt.date] = None, tol: int = 8) -> Optional[dict]:
        best = None
        for v in self.items:
            if v["start"] is None:
                continue
            n = (v["end"] - v["start"]).days
            if abs((v["end"] - end).days) > tol or not lo <= n <= hi:
                continue
            if start is not None and abs((v["start"] - start).days) > tol:
                continue
            if best is None or abs((v["end"] - end).days) < abs((best["end"] - end).days):
                best = v
        return best

    def instant(self, end: dt.date, tol: int = 8) -> Optional[float]:
        hits = [v for v in self.items if v["start"] is None and abs((v["end"] - end).days) <= tol]
        return min(hits, key=lambda v: abs((v["end"] - end).days))["val"] if hits else None

    def shortest(self, end: dt.date) -> Optional[dict]:
        """Shortest-period fact ending at `end` (the quarter's own figure when reported)."""
        hits = [v for v in self.items if v["start"] is not None and abs((v["end"] - end).days) <= 8]
        return min(hits, key=lambda v: (v["end"] - v["start"]).days) if hits else None

    def latest(self, end: dt.date) -> Optional[float]:
        hit = self.shortest(end)
        return hit["val"] if hit else None

    def ttm(self, end: dt.date) -> tuple[Optional[float], Optional[float]]:
        """(trailing twelve months, the quarter alone) for the period ending `end`."""
        fy = self.find(end, 350, 380)
        if fy:
            nine = self.find(end - dt.timedelta(days=91), 250, 290, start=fy["start"], tol=12)
            return fy["val"], (fy["val"] - nine["val"]) if nine else None
        ytds = [v for v in self.items if v["start"] and abs((v["end"] - end).days) <= 8 and 80 <= (v["end"] - v["start"]).days <= 300]
        if not ytds:
            return None, None
        ytd = max(ytds, key=lambda v: (v["end"] - v["start"]).days)
        q = self.find(end, 80, 100)
        q_val = q["val"] if q else None
        span = (ytd["end"] - ytd["start"]).days
        prior_fy = self.find(ytd["start"] - DAY, 350, 380)
        prior_ytd = self.find(_years_back(end), span - 15, span + 15, start=_years_back(ytd["start"]))
        if prior_fy and prior_ytd:
            return ytd["val"] + prior_fy["val"] - prior_ytd["val"], q_val
        # Fallback: add up the last four standalone quarters.
        total, e = 0.0, end
        for _ in range(4):
            qv = self.find(e, 80, 100)
            if qv is not None:
                total += qv["val"]
                e = qv["start"] - DAY
                continue
            fyv = self.find(e, 350, 380)
            nine = fyv and self.find(e - dt.timedelta(days=91), 250, 290, start=fyv["start"], tol=12)
            if not nine:
                return None, q_val
            total += fyv["val"] - nine["val"]
            e = nine["end"] - dt.timedelta(days=91)
        return total, q_val


def build_reports(
    facts: dict[str, dict],
    splits: list[tuple[dt.date, float]],
    releases: list[dt.date],
    calendar: tuple[dt.date, ...] = (),
) -> list[dict[str, Any]]:
    """One entry per 10-Q/10-K: its period, when the market first saw it, and its fundamentals."""
    series = {
        name: _Series(facts.get(name) or {}, splits, per_share={"eps": -1, "shares": 1}.get(name, 0))
        for name in CONCEPTS
    }

    # Group every fact by filing; a filing's period is the latest end date it reports.
    filings: dict[str, dict] = {}
    for s in series.values():
        for v in s.items:
            if not v["accn"]:
                continue
            g = filings.setdefault(v["accn"], {"filed": v["filed"], "end": v["end"], "fy": v["fy"], "fp": v["fp"], "form": v["form"]})
            g["filed"] = min(g["filed"], v["filed"])
            g["end"] = max(g["end"], v["end"])
    by_period: dict[dt.date, dict] = {}
    for g in filings.values():
        if g["end"] not in by_period or g["filed"] < by_period[g["end"]]["filed"]:
            by_period[g["end"]] = g

    reports = []
    for end, g in sorted(by_period.items()):
        eps, eps_q = series["eps"].ttm(end)
        revenue, _ = series["revenue"].ttm(end)
        ocf, _ = series["ocf"].ttm(end)
        capex, _ = series["capex"].ttm(end)
        extra = {f"ttm_{k}": series[k].ttm(end)[0] for k in TTM_EXTRAS}
        equity = series["equity"].instant(end)
        shares = series["shares"].latest(end)
        if shares is None:
            # Multi-class filers (e.g. Alphabet) report share counts per class only;
            # net income ÷ EPS for the same period gives the total.
            e = series["eps"].shortest(end)
            ni = e and series["net_income"].find(e["end"], (e["end"] - e["start"]).days - 3,
                                                 (e["end"] - e["start"]).days + 3, start=e["start"], tol=3)
            if e and ni and e["val"] and ni["val"] / e["val"] > 0:
                shares = ni["val"] / e["val"]
        if eps is None and extra.get("ttm_net_income") is not None and shares:
            # Some filers (e.g. Airbnb) tag EPS only per share class; 12-month net income
            # over the quarter's diluted shares is a close stand-in.
            eps = extra["ttm_net_income"] / shares
        if all(v is None for v in (eps, revenue, equity)):
            continue
        # The first earnings 8-K after the period closed (some 10-Ks follow weeks later),
        # else the earnings calendar's date, else the filing date itself.
        in_window = lambda d: end < d <= g["filed"] and (g["filed"] - d).days <= 75  # noqa: E731
        rel = [r for r in releases if in_window(r)]
        cal = [r for r in calendar if in_window(r)]
        release, source = (min(rel), "8-K") if rel else (min(cal), "calendar") if cal else (g["filed"], str(g["form"]))
        fp = str(g["fp"] or "")
        reports.append(
            {
                "label": f"{'Q4' if fp == 'FY' else fp} FY{g['fy']}" if g["fy"] else end.isoformat(),
                "period_end": end,
                "filed": g["filed"],
                "release": release,
                "release_source": source,
                "quarter_eps": eps_q,
                "ttm_eps": eps,
                "ttm_revenue": revenue,
                "ttm_fcf": (ocf - capex) if ocf is not None and capex is not None else None,
                "equity": equity,
                "shares": shares,
                "ttm_ocf": ocf,
                "ttm_capex": capex,
                **extra,
            }
        )
    return sorted(reports, key=lambda r: r["release"])


def ttm_snapshot(
    facts: dict[str, dict], splits: list[tuple[dt.date, float]] = ()
) -> Optional[dict[str, Any]]:
    """Trailing-twelve-month figures as of the latest 10-Q/10-K (for screens and ratios)."""
    reports = build_reports(facts, list(splits), [])
    if not reports:
        return None
    latest = max(reports, key=lambda r: r["period_end"])
    out = {k: v for k, v in latest.items() if k not in ("release", "release_source")}
    out["period_end"] = latest["period_end"].isoformat()
    out["filed"] = latest["filed"].isoformat()
    return out


def _calendar(symbol: str) -> tuple[list[dt.date], set[dt.date]]:
    """Cached earnings-calendar dates, and the ones that came before the open."""
    try:
        ev = load_earnings_events(symbol)
    except Exception:
        return [], set()
    if ev is None or ev.empty or "report_datetime" not in ev:
        return [], set()
    days, before_open = set(), set()
    for ts in ev["report_datetime"].dropna():
        ts = pd.Timestamp(ts)
        days.add(ts.date())
        if (ts.hour, ts.minute) != (0, 0) and ts.hour < 12:
            before_open.add(ts.date())
    return sorted(days), before_open


def schedule(
    reports: list[dict[str, Any]],
    trading_days: list[dt.date],
    before_open: set[dt.date] = frozenset(),
    basis: str = "release",
) -> list[dict[str, Any]]:
    """Attach `effective`: the first trading day each report's figures count.

    basis="release": the first close that already reflected the report (no look-ahead).
    basis="period": the quarter-end date itself, so figures line up with the period they
    cover (hindsight view: uses numbers before they were published).
    """
    for r in reports:
        if basis == "period":
            r["effective"] = next((d for d in trading_days if d >= r["period_end"]), None)
            continue
        rel = r["release"]
        same_day = any(abs((rel - d).days) <= 1 for d in before_open)
        r["effective"] = next((d for d in trading_days if d > rel or (same_day and d == rel)), None)
    return reports


def _ratio(num: Optional[float], den: Optional[float]) -> Optional[float]:
    if num is None or den is None or den <= 0:
        return None
    return round(num / den, 2)


def daily_rows(prices: pd.DataFrame, reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """prices: columns date (date), close (split-adjusted). One row per trading day."""
    live = sorted((r for r in reports if r.get("effective")), key=lambda r: r["effective"])
    out, i, cur = [], 0, None
    for day, close in zip(prices["date"], prices["close"]):
        while i < len(live) and live[i]["effective"] <= day:
            cur = live[i]
            i += 1
        close = float(close)
        get = (lambda k: cur.get(k)) if cur else (lambda k: None)
        shares = get("shares")
        mcap = close * shares if shares else None
        out.append(
            {
                "date": day.isoformat(),
                "close": round(close, 4),
                "pe": _ratio(close, get("ttm_eps")),
                "ps": _ratio(mcap, get("ttm_revenue")),
                "pb": _ratio(mcap, get("equity")),
                "pfcf": _ratio(mcap, get("ttm_fcf")),
                "market_cap": None if mcap is None else round(mcap),
                "ttm_eps": None if get("ttm_eps") is None else round(get("ttm_eps"), 4),
                "as_of": cur["label"] if cur else None,
            }
        )
    return out


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for m in METRICS:
        vals = [(r["date"], r[m]) for r in rows if r[m] is not None]
        if not vals:
            out[m] = None
            continue
        nums = sorted(v for _, v in vals)
        lo = min(vals, key=lambda x: x[1])
        hi = max(vals, key=lambda x: x[1])
        mid = len(nums) // 2
        median = nums[mid] if len(nums) % 2 else (nums[mid - 1] + nums[mid]) / 2
        out[m] = {
            "first": vals[0][1], "latest": vals[-1][1], "median": round(median, 2),
            "low": lo[1], "low_date": lo[0], "high": hi[1], "high_date": hi[0],
        }
    return out


def _load_sec(symbol: str, start: dt.date) -> tuple[Optional[str], dict, list[dt.date]]:
    """(CIK, facts, earnings-release dates), with the two big downloads run in parallel."""
    cik = cik_for(symbol)
    if not cik:
        return None, {}, []
    with ThreadPoolExecutor(max_workers=2) as pool:
        facts_job = pool.submit(fetch_facts, cik)
        releases_job = pool.submit(fetch_release_dates, cik, start - dt.timedelta(days=500))
        return cik, facts_job.result(), releases_job.result()


def _timing_note(basis: str) -> str:
    if basis == "period":
        return (
            "A quarter counts from its quarter-end date (hindsight view: figures are used "
            "before they were published). "
        )
    return (
        "A quarter counts from the first trading day after its earnings release "
        "(8-K Item 2.02, else the earnings calendar, else the filing date); before-open "
        "releases count the same day. "
    )


def method_note(basis: str) -> str:
    return (
        "Multiples use the split-adjusted daily close and SEC 10-Q/10-K figures as first "
        "reported. " + _timing_note(basis) + "P/E uses trailing-12-month diluted EPS. P/S, "
        "P/B and P/FCF use market cap = price × the quarter's diluted weighted-average shares, "
        "against trailing-12-month revenue, book equity at quarter end, and trailing-12-month "
        "operating cash flow minus capex."
    )


def compute_multiples_history(
    symbol: str,
    start: str,
    end: str,
    *,
    basis: str = "release",
    force_refresh: bool = False,
    price_primary: Optional[str] = None,
) -> dict[str, Any]:
    """Fetch (or refresh) prices and SEC data, then build the daily multiples."""
    if basis not in BASES:
        raise ValueError(f"basis must be one of {', '.join(BASES)}")
    symbol = symbol.upper().strip()
    primary = price_primary or get_settings().price_primary_normalized

    # Prices and SEC filings don't depend on each other: fetch them side by side.
    # (Split history is only needed when closes come already split-adjusted, i.e. not Tiingo.)
    with ThreadPoolExecutor(max_workers=3) as pool:
        prices_job = pool.submit(
            get_or_fetch_ohlcv, symbol, start=start, force_refresh=force_refresh, price_primary=price_primary
        )
        sec_job = pool.submit(_load_sec, symbol, _d(start))
        splits_job = pool.submit(yahoo_splits, symbol) if primary not in RAW_CLOSE_SOURCES else None
        prices_job.result()
        sec_result = sec_job.exception() or sec_job.result()
    return multiples_from_prices(
        symbol,
        load_ohlcv(symbol),
        start,
        end,
        basis=basis,
        sec_result=sec_result,
        yahoo_split_fn=splits_job.result if splits_job else None,
    )


def multiples_from_prices(
    symbol: str,
    full: pd.DataFrame,
    start: str,
    end: str,
    *,
    basis: str = "release",
    sec_result: Any = None,
    yahoo_split_fn: Optional[Callable[[], list[tuple[dt.date, float]]]] = None,
) -> dict[str, Any]:
    """Daily multiples from an already-loaded OHLCV frame (no price fetching).

    `sec_result` is what `_load_sec` returned (or the exception it raised); when None the
    SEC data is loaded here.
    """
    if basis not in BASES:
        raise ValueError(f"basis must be one of {', '.join(BASES)}")
    symbol = symbol.upper().strip()
    start_d, end_d = _d(start), _d(end)
    out: dict[str, Any] = {
        "symbol": symbol,
        "basis": basis,
        "start": start,
        "end": end,
        "rows": [],
        "reports": [],
        "summary": {},
        "splits": [],
        "price_source": None,
        "warnings": [],
        "method": method_note(basis),
    }
    if full is None or full.empty:
        out["error"] = f"No price data for {symbol}"
        return out
    full = full.sort_values("date").reset_index(drop=True)
    full["day"] = pd.to_datetime(full["date"]).dt.date
    if "source" not in full:
        full["source"] = None
    out["price_source"] = ", ".join(sorted(set(full["source"].dropna().astype(str)))) or None

    raw_mask = full["source"].isin(RAW_CLOSE_SOURCES).to_numpy()
    splits: list[tuple[dt.date, float]] = []
    if raw_mask.any():
        splits = detect_splits(full[raw_mask])
    else:
        try:
            splits = yahoo_split_fn() if yahoo_split_fn else yahoo_splits(symbol)
        except Exception:
            out["warnings"].append("Couldn't check for stock splits; values before a split may be off.")
    out["splits"] = [{"date": d.isoformat(), "ratio": r} for d, r in splits]

    closes = full["close"].astype(float).to_numpy().copy()
    for idx in range(len(full)):
        if raw_mask[idx]:
            closes[idx] = closes[idx] / factor_after(splits, full["day"].iat[idx])
    window = pd.DataFrame({"date": full["day"], "close": closes})
    window = window[(window["date"] >= start_d) & (window["date"] <= end_d)].dropna()
    if window.empty:
        out["error"] = f"No prices for {symbol} between {start} and {end}"
        return out

    if sec_result is None:
        try:
            sec_result = _load_sec(symbol, start_d)
        except Exception as exc:
            sec_result = exc

    calendar_days, before_open = _calendar(symbol)
    reports: list[dict[str, Any]] = []
    if isinstance(sec_result, Exception):  # SEC unreachable or rate-limited: still show prices
        out["warnings"].append(
            f"Couldn't load fundamentals from SEC EDGAR ({type(sec_result).__name__}): price only."
        )
    else:
        cik, facts, releases = sec_result
        if not cik:
            out["warnings"].append(
                f"No SEC filer found for {symbol} (ETFs, funds and 20-F filers aren't covered): price only."
            )
        elif not any(facts.values()):
            out["cik"] = cik
            out["warnings"].append("No US-GAAP figures in this company's SEC filings: price only.")
        else:
            out["cik"] = cik
            reports = build_reports(facts, splits, releases, tuple(calendar_days))

    days = list(window["date"])
    schedule(reports, days, before_open, basis)
    rows = daily_rows(window, reports)
    out["rows"] = rows
    out["summary"] = _summary(rows)
    if reports and rows and rows[0]["as_of"] is None:
        out["warnings"].append("SEC filings don't reach back to the start of this period.")

    in_effect = [r for r in reports if r.get("effective") and r["effective"] <= days[0]][-1:]
    shown = in_effect + [r for r in reports if r.get("effective") and days[0] < r["effective"] <= days[-1]]

    def rnd(v: Optional[float], n: int = 4) -> Optional[float]:
        return None if v is None else round(v, n)

    out["reports"] = [
        {
            "label": r["label"],
            "period_end": r["period_end"].isoformat(),
            "release": r["release"].isoformat(),
            "release_source": r["release_source"],
            "effective": r["effective"].isoformat() if r.get("effective") and r["effective"] > days[0] else None,
            "quarter_eps": rnd(r["quarter_eps"]),
            "ttm_eps": rnd(r["ttm_eps"]),
            "ttm_revenue": rnd(r["ttm_revenue"], 0),
            "ttm_fcf": rnd(r["ttm_fcf"], 0),
            "equity": rnd(r["equity"], 0),
            "shares": rnd(r["shares"], 0),
        }
        for r in shown
    ]
    return out


def history_bounds(full: pd.DataFrame, start: Optional[str], end: Optional[str]) -> tuple[str, str]:
    """Fill open-ended start/end from the cached price history."""
    first = pd.to_datetime(full["date"]).min().date().isoformat() if not full.empty else "1990-01-01"
    return (start or first)[:10], (end or dt.date.today().isoformat())[:10]
