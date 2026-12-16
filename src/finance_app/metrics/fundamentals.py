from __future__ import annotations

from typing import Any, Optional

import pandas as pd

from finance_app.db import load_fundamentals, load_fundamentals_ttm, load_ohlcv
from finance_app.ingest.edgar import (
    ingest_fundamentals,
    latest_fundamental_values,
    merge_ttm_values,
)

# Ordered balance-sheet presentation (SEC XBRL canonical keys).
BALANCE_SHEET_LINES: list[dict[str, str]] = [
    {"key": "Cash", "label": "Cash & equivalents", "section": "assets"},
    {"key": "ShortTermInvestments", "label": "Short-term investments", "section": "assets"},
    {"key": "AccountsReceivable", "label": "Accounts receivable", "section": "assets"},
    {"key": "Inventory", "label": "Inventory", "section": "assets"},
    {"key": "CurrentAssets", "label": "Total current assets", "section": "assets"},
    {"key": "PropertyPlantEquipment", "label": "Property, plant & equipment", "section": "assets"},
    {"key": "Goodwill", "label": "Goodwill", "section": "assets"},
    {"key": "IntangibleAssets", "label": "Intangible assets", "section": "assets"},
    {"key": "Assets", "label": "Total assets", "section": "assets"},
    {"key": "AccountsPayable", "label": "Accounts payable", "section": "liabilities"},
    {"key": "ShortTermDebt", "label": "Short-term debt", "section": "liabilities"},
    {"key": "CurrentLiabilities", "label": "Total current liabilities", "section": "liabilities"},
    {"key": "LongTermDebt", "label": "Long-term debt", "section": "liabilities"},
    {"key": "Liabilities", "label": "Total liabilities", "section": "liabilities"},
    {"key": "CommonStock", "label": "Common stock", "section": "equity"},
    {"key": "RetainedEarnings", "label": "Retained earnings", "section": "equity"},
    {"key": "Equity", "label": "Total equity", "section": "equity"},
]

BALANCE_SHEET_KEYS = [row["key"] for row in BALANCE_SHEET_LINES]


