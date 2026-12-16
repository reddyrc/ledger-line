from __future__ import annotations

import math
from collections import defaultdict, deque
from datetime import date, datetime
from statistics import median
from typing import Any, Optional
from zoneinfo import ZoneInfo

from finance_app.ingest.alpaca import parse_occ_symbol


def _extract_quote(snap: dict[str, Any]) -> tuple[float, float, int, int, Optional[str]]:
    q = snap.get("latestQuote") or {}
    bid = float(q.get("bp") or 0.0)
    ask = float(q.get("ap") or 0.0)
    bid_sz = int(q.get("bs") or 0)
    ask_sz = int(q.get("as") or 0)
    ts = q.get("t")
    return bid, ask, bid_sz, ask_sz, ts


def _mid(bid: float, ask: float, last: float = 0.0) -> float:
    if bid > 0 and ask > 0 and ask >= bid:
        return (bid + ask) / 2.0
    if last > 0:
        return last
    return max(bid, ask, 0.0)


def _dte(expiration: str, today: Optional[date] = None) -> Optional[int]:
    ref = today or datetime.utcnow().date()
    try:
        exp_d = date.fromisoformat(expiration)
        diff = (exp_d - ref).days
        return diff if diff >= 0 else None
    except ValueError:
        return None


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _bs_gamma(spot: float, strike: float, t_years: float, iv: float, r: float = 0.04) -> float:
    if spot <= 0 or strike <= 0 or t_years <= 0 or iv <= 0:
        return 0.0
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
    return _norm_pdf(d1) / (spot * iv * sqrt_t)


