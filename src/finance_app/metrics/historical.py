from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime
from typing import Any, Optional

_MONTH_LABELS = [
    ("01", "Jan"),
    ("02", "Feb"),
    ("03", "Mar"),
    ("04", "Apr"),
    ("05", "May"),
    ("06", "Jun"),
    ("07", "Jul"),
    ("08", "Aug"),
    ("09", "Sep"),
    ("10", "Oct"),
    ("11", "Nov"),
    ("12", "Dec"),
]

_WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri"]


def _days_between(d1: str, d2: str) -> int:
    try:
        return (datetime.strptime(d2, "%Y-%m-%d") - datetime.strptime(d1, "%Y-%m-%d")).days
    except ValueError:
        return 0


def compute_historical_analytics(
    bars: list[dict[str, Any]],
    *,
    benchmark_bars: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    Compute dense multi-year quant analytics from daily OHLCV bars:
      - Summary risk/return ratios (CAGR, Sharpe, Sortino, Calmar, Profit Factor, RSI-14, SMAs)
      - Equity & underwater drawdown curve vs benchmark
      - Rolling 1Y (252-day) return, volatility, and Sharpe
      - Monthly seasonality heatmap + Avg & Win Rate
      - Top 10 drawdown episodes (peak, trough, recovery, duration)
      - Top 10 best & worst single days
      - Conditional next-day edge (after big up/down days & streaks)
      - Weekday stats & daily return histogram
    """
    clean: list[dict[str, Any]] = []
    for b in bars:
        t_raw = str(b.get("t") or "")[:10]
        c_val = float(b.get("c") or 0.0)
        if len(t_raw) == 10 and c_val > 0:
            clean.append(
                {
                    "date": t_raw,
                    "o": float(b.get("o") or c_val),
                    "h": float(b.get("h") or c_val),
                    "l": float(b.get("l") or c_val),
                    "c": c_val,
                    "v": int(b.get("v") or 0),
                }
            )
    clean.sort(key=lambda x: x["date"])

    if len(clean) < 2:
        return {
            "summary": None,
            "equity_curve": [],
            "rolling_1y": [],
            "monthly_heatmap": {"rows": [], "month_summary": []},
            "drawdowns": [],
            "best_days": [],
            "worst_days": [],
            "conditional_stats": [],
            "weekday_stats": [],
            "return_histogram": [],
        }

    bench_map: dict[str, float] = {}
    if benchmark_bars:
        for b in benchmark_bars:
            t_raw = str(b.get("t") or "")[:10]
            c_val = float(b.get("c") or 0.0)
            if len(t_raw) == 10 and c_val > 0:
                bench_map[t_raw] = c_val

    first_close = clean[0]["c"]
    first_bench: Optional[float] = None
    for row in clean:
        if row["date"] in bench_map:
            first_bench = bench_map[row["date"]]
            break

    peak = first_close
    peak_date = clean[0]["date"]
    max_dd = 0.0
    daily_rets: list[float] = []
    daily_rows: list[dict[str, Any]] = []
    curve_all: list[dict[str, Any]] = []

    month_first_last: dict[tuple[str, str], list[float]] = defaultdict(list)
    year_first_last: dict[str, list[float]] = defaultdict(list)
    weekday_rets: dict[int, list[float]] = defaultdict(list)

    # Drawdown episode tracking
    dd_episodes: list[dict[str, Any]] = []
    in_dd = False
    cur_trough = first_close
    cur_trough_date = first_close and clean[0]["date"]

    # Streak tracking
    max_win_streak = 0
    max_loss_streak = 0
    cur_win = 0
    cur_loss = 0

    for idx, row in enumerate(clean):
        d_str = row["date"]
        close = row["c"]

        if close >= peak:
            if in_dd and cur_trough < peak:
                depth = ((cur_trough - peak) / peak) * 100.0
                if depth <= -2.0:
                    dd_episodes.append(
                        {
                            "peak_date": peak_date,
                            "trough_date": cur_trough_date,
                            "recovery_date": d_str,
                            "depth_pct": round(depth, 2),
                            "to_trough_days": _days_between(peak_date, cur_trough_date),
                            "recovery_days": _days_between(cur_trough_date, d_str),
                            "total_days": _days_between(peak_date, d_str),
                        }
                    )
            peak = close
            peak_date = d_str
            cur_trough = close
            cur_trough_date = d_str
            in_dd = False
        else:
            in_dd = True
            if close < cur_trough:
                cur_trough = close
                cur_trough_date = d_str

        dd_pct = ((close - peak) / peak) * 100.0
        if dd_pct < max_dd:
            max_dd = dd_pct
        ret_total = ((close - first_close) / first_close) * 100.0

        bench_ret: Optional[float] = None
        if first_bench and d_str in bench_map:
            bench_ret = round(((bench_map[d_str] - first_bench) / first_bench) * 100.0, 2)

        curve_all.append(
            {
                "date": d_str,
                "close": round(close, 2),
                "return_pct": round(ret_total, 2),
                "drawdown_pct": round(dd_pct, 2),
                "bench_return_pct": bench_ret,
            }
        )

        yr, mo = d_str[:4], d_str[5:7]
        month_first_last[(yr, mo)].append(close)
        year_first_last[yr].append(close)

        if idx > 0:
            prev_c = clean[idx - 1]["c"]
            d_ret = ((close - prev_c) / prev_c) * 100.0
            daily_rets.append(d_ret)
            daily_rows.append(
                {
                    "date": d_str,
                    "ret_pct": round(d_ret, 2),
                    "close": round(close, 2),
                    "volume": row["v"],
                }
            )
            if d_ret > 0:
                cur_win += 1
                cur_loss = 0
                if cur_win > max_win_streak:
                    max_win_streak = cur_win
            elif d_ret < 0:
                cur_loss += 1
                cur_win = 0
                if cur_loss > max_loss_streak:
                    max_loss_streak = cur_loss
            try:
                wd = datetime.strptime(d_str, "%Y-%m-%d").weekday()
                if 0 <= wd <= 4:
                    weekday_rets[wd].append(d_ret)
            except ValueError:
                pass

    # Include currently open drawdown if meaningful
    if in_dd and cur_trough < peak:
        depth = ((cur_trough - peak) / peak) * 100.0
        if depth <= -2.0:
            dd_episodes.append(
                {
                    "peak_date": peak_date,
                    "trough_date": cur_trough_date,
                    "recovery_date": None,
                    "depth_pct": round(depth, 2),
                    "to_trough_days": _days_between(peak_date, cur_trough_date),
                    "recovery_days": None,
                    "total_days": _days_between(peak_date, clean[-1]["date"]),
                }
            )

    dd_episodes.sort(key=lambda x: x["depth_pct"])
    top_drawdowns = dd_episodes[:10]

    # Downsample equity curve to <= 350 points
    step = max(1, len(curve_all) // 350)
    equity_curve = curve_all[::step]
    if equity_curve[-1]["date"] != curve_all[-1]["date"]:
        equity_curve.append(curve_all[-1])

    # Rolling 252-day metrics
    rolling_all: list[dict[str, Any]] = []
    if len(daily_rets) >= 252:
        for i in range(252, len(daily_rets)):
            window = daily_rets[i - 252 : i]
            c_now = clean[i + 1]["c"]
            c_prev = clean[i + 1 - 252]["c"]
            r_1y = ((c_now - c_prev) / c_prev) * 100.0
            m_w = sum(window) / 252.0
            v_w = sum((x - m_w) ** 2 for x in window) / 251.0
            vol_1y = math.sqrt(v_w) * math.sqrt(252.0)
            sh_1y = (m_w * 252.0) / vol_1y if vol_1y > 0 else 0.0
            rolling_all.append(
                {
                    "date": clean[i + 1]["date"],
                    "rolling_ret_1y": round(r_1y, 2),
                    "rolling_vol_1y": round(vol_1y, 2),
                    "rolling_sharpe_1y": round(sh_1y, 2),
                }
            )
    r_step = max(1, len(rolling_all) // 250) if rolling_all else 1
    rolling_1y = rolling_all[::r_step]
    if rolling_all and rolling_1y[-1]["date"] != rolling_all[-1]["date"]:
        rolling_1y.append(rolling_all[-1])

    # Summary stats
    last_close = clean[-1]["c"]
    total_ret = ((last_close - first_close) / first_close) * 100.0
    years_span = max(len(clean) / 252.0, 1.0 / 252.0)
    cagr = (
        ((last_close / first_close) ** (1.0 / years_span) - 1.0) * 100.0
        if last_close > 0 and first_close > 0
        else 0.0
    )
    mean_d = sum(daily_rets) / len(daily_rets) if daily_rets else 0.0
    var_d = (
        sum((r - mean_d) ** 2 for r in daily_rets) / max(len(daily_rets) - 1, 1)
        if daily_rets
        else 0.0
    )
    std_d = math.sqrt(var_d)
    ann_vol = std_d * math.sqrt(252.0)
    sharpe = ((mean_d * 252.0) / ann_vol) if ann_vol > 0 else 0.0

    neg_rets = [r for r in daily_rets if r < 0]
    pos_rets = [r for r in daily_rets if r > 0]
    down_dev = (
        math.sqrt(sum(r * r for r in neg_rets) / len(daily_rets)) * math.sqrt(252.0)
        if neg_rets and daily_rets
        else 0.0
    )
    sortino = ((mean_d * 252.0) / down_dev) if down_dev > 0 else 0.0
    calmar = (cagr / abs(max_dd)) if max_dd < 0 else 0.0
    profit_factor = (
        sum(pos_rets) / abs(sum(neg_rets)) if neg_rets and abs(sum(neg_rets)) > 0 else 0.0
    )
    win_rate = (len(pos_rets) / len(daily_rets)) * 100.0 if daily_rets else 0.0
    avg_up = (sum(pos_rets) / len(pos_rets)) if pos_rets else 0.0
    avg_dn = (sum(neg_rets) / len(neg_rets)) if neg_rets else 0.0

    # SMAs, 52W High/Low, RSI-14
    closes_only = [r["c"] for r in clean]
    sma_50 = round(sum(closes_only[-50:]) / 50.0, 2) if len(closes_only) >= 50 else None
    sma_200 = round(sum(closes_only[-200:]) / 200.0, 2) if len(closes_only) >= 200 else None
    high_52w = max(r["h"] for r in clean[-252:])
    low_52w = min(r["l"] for r in clean[-252:])
    pct_from_52w_high = round(((last_close - high_52w) / high_52w) * 100.0, 2) if high_52w > 0 else None

    rsi_14: Optional[float] = None
    if len(daily_rets) >= 14:
        last14 = daily_rets[-14:]
        gains = sum(r for r in last14 if r > 0) / 14.0
        losses = abs(sum(r for r in last14 if r < 0)) / 14.0
        if losses == 0:
            rsi_14 = 100.0
        else:
            rs = gains / losses
            rsi_14 = round(100.0 - (100.0 / (1.0 + rs)), 1)

    # Top 10 best / worst days
    sorted_by_ret = sorted(daily_rows, key=lambda x: x["ret_pct"], reverse=True)
    best_days = sorted_by_ret[:10]
    worst_days = list(reversed(sorted_by_ret[-10:]))

    # Conditional next-day probabilities
    def _cond_bucket(label: str, indices: list[int]) -> dict[str, Any]:
        next_rets = [daily_rets[i + 1] for i in indices if i + 1 < len(daily_rets)]
        if not next_rets:
            return {"condition": label, "occurrences": 0, "next_avg_pct": None, "next_win_pct": None}
        wins = sum(1 for r in next_rets if r > 0)
        return {
            "condition": label,
            "occurrences": len(next_rets),
            "next_avg_pct": round(sum(next_rets) / len(next_rets), 3),
            "next_win_pct": round((wins / len(next_rets)) * 100.0, 1),
        }

    up_3_idx = [i for i, r in enumerate(daily_rets) if r >= 3.0]
    dn_3_idx = [i for i, r in enumerate(daily_rets) if r <= -3.0]
    streak_3_up = [
        i
        for i in range(2, len(daily_rets))
        if daily_rets[i] > 0 and daily_rets[i - 1] > 0 and daily_rets[i - 2] > 0
    ]
    streak_3_dn = [
        i
        for i in range(2, len(daily_rets))
        if daily_rets[i] < 0 and daily_rets[i - 1] < 0 and daily_rets[i - 2] < 0
    ]
    conditional_stats = [
        _cond_bucket("After ≥ +3% Day", up_3_idx),
        _cond_bucket("After ≤ -3% Day", dn_3_idx),
        _cond_bucket("After 3+ Green Days", streak_3_up),
        _cond_bucket("After 3+ Red Days", streak_3_dn),
    ]

    # Monthly seasonality heatmap
    sorted_ym = sorted(month_first_last.keys())
    month_returns: dict[tuple[str, str], float] = {}
    prev_month_close: Optional[float] = None
    for ym in sorted_ym:
        vals = month_first_last[ym]
        last_c = vals[-1]
        ref_c = prev_month_close if prev_month_close is not None else vals[0]
        if ref_c > 0:
            month_returns[ym] = round(((last_c - ref_c) / ref_c) * 100.0, 2)
        prev_month_close = last_c

    years_sorted = sorted(year_first_last.keys(), reverse=True)
    heatmap_rows: list[dict[str, Any]] = []
    prev_yr_close: dict[str, float] = {}
    years_asc = sorted(year_first_last.keys())
    for i, y in enumerate(years_asc):
        prev_yr_close[y] = year_first_last[y][0] if i == 0 else year_first_last[years_asc[i - 1]][-1]

    for y in years_sorted:
        months_dict: dict[str, Optional[float]] = {
            mo_code: month_returns.get((y, mo_code)) for mo_code, _lbl in _MONTH_LABELS
        }
        y_ref = prev_yr_close[y]
        y_last = year_first_last[y][-1]
        y_tot = round(((y_last - y_ref) / y_ref) * 100.0, 2) if y_ref > 0 else None
        heatmap_rows.append({"year": y, "months": months_dict, "year_total_pct": y_tot})

    month_summary: list[dict[str, Any]] = []
    for mo_code, lbl in _MONTH_LABELS:
        vals = [v for (_yr, m), v in month_returns.items() if m == mo_code]
        if vals:
            avg_m = round(sum(vals) / len(vals), 2)
            win_m = round((sum(1 for v in vals if v > 0) / len(vals)) * 100.0, 1)
        else:
            avg_m = None
            win_m = None
        month_summary.append(
            {"month": mo_code, "label": lbl, "avg_pct": avg_m, "win_rate_pct": win_m}
        )

    weekday_stats: list[dict[str, Any]] = []
    for wd in range(5):
        rets = weekday_rets.get(wd) or []
        if not rets:
            continue
        weekday_stats.append(
            {
                "day": _WEEKDAY_LABELS[wd],
                "avg_ret_pct": round(sum(rets) / len(rets), 3),
                "green_pct": round((sum(1 for r in rets if r > 0) / len(rets)) * 100.0, 1),
                "samples": len(rets),
            }
        )

    bins = [
        ("<-5%", -999.0, -5.0),
        ("-5..-3%", -5.0, -3.0),
        ("-3..-2%", -3.0, -2.0),
        ("-2..-1%", -2.0, -1.0),
        ("-1..0%", -1.0, 0.0),
        ("0..1%", 0.0, 1.0),
        ("1..2%", 1.0, 2.0),
        ("2..3%", 2.0, 3.0),
        ("3..5%", 3.0, 5.0),
        (">5%", 5.0, 999.0),
    ]
    hist_counts = [0] * len(bins)
    for r in daily_rets:
        for i, (_lbl, lo, hi) in enumerate(bins):
            if lo <= r < hi or (i == len(bins) - 1 and r >= lo):
                hist_counts[i] += 1
                break
    return_histogram = [
        {"bucket": bins[i][0], "count": hist_counts[i]} for i in range(len(bins))
    ]

    return {
        "summary": {
            "start_date": clean[0]["date"],
            "end_date": clean[-1]["date"],
            "last_close": round(last_close, 2),
            "trading_days": len(clean),
            "total_return_pct": round(total_ret, 2),
            "cagr_pct": round(cagr, 2),
            "max_drawdown_pct": round(max_dd, 2),
            "ann_vol_pct": round(ann_vol, 2),
            "sharpe": round(sharpe, 2),
            "sortino": round(sortino, 2),
            "calmar": round(calmar, 2),
            "profit_factor": round(profit_factor, 2),
            "win_rate_pct": round(win_rate, 1),
            "avg_up_day_pct": round(avg_up, 2),
            "avg_down_day_pct": round(avg_dn, 2),
            "max_win_streak": max_win_streak,
            "max_loss_streak": max_loss_streak,
            "sma_50": sma_50,
            "sma_200": sma_200,
            "rsi_14": rsi_14,
            "high_52w": round(high_52w, 2),
            "low_52w": round(low_52w, 2),
            "pct_from_52w_high": pct_from_52w_high,
            "best_day": best_days[0] if best_days else None,
            "worst_day": worst_days[0] if worst_days else None,
        },
        "equity_curve": equity_curve,
        "rolling_1y": rolling_1y,
        "monthly_heatmap": {"rows": heatmap_rows, "month_summary": month_summary},
        "drawdowns": top_drawdowns,
        "best_days": best_days,
        "worst_days": worst_days,
        "conditional_stats": conditional_stats,
        "weekday_stats": weekday_stats,
        "return_histogram": return_histogram,
    }


def summarize_tick_microstructure(
    trades: list[dict[str, Any]],
    quotes: list[dict[str, Any]],
    *,
    min_size: int = 1,
) -> dict[str, Any]:
    """
    Compute tick-level microstructure stats from raw Alpaca equity trades & NBBO quotes:
      - Trade VWAP, odd-lot % (<100 sh), block prints (>=100 sh), venue breakdown
      - NBBO spread (cents & bps), avg bid/ask size, quote imbalance %
    """
    total_shares = 0
    notional_sum = 0.0
    odd_lots = 0
    blocks = 0
    by_exch: dict[str, dict[str, Any]] = defaultdict(lambda: {"prints": 0, "shares": 0})
    trade_series: list[dict[str, Any]] = []

    for tr in trades:
        px = float(tr.get("p") or 0.0)
        sz = int(tr.get("s") or 0)
        if px <= 0 or sz < min_size:
            continue
        ex = str(tr.get("x") or "—")
        total_shares += sz
        notional_sum += px * sz
        if sz < 100:
            odd_lots += 1
        else:
            blocks += 1
        by_exch[ex]["prints"] += 1
        by_exch[ex]["shares"] += sz
        trade_series.append(
            {
                "t": str(tr.get("t") or ""),
                "price": round(px, 2),
                "size": sz,
                "exchange": ex,
            }
        )
    trade_series.sort(key=lambda x: x["t"])

    n_trades = len(trade_series)
    vwap = round(notional_sum / total_shares, 2) if total_shares > 0 else None
    odd_lot_pct = round((odd_lots / n_trades) * 100.0, 1) if n_trades > 0 else None

    venues = [
        {
            "exchange": ex,
            "prints": info["prints"],
            "shares": info["shares"],
            "share_pct": round((info["shares"] / total_shares) * 100.0, 1)
            if total_shares > 0
            else 0.0,
        }
        for ex, info in by_exch.items()
    ]
    venues.sort(key=lambda x: x["shares"], reverse=True)

    spreads_cents: list[float] = []
    spreads_bps: list[float] = []
    bid_sizes: list[int] = []
    ask_sizes: list[int] = []
    quote_series: list[dict[str, Any]] = []

    for q in quotes:
        bp = float(q.get("bp") or 0.0)
        ap = float(q.get("ap") or 0.0)
        bs = int(q.get("bs") or 0)
        asz = int(q.get("as") or 0)
        if bp <= 0 or ap <= 0 or ap < bp:
            continue
        mid = (bp + ap) / 2.0
        sp_c = (ap - bp) * 100.0
        sp_bps = ((ap - bp) / mid) * 10000.0 if mid > 0 else 0.0
        spreads_cents.append(sp_c)
        spreads_bps.append(sp_bps)
        bid_sizes.append(bs)
        ask_sizes.append(asz)
        quote_series.append(
            {
                "t": str(q.get("t") or ""),
                "bid": round(bp, 2),
                "ask": round(ap, 2),
                "spread_bps": round(sp_bps, 2),
            }
        )
    quote_series.sort(key=lambda x: x["t"])

    n_quotes = len(spreads_cents)
    avg_sp_c = round(sum(spreads_cents) / n_quotes, 2) if n_quotes else None
    avg_sp_bps = round(sum(spreads_bps) / n_quotes, 2) if n_quotes else None
    avg_bs = round(sum(bid_sizes) / n_quotes, 1) if n_quotes else None
    avg_as = round(sum(ask_sizes) / n_quotes, 1) if n_quotes else None
    tot_bs = sum(bid_sizes)
    tot_as = sum(ask_sizes)
    imbalance_pct = (
        round(((tot_bs - tot_as) / (tot_bs + tot_as)) * 100.0, 1)
        if (tot_bs + tot_as) > 0
        else None
    )

    return {
        "summary": {
            "trade_prints": n_trades,
            "total_shares": total_shares,
            "vwap": vwap,
            "odd_lot_pct": odd_lot_pct,
            "block_prints_100plus": blocks,
            "quote_updates": n_quotes,
            "avg_spread_cents": avg_sp_c,
            "avg_spread_bps": avg_sp_bps,
            "avg_bid_size": avg_bs,
            "avg_ask_size": avg_as,
            "quote_imbalance_pct": imbalance_pct,
        },
        "venues": venues,
        "trade_series": trade_series[-500:],
        "quote_series": quote_series[-500:],
        "recent_trades": list(reversed(trade_series))[:30],
    }