def compute_fundamental_ratios(
    ticker: str,
    refresh: bool = False,
) -> dict[str, Any]:
    """
    Build simple ratios from cached EDGAR facts + latest market price.
    """
    ticker = ticker.upper()
    existing = load_fundamentals(ticker)
    if refresh or existing.empty or load_fundamentals_ttm(ticker) is None:
        error: Optional[str] = None
        try:
            ingest_fundamentals(ticker)
        except Exception as exc:
            if existing.empty or refresh:
                error = str(exc)  # otherwise keep going with the cached figures
        if error is not None:
            return {
                "ticker": ticker,
                "error": error,
                "ratios": {},
                "raw": {},
                "growth": {},
                "balance_sheet": None,
            }

    raw = latest_fundamental_values(ticker)
    # Income and cash-flow lines as trailing-twelve-month totals, not the latest quarter
    ttm_through = merge_ttm_values(raw, ticker)
    # Derive total liabilities when companies omit the tag but report Assets & Equity
    if raw.get("Liabilities") is None and raw.get("Assets") and raw.get("Equity"):
        raw["Liabilities"] = float(raw["Assets"]) - float(raw["Equity"])

    price = _latest_price(ticker)
    shares_approx = None

    eps = raw.get("EPS")
    equity = raw.get("Equity")
    assets = raw.get("Assets")
    revenue = raw.get("Revenue")
    net_income = raw.get("NetIncome")
    gross = raw.get("GrossProfit")
    op_income = raw.get("OperatingIncome")
    liabilities = raw.get("Liabilities")
    shares = raw.get("Shares")
    current_assets = raw.get("CurrentAssets")
    current_liabilities = raw.get("CurrentLiabilities")
    ocf = raw.get("OperatingCashFlow")
    capex_raw = raw.get("CapEx")
    capex = abs(capex_raw) if capex_raw is not None else None
    fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

    if shares and shares > 0:
        shares_approx = shares
    elif eps and net_income and eps != 0:
        shares_approx = net_income / eps

    market_cap = (price * shares_approx) if (price and shares_approx) else None

    # ROIC = NOPAT / Invested Capital
    roic: Optional[float] = None
    if op_income is not None and equity is not None:
        tax_exp = raw.get("IncomeTax")
        pre_tax = raw.get("PreTaxIncome")
        if tax_exp is not None and pre_tax is not None and pre_tax > 0:
            tax_rate = min(max(tax_exp / pre_tax, 0.0), 0.5)
        else:
            tax_rate = 0.21
        nopat = op_income * (1.0 - tax_rate)
        invested_capital = (
            equity
            + (raw.get("ShortTermDebt") or 0.0)
            + (raw.get("LongTermDebt") or 0.0)
            - (raw.get("Cash") or 0.0)
        )
        if invested_capital > 0:
            roic = nopat / invested_capital

    ratios: dict[str, Optional[float]] = {
        "pe": (price / eps) if (price and eps and eps != 0) else None,
        "pb": (market_cap / equity) if (market_cap and equity and equity != 0) else None,
        "roe": (net_income / equity) if (net_income and equity and equity != 0) else None,
        "roa": (net_income / assets) if (net_income and assets and assets != 0) else None,
        "roic": roic,
        "gross_margin": (gross / revenue) if (gross and revenue and revenue != 0) else None,
        "operating_margin": (
            (op_income / revenue) if (op_income is not None and revenue and revenue != 0) else None
        ),
        "net_margin": (net_income / revenue) if (net_income and revenue and revenue != 0) else None,
        "debt_to_assets": (
            (liabilities / assets) if (liabilities and assets and assets != 0) else None
        ),
        "current_ratio": (
            (current_assets / current_liabilities)
            if (current_assets and current_liabilities and current_liabilities != 0)
            else None
        ),
        "operating_cash_flow": ocf,
        "capex": capex,
        "free_cash_flow": fcf,
        "fcf_yield": (
            (fcf / market_cap) if (fcf is not None and market_cap and market_cap > 0) else None
        ),
        "fcf_margin": (
            (fcf / revenue) if (fcf is not None and revenue and revenue != 0) else None
        ),
        "price": price,
        "market_cap_approx": market_cap,
    }

    history = _growth_history(ticker)
    balance_sheet = build_balance_sheet(ticker)
    cash_flow_history = _build_cash_flow_history(history)

    return {
        "ticker": ticker,
        "ratios": {k: _round(v) for k, v in ratios.items()},
        "raw": {k: _round(v) for k, v in raw.items()},
        "growth": history,
        "cash_flow_history": cash_flow_history,
        "balance_sheet": balance_sheet,
        # Income and cash-flow figures are 12-month totals through this quarter
        "ttm_through": ttm_through,
        "disclaimer": (
            "Income, margin, return and cash-flow ratios use trailing-twelve-month totals"
            + (f" through {ttm_through}" if ttm_through else "")
            + "; balance-sheet items are the latest reported. "
            "Ratios and balance sheet use SEC EDGAR XBRL tags joined to cached prices; "
            "line items may be missing when a company uses nonstandard tags. "
            "Market cap is approximated from shares × price when available."
        ),
    }


def build_balance_sheet(ticker: str, *, max_periods: int = 8) -> dict[str, Any]:
    """Latest balance sheet + multi-period history (prefer annual 10-K)."""
    df = load_fundamentals(ticker, concepts=BALANCE_SHEET_KEYS)
    empty = {
        "as_of": None,
        "form": None,
        "lines": [],
        "history": {"periods": [], "rows": []},
    }
    if df.empty:
        return empty

    # Prefer 10-K for period columns; fall back to all forms
    annual = df[df["form"] == "10-K"]
    use = annual if not annual.empty else df
    periods = sorted(use["end_date"].dropna().unique().tolist())[-max_periods:]
    if not periods:
        return empty

    # Pivot concept × period (last value wins for duplicate end_date)
    by_concept: dict[str, dict[str, float]] = {}
    for concept, group in use.groupby("concept"):
        g = group.sort_values(["end_date", "filed"]).drop_duplicates(
            subset=["end_date"], keep="last"
        )
        by_concept[str(concept)] = {
            str(r["end_date"])[:10]: float(r["value"]) for _, r in g.iterrows()
        }

    # Fill Liabilities from Assets − Equity per period when missing
    for p in periods:
        p = str(p)[:10]
        assets = by_concept.get("Assets", {}).get(p)
        equity = by_concept.get("Equity", {}).get(p)
        liab_map = by_concept.setdefault("Liabilities", {})
        if p not in liab_map and assets is not None and equity is not None:
            liab_map[p] = assets - equity

    latest_period = str(periods[-1])[:10]
    # Find form for latest period
    latest_form = None
    latest_rows = use[use["end_date"].astype(str).str[:10] == latest_period]
    if not latest_rows.empty:
        latest_form = latest_rows.iloc[-1].get("form")

    lines: list[dict[str, Any]] = []
    history_rows: list[dict[str, Any]] = []
    for spec in BALANCE_SHEET_LINES:
        key = spec["key"]
        values_map = by_concept.get(key, {})
        values = [_round(values_map.get(str(p)[:10])) for p in periods]
        # Skip lines that have never appeared
        if all(v is None for v in values):
            continue
        latest_val = values[-1] if values else None
        prev_val = values[-2] if len(values) >= 2 else None
        yoy = None
        if latest_val is not None and prev_val is not None and prev_val != 0:
            yoy = (latest_val / prev_val) - 1.0
        line = {
            "key": key,
            "label": spec["label"],
            "section": spec["section"],
            "value": _round(latest_val),
            "yoy": _round(yoy),
        }
        lines.append(line)
        history_rows.append(
            {
                "key": key,
                "label": spec["label"],
                "section": spec["section"],
                "values": values,
            }
        )

    return {
        "as_of": latest_period,
        "form": latest_form,
        "lines": lines,
        "history": {
            "periods": [str(p)[:10] for p in periods],
            "rows": history_rows,
        },
    }


