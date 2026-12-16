"""Trailing-twelve-month snapshot used by the screener and fundamentals ratios (no network)."""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import finance_app.metrics.multiples_history as mh  # noqa: E402
from test_multiples_history import f, keyed, sample_facts  # noqa: E402


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.db as db
    from finance_app.config import Settings

    db_path = tmp_path / "ttm.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings(database_path=str(db_path)))
    db.init_db()
    return db


def test_snapshot_is_the_latest_quarter_with_12_month_totals():
    facts = sample_facts()
    facts["net_income"] = keyed([
        f("2024-01-01", "2024-06-30", 22.0, "2024-08-02", "A24Q2", 2024, "Q2"),
        f("2024-01-01", "2024-12-31", 55.0, "2025-02-07", "A24K", 2024, "FY", "10-K"),
        f("2025-01-01", "2025-06-30", 33.0, "2025-08-01", "A25Q2", 2025, "Q2"),
    ])
    snap = mh.ttm_snapshot(facts)
    assert snap["label"] == "Q2 FY2025"
    assert snap["period_end"] == "2025-06-30"
    assert snap["ttm_eps"] == pytest.approx(6.56)
    assert snap["ttm_revenue"] == pytest.approx(460)
    assert snap["ttm_net_income"] == pytest.approx(33 + 55 - 22)
    assert snap["ttm_ocf"] == pytest.approx(130) and snap["ttm_capex"] == pytest.approx(55)
    assert snap["equity"] == 500 and snap["shares"] == 10.0


def test_merge_prefers_snapshot_then_annual_fallback(fresh_db):
    from finance_app.ingest.edgar import latest_fundamental_values, merge_ttm_values

    # Stored facts: the latest EPS row is a single quarter (what the old ratios used).
    fresh_db.upsert_fundamentals([
        ("1", "AAA", "EPS", "2024-12-31", 5.53, "USD/shares", "10-K", 2024, "FY", "2025-02-07"),
        ("1", "AAA", "EPS", "2025-06-30", 1.68, "USD/shares", "10-Q", 2025, "Q2", "2025-08-01"),
        ("1", "AAA", "Revenue", "2025-06-30", 120.0, "USD", "10-Q", 2025, "Q2", "2025-08-01"),
        ("1", "AAA", "Assets", "2025-06-30", 900.0, "USD", "10-Q", 2025, "Q2", "2025-08-01"),
    ])
    raw = latest_fundamental_values("AAA")
    assert raw["EPS"] == 1.68  # the bug: one quarter

    # No snapshot yet: fall back to the latest full fiscal year
    label = merge_ttm_values(raw, "AAA")
    assert label == "FY2024" and raw["EPS"] == 5.53 and "Revenue" not in raw
    assert raw["Assets"] == 900.0  # balance-sheet items untouched

    fresh_db.upsert_fundamentals_ttm("AAA", mh.ttm_snapshot(sample_facts()))
    raw = latest_fundamental_values("AAA")
    label = merge_ttm_values(raw, "AAA")
    assert label == "Q2 FY2025"
    assert raw["EPS"] == pytest.approx(6.56) and raw["Revenue"] == pytest.approx(460)
    assert raw["Equity"] == 500 and raw["Shares"] == 10.0


def test_screener_pe_uses_trailing_eps(fresh_db):
    from finance_app.metrics.screener import compute_screen_metrics

    dates = pd.bdate_range("2025-01-02", periods=150)
    ohlcv = pd.DataFrame({"date": dates, "open": 65.6, "high": 65.6, "low": 65.6,
                          "close": 65.6, "adj_close": 65.6, "volume": 1.0})
    fresh_db.upsert_ohlcv(ohlcv, "AAA", source="unit")
    fresh_db.upsert_fundamentals([
        ("1", "AAA", "EPS", "2025-06-30", 1.68, "USD/shares", "10-Q", 2025, "Q2", "2025-08-01"),
    ])
    fresh_db.upsert_fundamentals_ttm("AAA", mh.ttm_snapshot(sample_facts()))
    row = compute_screen_metrics("AAA")
    assert row["pe"] == pytest.approx(65.6 / 6.56)  # not 65.6 / 1.68
    assert row["market_cap"] == pytest.approx(656.0)
    assert row["ps"] == pytest.approx(656 / 460, abs=1e-6)
    assert row["pb"] == pytest.approx(656 / 500, abs=1e-6)


def test_ingest_saves_snapshot_from_the_same_download(fresh_db):
    from finance_app.ingest.edgar import _store_ttm_snapshot

    def fact(start, end, val, filed, form="10-K", fp="FY"):
        return {"start": start, "end": end, "val": val, "filed": filed, "form": form,
                "fp": fp, "fy": 2024, "accn": "K"}

    companyfacts = {"facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": [fact("2024-01-01", "2024-12-31", 4.0, "2025-02-01")]}},
        "Revenues": {"units": {"USD": [fact("2024-01-01", "2024-12-31", 800.0, "2025-02-01")]}},
    }}}
    _store_ttm_snapshot("BBB", companyfacts)
    snap = fresh_db.load_fundamentals_ttm("BBB")
    assert snap["ttm_eps"] == 4.0 and snap["ttm_revenue"] == 800.0
    assert snap["label"] == "Q4 FY2024"


def test_snapshot_asks_yahoo_for_splits_when_prices_are_already_adjusted(fresh_db, monkeypatch):
    """Yahoo closes hide splits, so per-share figures need Yahoo's split dates."""
    from finance_app.ingest.edgar import _store_ttm_snapshot

    prices = pd.DataFrame({"date": pd.bdate_range("2025-01-02", periods=5), "open": 10.0,
                           "high": 10.0, "low": 10.0, "close": 10.0, "adj_close": 10.0,
                           "volume": 1.0})
    fresh_db.upsert_ohlcv(prices, "SPL", source="yfinance")
    monkeypatch.setattr(mh, "yahoo_splits", lambda t: [(pd.Timestamp("2025-06-01").date(), 2.0)])

    def fact(val):
        return {"start": "2024-01-01", "end": "2024-12-31", "val": val, "filed": "2025-02-01",
                "form": "10-K", "fp": "FY", "fy": 2024, "accn": "K"}

    companyfacts = {"facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": [fact(4.0)]}},
    }}}
    _store_ttm_snapshot("SPL", companyfacts)
    assert fresh_db.load_fundamentals_ttm("SPL")["ttm_eps"] == 2.0  # 2-for-1 after filing
