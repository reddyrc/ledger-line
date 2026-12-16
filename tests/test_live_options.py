from __future__ import annotations

from finance_app.ingest.alpaca import (
    normalize_corporate_actions,
    normalize_stock_auctions,
    parse_occ_symbol,
    summarize_option_trades,
)
from finance_app.metrics.historical import (
    compute_historical_analytics,
    summarize_tick_microstructure,
)
from finance_app.metrics.live_options import (
    SweepDetector,
    compute_cumulative_volume_curve,
    compute_gex_and_skew,
    compute_hourly_profile,
    compute_rvol_from_bars,
    compute_vol_edge,
    compute_wall_breakout_map,
    next_macro_catalyst,
    scan_arbitrage_from_snapshots,
    scan_uoa_from_snapshots,
)


def test_parse_occ_symbol() -> None:
    c = parse_occ_symbol("SPY261218C00720000")
    assert c is not None
    assert c.underlying == "SPY"
    assert c.expiration == "2026-12-18"
    assert c.option_type == "call"
    assert c.strike == 720.0

    p = parse_occ_symbol("NVDA270115P00145500")
    assert p is not None
    assert p.option_type == "put"
    assert p.strike == 145.5

    assert parse_occ_symbol("INVALID") is None


def test_scan_uoa_with_open_interest() -> None:
    snaps = {
        "SPY261218C00720000": {
            "dailyBar": {"v": 5000, "c": 4.20},
            "latestTrade": {"p": 4.25, "s": 120},
            "latestQuote": {"bp": 4.15, "ap": 4.25, "bs": 20, "as": 30},
        },
        "SPY261218C00725000": {
            "dailyBar": {"v": 100, "c": 2.10},
            "latestTrade": {"p": 2.05, "s": 5},
            "latestQuote": {"bp": 2.00, "ap": 2.10, "bs": 10, "as": 10},
        },
    }
    hits = scan_uoa_from_snapshots(
        "SPY",
        snaps,
        spot=720.0,
        open_interest_map={"SPY261218C00720000": 1000},
    )
    assert len(hits) >= 1
    top = hits[0]
    assert top["contract"] == "SPY261218C00720000"
    assert top["side"] == "ask"
    assert top["open_interest"] == 1000
    assert top["vol_oi_ratio"] == 5.0
    assert any("OI" in r for r in top["reasons"])


def test_scan_arbitrage_parity_butterfly_and_box() -> None:
    snaps = {
        # K=100, K=105, K=110 calls & puts
        "TEST270115C00100000": {"latestQuote": {"bp": 10.00, "ap": 10.20, "bs": 10, "as": 10}},
        "TEST270115P00100000": {"latestQuote": {"bp": 1.90, "ap": 2.00, "bs": 10, "as": 10}},
        "TEST270115C00105000": {"latestQuote": {"bp": 9.50, "ap": 9.70, "bs": 10, "as": 10}},
        "TEST270115P00105000": {"latestQuote": {"bp": 4.00, "ap": 4.10, "bs": 10, "as": 10}},
        "TEST270115C00110000": {"latestQuote": {"bp": 2.00, "ap": 2.10, "bs": 10, "as": 10}},
        "TEST270115P00110000": {"latestQuote": {"bp": 11.00, "ap": 11.20, "bs": 10, "as": 10}},
    }
    hits = scan_arbitrage_from_snapshots(
        "TEST", snaps, spot_bid=99.95, spot_ask=100.05, risk_free=0.04
    )
    strategies = {h["strategy"] for h in hits}
    assert "Conversion" in strategies
    assert "Call Butterfly" in strategies
    assert "Long Box" in strategies or "Short Box" in strategies


def test_compute_gex_and_skew() -> None:
    snaps = {
        "SPY270115P00095000": {
            "impliedVolatility": 0.28,
            "greeks": {"delta": -0.25, "gamma": 0.04},
        },
        "SPY270115C00100000": {
            "impliedVolatility": 0.22,
            "greeks": {"delta": 0.50, "gamma": 0.06},
        },
        "SPY270115C00105000": {
            "impliedVolatility": 0.20,
            "greeks": {"delta": 0.25, "gamma": 0.04},
        },
    }
    oi = {
        "SPY270115P00095000": 5000,
        "SPY270115C00100000": 2000,
        "SPY270115C00105000": 8000,
    }
    gex = compute_gex_and_skew("SPY", snaps, spot=100.0, open_interest_map=oi)
    assert gex["call_wall"] == 105.0
    assert gex["put_wall"] == 95.0
    assert gex["gamma_flip"] is not None
    assert gex["atm_iv"] == 22.0
    assert gex["skew_25d"] == 8.0
    assert gex["oi_source"] == "open_interest"


def test_sweep_detector() -> None:
    det = SweepDetector(window_ms=200.0, min_contracts=20, min_notional=1_000.0)
    assert (
        det.ingest_trade(
            contract="SPY261218C00720000",
            price=4.25,
            size=15,
            exchange="CBOE",
            ts_sec=1000.00,
            bid=4.15,
            ask=4.25,
        )
        is None
    )
    alert = det.ingest_trade(
        contract="SPY261218C00720000",
        price=4.25,
        size=15,
        exchange="NASDAQ",
        ts_sec=1000.05,
        bid=4.15,
        ask=4.25,
    )
    assert alert is not None
    assert alert["contracts"] == 30
    assert alert["side"] == "ask"
    assert alert["exchanges"] == ["CBOE", "NASDAQ"]


