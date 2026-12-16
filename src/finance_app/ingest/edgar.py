from __future__ import annotations

import time
from typing import Optional

import httpx
import pandas as pd

from finance_app.config import get_settings
from finance_app.db import upsert_fundamentals

EDGAR_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

# Prefer these US-GAAP tags when building ratios / statements
CONCEPT_ALIASES: dict[str, list[str]] = {
    "Revenue": [
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "NetIncome": ["NetIncomeLoss"],
    "EPS": ["EarningsPerShareDiluted", "EarningsPerShareBasic"],
    "Assets": ["Assets"],
    "CurrentAssets": ["AssetsCurrent"],
    "Cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "ShortTermInvestments": [
        "ShortTermInvestments",
        "MarketableSecuritiesCurrent",
        "AvailableForSaleSecuritiesCurrent",
    ],
    "AccountsReceivable": [
        "AccountsReceivableNetCurrent",
        "AccountsReceivableNet",
        "ReceivablesNetCurrent",
    ],
    "Inventory": ["InventoryNet"],
    "PropertyPlantEquipment": [
        "PropertyPlantAndEquipmentNet",
    ],
    "Goodwill": ["Goodwill"],
    "IntangibleAssets": [
        "IntangibleAssetsNetExcludingGoodwill",
        "FiniteLivedIntangibleAssetsNet",
    ],
    "Equity": [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ],
    "CommonStock": ["CommonStockValue"],
    "RetainedEarnings": ["RetainedEarningsAccumulatedDeficit"],
    "Liabilities": ["Liabilities"],
    "CurrentLiabilities": ["LiabilitiesCurrent"],
    "AccountsPayable": ["AccountsPayableCurrent", "AccountsPayableAndAccruedLiabilitiesCurrent"],
    "ShortTermDebt": [
        "ShortTermBorrowings",
        "LongTermDebtCurrent",
        "DebtCurrent",
        "CommercialPaper",
    ],
    "LongTermDebt": [
        "LongTermDebt",
        "LongTermDebtNoncurrent",
        "LongTermDebtAndCapitalLeaseObligations",
        "LongTermDebtNoncurrentAndCapitalLeaseObligations",
    ],
    "GrossProfit": ["GrossProfit"],
    "OperatingIncome": ["OperatingIncomeLoss"],
    "OperatingCashFlow": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "CapEx": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
    ],
    "DividendsPaid": [
        "PaymentsOfDividends",
        "PaymentsOfDividendsCommonStock",
    ],
    "IncomeTax": ["IncomeTaxExpenseBenefit"],
    "PreTaxIncome": [
        "IncomeBeforeTax",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ],
    "Shares": [
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "WeightedAverageNumberOfSharesOutstandingDiluted",
        "CommonStockSharesOutstanding",
        "EntityCommonStockSharesOutstanding",
        "WeightedAverageNumberOfSharesOutstandingBasic",
    ],
}


def _headers(host: str = "www.sec.gov") -> dict[str, str]:
    # SEC fair-use: identify the app + contact email; Accept-Encoding helps avoid 403s.
    return {
        "User-Agent": get_settings().sec_user_agent,
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
        "Host": host,
    }


def fetch_ticker_cik_map(client: Optional[httpx.Client] = None) -> dict[str, str]:
    """Return {TICKER: zero-padded CIK}."""
    owns = client is None
    client = client or httpx.Client(timeout=60.0, headers=_headers("www.sec.gov"))
    try:
        resp = client.get(EDGAR_TICKERS_URL, headers=_headers("www.sec.gov"))
        resp.raise_for_status()
        data = resp.json()
    finally:
        if owns:
            client.close()

    mapping: dict[str, str] = {}
    for item in data.values():
        ticker = str(item.get("ticker", "")).upper()
        cik = str(item.get("cik_str", "")).zfill(10)
        if ticker and cik:
            mapping[ticker] = cik
    return mapping


def resolve_cik(ticker: str, mapping: Optional[dict[str, str]] = None) -> Optional[str]:
    mapping = mapping or fetch_ticker_cik_map()
    return mapping.get(ticker.upper())


def fetch_company_facts(cik: str, client: Optional[httpx.Client] = None) -> dict:
    owns = client is None
    client = client or httpx.Client(timeout=60.0, headers=_headers("data.sec.gov"))
    try:
        url = COMPANY_FACTS_URL.format(cik=cik.zfill(10))
        resp = client.get(url, headers=_headers("data.sec.gov"))
        resp.raise_for_status()
        return resp.json()
    finally:
        if owns:
            client.close()


def parse_company_facts(
    facts: dict,
    ticker: str,
    concepts: Optional[list[str]] = None,
) -> list[tuple]:
    """
    Flatten companyfacts JSON into DB rows:
    (cik, ticker, concept, end_date, value, unit, form, fy, fp, filed)
    """
    cik = str(facts.get("cik", "")).zfill(10)
    us_gaap = facts.get("facts", {}).get("us-gaap", {})
    wanted = set(concepts) if concepts else set(CONCEPT_ALIASES.keys())

    # Expand aliases → actual tag names we will store under the canonical concept key
    tag_to_canonical: dict[str, str] = {}
    for canonical, aliases in CONCEPT_ALIASES.items():
        if canonical not in wanted:
            continue
        for tag in aliases:
            tag_to_canonical[tag] = canonical

    rows: list[tuple] = []
    for tag, payload in us_gaap.items():
        canonical = tag_to_canonical.get(tag)
        if not canonical:
            continue
        units = payload.get("units", {})
        # Prefer the unit that matches the concept (shares for Shares, USD/shares for EPS)
        if canonical == "Shares" and "shares" in units:
            series = units["shares"]
            unit_name = "shares"
        elif "USD/shares" in units:
            series = units["USD/shares"]
            unit_name = "USD/shares"
        elif "USD" in units:
            series = units["USD"]
            unit_name = "USD"
        else:
            unit_name = next(iter(units.keys()), "")
            series = units.get(unit_name, [])
        for obs in series:
            end = obs.get("end")
            val = obs.get("val")
            if end is None or val is None:
                continue
            filed = obs.get("filed")
            rows.append(
                (
                    cik,
                    ticker.upper(),
                    canonical,
                    end,
                    float(val),
                    unit_name,
                    obs.get("form"),
                    obs.get("fy"),
                    obs.get("fp"),
                    filed if filed else None,
                )
            )
    return rows


