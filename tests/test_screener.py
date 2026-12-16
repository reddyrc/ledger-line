"""Tests for screener snapshot compute + query (no network)."""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def test_load_sp500_universe():
    from finance_app.universe import load_sp500

    tickers = load_sp500()
    assert len(tickers) > 400
    assert any(t["ticker"] == "AAPL" for t in tickers)


def test_screen_metrics_and_query(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.db as db
    from finance_app.config import Settings
    from finance_app.metrics.screener import compute_screen_metrics

    db_path = tmp_path / "screen.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings(database_path=str(db_path)))
    db.init_db()

    dates = pd.bdate_range("2023-01-03", periods=300)
    prices = [100 * (1.001**i) for i in range(300)]
    ohlcv = pd.DataFrame(
        {
            "date": dates,
            "open": prices,
            "high": [p * 1.01 for p in prices],
            "low": [p * 0.99 for p in prices],
            "close": prices,
            "adj_close": prices,
            "volume": 1_000_000,
        }
    )
    db.upsert_ohlcv(ohlcv, "AAA", source="unit")
    db.upsert_fundamentals(
        [
            ("1", "AAA", "EPS", "2023-12-31", 5.0, "USD/shares", "10-K", 2023, "FY"),
            ("1", "AAA", "Equity", "2023-12-31", 50e9, "USD", "10-K", 2023, "FY"),
            ("1", "AAA", "Revenue", "2023-12-31", 100e9, "USD", "10-K", 2023, "FY"),
            ("1", "AAA", "NetIncome", "2023-12-31", 10e9, "USD", "10-K", 2023, "FY"),
            ("1", "AAA", "Shares", "2023-12-31", 1e9, "shares", "10-K", 2023, "FY"),
        ]
    )

    row = compute_screen_metrics("AAA")
    assert row["price"] is not None
    assert row["pe"] is not None
    assert row["momentum_12m"] is not None
    row["name"] = "Test Co"
    row["sector"] = "Information Technology"
    db.upsert_screen_snapshot(row)

    rows, total = db.query_screen_snapshots(
        filters={"pe": (None, 1000)},
        sort="ticker",
        order="asc",
    )
    assert total == 1
    assert rows[0]["ticker"] == "AAA"


def test_refresh_uses_yahoo_and_can_fill_only_the_gaps(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.db as db
    import finance_app.ingest.screener as scr
    from finance_app.config import Settings

    db_path = tmp_path / "refresh.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_path))
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(cfg, "get_settings", lambda: Settings(database_path=str(db_path)))
    db.init_db()

    universe = [{"ticker": t, "name": t, "sector": "X"} for t in ("AAA", "BBB", "CCC", "DDD")]
    monkeypatch.setattr(scr, "list_universe", lambda _u: universe)
    fetched = []
    monkeypatch.setattr(
        scr, "get_or_fetch_ohlcv",
        lambda t, force_refresh=False, price_primary=None: fetched.append((t, price_primary)),
    )
    monkeypatch.setattr(scr, "ingest_fundamentals", lambda t: 0)
    monkeypatch.setattr(scr, "compute_screen_metrics", lambda t: {"ticker": t, "price": 1.0})

    # AAA is done, EEE too (it has a price; only its SEC lookup failed);
    # BBB has no price, so it still counts as missing.
    universe.append({"ticker": "EEE", "name": "EEE", "sector": "X"})
    db.upsert_screen_snapshot({"ticker": "AAA", "price": 1.0})
    db.upsert_screen_snapshot({"ticker": "EEE", "price": 1.0, "error": "fundamentals: No SEC CIK"})
    db.upsert_screen_snapshot({"ticker": "BBB", "error": "no_price_data"})

    out = scr.refresh_screener(limit=2, missing_only=True, sleep_s=0)
    assert [t for t, _ in fetched] == ["BBB", "CCC"]
    assert {src for _, src in fetched} == {"yfinance"}
    assert out["processed"] == 2 and out["remaining"] == 1 and out["price_source"] == "yfinance"

    fetched.clear()
    out = scr.refresh_screener(limit=2, missing_only=True, sleep_s=0)
    assert [t for t, _ in fetched] == ["DDD"] and out["remaining"] == 0

    fetched.clear()
    out = scr.refresh_screener(limit=2, missing_only=True, sleep_s=0)
    assert fetched == [] and out["processed"] == 0