def test_normalize_corporate_actions() -> None:
    payload = {
        "corporate_actions": {
            "cash_dividends": [
                {"symbol": "AAPL", "ex_date": "2026-11-08", "rate": 0.25},
            ],
            "forward_splits": [
                {"symbol": "NVDA", "ex_date": "2026-12-01", "new_rate": 10, "old_rate": 1},
            ],
        }
    }
    rows = normalize_corporate_actions(payload)
    assert len(rows) == 2
    assert rows[0]["symbol"] == "NVDA"
    assert rows[0]["detail"] == "10:1"
    assert rows[1]["symbol"] == "AAPL"
    assert rows[1]["detail"] == "$0.25"


def test_compute_vol_edge() -> None:
    # 60 flat-ish daily closes (~0.5% daily moves), ATM straddle = $6 on $100 spot => 6% implied move
    closes = [100.0 + (0.5 if i % 2 == 0 else -0.5) for i in range(60)]
    snaps = {
        "SPY270115C00100000": {"latestQuote": {"bp": 2.90, "ap": 3.10}},
        "SPY270115P00100000": {"latestQuote": {"bp": 2.90, "ap": 3.10}},
    }
    res = compute_vol_edge("SPY", snaps, spot=100.0, closes=closes)
    assert res is not None
    assert res["implied_move_pct"] == 6.0
    assert res["verdict"] == "Overpriced (Sell Vol)"