def _latest_price(ticker: str) -> Optional[float]:
    df = load_ohlcv(ticker)
    if df.empty:
        return None
    col = "adj_close" if df["adj_close"].notna().any() else "close"
    return float(df.iloc[-1][col])


def _growth_history(ticker: str) -> dict[str, list[dict[str, Any]]]:
    df = load_fundamentals(
        ticker,
        concepts=[
            "Revenue",
            "NetIncome",
            "EPS",
            "OperatingIncome",
            "OperatingCashFlow",
            "CapEx",
        ],
    )
    out: dict[str, list[dict[str, Any]]] = {}
    if df.empty:
        return out
    for concept, group in df.groupby("concept"):
        # Prefer annual 10-K rows when present
        annual = group[group["form"] == "10-K"].sort_values("end_date")
        use = annual if not annual.empty else group.sort_values("end_date")
        use = use.drop_duplicates(subset=["end_date"], keep="last")
        series = []
        prev = None
        for _, row in use.iterrows():
            val = float(row["value"])
            if concept == "CapEx":
                val = abs(val)
            yoy = ((val / prev) - 1.0) if prev and prev != 0 else None
            series.append(
                {
                    "end_date": row["end_date"],
                    "value": _round(val),
                    "yoy": _round(yoy),
                    "form": row["form"],
                }
            )
            prev = val
        out[concept] = series[-12:]
    return out


def _build_cash_flow_history(
    growth: dict[str, list[dict[str, Any]]],
    max_periods: int = 8,
) -> list[dict[str, Any]]:
    """Align multi-period Revenue, Operating Income, Operating CF, CapEx, FCF & margins."""
    by_period: dict[str, dict[str, Optional[float]]] = {}
    for key in (
        "Revenue",
        "OperatingIncome",
        "NetIncome",
        "OperatingCashFlow",
        "CapEx",
    ):
        for pt in growth.get(key, []):
            end = str(pt.get("end_date", ""))[:10]
            if not end:
                continue
            by_period.setdefault(end, {})[key] = pt.get("value")

    periods = sorted(by_period.keys())[-max_periods:]
    rows: list[dict[str, Any]] = []
    for p in periods:
        d = by_period[p]
        rev = d.get("Revenue")
        op_inc = d.get("OperatingIncome")
        ocf = d.get("OperatingCashFlow")
        capex = d.get("CapEx")
        fcf = (ocf - capex) if (ocf is not None and capex is not None) else None
        op_margin = (op_inc / rev) if (op_inc is not None and rev and rev != 0) else None
        fcf_margin = (fcf / rev) if (fcf is not None and rev and rev != 0) else None
        if ocf is None and op_inc is None and rev is None:
            continue
        rows.append(
            {
                "period": p,
                "year": p[:4],
                "revenue": _round(rev),
                "operating_income": _round(op_inc),
                "operating_cash_flow": _round(ocf),
                "capex": _round(capex),
                "free_cash_flow": _round(fcf),
                "operating_margin": _round(op_margin),
                "fcf_margin": _round(fcf_margin),
            }
        )
    return rows


def _round(v: Optional[float], nd: int = 6) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
        if pd.isna(f):
            return None
        return round(f, nd)
    except (TypeError, ValueError):
        return None