def scan_uoa_from_snapshots(
    underlying: str,
    snapshots: dict[str, dict[str, Any]],
    *,
    spot: Optional[float] = None,
    open_interest_map: Optional[dict[str, int]] = None,
    min_notional: float = 25_000.0,
    min_volume: int = 25,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """
    Detect Unusual Options Activity (UOA) from Alpaca option snapshots.

    Flags contracts with outsized volume vs chain median, Volume > Open Interest,
    high dollar notional, and infers aggressor side from latestTrade vs latestQuote.
    """
    oi_map = open_interest_map or {}
    parsed_rows: list[dict[str, Any]] = []
    volumes: list[int] = []

    for occ, snap in snapshots.items():
        contract = parse_occ_symbol(occ)
        if not contract:
            continue
        dte_val = _dte(contract.expiration)
        if dte_val is None:
            continue
        bar = snap.get("dailyBar") or {}
        trade = snap.get("latestTrade") or {}
        greeks = snap.get("greeks") or {}

        vol = int(bar.get("v") or 0)
        last = float(trade.get("p") or bar.get("c") or 0.0)
        trade_size = int(trade.get("s") or 0)
        bid, ask, _bsz, _asz, ts = _extract_quote(snap)
        mid = _mid(bid, ask, last)
        oi = oi_map.get(occ)
        if oi is None and snap.get("openInterest") is not None:
            oi = int(snap.get("openInterest") or 0)

        if vol > 0:
            volumes.append(vol)

        spread_pct = (
            round(((ask - bid) / mid) * 100.0, 2)
            if (bid > 0 and ask > bid and mid > 0)
            else None
        )
        notional = round(vol * mid * 100.0, 2) if (vol > 0 and mid > 0) else 0.0
        vol_oi_ratio = round(vol / oi, 2) if (oi and oi > 0 and vol > 0) else None

        side = "mid"
        if last > 0 and bid > 0 and ask > bid:
            if last >= ask - 1e-4:
                side = "ask"
            elif last <= bid + 1e-4:
                side = "bid"

        moneyness_pct = (
            round(((contract.strike - spot) / spot) * 100.0, 2)
            if (spot and spot > 0)
            else None
        )

        parsed_rows.append(
            {
                "contract": occ,
                "underlying": underlying.upper(),
                "expiration": contract.expiration,
                "dte": dte_val,
                "type": contract.option_type,
                "strike": contract.strike,
                "bid": round(bid, 2) if bid > 0 else None,
                "ask": round(ask, 2) if ask > 0 else None,
                "last": round(last, 2) if last > 0 else None,
                "mid": round(mid, 2) if mid > 0 else None,
                "last_size": trade_size,
                "volume": vol,
                "open_interest": oi,
                "vol_oi_ratio": vol_oi_ratio,
                "notional": notional,
                "spread_pct": spread_pct,
                "side": side,
                "moneyness_pct": moneyness_pct,
                "iv": snap.get("impliedVolatility"),
                "delta": greeks.get("delta"),
                "gamma": greeks.get("gamma"),
                "theta": greeks.get("theta"),
                "vega": greeks.get("vega"),
                "updated_at": ts or trade.get("t") or bar.get("t"),
            }
        )

    med_vol = float(median(volumes)) if volumes else 1.0
    med_vol = max(med_vol, 1.0)

    hits: list[dict[str, Any]] = []
    for row in parsed_rows:
        vol = row["volume"]
        notional = row["notional"]
        vol_oi = row["vol_oi_ratio"]
        if vol < min_volume and notional < min_notional and not (vol_oi and vol_oi > 1.0):
            continue

        vol_ratio = round(vol / med_vol, 2)
        reasons: list[str] = []
        if vol_oi is not None and vol_oi > 1.0:
            reasons.append(f"Vol {vol_oi:.1f}x OI")
        if vol_ratio >= 3.0:
            reasons.append(f"{vol_ratio:.1f}x chain median vol")
        if notional >= min_notional:
            reasons.append(f"${notional:,.0f} notional")
        if row["side"] == "ask":
            reasons.append("ask-side print")
        elif row["side"] == "bid":
            reasons.append("bid-side print")
        if row["moneyness_pct"] is not None and abs(row["moneyness_pct"]) <= 3.0:
            reasons.append("near-ATM")

        if not reasons:
            reasons.append("elevated activity")

        oi_bonus = 25.0 if (vol_oi is not None and vol_oi > 1.0) else 0.0
        score = round(vol_ratio * 10.0 + (notional / 25_000.0) * 5.0 + oi_bonus, 1)
        side_desc = (
            "filled at the ask (buyer-initiated)"
            if row["side"] == "ask"
            else (
                "filled at the bid (seller-initiated)"
                if row["side"] == "bid"
                else "filled near mid-price"
            )
        )
        oi_desc = (
            f" vs {row['open_interest']:,} open interest ({vol_oi:.1f}x OI)"
            if (vol_oi is not None and row["open_interest"])
            else f" ({vol_ratio:.1f}x chain median)"
        )
        row["vol_vs_median"] = vol_ratio
        row["score"] = score
        row["reasons"] = reasons
        row["explanation"] = (
            f"{vol:,} contracts traded (${notional:,.0f} notional){oi_desc}, {side_desc}."
        )
        hits.append(row)

    hits.sort(key=lambda r: (r["score"], r["notional"]), reverse=True)
    return hits[:limit]


def scan_arbitrage_from_snapshots(
    underlying: str,
    snapshots: dict[str, dict[str, Any]],
    *,
    spot_bid: float,
    spot_ask: float,
    risk_free: float = 0.04,
    min_edge_per_share: float = 0.05,
    max_spread_pct: float = 15.0,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """
    Scan an option chain for bid/ask-executable arbitrage & mispricing candidates:
      1. Put-Call Parity (Conversion / Reversal)
      2. Vertical Strike Monotonicity violations
      3. Butterfly Convexity violations
      4. Box Spread arbitrage
      5. Intrinsic Value Floor violations
    """
    if spot_bid <= 0 or spot_ask <= 0:
        return []

    sym_u = underlying.upper()
    by_exp_strike: dict[tuple[str, float], dict[str, dict[str, Any]]] = {}
    by_exp_type: dict[tuple[str, str], list[dict[str, Any]]] = {}
    by_exp_pairs: dict[str, list[tuple[float, dict[str, Any], dict[str, Any]]]] = defaultdict(list)

    for occ, snap in snapshots.items():
        contract = parse_occ_symbol(occ)
        if not contract:
            continue
        dte_val = _dte(contract.expiration)
        if dte_val is None:
            continue
        bid, ask, bsz, asz, ts = _extract_quote(snap)
        if bid <= 0 or ask <= 0 or ask < bid:
            continue
        mid = (bid + ask) / 2.0
        spread_pct = ((ask - bid) / mid) * 100.0 if mid > 0 else 999.0
        if spread_pct > max_spread_pct:
            continue

        entry = {
            "contract": occ,
            "expiration": contract.expiration,
            "dte": dte_val,
            "type": contract.option_type,
            "strike": contract.strike,
            "bid": bid,
            "ask": ask,
            "bid_size": bsz,
            "ask_size": asz,
            "spread_pct": round(spread_pct, 2),
            "updated_at": ts,
        }
        by_exp_strike.setdefault((contract.expiration, contract.strike), {})[
            contract.option_type
        ] = entry
        by_exp_type.setdefault((contract.expiration, contract.option_type), []).append(
            entry
        )

    hits: list[dict[str, Any]] = []

    # 1. Put-Call Parity (Conversion & Reversal)
    for (exp, strike), pair in by_exp_strike.items():
        call = pair.get("call")
        put = pair.get("put")
        if not call or not put:
            continue
        by_exp_pairs[exp].append((strike, call, put))

        t_years = max(call["dte"], 1) / 365.0
        pv_strike = strike * math.exp(-risk_free * t_years)

        conv_cost = spot_ask + put["ask"] - call["bid"]
        conv_edge = pv_strike - conv_cost
        if conv_edge >= min_edge_per_share:
            hits.append(
                {
                    "underlying": sym_u,
                    "strategy": "Conversion",
                    "kind": "put_call_parity",
                    "expiration": exp,
                    "dte": call["dte"],
                    "strike": strike,
                    "edge_per_share": round(conv_edge, 3),
                    "edge_per_contract": round(conv_edge * 100.0, 2),
                    "max_spread_pct": max(call["spread_pct"], put["spread_pct"]),
                    "legs": (
                        f"Buy {sym_u}@{spot_ask:.2f} + "
                        f"Buy {strike:g}P@{put['ask']:.2f} + "
                        f"Sell {strike:g}C@{call['bid']:.2f}"
                    ),
                    "explanation": (
                        f"Net cost ${conv_cost:.2f}/sh vs ${strike:g} guaranteed at expiry "
                        f"(PV ${pv_strike:.2f}) → locks in +${conv_edge:.2f}/sh (+${conv_edge*100:.2f}/contract)."
                    ),
                    "leg_items": [
                        {"action": "buy", "type": "stock", "strike": spot_ask, "price": spot_ask, "qty": 100},
                        {"action": "buy", "type": "put", "strike": strike, "price": put["ask"], "qty": 1},
                        {"action": "sell", "type": "call", "strike": strike, "price": call["bid"], "qty": 1},
                    ],
                    "updated_at": call["updated_at"] or put["updated_at"],
                }
            )

        rev_credit = spot_bid + put["bid"] - call["ask"]
        rev_edge = rev_credit - pv_strike
        if rev_edge >= min_edge_per_share:
            hits.append(
                {
                    "underlying": sym_u,
                    "strategy": "Reversal",
                    "kind": "put_call_parity",
                    "expiration": exp,
                    "dte": call["dte"],
                    "strike": strike,
                    "edge_per_share": round(rev_edge, 3),
                    "edge_per_contract": round(rev_edge * 100.0, 2),
                    "max_spread_pct": max(call["spread_pct"], put["spread_pct"]),
                    "legs": (
                        f"Short {sym_u}@{spot_bid:.2f} + "
                        f"Buy {strike:g}C@{call['ask']:.2f} + "
                        f"Sell {strike:g}P@{put['bid']:.2f}"
                    ),
                    "explanation": (
                        f"Net credit +${rev_credit:.2f}/sh vs ${strike:g} owed at expiry "
                        f"(PV ${pv_strike:.2f}) → locks in +${rev_edge:.2f}/sh (+${rev_edge*100:.2f}/contract)."
                    ),
                    "leg_items": [
                        {"action": "sell", "type": "stock", "strike": spot_bid, "price": spot_bid, "qty": 100},
                        {"action": "buy", "type": "call", "strike": strike, "price": call["ask"], "qty": 1},
                        {"action": "sell", "type": "put", "strike": strike, "price": put["bid"], "qty": 1},
                    ],
                    "updated_at": call["updated_at"] or put["updated_at"],
                }
            )

    # 2. Vertical Monotonicity & 3. Butterfly Convexity
    for (exp, opt_type), legs in by_exp_type.items():
        legs_sorted = sorted(legs, key=lambda x: x["strike"])
        for i in range(len(legs_sorted) - 1):
            low_k = legs_sorted[i]
            high_k = legs_sorted[i + 1]
            if opt_type == "call":
                edge = high_k["bid"] - low_k["ask"]
                if edge >= min_edge_per_share:
                    hits.append(
                        {
                            "underlying": sym_u,
                            "strategy": "Call Monotonicity",
                            "kind": "vertical_arb",
                            "expiration": exp,
                            "dte": low_k["dte"],
                            "strike": low_k["strike"],
                            "edge_per_share": round(edge, 3),
                            "edge_per_contract": round(edge * 100.0, 2),
                            "max_spread_pct": max(low_k["spread_pct"], high_k["spread_pct"]),
                            "legs": (
                                f"Buy {low_k['strike']:g}C@{low_k['ask']:.2f} + "
                                f"Sell {high_k['strike']:g}C@{high_k['bid']:.2f}"
                            ),
                            "explanation": (
                                f"Higher {high_k['strike']:g}C bid (${high_k['bid']:.2f}) exceeds lower {low_k['strike']:g}C ask (${low_k['ask']:.2f}) "
                                f"→ net +${edge:.2f}/sh credit with zero downside."
                            ),
                            "leg_items": [
                                {"action": "buy", "type": "call", "strike": low_k["strike"], "price": low_k["ask"], "qty": 1},
                                {"action": "sell", "type": "call", "strike": high_k["strike"], "price": high_k["bid"], "qty": 1},
                            ],
                            "updated_at": low_k["updated_at"] or high_k["updated_at"],
                        }
                    )
            else:
                edge = low_k["bid"] - high_k["ask"]
                if edge >= min_edge_per_share:
                    hits.append(
                        {
                            "underlying": sym_u,
                            "strategy": "Put Monotonicity",
                            "kind": "vertical_arb",
                            "expiration": exp,
                            "dte": low_k["dte"],
                            "strike": high_k["strike"],
                            "edge_per_share": round(edge, 3),
                            "edge_per_contract": round(edge * 100.0, 2),
                            "max_spread_pct": max(low_k["spread_pct"], high_k["spread_pct"]),
                            "legs": (
                                f"Buy {high_k['strike']:g}P@{high_k['ask']:.2f} + "
                                f"Sell {low_k['strike']:g}P@{low_k['bid']:.2f}"
                            ),
                            "explanation": (
                                f"Lower {low_k['strike']:g}P bid (${low_k['bid']:.2f}) exceeds higher {high_k['strike']:g}P ask (${high_k['ask']:.2f}) "
                                f"→ net +${edge:.2f}/sh credit with zero downside."
                            ),
                            "leg_items": [
                                {"action": "buy", "type": "put", "strike": high_k["strike"], "price": high_k["ask"], "qty": 1},
                                {"action": "sell", "type": "put", "strike": low_k["strike"], "price": low_k["bid"], "qty": 1},
                            ],
                            "updated_at": low_k["updated_at"] or high_k["updated_at"],
                        }
                    )

        # Butterfly convexity: equal strike spacing K1 < K2 < K3
        by_strike = {leg["strike"]: leg for leg in legs_sorted}
        for i in range(len(legs_sorted) - 2):
            k1_leg = legs_sorted[i]
            k2_leg = legs_sorted[i + 1]
            width = round(k2_leg["strike"] - k1_leg["strike"], 4)
            if width <= 0:
                continue
            k3_strike = round(k2_leg["strike"] + width, 4)
            k3_leg = by_strike.get(k3_strike)
            if not k3_leg:
                continue
            # Short butterfly credit: Sell K1, Buy 2 K2? No, Long butterfly: Buy K1, Sell 2 K2, Buy K3
            # Payoff at expiry is >= 0 everywhere; if net credit > 0, risk-free!
            credit = 2.0 * k2_leg["bid"] - k1_leg["ask"] - k3_leg["ask"]
            if credit >= min_edge_per_share:
                tag = "C" if opt_type == "call" else "P"
                hits.append(
                    {
                        "underlying": sym_u,
                        "strategy": f"{opt_type.capitalize()} Butterfly",
                        "kind": "butterfly_arb",
                        "expiration": exp,
                        "dte": k1_leg["dte"],
                        "strike": k2_leg["strike"],
                        "edge_per_share": round(credit, 3),
                        "edge_per_contract": round(credit * 100.0, 2),
                        "max_spread_pct": max(
                            k1_leg["spread_pct"], k2_leg["spread_pct"], k3_leg["spread_pct"]
                        ),
                        "legs": (
                            f"Buy {k1_leg['strike']:g}{tag}@{k1_leg['ask']:.2f} + "
                            f"Sell 2x {k2_leg['strike']:g}{tag}@{k2_leg['bid']:.2f} + "
                            f"Buy {k3_leg['strike']:g}{tag}@{k3_leg['ask']:.2f}"
                        ),
                        "explanation": (
                            f"Collect +${credit:.2f}/sh (+${credit*100:.2f}/contract) credit up front. "
                            f"Wings cancel the 2x middle short strikes outside {k1_leg['strike']:g}–{k3_leg['strike']:g}, "
                            f"so expiry payoff is ≥ +${credit*100:.2f} everywhere (max +${(width + credit)*100:.2f} at {k2_leg['strike']:g})."
                        ),
                        "leg_items": [
                            {"action": "buy", "type": opt_type, "strike": k1_leg["strike"], "price": k1_leg["ask"], "qty": 1},
                            {"action": "sell", "type": opt_type, "strike": k2_leg["strike"], "price": k2_leg["bid"], "qty": 2},
                            {"action": "buy", "type": opt_type, "strike": k3_leg["strike"], "price": k3_leg["ask"], "qty": 1},
                        ],
                        "updated_at": k2_leg["updated_at"],
                    }
                )

    # 4. Box Spread Arbitrage (same expiration, K1 < K2 with both calls & puts)
    for exp, pairs in by_exp_pairs.items():
        if len(pairs) < 2:
            continue
        pairs_sorted = sorted(pairs, key=lambda x: x[0])
        for i in range(len(pairs_sorted) - 1):
            k1, c1, p1 = pairs_sorted[i]
            # Check next strike (adjacent pairs keep O(N) fast)
            k2, c2, p2 = pairs_sorted[i + 1]
            width = k2 - k1
            if width <= 0:
                continue
            t_years = max(c1["dte"], 1) / 365.0
            pv_width = width * math.exp(-risk_free * t_years)
            max_sp = max(c1["spread_pct"], p1["spread_pct"], c2["spread_pct"], p2["spread_pct"])

            # Long Box: Buy K1 Call, Sell K2 Call, Buy K2 Put, Sell K1 Put
            long_box_cost = (c1["ask"] - c2["bid"]) + (p2["ask"] - p1["bid"])
            long_edge = pv_width - long_box_cost
            if long_edge >= min_edge_per_share:
                hits.append(
                    {
                        "underlying": sym_u,
                        "strategy": "Long Box",
                        "kind": "box_arb",
                        "expiration": exp,
                        "dte": c1["dte"],
                        "strike": k1,
                        "edge_per_share": round(long_edge, 3),
                        "edge_per_contract": round(long_edge * 100.0, 2),
                        "max_spread_pct": max_sp,
                        "legs": (
                            f"Buy {k1:g}C@{c1['ask']:.2f} + Sell {k2:g}C@{c2['bid']:.2f} + "
                            f"Buy {k2:g}P@{p2['ask']:.2f} + Sell {k1:g}P@{p1['bid']:.2f}"
                        ),
                        "explanation": (
                            f"4-leg box across {k1:g}/{k2:g} costs ${long_box_cost:.2f}/sh vs ${width:g} guaranteed at expiry "
                            f"(PV ${pv_width:.2f}) → locks in +${long_edge:.2f}/sh."
                        ),
                        "leg_items": [
                            {"action": "buy", "type": "call", "strike": k1, "price": c1["ask"], "qty": 1},
                            {"action": "sell", "type": "call", "strike": k2, "price": c2["bid"], "qty": 1},
                            {"action": "buy", "type": "put", "strike": k2, "price": p2["ask"], "qty": 1},
                            {"action": "sell", "type": "put", "strike": k1, "price": p1["bid"], "qty": 1},
                        ],
                        "updated_at": c1["updated_at"] or p1["updated_at"],
                    }
                )

            # Short Box: Sell K1 Call, Buy K2 Call, Sell K2 Put, Buy K1 Put
            short_box_credit = (c1["bid"] - c2["ask"]) + (p2["bid"] - p1["ask"])
            short_edge = short_box_credit - pv_width
            if short_edge >= min_edge_per_share:
                hits.append(
                    {
                        "underlying": sym_u,
                        "strategy": "Short Box",
                        "kind": "box_arb",
                        "expiration": exp,
                        "dte": c1["dte"],
                        "strike": k1,
                        "edge_per_share": round(short_edge, 3),
                        "edge_per_contract": round(short_edge * 100.0, 2),
                        "max_spread_pct": max_sp,
                        "legs": (
                            f"Sell {k1:g}C@{c1['bid']:.2f} + Buy {k2:g}C@{c2['ask']:.2f} + "
                            f"Sell {k2:g}P@{p2['bid']:.2f} + Buy {k1:g}P@{p1['ask']:.2f}"
                        ),
                        "explanation": (
                            f"4-leg short box collects +${short_box_credit:.2f}/sh vs ${width:g} owed at expiry "
                            f"(PV ${pv_width:.2f}) → locks in +${short_edge:.2f}/sh."
                        ),
                        "leg_items": [
                            {"action": "sell", "type": "call", "strike": k1, "price": c1["bid"], "qty": 1},
                            {"action": "buy", "type": "call", "strike": k2, "price": c2["ask"], "qty": 1},
                            {"action": "sell", "type": "put", "strike": k2, "price": p2["bid"], "qty": 1},
                            {"action": "buy", "type": "put", "strike": k1, "price": p1["ask"], "qty": 1},
                        ],
                        "updated_at": c1["updated_at"] or p1["updated_at"],
                    }
                )

    # 5. Intrinsic Value Floor
    for (_exp, opt_type), legs in by_exp_type.items():
        for leg in legs:
            if opt_type == "call":
                intrinsic = max(0.0, spot_bid - leg["strike"])
                edge = intrinsic - leg["ask"]
                label = (
                    f"Buy {leg['strike']:g}C@{leg['ask']:.2f} + "
                    f"Short 100 {sym_u}@{spot_bid:.2f}"
                )
                explanation = (
                    f"Call ask (${leg['ask']:.2f}) is ${edge:.2f} below its "
                    f"${intrinsic:.2f} intrinsic value (stock bid ${spot_bid:.2f})."
                )
                leg_items = [
                    {"action": "buy", "type": "call", "strike": leg["strike"], "price": leg["ask"], "qty": 1},
                    {"action": "sell", "type": "stock", "strike": spot_bid, "price": spot_bid, "qty": 100},
                ]
            else:
                intrinsic = max(0.0, leg["strike"] - spot_ask)
                edge = intrinsic - leg["ask"]
                label = (
                    f"Buy {leg['strike']:g}P@{leg['ask']:.2f} + "
                    f"Buy 100 {sym_u}@{spot_ask:.2f}"
                )
                explanation = (
                    f"Put ask (${leg['ask']:.2f}) is ${edge:.2f} below its "
                    f"${intrinsic:.2f} intrinsic value (stock ask ${spot_ask:.2f})."
                )
                leg_items = [
                    {"action": "buy", "type": "put", "strike": leg["strike"], "price": leg["ask"], "qty": 1},
                    {"action": "buy", "type": "stock", "strike": spot_ask, "price": spot_ask, "qty": 100},
                ]

            if edge >= min_edge_per_share:
                hits.append(
                    {
                        "underlying": sym_u,
                        "strategy": "Below Intrinsic",
                        "kind": "intrinsic_arb",
                        "expiration": leg["expiration"],
                        "dte": leg["dte"],
                        "strike": leg["strike"],
                        "edge_per_share": round(edge, 3),
                        "edge_per_contract": round(edge * 100.0, 2),
                        "max_spread_pct": leg["spread_pct"],
                        "legs": label,
                        "explanation": explanation,
                        "leg_items": leg_items,
                        "updated_at": leg["updated_at"],
                    }
                )

    hits.sort(key=lambda r: r["edge_per_contract"], reverse=True)
    return hits[:limit]


def compute_gex_and_skew(
    underlying: str,
    snapshots: dict[str, dict[str, Any]],
    *,
    spot: float,
    open_interest_map: Optional[dict[str, int]] = None,
    risk_free: float = 0.04,
) -> dict[str, Any]:
    """
    Compute dealer Gamma Exposure (GEX) by strike and 25-delta IV skew.
    Uses Open Interest when available, falling back to intraday volume as proxy.
    """
    if spot <= 0:
        return {
            "underlying": underlying.upper(),
            "spot": spot,
            "net_gex_total": 0.0,
            "call_wall": None,
            "put_wall": None,
            "gamma_flip": None,
            "atm_iv": None,
            "put_25d_iv": None,
            "call_25d_iv": None,
            "skew_25d": None,
            "oi_source": "none",
            "strikes": [],
        }

    oi_map = open_interest_map or {}
    strike_buckets: dict[float, dict[str, float]] = defaultdict(
        lambda: {"call_gex": 0.0, "put_gex": 0.0}
    )
    used_real_oi = False
    used_vol_proxy = False

    atm_ivs: list[tuple[float, float]] = []
    put_25d_candidates: list[tuple[float, float]] = []
    call_25d_candidates: list[tuple[float, float]] = []

    for occ, snap in snapshots.items():
        contract = parse_occ_symbol(occ)
        if not contract:
            continue
        greeks = snap.get("greeks") or {}
        bar = snap.get("dailyBar") or {}
        iv_raw = snap.get("impliedVolatility")
        iv = float(iv_raw) if iv_raw and float(iv_raw) > 0 else 0.30

        if iv_raw and float(iv_raw) > 0:
            dist_atm = abs(contract.strike - spot) / spot
            if dist_atm <= 0.03:
                atm_ivs.append((dist_atm, float(iv_raw)))
            delta_raw = greeks.get("delta")
            if delta_raw is not None:
                d = float(delta_raw)
                if contract.option_type == "put" and -0.40 <= d <= -0.10:
                    put_25d_candidates.append((abs(d + 0.25), float(iv_raw)))
                elif contract.option_type == "call" and 0.10 <= d <= 0.40:
                    call_25d_candidates.append((abs(d - 0.25), float(iv_raw)))

        oi = oi_map.get(occ)
        if oi is None and snap.get("openInterest") is not None:
            oi = int(snap.get("openInterest") or 0)
        if oi and oi > 0:
            weight = float(oi)
            used_real_oi = True
        else:
            vol = int(bar.get("v") or 0)
            if vol <= 0:
                continue
            weight = float(vol)
            used_vol_proxy = True

        gamma_raw = greeks.get("gamma")
        if gamma_raw is not None and float(gamma_raw) > 0:
            gamma = float(gamma_raw)
        else:
            dte_val = _dte(contract.expiration)
            if dte_val is None:
                continue
            t_years = max(dte_val, 1) / 365.0
            gamma = _bs_gamma(spot, contract.strike, t_years, iv, risk_free)

        # Dealer GEX per 1% spot move
        gex_val = gamma * weight * 100.0 * (spot * spot) * 0.01
        if contract.option_type == "call":
            strike_buckets[contract.strike]["call_gex"] += gex_val
        else:
            strike_buckets[contract.strike]["put_gex"] -= gex_val

    strikes_out: list[dict[str, Any]] = []
    call_wall: Optional[float] = None
    call_wall_val = 0.0
    put_wall: Optional[float] = None
    put_wall_val = 0.0
    net_total = 0.0

    for k in sorted(strike_buckets.keys()):
        cg = round(strike_buckets[k]["call_gex"], 2)
        pg = round(strike_buckets[k]["put_gex"], 2)
        ng = round(cg + pg, 2)
        net_total += ng
        if cg > call_wall_val:
            call_wall_val = cg
            call_wall = k
        if pg < put_wall_val:
            put_wall_val = pg
            put_wall = k
        strikes_out.append(
            {"strike": k, "call_gex": cg, "put_gex": pg, "net_gex": ng}
        )

    # Gamma flip: strike closest to spot where net_gex changes sign
    gamma_flip: Optional[float] = None
    best_dist = float("inf")
    for i in range(len(strikes_out) - 1):
        g1 = strikes_out[i]["net_gex"]
        g2 = strikes_out[i + 1]["net_gex"]
        if (g1 <= 0 <= g2) or (g2 <= 0 <= g1):
            mid_k = round((strikes_out[i]["strike"] + strikes_out[i + 1]["strike"]) / 2.0, 2)
            d = abs(mid_k - spot)
            if d < best_dist:
                best_dist = d
                gamma_flip = mid_k

    atm_iv = round(min(atm_ivs, key=lambda x: x[0])[1] * 100.0, 2) if atm_ivs else None
    put_25d_iv = (
        round(min(put_25d_candidates, key=lambda x: x[0])[1] * 100.0, 2)
        if put_25d_candidates
        else None
    )
    call_25d_iv = (
        round(min(call_25d_candidates, key=lambda x: x[0])[1] * 100.0, 2)
        if call_25d_candidates
        else None
    )
    skew_25d = (
        round(put_25d_iv - call_25d_iv, 2)
        if (put_25d_iv is not None and call_25d_iv is not None)
        else None
    )

    oi_source = (
        "open_interest"
        if used_real_oi
        else ("volume_proxy" if used_vol_proxy else "none")
    )

    is_pos_gamma = (
        spot >= gamma_flip if gamma_flip is not None else net_total > 0
    )
    regime = (
        "Positive Gamma (Pin / Mean-Reverting)"
        if is_pos_gamma
        else "Negative Gamma (Acceleration)"
    )
    dist_flip = (
        round(((spot - gamma_flip) / spot) * 100.0, 2)
        if gamma_flip is not None and spot > 0
        else None
    )
    dist_call_wall = (
        round(((call_wall - spot) / spot) * 100.0, 2)
        if call_wall is not None and spot > 0
        else None
    )
    dist_put_wall = (
        round(((put_wall - spot) / spot) * 100.0, 2)
        if put_wall is not None and spot > 0
        else None
    )
    pin_risk = "Low"
    if is_pos_gamma and dist_call_wall is not None and dist_put_wall is not None:
        band = max(abs(dist_call_wall), abs(dist_put_wall))
        if band <= 3.0:
            pin_risk = "High"
        elif band <= 6.0:
            pin_risk = "Moderate"

    return {
        "underlying": underlying.upper(),
        "spot": round(spot, 2),
        "net_gex_total": round(net_total, 2),
        "call_wall": call_wall,
        "put_wall": put_wall,
        "gamma_flip": gamma_flip,
        "regime": regime,
        "pin_risk": pin_risk,
        "dist_to_flip_pct": dist_flip,
        "dist_to_call_wall_pct": dist_call_wall,
        "dist_to_put_wall_pct": dist_put_wall,
        "atm_iv": atm_iv,
        "put_25d_iv": put_25d_iv,
        "call_25d_iv": call_25d_iv,
        "skew_25d": skew_25d,
        "oi_source": oi_source,
        "strikes": strikes_out,
    }


def compute_vol_edge(
    underlying: str,
    snapshots: dict[str, dict[str, Any]],
    *,
    spot: float,
    closes: list[float],
) -> Optional[dict[str, Any]]:
    """
    Compare ATM straddle implied move against historical N-day realized move distribution.
    """
    if spot <= 0 or len(closes) < 20:
        return None

    # Group calls & puts by (expiration, strike)
    by_exp_strike: dict[tuple[str, float], dict[str, float]] = defaultdict(dict)
    exp_dte: dict[str, int] = {}

    for occ, snap in snapshots.items():
        contract = parse_occ_symbol(occ)
        if not contract:
            continue
        dte_val = _dte(contract.expiration)
        if dte_val is None:
            continue
        bid, ask, _bsz, _asz, _ts = _extract_quote(snap)
        last = float((snap.get("latestTrade") or {}).get("p") or 0.0)
        mid = _mid(bid, ask, last)
        if mid <= 0:
            continue
        by_exp_strike[(contract.expiration, contract.strike)][contract.option_type] = mid
        exp_dte[contract.expiration] = dte_val

    # Find nearest expiration (prefer >= 1 DTE, fallback 0 DTE) with a complete ATM straddle
    best_pair: Optional[tuple[int, str, float, float]] = None
    for (exp, strike), legs in by_exp_strike.items():
        if "call" not in legs or "put" not in legs:
            continue
        dte_val = exp_dte[exp]
        straddle = legs["call"] + legs["put"]
        dist = abs(strike - spot) / spot
        score_key = (0 if dte_val >= 1 else 1, dte_val, dist)
        if best_pair is None or score_key < (
            0 if best_pair[0] >= 1 else 1,
            best_pair[0],
            best_pair[2],
        ):
            best_pair = (dte_val, exp, dist, straddle)

    if best_pair is None:
        return None

    dte_val, exp, _dist, straddle = best_pair
    implied_move_pct = round((straddle / spot) * 100.0, 2)
    horizon_days = max(1, min(30, round(max(dte_val, 1) * 5 / 7)))

    if len(closes) <= horizon_days + 5:
        return None

    moves = sorted(
        abs((closes[i] - closes[i - horizon_days]) / closes[i - horizon_days]) * 100.0
        for i in range(horizon_days, len(closes))
        if closes[i - horizon_days] > 0
    )
    if not moves:
        return None

    n = len(moves)
    med_move = round(moves[n // 2], 2)
    p75_move = round(moves[min(n - 1, int(n * 0.75))], 2)
    p90_move = round(moves[min(n - 1, int(n * 0.90))], 2)
    ratio = round(implied_move_pct / med_move, 2) if med_move > 0 else None

    verdict = "Fairly Priced"
    if ratio is not None:
        if ratio >= 1.25:
            verdict = "Overpriced (Sell Vol)"
        elif ratio <= 0.80:
            verdict = "Underpriced (Buy Vol)"

    return {
        "underlying": underlying.upper(),
        "expiration": exp,
        "dte": dte_val,
        "horizon_trading_days": horizon_days,
        "straddle_price": round(straddle, 2),
        "implied_move_pct": implied_move_pct,
        "hist_median_move_pct": med_move,
        "hist_p75_move_pct": p75_move,
        "hist_p90_move_pct": p90_move,
        "vol_edge_ratio": ratio,
        "verdict": verdict,
        "sample_windows": n,
    }


class SweepDetector:
    """
    Clusters rapid multi-exchange OPRA trade prints on the same contract & side
    into Intermarket Sweep alerts.
    """

    def __init__(
        self,
        *,
        window_ms: float = 200.0,
        min_contracts: int = 25,
        min_notional: float = 10_000.0,
    ) -> None:
        self.window_sec = window_ms / 1000.0
        self.min_contracts = min_contracts
        self.min_notional = min_notional
        self._buckets: dict[tuple[str, str], deque[dict[str, Any]]] = defaultdict(deque)

    def ingest_trade(
        self,
        *,
        contract: str,
        price: float,
        size: int,
        exchange: str,
        ts_sec: float,
        bid: float = 0.0,
        ask: float = 0.0,
    ) -> Optional[dict[str, Any]]:
        if size <= 0 or price <= 0:
            return None
        parsed = parse_occ_symbol(contract)
        if not parsed:
            return None

        side = "mid"
        if bid > 0 and ask > bid:
            if price >= ask - 1e-4:
                side = "ask"
            elif price <= bid + 1e-4:
                side = "bid"

        key = (parsed.symbol, side)
        q = self._buckets[key]
        q.append(
            {
                "price": price,
                "size": size,
                "exchange": exchange or "?",
                "ts": ts_sec,
            }
        )
        cutoff = ts_sec - self.window_sec
        while q and q[0]["ts"] < cutoff:
            q.popleft()

        exchanges = {item["exchange"] for item in q}
        total_size = sum(item["size"] for item in q)
        total_notional = sum(item["size"] * item["price"] * 100.0 for item in q)

        if (
            len(exchanges) >= 2
            and (total_size >= self.min_contracts or total_notional >= self.min_notional)
        ):
            avg_px = sum(item["size"] * item["price"] for item in q) / total_size
            alert = {
                "contract": parsed.symbol,
                "underlying": parsed.underlying,
                "expiration": parsed.expiration,
                "dte": _dte(parsed.expiration) or 0,
                "type": parsed.option_type,
                "strike": parsed.strike,
                "side": side,
                "contracts": total_size,
                "avg_price": round(avg_px, 2),
                "notional": round(total_notional, 2),
                "exchanges": sorted(exchanges),
                "prints": len(q),
                "ts": ts_sec,
            }
            q.clear()
            return alert
        return None


def compute_rvol_from_bars(bars: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """
    Compute Relative Volume (RVOL) at the current time-of-day.
    Compares the latest session's cumulative volume up to its latest bar's HH:MM
    against the average cumulative volume at that same HH:MM across prior sessions.
    """
    if not bars:
        return None

    by_day: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for b in bars:
        ts_raw = str(b.get("t") or "")
        vol = int(b.get("v") or 0)
        if len(ts_raw) < 16 or vol < 0:
            continue
        day_str = ts_raw[:10]
        hhmm = ts_raw[11:16]
        by_day[day_str].append((hhmm, vol))

    if len(by_day) < 2:
        return None

    days_sorted = sorted(by_day.keys())
    latest_day = days_sorted[-1]
    latest_bars = sorted(by_day[latest_day], key=lambda x: x[0])
    if not latest_bars:
        return None
    cutoff_hhmm = latest_bars[-1][0]
    today_vol = sum(v for hm, v in latest_bars if hm <= cutoff_hhmm)

    hist_vols: list[int] = []
    for d in days_sorted[:-1]:
        day_vol = sum(v for hm, v in by_day[d] if hm <= cutoff_hhmm)
        if day_vol > 0:
            hist_vols.append(day_vol)

    if not hist_vols or today_vol <= 0:
        return None

    avg_vol = sum(hist_vols) / len(hist_vols)
    if avg_vol <= 0:
        return None
    rvol = round(today_vol / avg_vol, 2)
    return {
        "rvol": rvol,
        "today_vol": today_vol,
        "avg_vol_at_time": round(avg_vol),
        "sample_days": len(hist_vols),
        "cutoff_utc": cutoff_hhmm,
    }


_MACRO_EVENTS = (
    ("2026-12-10", "CPI"),
    ("2026-12-16", "FOMC"),
    ("2027-01-13", "CPI"),
    ("2027-01-27", "FOMC"),
    ("2027-02-10", "CPI"),
    ("2027-03-10", "CPI"),
    ("2027-03-17", "FOMC"),
    ("2027-04-13", "CPI"),
    ("2027-04-28", "FOMC"),
    ("2027-05-12", "CPI"),
    ("2027-06-09", "CPI"),
    ("2027-06-16", "FOMC"),
)


def next_macro_catalyst(today: Optional[date] = None) -> Optional[dict[str, Any]]:
    """Return the next upcoming FOMC or CPI date and days remaining."""
    ref = today or datetime.utcnow().date()
    for d_str, label in _MACRO_EVENTS:
        try:
            d_val = date.fromisoformat(d_str)
        except ValueError:
            continue
        if d_val >= ref:
            return {
                "event": label,
                "date": d_str,
                "days": (d_val - ref).days,
            }
    return None


def compute_wall_breakout_map(
    gex_data: Optional[dict[str, Any]],
    vol_edge: Optional[dict[str, Any]],
) -> Optional[dict[str, Any]]:
    """
    Compare ATM Implied Move range against Dealer Call Wall and Put Wall.
    Determines whether options are pricing a Wall Breakout or a Pinned Range.
    """
    if not gex_data or not vol_edge:
        return None
    spot = float(gex_data.get("spot") or 0.0)
    imp = vol_edge.get("implied_move_pct")
    if spot <= 0 or imp is None:
        return None
    imp_pct = float(imp)
    upper_implied = round(spot * (1.0 + imp_pct / 100.0), 2)
    lower_implied = round(spot * (1.0 - imp_pct / 100.0), 2)
    call_wall = gex_data.get("call_wall")
    put_wall = gex_data.get("put_wall")

    breaks_call = call_wall is not None and upper_implied >= float(call_wall)
    breaks_put = put_wall is not None and lower_implied <= float(put_wall)

    if breaks_call and breaks_put:
        status = "Breakout Both Sides"
    elif breaks_call:
        status = "Upside Wall Breakout"
    elif breaks_put:
        status = "Downside Wall Breakout"
    else:
        status = "Pinned Inside Walls"

    return {
        "upper_implied": upper_implied,
        "lower_implied": lower_implied,
        "implied_move_pct": imp_pct,
        "call_wall": call_wall,
        "put_wall": put_wall,
        "breaks_call_wall": breaks_call,
        "breaks_put_wall": breaks_put,
        "status": status,
    }


_ET_TZ = ZoneInfo("America/New_York")
_HOUR_LABELS = {
    9: "9–10 AM",
    10: "10–11 AM",
    11: "11 AM–12 PM",
    12: "12–1 PM",
    13: "1–2 PM",
    14: "2–3 PM",
    15: "3–4 PM",
}


def compute_hourly_profile(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Compute hour-of-day (ET) average range %, return %, green-bar win rate,
    average volume, and latest session's volume vs average from 1-hour stock bars.
    """
    buckets: dict[int, list[tuple[float, float, int]]] = defaultdict(list)
    by_day_hour: dict[tuple[str, int], int] = defaultdict(int)
    latest_day: Optional[str] = None

    for b in bars:
        ts_raw = str(b.get("t") or "")
        if not ts_raw:
            continue
        try:
            dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(_ET_TZ)
        except ValueError:
            continue
        hr = dt.hour
        if hr < 9 or hr > 15:
            continue
        day_str = dt.date().isoformat()
        if latest_day is None or day_str > latest_day:
            latest_day = day_str
        op = float(b.get("o") or 0.0)
        hi = float(b.get("h") or 0.0)
        lo = float(b.get("l") or 0.0)
        cl = float(b.get("c") or 0.0)
        vol = int(b.get("v") or 0)
        by_day_hour[(day_str, hr)] += vol
        if op <= 0:
            continue
        rng_pct = ((hi - lo) / op) * 100.0
        ret_pct = ((cl - op) / op) * 100.0
        buckets[hr].append((rng_pct, ret_pct, vol))

    hours_out: list[dict[str, Any]] = []
    for hr in range(9, 16):
        items = buckets.get(hr) or []
        if not items:
            continue
        n = len(items)
        avg_rng = round(sum(x[0] for x in items) / n, 3)
        avg_ret = round(sum(x[1] for x in items) / n, 3)
        greens = sum(1 for x in items if x[1] > 0)
        avg_vol = round(sum(x[2] for x in items) / n)
        today_vol = by_day_hour.get((latest_day, hr), 0) if latest_day else 0
        vol_vs_avg = round(today_vol / avg_vol, 2) if (avg_vol > 0 and today_vol > 0) else None
        hours_out.append(
            {
                "hour_et": hr,
                "label": _HOUR_LABELS.get(hr, f"{hr}:00"),
                "avg_range_pct": avg_rng,
                "avg_ret_pct": avg_ret,
                "green_pct": round((greens / n) * 100.0, 1),
                "avg_volume": avg_vol,
                "today_volume": today_vol,
                "vol_vs_avg": vol_vs_avg,
                "samples": n,
            }
        )

    most_vol = max(hours_out, key=lambda x: x["avg_range_pct"], default=None)
    highest_vol = max(hours_out, key=lambda x: x["avg_volume"], default=None)
    best_ret = max(hours_out, key=lambda x: x["avg_ret_pct"], default=None)

    return {
        "latest_day": latest_day,
        "hours": hours_out,
        "summary": {
            "most_volatile_hour": most_vol["label"] if most_vol else None,
            "highest_volume_hour": highest_vol["label"] if highest_vol else None,
            "best_return_hour": best_ret["label"] if best_ret else None,
        },
    }


def compute_cumulative_volume_curve(bars: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Build a 5-minute cumulative volume curve (09:30–16:00 ET) comparing
    the latest session's cumulative volume against the historical daily average.
    """
    by_day_slot: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for b in bars:
        ts_raw = str(b.get("t") or "")
        vol = int(b.get("v") or 0)
        if not ts_raw or vol < 0:
            continue
        try:
            dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(_ET_TZ)
        except ValueError:
            continue
        mins = dt.hour * 60 + dt.minute
        if mins < 9 * 60 + 30 or mins >= 16 * 60:
            continue
        bucket_mins = (mins // 5) * 5
        slot = f"{bucket_mins // 60:02d}:{bucket_mins % 60:02d}"
        by_day_slot[dt.date().isoformat()][slot] += vol

    if not by_day_slot:
        return {"latest_day": None, "sample_days": 0, "points": []}

    # Generate all 5-min slots from 09:30 to 15:55
    all_slots: list[str] = []
    for m in range(9 * 60 + 30, 16 * 60, 5):
        all_slots.append(f"{m // 60:02d}:{m % 60:02d}")

    days_sorted = sorted(by_day_slot.keys())
    latest_day = days_sorted[-1]
    hist_days = days_sorted[:-1]

    # Build cumulative volume per day
    hist_cum: dict[str, list[int]] = defaultdict(list)
    for d in hist_days:
        running = 0
        for s in all_slots:
            running += by_day_slot[d].get(s, 0)
            hist_cum[s].append(running)

    latest_slots = by_day_slot[latest_day]
    latest_max_slot = max(latest_slots.keys()) if latest_slots else ""
    running_today = 0

    points: list[dict[str, Any]] = []
    for s in all_slots:
        avg_val = (
            round(sum(hist_cum[s]) / len(hist_cum[s]))
            if hist_cum.get(s)
            else None
        )
        today_val: Optional[int] = None
        if latest_max_slot and s <= latest_max_slot:
            running_today += latest_slots.get(s, 0)
            today_val = running_today
        if avg_val is None and today_val is None:
            continue
        points.append(
            {
                "time": s,
                "avg_cum_vol": avg_val,
                "today_cum_vol": today_val,
            }
        )

    return {
        "latest_day": latest_day,
        "sample_days": len(hist_days),
        "points": points,
    }