def test_uoa_signal_log_and_list(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "test_signals.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    from finance_app.config import get_settings

    get_settings.cache_clear()
    from finance_app.db import init_db, list_uoa_signals, log_uoa_signals

    init_db()
    inserted = log_uoa_signals(
        [
            {
                "contract": "SPY270115C00500000",
                "underlying": "SPY",
                "type": "call",
                "strike": 500.0,
                "expiration": "2027-01-15",
                "dte": 30,
                "side": "ask",
                "score": 45.0,
                "notional": 120000.0,
                "volume": 300,
                "open_interest": 100,
                "mid": 4.0,
                "reasons": ["Vol 3.0x OI"],
            }
        ],
        {"SPY": {"mid": 502.0}},
    )
    assert inserted == 1
    out = list_uoa_signals(limit=10)
    assert out["summary"]["total"] == 1
    assert out["rows"][0]["contract"] == "SPY270115C00500000"
    get_settings.cache_clear()


def test_summarize_option_trades() -> None:
    trades = [
        {"s": 100, "p": 3.5},
        {"s": 50, "p": 3.55},
        {"s": 5, "p": 3.6},
    ]
    s = summarize_option_trades(trades)
    assert s["total_prints"] == 3
    assert s["total_contracts"] == 155
    assert s["max_single_print"] == 100
    assert s["block_prints_25plus"] == 2
    assert s["block_share_pct"] == 96.8


def test_normalize_stock_auctions() -> None:
    payload = {
        "auctions": {
            "SPY": [
                {
                    "d": "2026-12-07",
                    "o": [{"p": 720.0, "s": 10000, "x": "P", "c": "O"}],
                    "c": [{"p": 721.0, "s": 50000, "x": "P", "c": "6"}],
                }
            ]
        }
    }
    rows = normalize_stock_auctions(payload)
    assert len(rows) == 2
    assert rows[0]["session"] == "close"
    assert rows[0]["notional"] == 36050000.0
    assert rows[1]["session"] == "open"


def test_compute_rvol_and_macro_catalyst() -> None:
    from datetime import date

    bars = [
        {"t": "2026-12-04T14:30:00Z", "v": 1000},
        {"t": "2026-12-04T14:45:00Z", "v": 1000},
        {"t": "2026-12-04T15:00:00Z", "v": 9999},  # after today's cutoff
        {"t": "2026-12-07T14:30:00Z", "v": 2500},
        {"t": "2026-12-07T14:45:00Z", "v": 1500},
    ]
    rv = compute_rvol_from_bars(bars)
    assert rv is not None
    assert rv["today_vol"] == 4000
    assert rv["avg_vol_at_time"] == 2000
    assert rv["rvol"] == 2.0

    cat = next_macro_catalyst(date(2026, 12, 8))
    assert cat is not None
    assert cat["event"] == "CPI"
    assert cat["days"] == 2


def test_repeat_flow_map(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "test_repeat.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    from finance_app.config import get_settings

    get_settings.cache_clear()
    from finance_app.db import get_conn, get_repeat_flow_map, init_db

    init_db()
    with get_conn() as conn:
        for dt in ("2026-12-06T15:00:00+00:00", "2026-12-07T15:00:00+00:00"):
            conn.execute(
                """
                INSERT INTO uoa_signal_log(
                    contract, underlying, opt_type, strike, expiration, dte,
                    side, score, notional, volume, open_interest,
                    spot_at_alert, contract_mid_at_alert, reasons_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "NVDA270115C00150000",
                    "NVDA",
                    "call",
                    150.0,
                    "2027-01-15",
                    38,
                    "ask",
                    40.0,
                    60000.0,
                    200,
                    100,
                    140.0,
                    3.0,
                    "[]",
                    dt,
                ),
            )
        conn.commit()
    rmap = get_repeat_flow_map(["NVDA"])
    assert "NVDA270115C00150000" in rmap
    assert rmap["NVDA270115C00150000"]["days"] == 2
    assert rmap["NVDA270115C00150000"]["hits"] == 2
    get_settings.cache_clear()


def test_compute_wall_breakout_map() -> None:
    gex = {"spot": 100.0, "call_wall": 105.0, "put_wall": 95.0}
    pinned = compute_wall_breakout_map(gex, {"implied_move_pct": 3.0})
    assert pinned is not None
    assert pinned["status"] == "Pinned Inside Walls"

    gex_up = {"spot": 100.0, "call_wall": 104.0, "put_wall": 90.0}
    up = compute_wall_breakout_map(gex_up, {"implied_move_pct": 5.0})
    assert up is not None
    assert up["status"] == "Upside Wall Breakout"
    assert up["breaks_call_wall"] is True
    assert up["breaks_put_wall"] is False


def test_compute_hourly_profile() -> None:
    # 14:30 UTC in Dec (EST, UTC-5) = 9:30 AM ET -> hour 9
    # 15:00 UTC in Dec = 10:00 AM ET -> hour 10
    bars = [
        {"t": "2026-12-07T14:30:00Z", "o": 100.0, "h": 103.0, "l": 99.0, "c": 102.0, "v": 50000},
        {"t": "2026-12-07T15:00:00Z", "o": 102.0, "h": 102.5, "l": 101.5, "c": 102.0, "v": 15000},
    ]
    prof = compute_hourly_profile(bars)
    assert len(prof["hours"]) == 2
    assert prof["latest_day"] == "2026-12-07"
    assert prof["hours"][0]["today_volume"] == 50000
    assert prof["hours"][0]["vol_vs_avg"] == 1.0
    assert prof["summary"]["most_volatile_hour"] == "9–10 AM"
    assert prof["summary"]["highest_volume_hour"] == "9–10 AM"


def test_compute_cumulative_volume_curve() -> None:
    bars = [
        {"t": "2026-12-04T14:30:00Z", "v": 1000},
        {"t": "2026-12-04T14:35:00Z", "v": 2000},
        {"t": "2026-12-07T14:30:00Z", "v": 1500},
        {"t": "2026-12-07T14:35:00Z", "v": 3500},
    ]
    curve = compute_cumulative_volume_curve(bars)
    assert curve["latest_day"] == "2026-12-07"
    assert curve["sample_days"] == 1
    assert curve["points"][0]["time"] == "09:30"
    assert curve["points"][0]["avg_cum_vol"] == 1000
    assert curve["points"][0]["today_cum_vol"] == 1500
    assert curve["points"][1]["time"] == "09:35"
    assert curve["points"][1]["avg_cum_vol"] == 3000
    assert curve["points"][1]["today_cum_vol"] == 5000


def test_compute_historical_analytics() -> None:
    bars = [
        {"t": "2025-11-03T05:00:00Z", "c": 100.0},
        {"t": "2025-11-04T05:00:00Z", "c": 110.0},
        {"t": "2025-12-01T05:00:00Z", "c": 99.0},
        {"t": "2025-12-02T05:00:00Z", "c": 120.0},
    ]
    res = compute_historical_analytics(bars)
    s = res["summary"]
    assert s is not None
    assert s["total_return_pct"] == 20.0
    assert s["max_drawdown_pct"] == -10.0
    assert s["sortino"] is not None
    assert len(res["drawdowns"]) == 1
    assert res["drawdowns"][0]["depth_pct"] == -10.0
    assert len(res["best_days"]) == 3
    assert len(res["conditional_stats"]) == 4
    assert len(res["monthly_heatmap"]["rows"]) == 1
    assert len(res["weekday_stats"]) >= 1
    assert sum(b["count"] for b in res["return_histogram"]) == 3


def test_summarize_tick_microstructure() -> None:
    trades = [
        {"t": "2026-12-07T15:00:02Z", "p": 100.5, "s": 200, "x": "Q"},
        {"t": "2026-12-07T15:00:01Z", "p": 100.0, "s": 50, "x": "V"},
    ]
    quotes = [
        {"t": "2026-12-07T15:00:02Z", "bp": 100.40, "ap": 100.60, "bs": 30, "as": 10},
    ]
    res = summarize_tick_microstructure(trades, quotes)
    s = res["summary"]
    assert s["trade_prints"] == 2
    assert s["total_shares"] == 250
    assert s["vwap"] == 100.4
    assert s["odd_lot_pct"] == 50.0
    assert s["block_prints_100plus"] == 1
    assert s["avg_spread_cents"] == 20.0
    assert s["quote_imbalance_pct"] == 50.0