def ingest_fundamentals(ticker: str) -> int:
    """Fetch EDGAR companyfacts for ticker and cache in SQLite. Returns row count."""
    # Separate hosts (www.sec.gov vs data.sec.gov) — set Host per request.
    with httpx.Client(timeout=60.0) as client:
        cik = resolve_cik(ticker, fetch_ticker_cik_map(client))
        if not cik:
            raise ValueError(f"No SEC CIK found for ticker {ticker}")
        # Fair-use: be polite between requests
        time.sleep(0.2)
        facts = fetch_company_facts(cik, client)

    rows = parse_company_facts(facts, ticker)
    count = upsert_fundamentals(rows)
    _store_ttm_snapshot(ticker, facts)
    return count


def _store_ttm_snapshot(ticker: str, companyfacts: dict) -> None:
    """Save trailing-twelve-month figures from the same download (screener, ratios).

    The table above keeps one value per period end, so it can't tell a quarter from a
    year-to-date figure; this snapshot keeps the proper 12-month totals.
    """
    from finance_app.db import load_ohlcv, upsert_fundamentals_ttm
    from finance_app.metrics import multiples_history as mh

    try:
        prices = load_ohlcv(ticker)
        raw = prices[prices["source"].isin(mh.RAW_CLOSE_SOURCES)] if not prices.empty else prices
        if not raw.empty:
            splits = mh.detect_splits(raw)
        elif prices.empty:
            splits = []
        else:
            # Yahoo closes are already split-adjusted, so a split can't be seen in them;
            # ask Yahoo for the dates so per-share figures match today's share count.
            try:
                splits = mh.yahoo_splits(ticker)
            except Exception:
                splits = []
        snap = mh.ttm_snapshot(mh.extract_facts(companyfacts), splits)
        if snap:
            upsert_fundamentals_ttm(ticker, snap)
    except Exception:
        pass  # ratios fall back to blanks; ingestion itself succeeded


def latest_fundamental_values(ticker: str) -> dict[str, float]:
    from finance_app.db import load_fundamentals

    df = load_fundamentals(ticker)
    if df.empty:
        return {}
    out: dict[str, float] = {}
    for concept, group in df.groupby("concept"):
        # Prefer 10-K / 10-Q annual-ish latest end_date
        g = group.sort_values("end_date")
        out[concept] = float(g.iloc[-1]["value"])
    return out


# Canonical concept → trailing-twelve-month snapshot field (metrics.multiples_history).
TTM_FLOW_FIELDS: dict[str, str] = {
    "EPS": "ttm_eps",
    "Revenue": "ttm_revenue",
    "NetIncome": "ttm_net_income",
    "GrossProfit": "ttm_gross_profit",
    "OperatingIncome": "ttm_operating_income",
    "IncomeTax": "ttm_income_tax",
    "PreTaxIncome": "ttm_pretax_income",
    "OperatingCashFlow": "ttm_ocf",
    "CapEx": "ttm_capex",
}
TTM_INSTANT_FIELDS: dict[str, str] = {"Equity": "equity", "Shares": "shares"}


def latest_ttm_values(ticker: str) -> tuple[dict[str, Optional[float]], Optional[str]]:
    """Twelve-month income and cash-flow figures (plus equity and diluted shares) for ratios.

    Returns (values keyed by canonical concept, the quarter they run through). Uses the
    snapshot saved at ingest; without one, falls back to the latest 10-K full-year figures.
    `latest_fundamental_values` is not usable for these: it can return one quarter or a
    year-to-date total, depending on which fact was stored last.
    """
    from finance_app.db import load_fundamentals, load_fundamentals_ttm

    snap = load_fundamentals_ttm(ticker)
    if snap:
        out = {k: snap.get(v) for k, v in TTM_FLOW_FIELDS.items()}
        out.update({k: snap.get(v) for k, v in TTM_INSTANT_FIELDS.items()})
        return out, snap.get("label")

    df = load_fundamentals(ticker)
    if df.empty:
        return {}, None
    annual = df[df["form"].astype(str).str.startswith("10-K") & (df["fp"] == "FY")]
    out: dict[str, Optional[float]] = {k: None for k in TTM_FLOW_FIELDS}
    for concept, group in annual.groupby("concept"):
        if concept in TTM_FLOW_FIELDS or concept in TTM_INSTANT_FIELDS:
            out[concept] = float(group.sort_values("end_date").iloc[-1]["value"])
    fy = annual["fy"].dropna()
    return out, (f"FY{int(fy.max())}" if not fy.empty else None)


def merge_ttm_values(raw: dict[str, float], ticker: str) -> Optional[str]:
    """Overwrite income/cash-flow values in `raw` with 12-month totals; returns the period label."""
    ttm, label = latest_ttm_values(ticker)
    if not ttm:
        return None
    for key in TTM_FLOW_FIELDS:
        value = ttm.get(key)
        if value is None:
            raw.pop(key, None)  # better blank than a single quarter
        else:
            raw[key] = float(value)
    for key in TTM_INSTANT_FIELDS:
        if ttm.get(key) is not None:
            raw[key] = float(ttm[key])
    return label
