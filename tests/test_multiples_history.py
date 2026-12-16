"""Point-in-time valuation multiples (no network)."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import finance_app.metrics.multiples_history as mh  # noqa: E402

D = dt.date.fromisoformat


def f(start, end, val, filed, accn, fy, fp, form="10-Q"):
    return {"start": start, "end": end, "val": val, "filed": filed, "accn": accn, "fy": fy, "fp": fp, "form": form}


def keyed(rows):
    out = {}
    for r in rows:
        key = (r["start"], r["end"])
        if key not in out or r["filed"] < out[key]["filed"]:
            out[key] = r
    return out


def sample_facts(q2_eps_six=3.27, q2_eps_three=1.68, q2_shares=10.0):
    eps = [
        f("2024-01-01", "2024-03-31", 0.98, "2024-05-01", "A24Q1", 2024, "Q1"),
        f("2024-01-01", "2024-06-30", 2.24, "2024-08-02", "A24Q2", 2024, "Q2"),
        f("2024-01-01", "2024-09-30", 3.67, "2024-11-01", "A24Q3", 2024, "Q3"),
        f("2023-01-01", "2023-12-31", 2.90, "2025-02-07", "A24K", 2024, "FY", "10-K"),
        f("2024-01-01", "2024-12-31", 5.53, "2025-02-07", "A24K", 2024, "FY", "10-K"),
        f("2025-01-01", "2025-03-31", 1.59, "2025-05-02", "A25Q1", 2025, "Q1"),
        f("2025-01-01", "2025-06-30", q2_eps_six, "2025-08-01", "A25Q2", 2025, "Q2"),
        f("2025-04-01", "2025-06-30", q2_eps_three, "2025-08-01", "A25Q2", 2025, "Q2"),
        # a later restatement of FY2024 must be ignored (first-reported wins)
        f("2024-01-01", "2024-12-31", 9.99, "2026-02-06", "A25K", 2025, "FY", "10-K"),
    ]
    revenue = [
        f("2024-01-01", "2024-06-30", 200.0, "2024-08-02", "A24Q2", 2024, "Q2"),
        f("2024-01-01", "2024-12-31", 420.0, "2025-02-07", "A24K", 2024, "FY", "10-K"),
        f("2025-01-01", "2025-06-30", 240.0, "2025-08-01", "A25Q2", 2025, "Q2"),
    ]
    ocf = [  # cash flow statements are year-to-date only
        f("2024-01-01", "2024-06-30", 50.0, "2024-08-02", "A24Q2", 2024, "Q2"),
        f("2024-01-01", "2024-12-31", 110.0, "2025-02-07", "A24K", 2024, "FY", "10-K"),
        f("2025-01-01", "2025-06-30", 70.0, "2025-08-01", "A25Q2", 2025, "Q2"),
    ]
    capex = [
        f("2024-01-01", "2024-06-30", 20.0, "2024-08-02", "A24Q2", 2024, "Q2"),
        f("2024-01-01", "2024-12-31", 45.0, "2025-02-07", "A24K", 2024, "FY", "10-K"),
        f("2025-01-01", "2025-06-30", 30.0, "2025-08-01", "A25Q2", 2025, "Q2"),
    ]
    equity = [
        f(None, "2025-06-30", 500.0, "2025-08-01", "A25Q2", 2025, "Q2"),
        f(None, "2024-12-31", 480.0, "2025-02-07", "A24K", 2024, "FY", "10-K"),
    ]
    shares = [
        f("2025-04-01", "2025-06-30", q2_shares, "2025-08-01", "A25Q2", 2025, "Q2"),
        f("2025-01-01", "2025-06-30", q2_shares + 0.2, "2025-08-01", "A25Q2", 2025, "Q2"),
        f("2025-01-01", "2025-03-31", 10.1, "2025-05-02", "A25Q1", 2025, "Q1"),
    ]
    return {
        "eps": keyed(eps), "revenue": keyed(revenue), "ocf": keyed(ocf), "capex": keyed(capex),
        "equity": keyed(equity), "shares": keyed(shares),
    }


RELEASES = [D("2025-02-06"), D("2025-05-01"), D("2025-07-31")]


def by_label(reports):
    return {r["label"]: r for r in reports}


def test_ttm_figures_use_year_to_date_math():
    reps = by_label(mh.build_reports(sample_facts(), [], RELEASES))
    q4, q1, q2 = reps["Q4 FY2024"], reps["Q1 FY2025"], reps["Q2 FY2025"]
    assert q4["ttm_eps"] == pytest.approx(5.53)
    assert q4["quarter_eps"] == pytest.approx(5.53 - 3.67)
    assert q1["ttm_eps"] == pytest.approx(1.59 + 5.53 - 0.98)
    assert q2["ttm_eps"] == pytest.approx(3.27 + 5.53 - 2.24)
    assert q2["ttm_revenue"] == pytest.approx(240 + 420 - 200)
    assert q2["ttm_fcf"] == pytest.approx((70 + 110 - 50) - (30 + 45 - 20))
    assert q2["equity"] == pytest.approx(500)
    assert q2["shares"] == pytest.approx(10.0)  # the quarter's own figure, not year-to-date


def test_release_dates_prefer_8k_then_calendar_then_filing():
    reps = by_label(mh.build_reports(sample_facts(), [], RELEASES))
    assert reps["Q4 FY2024"]["release"] == D("2025-02-06")
    assert reps["Q4 FY2024"]["release_source"] == "8-K"
    reps = by_label(mh.build_reports(sample_facts(), [], [], (D("2025-04-30"),)))
    assert reps["Q1 FY2025"]["release"] == D("2025-04-30")
    assert reps["Q1 FY2025"]["release_source"] == "calendar"
    assert reps["Q2 FY2025"]["release"] == D("2025-08-01")
    assert reps["Q2 FY2025"]["release_source"] == "10-Q"


def test_splits_scale_eps_down_and_shares_up():
    # 10-for-1 split on 2025-06-10; Q2 2025 was filed afterwards on the new basis
    facts = sample_facts(q2_eps_six=0.327, q2_eps_three=0.168, q2_shares=100.0)
    reps = by_label(mh.build_reports(facts, [(D("2025-06-10"), 10.0)], RELEASES))
    assert reps["Q1 FY2025"]["ttm_eps"] == pytest.approx((1.59 + 5.53 - 0.98) / 10)
    assert reps["Q1 FY2025"]["shares"] == pytest.approx(101.0)
    assert reps["Q2 FY2025"]["ttm_eps"] == pytest.approx(0.327 + 0.553 - 0.224)
    assert reps["Q2 FY2025"]["shares"] == pytest.approx(100.0)


def test_no_look_ahead_and_before_open_same_day():
    days = list(pd.bdate_range("2025-07-28", "2025-08-05").date)
    prices = pd.DataFrame({"date": days, "close": [100.0] * len(days)})

    reports = mh.schedule(mh.build_reports(sample_facts(), [], RELEASES), days)
    rows = {r["date"]: r for r in mh.daily_rows(prices, reports)}
    assert rows["2025-07-31"]["pe"] == pytest.approx(100 / 6.14, abs=0.01)  # Q2 out after the close
    assert rows["2025-07-31"]["ps"] is None  # Q1 had no revenue figure in this sample
    aug1 = rows["2025-08-01"]
    assert aug1["as_of"] == "Q2 FY2025"
    assert aug1["pe"] == pytest.approx(100 / 6.56, abs=0.01)
    assert aug1["ps"] == pytest.approx(100 * 10 / 460, abs=0.01)
    assert aug1["pb"] == pytest.approx(100 * 10 / 500, abs=0.01)
    assert aug1["pfcf"] == pytest.approx(100 * 10 / 75, abs=0.01)
    assert aug1["market_cap"] == 1000

    reports = mh.schedule(mh.build_reports(sample_facts(), [], RELEASES), days, before_open={D("2025-07-31")})
    rows = {r["date"]: r for r in mh.daily_rows(prices, reports)}
    assert rows["2025-07-31"]["as_of"] == "Q2 FY2025"


def test_negative_denominators_leave_blanks():
    assert mh._ratio(100, -5) is None
    assert mh._ratio(100, 0) is None
    assert mh._ratio(None, 5) is None


def test_detect_splits_from_raw_and_adjusted_closes():
    days = pd.bdate_range("2025-06-04", periods=6)
    raw = [100.0, 101.0, 102.0, 10.3, 10.4, 10.2]  # 10-for-1 effective on the 4th day
    adj = [9.9, 10.0, 10.1, 10.3, 10.4, 10.2 * 0.99]  # last step: a dividend, not a split
    found = mh.detect_splits(pd.DataFrame({"date": days, "close": raw, "adj_close": adj}))
    assert found == [(days[3].date(), 10.0)]
    assert mh._snap_ratio(1.5) == pytest.approx(1.5)
    assert mh._snap_ratio(1.25) == pytest.approx(1.25)
    assert mh._snap_ratio(20.3) == pytest.approx(20.0)
    assert mh._snap_ratio(0.1) == pytest.approx(0.1)  # 1-for-10 reverse split
    assert mh._snap_ratio(1.43) is None


def test_extract_facts_keeps_first_reported_and_instants():
    cf = {"facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": [
            {"start": "2025-01-01", "end": "2025-03-31", "val": 1.0, "filed": "2025-05-01", "form": "10-Q", "accn": "a"},
            {"start": "2025-01-01", "end": "2025-03-31", "val": 1.1, "filed": "2026-05-01", "form": "10-Q", "accn": "b"},
            {"start": "2025-01-01", "end": "2025-03-31", "val": 9.0, "filed": "2025-04-01", "form": "8-K", "accn": "c"},
        ]}},
        "StockholdersEquity": {"units": {"USD": [
            {"end": "2025-03-31", "val": 50.0, "filed": "2025-05-01", "form": "10-Q", "accn": "a"},
        ]}},
    }}}
    facts = mh.extract_facts(cf)
    assert facts["eps"][("2025-01-01", "2025-03-31")]["val"] == 1.0
    assert facts["equity"][(None, "2025-03-31")]["val"] == 50.0


def _patch(monkeypatch, ohlcv, cik="0000000001", facts=None):
    monkeypatch.setattr(mh, "get_or_fetch_ohlcv", lambda *a, **k: ohlcv)
    monkeypatch.setattr(mh, "load_ohlcv", lambda *a, **k: ohlcv.copy())
    monkeypatch.setattr(mh, "yahoo_splits", lambda s: [])
    monkeypatch.setattr(mh, "cik_for", lambda s: cik)
    monkeypatch.setattr(mh, "fetch_facts", lambda c: facts or sample_facts())
    monkeypatch.setattr(mh, "fetch_release_dates", lambda c, since: RELEASES)
    monkeypatch.setattr(mh, "load_earnings_events", lambda s: pd.DataFrame())


def test_compute_multiples_history_end_to_end(monkeypatch):
    days = pd.bdate_range("2025-01-02", "2025-08-08")
    ohlcv = pd.DataFrame({"date": days, "close": 50.0, "adj_close": 49.0, "source": "yfinance"})
    _patch(monkeypatch, ohlcv)
    out = mh.compute_multiples_history("test", "2025-06-01", "2025-08-08")
    assert out["symbol"] == "TEST"
    assert out["rows"][0]["date"] == "2025-06-02"
    assert out["rows"][0]["as_of"] == "Q1 FY2025"
    assert out["rows"][-1]["pe"] == pytest.approx(50 / 6.56, abs=0.01)
    assert [r["label"] for r in out["reports"]] == ["Q1 FY2025", "Q2 FY2025"]
    assert out["reports"][0]["effective"] is None  # already in effect when the period starts
    assert out["reports"][1]["effective"] == "2025-08-01"
    assert out["summary"]["pe"]["latest"] == out["rows"][-1]["pe"]
    assert out["summary"]["ps"]["latest"] == pytest.approx(50 * 10 / 460, abs=0.01)


def test_raw_tiingo_closes_are_split_adjusted(monkeypatch):
    days = pd.bdate_range("2025-06-02", "2025-06-13")
    raw = [1000.0] * 6 + [100.0] * 4  # 10-for-1 on 2025-06-10
    ohlcv = pd.DataFrame({"date": days, "close": raw, "adj_close": [100.0] * 10, "source": "tiingo"})
    _patch(monkeypatch, ohlcv)
    out = mh.compute_multiples_history("test", "2025-06-02", "2025-06-13")
    assert out["splits"] == [{"date": "2025-06-10", "ratio": 10.0}]
    assert {r["close"] for r in out["rows"]} == {100.0}


def test_price_only_when_no_sec_filer(monkeypatch):
    days = pd.bdate_range("2025-01-02", "2025-02-28")
    ohlcv = pd.DataFrame({"date": days, "close": 10.0, "adj_close": 10.0, "source": "tiingo"})
    _patch(monkeypatch, ohlcv, cik=None)
    out = mh.compute_multiples_history("SPY", "2025-01-15", "2025-02-28")
    assert out["rows"] and all(r["pe"] is None for r in out["rows"])
    assert any("price only" in w for w in out["warnings"])


def test_shares_fall_back_to_net_income_over_eps():
    facts = sample_facts()
    facts["shares"] = {}
    facts["net_income"] = keyed([
        f("2025-04-01", "2025-06-30", 16.8, "2025-08-01", "A25Q2", 2025, "Q2"),
    ])
    reps = by_label(mh.build_reports(facts, [], RELEASES))
    assert reps["Q2 FY2025"]["shares"] == pytest.approx(16.8 / 1.68)
    assert reps["Q1 FY2025"]["shares"] is None


def test_period_basis_counts_from_quarter_end():
    days = list(pd.bdate_range("2025-06-26", "2025-08-05").date)
    prices = pd.DataFrame({"date": days, "close": [100.0] * len(days)})
    reports = mh.schedule(mh.build_reports(sample_facts(), [], RELEASES), days, basis="period")
    rows = {r["date"]: r for r in mh.daily_rows(prices, reports)}
    assert rows["2025-06-27"]["as_of"] == "Q1 FY2025"
    assert rows["2025-06-30"]["as_of"] == "Q2 FY2025"  # a month before the 7/31 release
    assert rows["2025-06-30"]["pe"] == pytest.approx(100 / 6.56, abs=0.01)


def test_compute_rejects_unknown_basis(monkeypatch):
    with pytest.raises(ValueError):
        mh.compute_multiples_history("X", "2025-01-01", "2025-02-01", basis="fiscal")


def test_compute_period_basis_end_to_end(monkeypatch):
    days = pd.bdate_range("2025-01-02", "2025-08-08")
    ohlcv = pd.DataFrame({"date": days, "close": 50.0, "adj_close": 49.0, "source": "yfinance"})
    _patch(monkeypatch, ohlcv)
    out = mh.compute_multiples_history("test", "2025-06-01", "2025-08-08", basis="period")
    assert out["basis"] == "period"
    assert out["reports"][-1]["effective"] == "2025-06-30"
    assert "quarter-end" in out["method"]


def test_eps_falls_back_to_net_income_over_shares():
    facts = sample_facts()
    facts["eps"] = {}  # e.g. EPS tagged only per share class
    facts["net_income"] = keyed([
        f("2024-01-01", "2024-06-30", 22.0, "2024-08-02", "A24Q2", 2024, "Q2"),
        f("2024-01-01", "2024-12-31", 55.0, "2025-02-07", "A24K", 2024, "FY", "10-K"),
        f("2025-01-01", "2025-06-30", 33.0, "2025-08-01", "A25Q2", 2025, "Q2"),
    ])
    reps = by_label(mh.build_reports(facts, [], RELEASES))
    assert reps["Q2 FY2025"]["ttm_eps"] == pytest.approx((33 + 55 - 22) / 10.0)


def test_continuing_operations_eps_fills_in_only_when_plain_eps_is_missing():
    def fact(tag_val, start, end, filed):
        return {"start": start, "end": end, "val": tag_val, "filed": filed, "form": "10-K",
                "fp": "FY", "fy": 2025, "accn": "K"}

    both = {"facts": {"us-gaap": {
        "EarningsPerShareDiluted": {"units": {"USD/shares": [fact(4.0, "2025-01-01", "2025-12-31", "2026-02-01")]}},
        "IncomeLossFromContinuingOperationsPerDilutedShare": {"units": {"USD/shares": [
            fact(4.5, "2025-01-01", "2025-12-31", "2026-02-01"),
            fact(3.0, "2024-01-01", "2024-12-31", "2025-02-01"),
        ]}},
    }}}
    eps = mh.extract_facts(both)["eps"]
    assert eps[("2025-01-01", "2025-12-31")]["val"] == 4.0  # plain EPS wins in the same filing
    assert eps[("2024-01-01", "2024-12-31")]["val"] == 3.0  # continuing-ops EPS fills the gap
