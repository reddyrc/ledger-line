"""Unit tests for historical valuation series (no network)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import finance_app.metrics.multiples_history as mh  # noqa: E402
from finance_app.metrics.valuation_history import (  # noqa: E402
    _forward_returns,
    _summary_stats,
    _with_q4_eps,
    compute_valuation_history,
)


def _patch_sec(monkeypatch, filed="2023-01-02"):
    """SEC figures for TEST: FY2022 EPS 5, revenue 100B, equity 50B, 1B diluted shares."""

    def fact(start, val):
        return {"start": start, "end": "2022-12-31", "val": val, "filed": filed,
                "accn": "K22", "fy": 2022, "fp": "FY", "form": "10-K"}

    facts = {
        "eps": {("2022-01-01", "2022-12-31"): fact("2022-01-01", 5.0)},
        "revenue": {("2022-01-01", "2022-12-31"): fact("2022-01-01", 100_000_000_000.0)},
        "equity": {(None, "2022-12-31"): fact(None, 50_000_000_000.0)},
        "shares": {("2022-01-01", "2022-12-31"): fact("2022-01-01", 1_000_000_000.0)},
    }
    monkeypatch.setattr(mh, "cik_for", lambda s: "0000000001")
    monkeypatch.setattr(mh, "fetch_facts", lambda cik: facts)
    monkeypatch.setattr(mh, "fetch_release_dates", lambda cik, since: [])
    monkeypatch.setattr(mh, "yahoo_splits", lambda s: [])



def test_summary_stats_avg_median():
    dates = pd.bdate_range("2024-01-01", periods=5)
    merged = pd.DataFrame(
        {
            "date": dates,
            "pe": [10.0, 20.0, 30.0, 40.0, 50.0],
            "pb": [1.0, 2.0, 3.0, 4.0, 5.0],
            "ps": [2.0, 2.0, 2.0, 2.0, 2.0],
            "market_cap": [100.0, 200.0, 300.0, 400.0, 500.0],
        }
    )
    summary = _summary_stats(merged)
    assert summary["pe"]["avg"] == 30.0
    assert summary["pe"]["median"] == 30.0
    assert summary["pe"]["latest"] == 50.0
    assert summary["pe"]["count"] == 5
    assert summary["ps"]["avg"] == 2.0


def test_compute_valuation_history_synthetic(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.db as db
    from finance_app.config import Settings

    db_path = tmp_path / "val.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings(database_path=str(db_path)))
    db.init_db()

    # Prices: 100 trading days at $100
    dates = pd.bdate_range("2023-01-03", periods=100)
    ohlcv = pd.DataFrame(
        {
            "date": dates,
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "adj_close": 100.0,
            "volume": 1_000_000,
        }
    )
    db.upsert_ohlcv(ohlcv, "TEST", source="unit")

    # Fundamentals: annual EPS=5, equity=50e9, revenue=100e9, shares=1e9
    # PE = 100/5 = 20, mkt cap = 100*1e9 = 1e11, PB = 1e11/50e9 = 2, PS = 1e11/100e9 = 1
    rows = [
        ("0000000001", "TEST", "EPS", "2022-12-31", 5.0, "USD/shares", "10-K", 2022, "FY"),
        ("0000000001", "TEST", "Equity", "2022-12-31", 50_000_000_000.0, "USD", "10-K", 2022, "FY"),
        ("0000000001", "TEST", "Revenue", "2022-12-31", 100_000_000_000.0, "USD", "10-K", 2022, "FY"),
        ("0000000001", "TEST", "Shares", "2022-12-31", 1_000_000_000.0, "shares", "10-K", 2022, "FY"),
    ]
    db.upsert_fundamentals(rows)

    _patch_sec(monkeypatch)
    result = compute_valuation_history("TEST", refresh=False)
    assert not result.get("error"), result.get("error")
    assert len(result["series"]) == 100
    pe_vals = [p["pe"] for p in result["series"] if p["pe"] is not None]
    assert len(pe_vals) > 0
    assert abs(pe_vals[-1] - 20.0) < 1e-6
    assert abs(result["series"][-1]["pb"] - 2.0) < 1e-6
    assert abs(result["series"][-1]["ps"] - 1.0) < 1e-6
    assert abs(result["summary"]["pe"]["avg"] - 20.0) < 1e-6
    assert abs(result["summary"]["pe"]["median"] - 20.0) < 1e-6
    assert len(result["earnings"]) >= 1
    assert result["earnings"][0]["eps"] == 5.0
    e0 = result["earnings"][0]
    assert e0["anchor"] is None
    assert e0["report_date"] is None
    assert e0["filed"] is None
    # Never calculate returns from fiscal period end.
    assert e0["ret_1d"] is None
    assert e0["ret_3d"] is None
    assert e0["ret_5d"] is None
    assert e0["ret_1m"] is None


def test_forward_returns_horizons():
    dates = pd.bdate_range("2024-01-02", periods=30)
    # Price rises +1 each day: 100, 101, 102, ...
    prices = pd.DataFrame(
        {
            "date": dates,
            "price": [100.0 + i for i in range(len(dates))],
        }
    )
    # Event on the 3rd trading day (index 2). Pre-event close = index 1 = 101.
    event = dates[2]
    rets = _forward_returns(prices, event)
    # +1d → index 2 = 102 → (102/101)-1
    assert abs(rets["ret_1d"] - (102 / 101 - 1)) < 1e-6
    # +3d → index 4 = 104
    assert abs(rets["ret_3d"] - (104 / 101 - 1)) < 1e-6
    # +5d → index 6 = 106
    assert abs(rets["ret_5d"] - (106 / 101 - 1)) < 1e-6
    # +1m (21) → index 22 = 122
    assert abs(rets["ret_1m"] - (122 / 101 - 1)) < 1e-6


def test_earnings_uses_actual_report_date(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.db as db
    from finance_app.config import Settings

    db_path = tmp_path / "val_report.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings(database_path=str(db_path)))
    db.init_db()

    dates = pd.bdate_range("2023-01-03", periods=80)
    # Jump +10% on a before-market earnings report date.
    prices = []
    for d in dates:
        p = 100.0
        if d >= pd.Timestamp("2023-02-01"):
            p = 110.0
        prices.append(p)
    ohlcv = pd.DataFrame(
        {
            "date": dates,
            "open": prices,
            "high": prices,
            "low": prices,
            "close": prices,
            "adj_close": prices,
            "volume": 1_000_000,
        }
    )
    db.upsert_ohlcv(ohlcv, "TEST", source="unit")

    # Index proxies: flat until the report date, then SPY +1%, DIA +2%, QQQ -1%.
    for sym, base, after in (
        ("SPY", 400.0, 404.0),
        ("DIA", 340.0, 346.8),
        ("QQQ", 300.0, 297.0),
    ):
        px = [base if d < pd.Timestamp("2023-02-01") else after for d in dates]
        frame = pd.DataFrame(
            {
                "date": dates,
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "adj_close": px,
                "volume": 1_000_000,
            }
        )
        db.upsert_ohlcv(frame, sym, source="unit")

    rows = [
        (
            "0000000001",
            "TEST",
            "EPS",
            "2022-12-31",
            5.0,
            "USD/shares",
            "10-K",
            2022,
            "FY",
            "2023-02-10",
        ),
        (
            "0000000001",
            "TEST",
            "Equity",
            "2022-12-31",
            50_000_000_000.0,
            "USD",
            "10-K",
            2022,
            "FY",
            "2023-02-10",
        ),
        (
            "0000000001",
            "TEST",
            "Revenue",
            "2022-12-31",
            100_000_000_000.0,
            "USD",
            "10-K",
            2022,
            "FY",
            "2023-02-10",
        ),
        (
            "0000000001",
            "TEST",
            "Shares",
            "2022-12-31",
            1_000_000_000.0,
            "shares",
            "10-K",
            2022,
            "FY",
            "2023-02-10",
        ),
    ]
    db.upsert_fundamentals(rows)
    db.upsert_earnings_events(
        "TEST",
        [("2023-02-01T08:00:00", 5.0, 4.8, 4.1667)],
    )

    _patch_sec(monkeypatch)
    result = compute_valuation_history("TEST", refresh=False)
    assert not result.get("error"), result.get("error")
    e0 = result["earnings"][0]
    assert e0["anchor"] == "report_date"
    assert e0["report_date"] == "2023-02-01"
    assert e0["filed"] == "2023-02-10"
    # Pre-report close 100 → report-day close 110 → +10%.
    assert abs(e0["ret_1d"] - 0.1) < 1e-6
    assert abs(e0["ret_3d"] - 0.1) < 1e-6
    assert abs(e0["ret_5d"] - 0.1) < 1e-6
    assert abs(e0["ret_1m"] - 0.1) < 1e-6
    # Index proxies moved SPY +1%, DIA +2%, QQQ -1% over the same windows.
    assert result["benchmarks"] == ["SPY", "DIA", "QQQ"]
    idx = e0["index_returns"]
    assert abs(idx["SPY"]["ret_1d"] - 0.01) < 1e-6
    assert abs(idx["SPY"]["ret_1m"] - 0.01) < 1e-6
    assert abs(idx["DIA"]["ret_1d"] - 0.02) < 1e-6
    assert abs(idx["QQQ"]["ret_1d"] - (-0.01)) < 1e-6


def test_quarter_end_basis_counts_figures_before_release(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.db as db
    from finance_app.config import Settings

    db_path = tmp_path / "val_basis.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings(database_path=str(db_path)))
    db.init_db()
    dates = pd.bdate_range("2023-01-03", periods=40)
    ohlcv = pd.DataFrame({"date": dates, "open": 100.0, "high": 100.0, "low": 100.0,
                          "close": 100.0, "adj_close": 100.0, "volume": 1.0})
    db.upsert_ohlcv(ohlcv, "TEST", source="unit")
    _patch_sec(monkeypatch, filed="2023-02-10")  # published six weeks into the series
    import finance_app.metrics.valuation_history as vh

    monkeypatch.setattr(vh, "ingest_fundamentals", lambda t: 0)  # no network
    monkeypatch.setattr(vh, "fetch_earnings_events_with_fallback", lambda *a, **k: (pd.DataFrame(), None))

    release = compute_valuation_history("TEST", basis="release")
    period = compute_valuation_history("TEST", basis="period")
    assert release["series"][0]["pe"] is None  # FY2022 not out yet on Jan 3
    assert release["series"][-1]["pe"] == 20.0
    assert period["series"][0]["pe"] == 20.0  # counted from the Dec 31 quarter end
    assert period["basis"] == "period"


def test_eps_bars_show_the_fourth_quarter_not_the_full_year():
    earnings = [
        {"date": "2025-09-30", "eps": 1.95, "form": "10-Q", "fp": "Q3"},
        {"date": "2025-12-31", "eps": 7.17, "form": "10-K", "fp": "FY"},
    ]
    reports = [
        {"period_end": "2025-09-30", "quarter_eps": 1.95},
        {"period_end": "2025-12-31", "quarter_eps": 1.95},
    ]
    out = _with_q4_eps(earnings, reports)
    assert out[0]["eps"] == 1.95 and out[0]["fp"] == "Q3"
    assert out[1]["eps"] == 1.95 and out[1]["fp"] == "Q4"
