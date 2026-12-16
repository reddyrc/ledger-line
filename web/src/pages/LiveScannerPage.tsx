import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { fmtCompact, fmtNum, fmtPct, fmtPrice } from "../lib/format";
import { useSeo } from "../lib/seo";

interface LiveQuote {
  symbol: string;
  bid?: number;
  ask?: number;
  mid?: number;
  last?: number;
  change_pct?: number | null;
  volume?: number;
  updated_at?: string;
}

interface UoaHit {
  contract: string;
  underlying: string;
  expiration: string;
  dte: number;
  type: "call" | "put";
  strike: number;
  bid: number | null;
  ask: number | null;
  last: number | null;
  mid: number | null;
  volume: number;
  open_interest: number | null;
  vol_oi_ratio: number | null;
  notional: number;
  side: "ask" | "bid" | "mid";
  vol_vs_median: number;
  score: number;
  reasons: string[];
  sec_tags?: string[];
  explanation?: string;
  iv?: number | null;
  delta?: number | null;
  gamma?: number | null;
  theta?: number | null;
  vega?: number | null;
  updated_at?: string | null;
}

interface LegItem {
  action: "buy" | "sell";
  type: "call" | "put" | "stock";
  strike: number;
  price: number;
  qty: number;
}

interface ArbHit {
  underlying: string;
  strategy: string;
  kind: string;
  expiration: string;
  dte: number;
  strike: number;
  edge_per_share: number;
  edge_per_contract: number;
  max_spread_pct: number;
  legs: string;
  explanation?: string;
  leg_items?: LegItem[];
  updated_at?: string | null;
}

interface GexStrike {
  strike: number;
  call_gex: number;
  put_gex: number;
  net_gex: number;
}

interface GexSummary {
  underlying: string;
  spot: number;
  net_gex_total: number;
  call_wall: number | null;
  put_wall: number | null;
  gamma_flip: number | null;
  regime?: string;
  pin_risk?: string;
  dist_to_flip_pct?: number | null;
  dist_to_call_wall_pct?: number | null;
  dist_to_put_wall_pct?: number | null;
  atm_iv: number | null;
  put_25d_iv: number | null;
  call_25d_iv: number | null;
  skew_25d: number | null;
  oi_source: string;
  strikes: GexStrike[];
  wall_map?: {
    upper_implied: number;
    lower_implied: number;
    implied_move_pct: number;
    call_wall: number | null;
    put_wall: number | null;
    breaks_call_wall: boolean;
    breaks_put_wall: boolean;
    status: string;
  };
}

interface VolEdgeSummary {
  underlying: string;
  expiration: string;
  dte: number;
  horizon_trading_days: number;
  straddle_price: number;
  implied_move_pct: number;
  hist_median_move_pct: number;
  hist_p75_move_pct: number;
  hist_p90_move_pct: number;
  vol_edge_ratio: number | null;
  verdict: string;
  sample_windows: number;
}

interface SecOverlaySummary {
  tags: string[];
  insider_buys: number;
  insider_sells: number;
}

interface SignalStatBucket {
  count: number;
  win_rate: number | null;
  avg_ret: number | null;
}

interface SignalLogResponse {
  rows: Array<{
    id: number;
    contract: string;
    underlying: string;
    opt_type: string;
    strike: number;
    expiration: string;
    dte: number;
    side: string;
    score: number;
    notional: number;
    spot_at_alert: number;
    created_at: string;
    ret_15m_pct: number | null;
    ret_1h_pct: number | null;
    ret_1d_pct: number | null;
    reasons: string[];
  }>;
  summary: {
    total: number;
    m15: SignalStatBucket;
    h1: SignalStatBucket;
    d1: SignalStatBucket;
  };
}

interface SweepAlert {
  contract: string;
  underlying: string;
  expiration: string;
  dte: number;
  type: "call" | "put";
  strike: number;
  side: string;
  contracts: number;
  avg_price: number;
  notional: number;
  exchanges: string[];
  prints: number;
  ts: number;
}

interface LiveStatePayload {
  type: string;
  alpaca_configured: boolean;
  equity_feed: string;
  options_feed: string;
  stream_status: string;
  stream_error: string | null;
  scanning: boolean;
  last_scan_at: string | null;
  watchlist: string[];
  quotes: Record<string, LiveQuote>;
  uoa_hits: UoaHit[];
  arb_hits: ArbHit[];
  gex_by_symbol?: Record<string, GexSummary>;
  vol_edge_by_symbol?: Record<string, VolEdgeSummary>;
  sec_overlay_by_symbol?: Record<string, SecOverlaySummary>;
  rvol_by_symbol?: Record<
    string,
    { rvol: number; today_vol: number; avg_vol_at_time: number; sample_days: number }
  >;
  catalysts_by_symbol?: Record<
    string,
    { next_earnings: string | null; days_to_earnings: number | null }
  >;
  short_interest_by_symbol?: Record<
    string,
    { short_pct_float: number | null; days_to_cover: number | null }
  >;
  next_macro?: { event: string; date: string; days: number } | null;
  sweeps?: SweepAlert[];
  live_news?: NewsArticle[];
}

interface PaperAccountData {
  account: {
    equity?: string;
    buying_power?: string;
    cash?: string;
    status?: string;
  };
  positions: Array<{
    symbol: string;
    qty: string;
    side: string;
    avg_entry_price: string;
    current_price: string;
    unrealized_pl: string;
  }>;
  orders: Array<{
    id: string;
    symbol: string;
    qty: string;
    side: string;
    type: string;
    status: string;
    filled_avg_price?: string | null;
    submitted_at?: string;
  }>;
}

type SelectedItem =
  | { kind: "uoa"; data: UoaHit }
  | { kind: "arb"; data: ArbHit };

interface MoverItem {
  symbol: string;
  price?: number;
  change?: number;
  percent_change?: number;
  volume?: number;
  trade_count?: number;
}

interface MoversPayload {
  gainers: MoverItem[];
  losers: MoverItem[];
  most_actives: MoverItem[];
}

interface NewsArticle {
  id: number | string;
  headline: string;
  summary?: string;
  source?: string;
  url?: string;
  symbols: string[];
  created_at?: string;
}

interface BarPoint {
  t: string;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number;
  vw?: number;
}

interface OptionTradePrint {
  t: string;
  p: number;
  s: number;
  x?: string;
}

interface OptionTradesPayload {
  contract: string;
  trades: OptionTradePrint[];
  summary: {
    total_prints: number;
    total_contracts: number;
    max_single_print: number;
    block_prints_25plus: number;
    block_share_pct: number;
  };
}

interface AuctionRow {
  symbol: string;
  date: string;
  session: "open" | "close";
  price: number;
  size: number;
  notional: number;
  exchange: string;
  condition: string;
  timestamp?: string | null;
}

interface HourlyProfilePayload {
  symbol: string;
  days: number;
  latest_day?: string | null;
  hours: Array<{
    hour_et: number;
    label: string;
    avg_range_pct: number;
    avg_ret_pct: number;
    green_pct: number;
    avg_volume: number;
    today_volume?: number;
    vol_vs_avg?: number | null;
    samples: number;
  }>;
  summary: {
    most_volatile_hour: string | null;
    highest_volume_hour: string | null;
    best_return_hour: string | null;
  };
}

interface VolumeCurvePayload {
  symbol: string;
  days: number;
  latest_day: string | null;
  sample_days: number;
  points: Array<{
    time: string;
    avg_cum_vol: number | null;
    today_cum_vol: number | null;
  }>;
}

interface CorporateActionRow {
  kind: string;
  symbol: string;
  ex_date?: string | null;
  payable_date?: string | null;
  detail?: string;
}

const EXCHANGE_NAMES: Record<string, string> = {
  A: "NYSE American",
  B: "Nasdaq BX",
  C: "NYSE National",
  D: "FINRA ADF",
  E: "MIAX Emerald",
  H: "MIAX Pearl",
  I: "Nasdaq ISE",
  J: "Cboe EDGA",
  K: "Cboe EDGX",
  L: "LTSE",
  M: "NYSE Chicago",
  N: "NYSE",
  O: "NYSE Arca Options",
  P: "NYSE Arca",
  Q: "Nasdaq",
  T: "Nasdaq GEMX",
  U: "MEMX",
  V: "IEX",
  W: "Cboe",
  X: "Nasdaq PSX",
  Y: "Cboe BYX",
  Z: "Cboe BZX",
};

function formatExchange(code?: string | null): string {
  const c = (code || "").trim().toUpperCase();
  if (!c || c === "—") return "—";
  return EXCHANGE_NAMES[c] ?? c;
}

function formatOccLabel(occ: string): { title: string; subtitle?: string } {
  const m = /^([A-Z]{1,6})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$/.exec(
    (occ || "").trim().toUpperCase(),
  );
  if (!m) return { title: occ };
  const [, sym, yy, mm, dd, cp, strikeRaw] = m;
  const strike = Number(strikeRaw) / 1000;
  const strikeStr = Number.isInteger(strike) ? String(strike) : strike.toFixed(2);
  const typeLabel = cp === "C" ? "Call" : "Put";
  const expDate = new Date(Date.UTC(2000 + Number(yy), Number(mm) - 1, Number(dd)));
  const expStr = expDate.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
  return {
    title: `${sym} $${strikeStr} ${typeLabel} · ${expStr}`,
    subtitle: occ,
  };
}

interface HoverSection {
  heading: string;
  bullets: string[];
}

interface HoverCardData {
  title: string;
  badge?: string;
  sections: HoverSection[];
  x: number;
  y: number;
}

function buildArbSections(row: ArbHit): HoverSection[] {
  const legs = row.leg_items ?? [];
  const legBullets = legs.map((l) => {
    const verb = l.action === "buy" ? "Buy" : "Sell";
    const sign = l.action === "buy" ? "-" : "+";
    if (l.type === "stock") {
      return `${verb} ${l.qty} ${row.underlying} @ $${l.price.toFixed(2)}`;
    }
    const optLabel = l.type === "call" ? "Call" : "Put";
    const tot = (l.price * l.qty).toFixed(2);
    return `${verb} ${l.qty}x $${l.strike} ${optLabel} at $${l.price.toFixed(2)} (${sign}$${tot})`;
  });
  legBullets.push(
    `Net: +$${row.edge_per_share.toFixed(3)}/sh = +$${row.edge_per_contract.toFixed(2)} per contract`,
  );

  const edgeStr = `+$${row.edge_per_contract.toFixed(2)}`;
  let scenarioBullets: string[] = [];
  if (row.kind === "butterfly_arb" && legs.length >= 3) {
    const k1 = legs[0].strike;
    const k2 = legs[1].strike;
    const k3 = legs[2].strike;
    const maxProfit = ((k2 - k1) * 100 + row.edge_per_contract).toFixed(2);
    scenarioBullets = [
      `If ${row.underlying} ≤ $${k1}: All options expire worthless → keep ${edgeStr}.`,
      `If ${row.underlying} = $${k2}: Peak payoff → make +$${maxProfit}.`,
      `If ${row.underlying} ≥ $${k3}: Outer wings cancel the 2x middle shorts → keep ${edgeStr}.`,
    ];
  } else if (row.kind === "vertical_arb" && legs.length >= 2) {
    const lo = Math.min(legs[0].strike, legs[1].strike);
    const hi = Math.max(legs[0].strike, legs[1].strike);
    scenarioBullets = [
      `If ${row.underlying} ≤ $${lo}: Both legs expire $0 → keep ${edgeStr}.`,
      `If ${row.underlying} ≥ $${hi}: Spread settles cleanly → keep ${edgeStr}.`,
    ];
  } else {
    scenarioBullets = [
      `At expiry (${row.expiration}): Combined legs lock in ${edgeStr} regardless of where ${row.underlying} closes.`,
    ];
  }

  return [
    { heading: `1. The Cash Up Front (${edgeStr})`, bullets: legBullets },
    { heading: "2. Why It Can't Lose at Expiry (on paper)", bullets: scenarioBullets },
  ];
}

function buildUoaSections(row: UoaHit): HoverSection[] {
  const flowBullets = [
    `Volume: ${row.volume.toLocaleString()} contracts (${
      row.open_interest !== null
        ? `${row.vol_oi_ratio ?? 0}x of ${row.open_interest.toLocaleString()} OI`
        : `${row.vol_vs_median}x chain median`
    })`,
    `Notional: $${fmtCompact(row.notional)} · Side: ${row.side.toUpperCase()}`,
    `Bid / Ask: ${
      row.bid !== null && row.ask !== null
        ? `$${row.bid.toFixed(2)} / $${row.ask.toFixed(2)}`
        : "—"
    }`,
  ];
  const sigBullets = [...row.reasons];
  if (row.sec_tags?.length) {
    sigBullets.push(`SEC Filings: ${row.sec_tags.join(", ")}`);
  }
  return [
    { heading: "1. Activity & Size", bullets: flowBullets },
    { heading: "2. Why It Flagged", bullets: sigBullets },
  ];
}

function buildWatchlistSections(
  sym: string,
  q: LiveQuote | undefined,
  rvol:
    | { rvol: number; today_vol: number; avg_vol_at_time: number; sample_days: number }
    | undefined,
  cat: { next_earnings: string | null; days_to_earnings: number | null } | undefined,
  si: { short_pct_float: number | null; days_to_cover: number | null } | undefined,
): HoverSection[] {
  const priceBullets: string[] = [];
  const lastOrMid = q?.last ?? q?.mid;
  const chgStr =
    q?.change_pct !== undefined && q?.change_pct !== null
      ? ` (${q.change_pct >= 0 ? "+" : ""}${q.change_pct.toFixed(2)}% vs prior close)`
      : "";
  priceBullets.push(
    `Price (${lastOrMid ? fmtPrice(lastOrMid) : "—"}): Latest trade or midpoint price${chgStr}.`,
  );
  if (q?.bid && q?.ask) {
    priceBullets.push(
      `Bid × Ask (${fmtNum(q.bid, 2)} × ${fmtNum(q.ask, 2)}): Best live bid and ask on the active equity feed (spreads widen off-hours).`,
    );
  }

  const statBullets: string[] = [];
  if (rvol) {
    statBullets.push(
      `Volume (${fmtCompact(rvol.today_vol)} vs ${fmtCompact(rvol.avg_vol_at_time)} avg = ${fmtNum(rvol.rvol, 2)}x RVOL): Today's volume vs its ${rvol.sample_days}-day average at this exact time of day (>2.0x = heavy pace).`,
    );
  }
  if (si?.short_pct_float !== null && si?.short_pct_float !== undefined) {
    statBullets.push(
      `Short Interest (${fmtNum(si.short_pct_float, 1)}% of float): Percentage of tradable shares currently sold short.`,
    );
  }
  if (si?.days_to_cover !== null && si?.days_to_cover !== undefined) {
    statBullets.push(
      `DTC (${fmtNum(si.days_to_cover, 1)}d — Days to Cover): Total short shares divided by avg daily volume; ≥5d signals squeeze potential.`,
    );
  }
  if (cat?.days_to_earnings !== null && cat?.days_to_earnings !== undefined) {
    statBullets.push(
      `Earnings (${cat.days_to_earnings}d): Days until ${sym}'s next scheduled earnings report.`,
    );
  }
  if (!statBullets.length) {
    statBullets.push("Waiting for RVOL / short interest / catalyst data.");
  }

  return [
    { heading: "1. Price & Quote", bullets: priceBullets },
    { heading: "2. Volume, Short Interest & Catalysts", bullets: statBullets },
  ];
}

const CHART_TOOLTIP_STYLE = {
  backgroundColor: "#0c1110",
  border: "1px solid #2d3b35",
  borderRadius: "8px",
  color: "#e8efec",
};

const CHART_LABEL_STYLE = {
  color: "#9fd4be",
  fontWeight: 600,
};

function getApiBase(): string {
  return import.meta.env.VITE_API_URL ?? "http://localhost:8000/api/v1";
}

function getLiveWsUrl(): string {
  const apiBase = getApiBase();
  if (apiBase.startsWith("http://") || apiBase.startsWith("https://")) {
    return `${apiBase.replace(/^http/, "ws")}/live/ws`;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const cleanBase = apiBase.startsWith("/") ? apiBase : `/${apiBase}`;
  return `${proto}//${window.location.host}${cleanBase}/live/ws`;
}

function buildPayoffSeries(
  legs: LegItem[],
  spot: number,
): Array<{ price: number; pnl: number }> {
  if (!legs.length || spot <= 0) return [];
  const low = Math.max(0.5, spot * 0.85);
  const high = spot * 1.15;
  const steps = 40;
  const step = (high - low) / steps;
  const points: Array<{ price: number; pnl: number }> = [];

  for (let i = 0; i <= steps; i++) {
    const px = low + i * step;
    let pnl = 0;
    for (const leg of legs) {
      const sign = leg.action === "buy" ? 1 : -1;
      if (leg.type === "stock") {
        pnl += sign * (px - leg.price) * leg.qty;
      } else {
        const intrinsic =
          leg.type === "call"
            ? Math.max(0, px - leg.strike)
            : Math.max(0, leg.strike - px);
        pnl += sign * (intrinsic - leg.price) * 100 * leg.qty;
      }
    }
    points.push({ price: Number(px.toFixed(2)), pnl: Number(pnl.toFixed(2)) });
  }
  return points;
}

export function LiveScannerPage() {
  useSeo(
    "Live Options Scanner — UOA, Arbitrage, GEX & Paper Trading",
    "Real-time equity quotes and live options unusual activity, arbitrage, GEX/skew, sweeps, and paper trading powered by Alpaca.",
  );

  const [state, setState] = useState<LiveStatePayload | null>(null);
  const [wsStatus, setWsStatus] = useState<"connecting" | "open" | "closed">(
    "connecting",
  );
  const [watchlistInput, setWatchlistInput] = useState("SPY, QQQ, NVDA, AAPL, TSLA");
  const [tab, setTab] = useState<
    | "uoa"
    | "arb"
    | "gex"
    | "vol_edge"
    | "signals"
    | "sweeps"
    | "movers"
    | "news"
    | "intraday"
    | "hourly"
    | "auctions"
    | "paper"
  >("uoa");
  const [gexSymbol, setGexSymbol] = useState("SPY");
  const [intradaySymbol, setIntradaySymbol] = useState("SPY");
  const [selected, setSelected] = useState<SelectedItem | null>(null);
  const [signalLog, setSignalLog] = useState<SignalLogResponse | null>(null);
  const [auctions, setAuctions] = useState<AuctionRow[]>([]);
  const [hourlyProfile, setHourlyProfile] = useState<HourlyProfilePayload | null>(null);
  const [volumeCurve, setVolumeCurve] = useState<VolumeCurvePayload | null>(null);
  const [hoverExplain, setHoverExplain] = useState<HoverCardData | null>(null);

  const [movers, setMovers] = useState<MoversPayload | null>(null);
  const [news, setNews] = useState<NewsArticle[]>([]);
  const [corpActions, setCorpActions] = useState<CorporateActionRow[]>([]);
  const [stockBars, setStockBars] = useState<BarPoint[]>([]);
  const [optionBars, setOptionBars] = useState<BarPoint[]>([]);
  const [optionTrades, setOptionTrades] = useState<OptionTradesPayload | null>(null);
  const [extraBusy, setExtraBusy] = useState(false);

  const [paperData, setPaperData] = useState<PaperAccountData | null>(null);
  const [paperErr, setPaperErr] = useState<string | null>(null);
  const [paperBusy, setPaperBusy] = useState(false);
  const [orderMsg, setOrderMsg] = useState<string | null>(null);
  const [orderQty, setOrderQty] = useState(1);
  const [orderSide, setOrderSide] = useState<"buy" | "sell">("buy");
  const [orderType, setOrderType] = useState<"market" | "limit">("limit");

  const wsRef = useRef<WebSocket | null>(null);
  const drawerRef = useRef<HTMLElement | null>(null);
  const initializedWatchlist = useRef(false);

  function selectItem(item: SelectedItem) {
    setSelected(item);
    setOrderMsg(null);
    window.setTimeout(() => {
      drawerRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }, 30);
  }

  useEffect(() => {
    let alive = true;
    let reconnectTimer: number | undefined;

    function connect() {
      if (!alive) return;
      setWsStatus("connecting");
      const ws = new WebSocket(getLiveWsUrl());
      wsRef.current = ws;

      ws.onopen = () => {
        if (!alive) return;
        setWsStatus("open");
      };

      ws.onmessage = (evt) => {
        if (!alive) return;
        try {
          const data = JSON.parse(evt.data) as LiveStatePayload;
          setState(data);
          if (!initializedWatchlist.current && data.watchlist?.length) {
            setWatchlistInput(data.watchlist.join(", "));
            setGexSymbol(data.watchlist[0]);
            setIntradaySymbol(data.watchlist[0]);
            initializedWatchlist.current = true;
          }
        } catch {
          /* ignore malformed frames */
        }
      };

      ws.onclose = () => {
        if (!alive) return;
        setWsStatus("closed");
        wsRef.current = null;
        reconnectTimer = window.setTimeout(connect, 2500);
      };

      ws.onerror = () => {
        ws.close();
      };
    }

    connect();
    return () => {
      alive = false;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      wsRef.current?.close();
    };
  }, []);

  const loadPaperAccount = useCallback(async () => {
    setPaperBusy(true);
    setPaperErr(null);
    try {
      const res = await fetch(`${getApiBase()}/live/paper/account`);
      if (!res.ok) {
        const body = (await res.json().catch(() => ({}))) as { detail?: string };
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const json = (await res.json()) as PaperAccountData;
      setPaperData(json);
    } catch (err) {
      setPaperErr(err instanceof Error ? err.message : String(err));
    } finally {
      setPaperBusy(false);
    }
  }, []);

  useEffect(() => {
    if (tab === "paper") {
      void loadPaperAccount();
    } else if (tab === "movers") {
      setExtraBusy(true);
      fetch(`${getApiBase()}/live/movers`)
        .then((r) => (r.ok ? r.json() : null))
        .then((d: MoversPayload | null) => {
          if (d) setMovers(d);
        })
        .catch(() => {})
        .finally(() => setExtraBusy(false));
    } else if (tab === "news") {
      setExtraBusy(true);
      Promise.all([
        fetch(`${getApiBase()}/live/news`).then((r) => (r.ok ? r.json() : null)),
        fetch(`${getApiBase()}/live/corporate-actions`).then((r) =>
          r.ok ? r.json() : null,
        ),
      ])
        .then(([nRes, caRes]) => {
          if (nRes?.articles) setNews(nRes.articles as NewsArticle[]);
          if (caRes?.actions) setCorpActions(caRes.actions as CorporateActionRow[]);
        })
        .catch(() => {})
        .finally(() => setExtraBusy(false));
    } else if (tab === "intraday") {
      setExtraBusy(true);
      fetch(`${getApiBase()}/live/bars/stock/${encodeURIComponent(intradaySymbol)}`)
        .then((r) => (r.ok ? r.json() : null))
        .then((d: { bars?: BarPoint[] } | null) => {
          setStockBars(d?.bars ?? []);
        })
        .catch(() => {})
        .finally(() => setExtraBusy(false));
    } else if (tab === "signals") {
      setExtraBusy(true);
      fetch(`${getApiBase()}/live/signals`)
        .then((r) => (r.ok ? r.json() : null))
        .then((d: SignalLogResponse | null) => {
          if (d) setSignalLog(d);
        })
        .catch(() => {})
        .finally(() => setExtraBusy(false));
    } else if (tab === "auctions") {
      setExtraBusy(true);
      fetch(`${getApiBase()}/live/auctions`)
        .then((r) => (r.ok ? r.json() : null))
        .then((d: { rows?: AuctionRow[] } | null) => {
          setAuctions(d?.rows ?? []);
        })
        .catch(() => {})
        .finally(() => setExtraBusy(false));
    } else if (tab === "hourly") {
      setExtraBusy(true);
      Promise.all([
        fetch(`${getApiBase()}/live/profile/${encodeURIComponent(intradaySymbol)}`).then(
          (r) => (r.ok ? r.json() : null),
        ),
        fetch(`${getApiBase()}/live/volume-curve/${encodeURIComponent(intradaySymbol)}`).then(
          (r) => (r.ok ? r.json() : null),
        ),
      ])
        .then(([pRes, cRes]) => {
          if (pRes) setHourlyProfile(pRes as HourlyProfilePayload);
          if (cRes) setVolumeCurve(cRes as VolumeCurvePayload);
        })
        .catch(() => {})
        .finally(() => setExtraBusy(false));
    }
  }, [tab, intradaySymbol, loadPaperAccount]);

  useEffect(() => {
    if (!selected || selected.kind !== "uoa") {
      setOptionBars([]);
      setOptionTrades(null);
      return;
    }
    const occ = selected.data.contract;
    fetch(`${getApiBase()}/live/bars/option/${encodeURIComponent(occ)}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d: { bars?: BarPoint[] } | null) => {
        setOptionBars(d?.bars ?? []);
      })
      .catch(() => setOptionBars([]));
    fetch(`${getApiBase()}/live/trades/option/${encodeURIComponent(occ)}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d: OptionTradesPayload | null) => {
        setOptionTrades(d);
      })
      .catch(() => setOptionTrades(null));
  }, [selected]);

  async function handleLoadTopMoversToWatchlist() {
    setExtraBusy(true);
    try {
      const res = await fetch(`${getApiBase()}/live/movers?top=5`);
      if (!res.ok) return;
      const d = (await res.json()) as MoversPayload;
      setMovers(d);
      const syms = Array.from(
        new Set(
          [...(d.most_actives ?? []), ...(d.gainers ?? [])]
            .map((m) => m.symbol)
            .filter(Boolean),
        ),
      ).slice(0, 8);
      if (syms.length && wsRef.current?.readyState === WebSocket.OPEN) {
        setWatchlistInput(syms.join(", "));
        setGexSymbol(syms[0]);
        setIntradaySymbol(syms[0]);
        wsRef.current.send(JSON.stringify({ action: "set_watchlist", symbols: syms }));
      }
    } finally {
      setExtraBusy(false);
    }
  }

  async function submitPaperOrder(symbol: string, limitPrice?: number | null) {
    setPaperBusy(true);
    setOrderMsg(null);
    try {
      const res = await fetch(`${getApiBase()}/live/paper/order`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol,
          qty: orderQty,
          side: orderSide,
          order_type: orderType,
          time_in_force: "day",
          limit_price: orderType === "limit" ? (limitPrice ?? undefined) : undefined,
        }),
      });
      const body = (await res.json().catch(() => ({}))) as {
        detail?: string;
        order?: { id: string; status: string; symbol: string };
      };
      if (!res.ok) {
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      setOrderMsg(
        `Submitted ${orderSide.toUpperCase()} ${orderQty} ${body.order?.symbol ?? symbol} (${body.order?.status ?? "accepted"})`,
      );
      void loadPaperAccount();
    } catch (err) {
      setOrderMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setPaperBusy(false);
    }
  }

  function handleUpdateWatchlist(e: React.FormEvent) {
    e.preventDefault();
    const symbols = watchlistInput
      .split(/[\s,]+/)
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean);
    if (!symbols.length) return;
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ action: "set_watchlist", symbols }));
      setGexSymbol(symbols[0]);
    }
  }

  function handleScanNow() {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ action: "scan" }));
    }
  }

  const watchlist = state?.watchlist ?? [];
  const rawQuotes = state?.quotes;
  const quotes = rawQuotes ?? {};
  const uoaHits = state?.uoa_hits ?? [];
  const arbHits = state?.arb_hits ?? [];
  const sweeps = state?.sweeps ?? [];
  const liveNewsStream = state?.live_news ?? [];
  const mergedNews = useMemo(() => {
    const seen = new Set<string>();
    const out: NewsArticle[] = [];
    for (const item of [...liveNewsStream, ...news]) {
      const k = String(item.id ?? item.headline);
      if (seen.has(k)) continue;
      seen.add(k);
      out.push(item);
    }
    return out.slice(0, 30);
  }, [liveNewsStream, news]);
  const activeGex = state?.gex_by_symbol?.[gexSymbol];

  const liveVolumeCurvePoints = useMemo(() => {
    const pts = volumeCurve?.points ?? [];
    if (!pts.length) return [];
    const liveVol = (rawQuotes ?? {})[intradaySymbol]?.volume;
    if (!liveVol || liveVol <= 0) return pts;
    // Update the latest active today_cum_vol point with real-time WS volume
    let lastTodayIdx = -1;
    for (let i = pts.length - 1; i >= 0; i--) {
      if (pts[i].today_cum_vol !== null) {
        lastTodayIdx = i;
        break;
      }
    }
    if (lastTodayIdx < 0) return pts;
    const cur = pts[lastTodayIdx].today_cum_vol ?? 0;
    if (liveVol <= cur) return pts;
    return pts.map((p, idx) =>
      idx === lastTodayIdx ? { ...p, today_cum_vol: liveVol } : p,
    );
  }, [volumeCurve, rawQuotes, intradaySymbol]);

  const drawerPayoff = useMemo(() => {
    if (!selected) return [];
    const qMap = rawQuotes ?? {};
    if (selected.kind === "uoa") {
      const row = selected.data;
      const spot = qMap[row.underlying]?.mid ?? qMap[row.underlying]?.last ?? row.strike;
      const px = row.ask ?? row.mid ?? row.last ?? 1;
      return buildPayoffSeries(
        [{ action: "buy", type: row.type, strike: row.strike, price: px, qty: 1 }],
        spot,
      );
    }
    const arb = selected.data;
    const spot = qMap[arb.underlying]?.mid ?? qMap[arb.underlying]?.last ?? arb.strike;
    return buildPayoffSeries(arb.leg_items ?? [], spot);
  }, [selected, rawQuotes]);

  const drawerStats = useMemo(() => {
    if (!drawerPayoff.length) return null;
    let minPnl = Infinity;
    let maxPnl = -Infinity;
    for (const pt of drawerPayoff) {
      if (pt.pnl < minPnl) minPnl = pt.pnl;
      if (pt.pnl > maxPnl) maxPnl = pt.pnl;
    }
    return { minPnl, maxPnl };
  }, [drawerPayoff]);

  const drawerSpot = useMemo(() => {
    if (!selected) return undefined;
    const sym = selected.data.underlying;
    const q = (rawQuotes ?? {})[sym];
    return q?.mid ?? q?.last;
  }, [selected, rawQuotes]);

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      {hoverExplain && (
        <div
          role="tooltip"
          style={{
            position: "fixed",
            top: Math.max(12, Math.min(hoverExplain.y + 14, window.innerHeight - 310)),
            left: Math.max(12, Math.min(hoverExplain.x + 14, window.innerWidth - 450)),
            width: "min(430px, calc(100vw - 24px))",
            zIndex: 60,
            pointerEvents: "none",
            padding: "0.9rem 1.05rem",
            borderRadius: "10px",
            border: "1px solid var(--border, #2d3b35)",
            background: "#0c1110",
            color: "#e8efec",
            boxShadow: "0 18px 44px rgba(0, 0, 0, 0.65)",
            display: "grid",
            gap: "0.65rem",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: "0.5rem",
              borderBottom: "1px solid rgba(255,255,255,0.08)",
              paddingBottom: "0.45rem",
            }}
          >
            <strong style={{ fontSize: "0.95rem" }}>{hoverExplain.title}</strong>
            {hoverExplain.badge && (
              <span
                className="chip mono"
                style={{ fontSize: "0.74rem", padding: "0.15rem 0.5rem" }}
              >
                {hoverExplain.badge}
              </span>
            )}
          </div>
          {hoverExplain.sections.map((sec) => (
            <div key={sec.heading} style={{ display: "grid", gap: "0.25rem" }}>
              <div style={{ fontWeight: 600, fontSize: "0.84rem", color: "#9fd4be" }}>
                {sec.heading}
              </div>
              <ul
                style={{
                  margin: 0,
                  paddingLeft: "1.1rem",
                  display: "grid",
                  gap: "0.2rem",
                  fontSize: "0.8rem",
                  lineHeight: 1.4,
                }}
              >
                {sec.bullets.map((b, i) => (
                  <li key={i}>{b}</li>
                ))}
              </ul>
            </div>
          ))}
          <div style={{ fontSize: "0.72rem", opacity: 0.6 }}>
            Click row to open P/L graph
          </div>
        </div>
      )}
      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 style={{ margin: 0 }}>Live Options Scanner</h2>
            <p className="panel-sub" style={{ margin: "0.25rem 0 0" }}>
              Real-time equity stream + options UOA (Vol/OI), arbitrage bounds,
              GEX/skew, OPRA sweeps, and Alpaca Paper Trading.
            </p>
          </div>
          <div className="chip-row">
            <span className="chip mono">
              WS: {wsStatus === "open" ? "connected" : wsStatus}
            </span>
            <span className="chip mono">
              Alpaca: {state?.stream_status ?? "…"}
            </span>
            <span className="chip mono">
              Feeds: {state?.equity_feed ?? "iex"} /{" "}
              {state?.options_feed ?? "indicative"}
            </span>
            {state?.next_macro && (
              <span className="chip mono">
                Next {state.next_macro.event}: {state.next_macro.days}d ({state.next_macro.date})
              </span>
            )}
            <button
              type="button"
              className="btn-secondary"
              onClick={handleScanNow}
              disabled={wsStatus !== "open" || state?.scanning}
            >
              {state?.scanning ? "Scanning…" : "Scan now"}
            </button>
          </div>
        </div>

        {state && !state.alpaca_configured && (
          <p className="muted" style={{ marginTop: "0.75rem" }}>
            Set <code>ALPACA_API_KEY</code> and <code>ALPACA_API_SECRET</code> in{" "}
            <code>.env</code> and restart the API to enable live streaming.
          </p>
        )}

        {state?.stream_error && (
          <p className="muted" style={{ marginTop: "0.5rem" }}>
            Stream notice: <span className="mono">{state.stream_error}</span>
          </p>
        )}

        {state?.options_feed === "indicative" && (
          <p className="muted" style={{ marginTop: "0.5rem", fontSize: "0.85rem" }}>
            Running on Alpaca free tier (<code>iex</code> equities +{" "}
            <code>indicative</code> options). Upgrade to Algo Trader Plus and set{" "}
            <code>ALPACA_FEED=sip</code> and{" "}
            <code>ALPACA_OPTIONS_FEED=opra</code> for live OPRA quotes &amp; sweeps.
          </p>
        )}

        <form
          onSubmit={handleUpdateWatchlist}
          style={{
            display: "flex",
            gap: "0.5rem",
            marginTop: "0.75rem",
            flexWrap: "wrap",
            alignItems: "center",
          }}
        >
          <input
            type="text"
            value={watchlistInput}
            onChange={(e) => setWatchlistInput(e.target.value)}
            placeholder="SPY, QQQ, NVDA, AAPL, TSLA"
            aria-label="Watchlist symbols"
            className="mono"
            style={{
              flex: "1 1 280px",
              padding: "0.45rem 0.65rem",
              borderRadius: "6px",
              border: "1px solid var(--border, #333)",
              background: "var(--bg-elevated, transparent)",
              color: "inherit",
            }}
          />
          <button
            type="submit"
            className="btn-secondary"
            disabled={wsStatus !== "open"}
          >
            Update watchlist
          </button>
          <button
            type="button"
            className="btn-secondary"
            disabled={wsStatus !== "open" || extraBusy}
            onClick={() => void handleLoadTopMoversToWatchlist()}
          >
            {extraBusy ? "Loading…" : "Auto-fill Top Movers"}
          </button>
          {state?.last_scan_at && (
            <span className="muted mono" style={{ fontSize: "0.8rem" }}>
              Last scan: {new Date(state.last_scan_at).toLocaleTimeString()}
            </span>
          )}
        </form>
      </section>

      <section
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))",
          gap: "0.75rem",
        }}
      >
        {watchlist.map((sym) => {
          const q = quotes[sym];
          const chg = q?.change_pct;
          return (
            <Link
              key={sym}
              to={`/s/${sym}/options`}
              className="panel"
              onMouseEnter={(e) =>
                setHoverExplain({
                  title: `${sym} · Watchlist Summary`,
                  badge: q?.last ? fmtPrice(q.last) : q?.mid ? fmtPrice(q.mid) : undefined,
                  sections: buildWatchlistSections(
                    sym,
                    q,
                    state?.rvol_by_symbol?.[sym],
                    state?.catalysts_by_symbol?.[sym],
                    state?.short_interest_by_symbol?.[sym],
                  ),
                  x: e.clientX,
                  y: e.clientY,
                })
              }
              onMouseMove={(e) =>
                setHoverExplain((prev) =>
                  prev ? { ...prev, x: e.clientX, y: e.clientY } : null,
                )
              }
              onMouseLeave={() => setHoverExplain(null)}
              style={{
                textDecoration: "none",
                color: "inherit",
                padding: "0.75rem 0.9rem",
                display: "grid",
                gap: "0.25rem",
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "baseline",
                }}
              >
                <strong className="mono">{sym}</strong>
                {chg !== undefined && chg !== null && (
                  <span
                    className="mono"
                    style={{
                      fontSize: "0.82rem",
                      color:
                        chg >= 0
                          ? "var(--pos, #22c55e)"
                          : "var(--neg, #ef4444)",
                    }}
                  >
                    {fmtPct(chg / 100)}
                  </span>
                )}
              </div>
              <div className="mono" style={{ fontSize: "1.05rem" }}>
                {q?.last ? fmtPrice(q.last) : q?.mid ? fmtPrice(q.mid) : "—"}
              </div>
              <div className="muted mono" style={{ fontSize: "0.75rem" }}>
                {q?.bid && q?.ask
                  ? `${fmtNum(q.bid, 2)} × ${fmtNum(q.ask, 2)}`
                  : "Waiting for quote"}
              </div>
              <div className="muted mono" style={{ fontSize: "0.72rem", display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
                {state?.rvol_by_symbol?.[sym] && (
                  <span title={`Through ${state.rvol_by_symbol[sym].sample_days}d avg at same time`}>
                    Vol {fmtCompact(state.rvol_by_symbol[sym].today_vol)} /{" "}
                    {fmtCompact(state.rvol_by_symbol[sym].avg_vol_at_time)} avg (
                    {fmtNum(state.rvol_by_symbol[sym].rvol, 2)}x)
                  </span>
                )}
                {state?.catalysts_by_symbol?.[sym]?.days_to_earnings !== null &&
                  state?.catalysts_by_symbol?.[sym]?.days_to_earnings !== undefined && (
                    <span>Earn {state.catalysts_by_symbol[sym].days_to_earnings}d</span>
                  )}
                {state?.short_interest_by_symbol?.[sym]?.short_pct_float !== null &&
                  state?.short_interest_by_symbol?.[sym]?.short_pct_float !== undefined && (
                    <span>SI {fmtNum(state.short_interest_by_symbol[sym].short_pct_float ?? 0, 1)}%</span>
                  )}
                {state?.short_interest_by_symbol?.[sym]?.days_to_cover !== null &&
                  state?.short_interest_by_symbol?.[sym]?.days_to_cover !== undefined && (
                    <span>DTC {fmtNum(state.short_interest_by_symbol[sym].days_to_cover ?? 0, 1)}d</span>
                  )}
              </div>
            </Link>
          );
        })}
      </section>

      {selected && (
        <section
          ref={drawerRef}
          className="panel"
          style={{ border: "1px solid var(--accent, #3b82f6)" }}
        >
          <div className="panel-head">
            <div>
              <h3 style={{ margin: 0 }}>
                {selected.kind === "uoa"
                  ? formatOccLabel(selected.data.contract).title
                  : `${selected.data.underlying} — ${selected.data.strategy}`}
              </h3>
              <p className="panel-sub" style={{ margin: "0.2rem 0 0" }}>
                {selected.kind === "uoa"
                  ? `Exp ${selected.data.expiration} (${selected.data.dte}d) · Side: ${selected.data.side} · Vol: ${selected.data.volume.toLocaleString()}${
                      selected.data.open_interest !== null
                        ? ` / OI ${selected.data.open_interest.toLocaleString()}`
                        : ""
                    }`
                  : selected.data.explanation || selected.data.legs}
              </p>
            </div>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => {
                setSelected(null);
                setOrderMsg(null);
              }}
            >
              Close P/L
            </button>
          </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
              gap: "1rem",
              marginTop: "0.75rem",
              alignItems: "start",
            }}
          >
            <div>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginBottom: "0.35rem",
                }}
              >
                <span className="muted" style={{ fontSize: "0.8rem" }}>
                  Expiry P/L Graph ($ per 1 contract)
                </span>
                {drawerStats && (
                  <span className="mono" style={{ fontSize: "0.78rem" }}>
                    Min ${fmtNum(drawerStats.minPnl, 0)} · Max ${fmtNum(drawerStats.maxPnl, 0)}
                  </span>
                )}
              </div>
              {drawerPayoff.length > 0 ? (
                <div style={{ width: "100%", height: 220 }}>
                  <ResponsiveContainer>
                    <AreaChart data={drawerPayoff}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                      <XAxis dataKey="price" tickFormatter={(v) => `$${v}`} />
                      <YAxis tickFormatter={(v) => `$${v}`} />
                      <Tooltip
                        contentStyle={CHART_TOOLTIP_STYLE}
                        labelStyle={CHART_LABEL_STYLE}
                        formatter={(val) => [`$${Number(val).toFixed(2)}`, "P/L"]}
                        labelFormatter={(l) => `Stock at Expiry: $${l}`}
                      />
                      <ReferenceLine y={0} stroke="#888" strokeDasharray="3 3" />
                      {drawerSpot !== undefined && (
                        <ReferenceLine
                          x={Number(drawerSpot.toFixed(2))}
                          stroke="#22c55e"
                          strokeDasharray="3 3"
                        />
                      )}
                      <Area
                        type="monotone"
                        dataKey="pnl"
                        stroke="#3b82f6"
                        fill="#3b82f6"
                        fillOpacity={0.2}
                      />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>
              ) : (
                <p className="muted">Payoff preview unavailable for this leg.</p>
              )}
            </div>

            <div style={{ display: "grid", gap: "0.6rem" }}>
              {selected.kind === "uoa" && (
                <>
                  {optionBars.length > 0 && (
                    <div>
                      <div className="muted" style={{ fontSize: "0.8rem", marginBottom: "0.25rem" }}>
                        Contract Intraday 5m Price
                      </div>
                      <div style={{ width: "100%", height: 130 }}>
                        <ResponsiveContainer>
                          <LineChart data={optionBars}>
                            <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                            <XAxis
                              dataKey="t"
                              tickFormatter={(v) =>
                                new Date(String(v)).toLocaleTimeString([], {
                                  hour: "2-digit",
                                  minute: "2-digit",
                                })
                              }
                            />
                            <YAxis domain={["auto", "auto"]} tickFormatter={(v) => `$${v}`} />
                            <Tooltip
                              contentStyle={CHART_TOOLTIP_STYLE}
                              labelStyle={CHART_LABEL_STYLE}
                              formatter={(val) => [`$${Number(val).toFixed(2)}`, "Close"]}
                              labelFormatter={(l) => new Date(String(l)).toLocaleString()}
                            />
                            <Line type="monotone" dataKey="c" stroke="#22c55e" dot={false} />
                          </LineChart>
                        </ResponsiveContainer>
                      </div>
                    </div>
                  )}
                  <div className="chip-row">
                    <span className="chip mono">
                      Bid/Ask:{" "}
                      {selected.data.bid !== null && selected.data.ask !== null
                        ? `${selected.data.bid} / ${selected.data.ask}`
                        : "—"}
                    </span>
                    <span className="chip mono">
                      IV: {selected.data.iv ? `${(selected.data.iv * 100).toFixed(1)}%` : "—"}
                    </span>
                    <span className="chip mono">
                      Δ {selected.data.delta !== null && selected.data.delta !== undefined ? selected.data.delta.toFixed(2) : "—"}
                    </span>
                    <span className="chip mono">
                      Γ {selected.data.gamma !== null && selected.data.gamma !== undefined ? selected.data.gamma.toFixed(4) : "—"}
                    </span>
                    <span className="chip mono">
                      Θ {selected.data.theta !== null && selected.data.theta !== undefined ? selected.data.theta.toFixed(3) : "—"}
                    </span>
                  </div>

                  <div
                    style={{
                      display: "flex",
                      gap: "0.5rem",
                      flexWrap: "wrap",
                      alignItems: "center",
                      marginTop: "0.25rem",
                    }}
                  >
                    <select
                      value={orderSide}
                      onChange={(e) => setOrderSide(e.target.value as "buy" | "sell")}
                      className="options-exp-select mono"
                    >
                      <option value="buy">BUY</option>
                      <option value="sell">SELL</option>
                    </select>
                    <input
                      type="number"
                      min={1}
                      max={100}
                      value={orderQty}
                      onChange={(e) => setOrderQty(Math.max(1, Number(e.target.value)))}
                      className="mono"
                      style={{ width: "4.5rem", padding: "0.35rem" }}
                    />
                    <select
                      value={orderType}
                      onChange={(e) =>
                        setOrderType(e.target.value as "market" | "limit")
                      }
                      className="options-exp-select mono"
                    >
                      <option value="limit">LIMIT</option>
                      <option value="market">MARKET</option>
                    </select>
                    <button
                      type="button"
                      className="btn-secondary"
                      disabled={paperBusy}
                      onClick={() =>
                        void submitPaperOrder(
                          selected.data.contract,
                          selected.data.mid ?? selected.data.ask ?? selected.data.last,
                        )
                      }
                    >
                      {paperBusy ? "Sending…" : "Paper Trade Contract"}
                    </button>
                  </div>
                  {orderMsg && (
                    <div className="mono" style={{ fontSize: "0.82rem" }}>
                      {orderMsg}
                    </div>
                  )}
                  {optionTrades && optionTrades.trades.length > 0 && (
                    <div style={{ marginTop: "0.35rem" }}>
                      <div className="muted mono" style={{ fontSize: "0.78rem", marginBottom: "0.25rem" }}>
                        Trade Tape: {optionTrades.summary.total_prints} prints ·{" "}
                        {optionTrades.summary.block_share_pct}% block (≥25x) · max{" "}
                        {optionTrades.summary.max_single_print}x
                      </div>
                      <div style={{ maxHeight: 130, overflowY: "auto" }}>
                        <table className="data-table screener-table">
                          <thead>
                            <tr>
                              <th>Time</th>
                              <th>Size</th>
                              <th>Price</th>
                              <th>Exch</th>
                            </tr>
                          </thead>
                          <tbody>
                            {optionTrades.trades.slice(0, 12).map((tr, i) => (
                              <tr key={`${tr.t}-${i}`}>
                                <td className="mono" style={{ fontSize: "0.75rem" }}>
                                  {new Date(tr.t).toLocaleTimeString()}
                                </td>
                                <td className="mono">{tr.s}x</td>
                                <td className="mono">${fmtNum(tr.p, 2)}</td>
                                <td className="mono" title={tr.x || ""}>
                                  {formatExchange(tr.x)}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}
                </>
              )}
              {selected.kind === "arb" && (
                <div className="chip-row">
                  <span className="chip mono">
                    Edge: ${fmtNum(selected.data.edge_per_contract, 2)} / contract
                  </span>
                  <span className="chip mono">
                    Max spread: {fmtNum(selected.data.max_spread_pct, 1)}%
                  </span>
                </div>
              )}
            </div>
          </div>
        </section>
      )}

      <section className="panel">
        <div className="panel-head">
          <div className="chip-row">
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("uoa")}
              style={{ fontWeight: tab === "uoa" ? 700 : 400, opacity: tab === "uoa" ? 1 : 0.7 }}
            >
              UOA ({uoaHits.length})
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("arb")}
              style={{ fontWeight: tab === "arb" ? 700 : 400, opacity: tab === "arb" ? 1 : 0.7 }}
            >
              Arbitrage ({arbHits.length})
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("gex")}
              style={{ fontWeight: tab === "gex" ? 700 : 400, opacity: tab === "gex" ? 1 : 0.7 }}
            >
              GEX &amp; Pinning
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("vol_edge")}
              style={{ fontWeight: tab === "vol_edge" ? 700 : 400, opacity: tab === "vol_edge" ? 1 : 0.7 }}
            >
              Implied vs Actual Move
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("signals")}
              style={{ fontWeight: tab === "signals" ? 700 : 400, opacity: tab === "signals" ? 1 : 0.7 }}
            >
              Signal Log
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("sweeps")}
              style={{ fontWeight: tab === "sweeps" ? 700 : 400, opacity: tab === "sweeps" ? 1 : 0.7 }}
            >
              OPRA Sweeps ({sweeps.length})
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("movers")}
              style={{ fontWeight: tab === "movers" ? 700 : 400, opacity: tab === "movers" ? 1 : 0.7 }}
            >
              Movers
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("news")}
              style={{ fontWeight: tab === "news" ? 700 : 400, opacity: tab === "news" ? 1 : 0.7 }}
            >
              News &amp; Events ({mergedNews.length})
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("intraday")}
              style={{ fontWeight: tab === "intraday" ? 700 : 400, opacity: tab === "intraday" ? 1 : 0.7 }}
            >
              Intraday 5m
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("hourly")}
              style={{ fontWeight: tab === "hourly" ? 700 : 400, opacity: tab === "hourly" ? 1 : 0.7 }}
            >
              Volume Pace &amp; Hourly
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("auctions")}
              style={{ fontWeight: tab === "auctions" ? 700 : 400, opacity: tab === "auctions" ? 1 : 0.7 }}
            >
              Auctions
            </button>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setTab("paper")}
              style={{ fontWeight: tab === "paper" ? 700 : 400, opacity: tab === "paper" ? 1 : 0.7 }}
            >
              Paper Trading
            </button>
          </div>
        </div>

        {tab === "uoa" && (
          <div style={{ overflowX: "auto", marginTop: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", marginTop: 0 }}>
              Contracts with unusually high intraday volume, dollar notional, or
              Volume &gt; Open Interest. Hover any row for a plain-English
              breakdown, or click <strong>P/L</strong> for the payoff chart.
            </p>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Contract</th>
                  <th>Type</th>
                  <th>Strike</th>
                  <th>Exp (DTE)</th>
                  <th>Bid / Ask</th>
                  <th>Side</th>
                  <th>Vol / OI</th>
                  <th>Notional</th>
                  <th>Signals</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {uoaHits.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="muted">
                      {state?.scanning
                        ? "Scanning option chains…"
                        : "No unusual activity hits yet for the current watchlist."}
                    </td>
                  </tr>
                ) : (
                  uoaHits.map((row) => (
                    <tr
                      key={row.contract}
                      onMouseEnter={(e) =>
                        setHoverExplain({
                          title: formatOccLabel(row.contract).title,
                          badge: `${row.side.toUpperCase()} · $${fmtCompact(row.notional)}`,
                          sections: buildUoaSections(row),
                          x: e.clientX,
                          y: e.clientY,
                        })
                      }
                      onMouseMove={(e) =>
                        setHoverExplain((prev) =>
                          prev ? { ...prev, x: e.clientX, y: e.clientY } : null,
                        )
                      }
                      onMouseLeave={() => setHoverExplain(null)}
                      onClick={() => selectItem({ kind: "uoa", data: row })}
                      style={{ cursor: "pointer" }}
                    >
                      <td className="mono">
                        <div>{formatOccLabel(row.contract).title}</div>
                        <div className="muted" style={{ fontSize: "0.72rem" }}>
                          {row.contract}
                        </div>
                      </td>
                      <td className="mono">{row.type.toUpperCase()}</td>
                      <td className="mono">{fmtNum(row.strike, 2)}</td>
                      <td className="mono">
                        {row.expiration} ({row.dte}d)
                      </td>
                      <td className="mono">
                        {row.bid !== null && row.ask !== null
                          ? `${fmtNum(row.bid, 2)} / ${fmtNum(row.ask, 2)}`
                          : "—"}
                      </td>
                      <td className="mono">{row.side}</td>
                      <td className="mono">
                        {row.volume.toLocaleString()} /{" "}
                        {row.open_interest !== null
                          ? `${row.open_interest.toLocaleString()} (${row.vol_oi_ratio ?? 0}x)`
                          : `${row.vol_vs_median}x med`}
                      </td>
                      <td className="mono">${fmtCompact(row.notional)}</td>
                      <td style={{ fontSize: "0.8rem" }}>
                        <div>{row.reasons.join(" · ")}</div>
                        {row.sec_tags && row.sec_tags.length > 0 && (
                          <div className="muted mono" style={{ fontSize: "0.75rem", marginTop: "0.15rem" }}>
                            SEC: {row.sec_tags.join(" · ")}
                          </div>
                        )}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn-secondary"
                          onClick={(e) => {
                            e.stopPropagation();
                            selectItem({ kind: "uoa", data: row });
                          }}
                        >
                          P/L
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}

        {tab === "arb" && (
          <div style={{ overflowX: "auto", marginTop: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", marginTop: 0 }}>
              Bid/ask-executable mispricings across Put-Call Parity
              (Conversions/Reversals), Vertical spreads, Butterflies, Box
              spreads, and Below-Intrinsic quotes. Hover any row for the exact
              math.
            </p>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Underlying</th>
                  <th>Strategy</th>
                  <th>Exp (DTE)</th>
                  <th>Strike</th>
                  <th>Edge / Sh</th>
                  <th>Edge / Contract</th>
                  <th>Max Spread</th>
                  <th>Trade Legs &amp; Why</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {arbHits.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="muted">
                      {state?.scanning
                        ? "Scanning put-call parity, box & butterfly bounds…"
                        : "No bid/ask arbitrage candidates found."}
                    </td>
                  </tr>
                ) : (
                  arbHits.map((row, idx) => (
                    <tr
                      key={`${row.underlying}-${row.strategy}-${row.expiration}-${row.strike}-${idx}`}
                      onMouseEnter={(e) =>
                        setHoverExplain({
                          title: `${row.underlying} · ${row.strategy} (${row.expiration})`,
                          badge: `+$${fmtNum(row.edge_per_contract, 2)} Credit`,
                          sections: buildArbSections(row),
                          x: e.clientX,
                          y: e.clientY,
                        })
                      }
                      onMouseMove={(e) =>
                        setHoverExplain((prev) =>
                          prev ? { ...prev, x: e.clientX, y: e.clientY } : null,
                        )
                      }
                      onMouseLeave={() => setHoverExplain(null)}
                      onClick={() => selectItem({ kind: "arb", data: row })}
                      style={{ cursor: "pointer" }}
                    >
                      <td className="mono">{row.underlying}</td>
                      <td>{row.strategy}</td>
                      <td className="mono">
                        {row.expiration} ({row.dte}d)
                      </td>
                      <td className="mono">{fmtNum(row.strike, 2)}</td>
                      <td className="mono">${fmtNum(row.edge_per_share, 3)}</td>
                      <td className="mono">${fmtNum(row.edge_per_contract, 2)}</td>
                      <td className="mono">{fmtNum(row.max_spread_pct, 1)}%</td>
                      <td style={{ fontSize: "0.8rem" }}>
                        <div className="mono">{row.legs}</div>
                        {row.explanation && (
                          <div className="muted" style={{ marginTop: "0.15rem" }}>
                            {row.explanation}
                          </div>
                        )}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="btn-secondary"
                          onClick={(e) => {
                            e.stopPropagation();
                            selectItem({ kind: "arb", data: row });
                          }}
                        >
                          P/L
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}

        {tab === "gex" && (
          <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>
              Net dealer Gamma Exposure (GEX) by strike and 25Δ IV skew.
              Positive gamma above the Gamma Flip tends to pin price between
              Call/Put Walls; negative gamma tends to amplify moves.
            </p>
            <div className="chip-row" style={{ alignItems: "center" }}>
              <select
                value={gexSymbol}
                onChange={(e) => setGexSymbol(e.target.value)}
                className="options-exp-select mono"
              >
                {watchlist.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
              {activeGex && (
                <>
                  <span className="chip mono">Spot: ${fmtNum(activeGex.spot, 2)}</span>
                  {activeGex.regime && (
                    <span className="chip mono">{activeGex.regime}</span>
                  )}
                  {activeGex.pin_risk && (
                    <span className="chip mono">Pin Risk: {activeGex.pin_risk}</span>
                  )}
                  <span className="chip mono">
                    Call Wall: {activeGex.call_wall ?? "—"}
                    {activeGex.dist_to_call_wall_pct !== null && activeGex.dist_to_call_wall_pct !== undefined
                      ? ` (${activeGex.dist_to_call_wall_pct > 0 ? "+" : ""}${activeGex.dist_to_call_wall_pct}%)`
                      : ""}
                  </span>
                  <span className="chip mono">
                    Put Wall: {activeGex.put_wall ?? "—"}
                    {activeGex.dist_to_put_wall_pct !== null && activeGex.dist_to_put_wall_pct !== undefined
                      ? ` (${activeGex.dist_to_put_wall_pct > 0 ? "+" : ""}${activeGex.dist_to_put_wall_pct}%)`
                      : ""}
                  </span>
                  <span className="chip mono">
                    Gamma Flip: {activeGex.gamma_flip ?? "—"}
                  </span>
                  <span className="chip mono">
                    ATM IV: {activeGex.atm_iv !== null ? `${activeGex.atm_iv}%` : "—"}
                  </span>
                  <span className="chip mono">
                    25Δ Skew: {activeGex.skew_25d !== null ? `${activeGex.skew_25d}%` : "—"}
                  </span>
                  {activeGex.wall_map && (
                    <span className="chip mono">
                      {activeGex.wall_map.status} (${activeGex.wall_map.lower_implied}–${activeGex.wall_map.upper_implied})
                    </span>
                  )}
                  <span className="chip mono">Source: {activeGex.oi_source}</span>
                </>
              )}
            </div>

            {activeGex && activeGex.strikes.length > 0 ? (
              <div style={{ width: "100%", height: 280 }}>
                <ResponsiveContainer>
                  <BarChart data={activeGex.strikes}>
                    <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                    <XAxis dataKey="strike" />
                    <YAxis tickFormatter={(v) => fmtCompact(Number(v))} />
                    <Tooltip
                      contentStyle={CHART_TOOLTIP_STYLE}
                      labelStyle={CHART_LABEL_STYLE}
                      formatter={(val) => [`$${fmtCompact(Number(val))}`, "Net GEX"]}
                      labelFormatter={(l) => `Strike $${l}`}
                    />
                    <ReferenceLine y={0} stroke="#888" />
                    <Bar dataKey="net_gex" fill="#3b82f6" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <p className="muted">
                Waiting for option chain snapshot to compute GEX profile.
              </p>
            )}
          </div>
        )}

        {tab === "vol_edge" && (
          <div style={{ overflowX: "auto", marginTop: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", marginTop: 0 }}>
              Compares the nearest ATM straddle&apos;s implied move against the stock&apos;s
              actual historical rolling N-day move distribution.
            </p>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Exp (DTE)</th>
                  <th>Straddle</th>
                  <th>Implied Move</th>
                  <th>Hist Median</th>
                  <th>Hist P75 / P90</th>
                  <th>Ratio</th>
                  <th>Verdict</th>
                  <th>Wall Map</th>
                  <th>Catalyst</th>
                </tr>
              </thead>
              <tbody>
                {watchlist.filter((s) => state?.vol_edge_by_symbol?.[s]).length === 0 ? (
                  <tr>
                    <td colSpan={10} className="muted">
                      No cached historical price series available yet for watchlist tickers (open a ticker page once to cache OHLCV).
                    </td>
                  </tr>
                ) : (
                  watchlist
                    .map((s) => state?.vol_edge_by_symbol?.[s])
                    .filter((v): v is VolEdgeSummary => Boolean(v))
                    .map((v) => {
                      const dteEarn = state?.catalysts_by_symbol?.[v.underlying]?.days_to_earnings;
                      const catParts: string[] = [];
                      if (dteEarn !== null && dteEarn !== undefined) {
                        catParts.push(`Earn ${dteEarn}d`);
                      }
                      if (state?.next_macro && state.next_macro.days <= v.dte) {
                        catParts.push(`${state.next_macro.event} ${state.next_macro.days}d`);
                      }
                      const wallStatus = state?.gex_by_symbol?.[v.underlying]?.wall_map?.status;
                      return (
                        <tr key={v.underlying}>
                          <td className="mono">{v.underlying}</td>
                          <td className="mono">
                            {v.expiration} ({v.dte}d)
                          </td>
                          <td className="mono">${fmtNum(v.straddle_price, 2)}</td>
                          <td className="mono">±{fmtNum(v.implied_move_pct, 2)}%</td>
                          <td className="mono">±{fmtNum(v.hist_median_move_pct, 2)}%</td>
                          <td className="mono">
                            ±{fmtNum(v.hist_p75_move_pct, 2)}% / ±{fmtNum(v.hist_p90_move_pct, 2)}%
                          </td>
                          <td className="mono">{v.vol_edge_ratio ?? "—"}x</td>
                          <td>{v.verdict}</td>
                          <td style={{ fontSize: "0.78rem" }}>{wallStatus || "—"}</td>
                          <td className="mono" style={{ fontSize: "0.78rem" }}>
                            {catParts.length ? catParts.join(" · ") : "—"}
                          </td>
                        </tr>
                      );
                    })
                )}
              </tbody>
            </table>
          </div>
        )}

        {tab === "signals" && (
          <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>
              Accountability log of high-score UOA alerts saved to SQLite,
              automatically graded at +15m, +1h, and +1d to track whether flow
              signals worked.
            </p>
            {signalLog?.summary && (
              <div className="chip-row">
                <span className="chip mono">Logged: {signalLog.summary.total}</span>
                <span className="chip mono">
                  +15m Win: {signalLog.summary.m15.win_rate !== null ? `${signalLog.summary.m15.win_rate}% (${signalLog.summary.m15.avg_ret}%)` : "—"}
                </span>
                <span className="chip mono">
                  +1h Win: {signalLog.summary.h1.win_rate !== null ? `${signalLog.summary.h1.win_rate}% (${signalLog.summary.h1.avg_ret}%)` : "—"}
                </span>
                <span className="chip mono">
                  +1d Win: {signalLog.summary.d1.win_rate !== null ? `${signalLog.summary.d1.win_rate}% (${signalLog.summary.d1.avg_ret}%)` : "—"}
                </span>
              </div>
            )}
            <div style={{ overflowX: "auto" }}>
              <table className="data-table screener-table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Contract</th>
                    <th>Side</th>
                    <th>Notional</th>
                    <th>Spot @ Alert</th>
                    <th>+15m</th>
                    <th>+1h</th>
                    <th>+1d</th>
                  </tr>
                </thead>
                <tbody>
                  {!signalLog || signalLog.rows.length === 0 ? (
                    <tr>
                      <td colSpan={8} className="muted">
                        High-score UOA signals are logged here automatically and graded as time elapses.
                      </td>
                    </tr>
                  ) : (
                    signalLog.rows.map((r) => (
                      <tr key={r.id}>
                        <td className="mono" style={{ fontSize: "0.78rem" }}>
                          {new Date(r.created_at).toLocaleString()}
                        </td>
                        <td className="mono">
                          <div>{formatOccLabel(r.contract).title}</div>
                          <div className="muted" style={{ fontSize: "0.72rem" }}>
                            {r.contract}
                          </div>
                        </td>
                        <td className="mono">{r.side}</td>
                        <td className="mono">${fmtCompact(r.notional)}</td>
                        <td className="mono">${fmtNum(r.spot_at_alert, 2)}</td>
                        <td className="mono">
                          {r.ret_15m_pct !== null ? `${r.ret_15m_pct > 0 ? "+" : ""}${r.ret_15m_pct}%` : "—"}
                        </td>
                        <td className="mono">
                          {r.ret_1h_pct !== null ? `${r.ret_1h_pct > 0 ? "+" : ""}${r.ret_1h_pct}%` : "—"}
                        </td>
                        <td className="mono">
                          {r.ret_1d_pct !== null ? `${r.ret_1d_pct > 0 ? "+" : ""}${r.ret_1d_pct}%` : "—"}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === "sweeps" && (
          <div style={{ overflowX: "auto", marginTop: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", marginTop: 0 }}>
              Multi-exchange option fills on the same contract and side within
              200ms, signaling urgent institutional sweeps.
              {state?.options_feed !== "opra" && (
                <>
                  {" "}
                  Requires <code>ALPACA_OPTIONS_FEED=opra</code> (Algo Trader
                  Plus).
                </>
              )}
            </p>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Contract</th>
                  <th>Type</th>
                  <th>Strike</th>
                  <th>Exp</th>
                  <th>Side</th>
                  <th>Contracts</th>
                  <th>Avg Price</th>
                  <th>Notional</th>
                  <th>Exchanges</th>
                </tr>
              </thead>
              <tbody>
                {sweeps.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="muted">
                      No intermarket sweeps detected yet.
                    </td>
                  </tr>
                ) : (
                  sweeps.map((sw, idx) => (
                    <tr key={`${sw.contract}-${sw.ts}-${idx}`}>
                      <td className="mono">
                        <div>{formatOccLabel(sw.contract).title}</div>
                        <div className="muted" style={{ fontSize: "0.72rem" }}>
                          {sw.contract}
                        </div>
                      </td>
                      <td className="mono">{sw.type.toUpperCase()}</td>
                      <td className="mono">{fmtNum(sw.strike, 2)}</td>
                      <td className="mono">{sw.expiration}</td>
                      <td className="mono">{sw.side}</td>
                      <td className="mono">{sw.contracts.toLocaleString()}</td>
                      <td className="mono">${fmtNum(sw.avg_price, 2)}</td>
                      <td className="mono">${fmtCompact(sw.notional)}</td>
                      <td className="mono">{sw.exchanges.join(", ")}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}

        {tab === "movers" && (
          <div style={{ marginTop: "0.75rem", display: "grid", gap: "1rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>
              Real-time top gainers, losers, and highest-volume stocks from
              Alpaca&apos;s market screener.
            </p>
            {extraBusy && !movers && <p className="muted">Loading Alpaca movers…</p>}
            {movers && (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
                  gap: "1rem",
                }}
              >
                {[
                  { title: "Top Gainers", rows: movers.gainers },
                  { title: "Top Losers", rows: movers.losers },
                  { title: "Most Active", rows: movers.most_actives },
                ].map((grp) => (
                  <div key={grp.title}>
                    <h4 style={{ margin: "0 0 0.35rem" }}>{grp.title}</h4>
                    <table className="data-table screener-table">
                      <thead>
                        <tr>
                          <th>Symbol</th>
                          <th>Price</th>
                          <th>Change</th>
                          <th>Vol</th>
                        </tr>
                      </thead>
                      <tbody>
                        {grp.rows.length === 0 ? (
                          <tr>
                            <td colSpan={4} className="muted">
                              No data
                            </td>
                          </tr>
                        ) : (
                          grp.rows.map((m) => (
                            <tr key={`${grp.title}-${m.symbol}`}>
                              <td className="mono">
                                <Link to={`/s/${m.symbol}/options`}>{m.symbol}</Link>
                              </td>
                              <td className="mono">
                                {m.price !== undefined ? fmtPrice(m.price) : "—"}
                              </td>
                              <td className="mono">
                                {m.percent_change !== undefined
                                  ? `${m.percent_change >= 0 ? "+" : ""}${fmtNum(m.percent_change, 2)}%`
                                  : "—"}
                              </td>
                              <td className="mono">
                                {m.volume !== undefined ? fmtCompact(m.volume) : "—"}
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {tab === "news" && (
          <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>
              Live breaking news headlines streamed from Alpaca alongside
              upcoming and recent corporate actions (dividends, splits,
              mergers) for your watchlist.
            </p>
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
                gap: "1rem",
              }}
            >
            <div>
              <h4 style={{ margin: "0 0 0.5rem" }}>Live News ({mergedNews.length})</h4>
              {extraBusy && mergedNews.length === 0 && <p className="muted">Loading news…</p>}
              {!extraBusy && mergedNews.length === 0 && (
                <p className="muted">No recent news articles found for watchlist.</p>
              )}
              <div style={{ display: "grid", gap: "0.6rem" }}>
                {mergedNews.map((n) => (
                  <div
                    key={String(n.id)}
                    style={{
                      padding: "0.6rem 0.75rem",
                      borderRadius: "6px",
                      border: "1px solid var(--border, #2a2a2a)",
                    }}
                  >
                    <div className="muted mono" style={{ fontSize: "0.75rem" }}>
                      {n.symbols.join(", ")} · {n.source || "Alpaca"} ·{" "}
                      {n.created_at ? new Date(n.created_at).toLocaleString() : ""}
                    </div>
                    {n.url ? (
                      <a
                        href={n.url}
                        target="_blank"
                        rel="noreferrer"
                        style={{ fontWeight: 600, display: "block", marginTop: "0.2rem" }}
                      >
                        {n.headline}
                      </a>
                    ) : (
                      <div style={{ fontWeight: 600, marginTop: "0.2rem" }}>
                        {n.headline}
                      </div>
                    )}
                    {n.summary && (
                      <p className="muted" style={{ margin: "0.25rem 0 0", fontSize: "0.82rem" }}>
                        {n.summary.slice(0, 180)}
                        {n.summary.length > 180 ? "…" : ""}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            </div>

            <div>
              <h4 style={{ margin: "0 0 0.5rem" }}>
                Corporate Actions ({corpActions.length})
              </h4>
              <table className="data-table screener-table">
                <thead>
                  <tr>
                    <th>Symbol</th>
                    <th>Type</th>
                    <th>Ex Date</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {corpActions.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="muted">
                        No upcoming or recent dividends/splits for watchlist.
                      </td>
                    </tr>
                  ) : (
                    corpActions.map((ca, idx) => (
                      <tr key={`${ca.symbol}-${ca.kind}-${ca.ex_date}-${idx}`}>
                        <td className="mono">{ca.symbol}</td>
                        <td>{ca.kind}</td>
                        <td className="mono">{ca.ex_date || "—"}</td>
                        <td className="mono">{ca.detail || "—"}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            </div>
          </div>
        )}

        {tab === "intraday" && (
          <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>
              5-minute intraday stock price (Close vs. VWAP) over recent trading
              sessions.
            </p>
            <div className="chip-row" style={{ alignItems: "center" }}>
              <select
                value={intradaySymbol}
                onChange={(e) => setIntradaySymbol(e.target.value)}
                className="options-exp-select mono"
              >
                {watchlist.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
              <span className="muted" style={{ fontSize: "0.85rem" }}>
                5-minute bars (Price vs VWAP)
              </span>
            </div>
            {stockBars.length > 0 ? (
              <div style={{ width: "100%", height: 280 }}>
                <ResponsiveContainer>
                  <LineChart data={stockBars}>
                    <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                    <XAxis
                      dataKey="t"
                      tickFormatter={(v) =>
                        new Date(String(v)).toLocaleTimeString([], {
                          hour: "2-digit",
                          minute: "2-digit",
                        })
                      }
                    />
                    <YAxis domain={["auto", "auto"]} tickFormatter={(v) => `$${v}`} />
                    <Tooltip
                      contentStyle={CHART_TOOLTIP_STYLE}
                      labelStyle={CHART_LABEL_STYLE}
                      formatter={(val, name) => [`$${Number(val).toFixed(2)}`, String(name)]}
                      labelFormatter={(l) => new Date(String(l)).toLocaleString()}
                    />
                    <Line type="monotone" dataKey="c" name="Close" stroke="#3b82f6" dot={false} />
                    <Line type="monotone" dataKey="vw" name="VWAP" stroke="#f59e0b" dot={false} strokeDasharray="4 2" />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <p className="muted">
                {extraBusy ? "Loading intraday bars…" : "No intraday bars returned."}
              </p>
            )}
          </div>
        )}

        {tab === "hourly" && (
          <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>
              Historical hour-of-day (ET) volatility, return, and volume profile
              from Alpaca 1-hour bars—shows which hours actually move vs. chop.
            </p>
            <div className="chip-row" style={{ alignItems: "center" }}>
              <select
                value={intradaySymbol}
                onChange={(e) => setIntradaySymbol(e.target.value)}
                className="options-exp-select mono"
              >
                {watchlist.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
              {hourlyProfile?.summary && (
                <>
                  {hourlyProfile.summary.most_volatile_hour && (
                    <span className="chip mono">
                      Most Volatile: {hourlyProfile.summary.most_volatile_hour}
                    </span>
                  )}
                  {hourlyProfile.summary.highest_volume_hour && (
                    <span className="chip mono">
                      Peak Volume: {hourlyProfile.summary.highest_volume_hour}
                    </span>
                  )}
                  {hourlyProfile.summary.best_return_hour && (
                    <span className="chip mono">
                      Best Avg Return: {hourlyProfile.summary.best_return_hour}
                    </span>
                  )}
                </>
              )}
            </div>
            {liveVolumeCurvePoints.length > 0 && (
              <div>
                <div className="muted" style={{ fontSize: "0.82rem", marginBottom: "0.3rem" }}>
                  Real-Time Cumulative Volume vs. {volumeCurve?.sample_days ?? 20}-Day
                  Historical Average ({volumeCurve?.latest_day ?? "Today"})
                </div>
                <div style={{ width: "100%", height: 240 }}>
                  <ResponsiveContainer>
                    <LineChart data={liveVolumeCurvePoints}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                      <XAxis dataKey="time" minTickGap={24} />
                      <YAxis tickFormatter={(v) => fmtCompact(Number(v))} />
                      <Tooltip
                        contentStyle={CHART_TOOLTIP_STYLE}
                        labelStyle={CHART_LABEL_STYLE}
                        formatter={(val, name) => [
                          fmtCompact(Number(val)),
                          String(name),
                        ]}
                        labelFormatter={(l) => `${l} ET`}
                      />
                      <Line
                        type="monotone"
                        dataKey="avg_cum_vol"
                        name="Hist Avg Cumulative Vol"
                        stroke="#94a3b8"
                        strokeDasharray="5 3"
                        dot={false}
                      />
                      <Line
                        type="monotone"
                        dataKey="today_cum_vol"
                        name="Live Cumulative Vol"
                        stroke="#22c55e"
                        strokeWidth={2}
                        dot={false}
                        connectNulls={false}
                      />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            )}
            {hourlyProfile && hourlyProfile.hours.length > 0 ? (
              <>
                <div style={{ width: "100%", height: 220 }}>
                  <ResponsiveContainer>
                    <BarChart data={hourlyProfile.hours}>
                      <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                      <XAxis dataKey="label" />
                      <YAxis tickFormatter={(v) => `${v}%`} />
                      <Tooltip
                        contentStyle={CHART_TOOLTIP_STYLE}
                        labelStyle={CHART_LABEL_STYLE}
                        formatter={(val) => [`${Number(val).toFixed(2)}%`, "Avg Range"]}
                      />
                      <Bar dataKey="avg_range_pct" fill="#3b82f6" />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
                <div style={{ overflowX: "auto" }}>
                  <table className="data-table screener-table">
                    <thead>
                      <tr>
                        <th>Hour (ET)</th>
                        <th>Avg Range %</th>
                        <th>Avg Return %</th>
                        <th>Green %</th>
                        <th>
                          {hourlyProfile.latest_day
                            ? `Vol (${hourlyProfile.latest_day})`
                            : "Latest Vol"}
                        </th>
                        <th>Avg Vol</th>
                        <th>vs Avg</th>
                        <th>Days</th>
                      </tr>
                    </thead>
                    <tbody>
                      {hourlyProfile.hours.map((h) => (
                        <tr key={h.hour_et}>
                          <td className="mono">{h.label}</td>
                          <td className="mono">{fmtNum(h.avg_range_pct, 2)}%</td>
                          <td className="mono">
                            {h.avg_ret_pct > 0 ? "+" : ""}
                            {fmtNum(h.avg_ret_pct, 3)}%
                          </td>
                          <td className="mono">{fmtNum(h.green_pct, 1)}%</td>
                          <td className="mono">
                            {h.today_volume ? fmtCompact(h.today_volume) : "—"}
                          </td>
                          <td className="mono">{fmtCompact(h.avg_volume)}</td>
                          <td className="mono">
                            {h.vol_vs_avg !== null && h.vol_vs_avg !== undefined
                              ? `${fmtNum(h.vol_vs_avg, 2)}x`
                              : "—"}
                          </td>
                          <td className="mono">{h.samples}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            ) : (
              <p className="muted">
                {extraBusy ? "Loading hourly profile…" : "No hourly bars returned."}
              </p>
            )}
          </div>
        )}

        {tab === "auctions" && (
          <div style={{ overflowX: "auto", marginTop: "0.75rem", display: "grid", gap: "0.65rem" }}>
            <div
              className="muted"
              style={{
                fontSize: "0.84rem",
                lineHeight: 1.5,
                padding: "0.65rem 0.85rem",
                borderRadius: "6px",
                border: "1px solid var(--border, #2a2a2a)",
              }}
            >
              <strong>How Stock Auctions Work:</strong> Twice a day—at the{" "}
              <strong>Open (9:30 AM ET)</strong> and{" "}
              <strong>Close (4:00 PM ET)</strong>—exchanges pool orders from
              ETFs, index funds, and institutions that want the single official
              opening or closing price, then match all of them at once in one
              large print. Spikes to 2x–3x normal auction size signal heavy
              institutional rebalancing or fund flows at the bell.
            </div>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Symbol</th>
                  <th>Session</th>
                  <th>Price</th>
                  <th>Shares</th>
                  <th>Notional</th>
                  <th>Exch</th>
                </tr>
              </thead>
              <tbody>
                {auctions.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="muted">
                      {extraBusy ? "Loading stock auctions…" : "No auction prints returned for watchlist."}
                    </td>
                  </tr>
                ) : (
                  auctions.map((a, idx) => (
                    <tr key={`${a.symbol}-${a.date}-${a.session}-${idx}`}>
                      <td className="mono">{a.date}</td>
                      <td className="mono">{a.symbol}</td>
                      <td className="mono">{a.session.toUpperCase()}</td>
                      <td className="mono">${fmtNum(a.price, 2)}</td>
                      <td className="mono">{a.size.toLocaleString()}</td>
                      <td className="mono">${fmtCompact(a.notional)}</td>
                      <td className="mono" title={a.exchange}>
                        {formatExchange(a.exchange)}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        )}

        {tab === "paper" && (
          <div style={{ marginTop: "0.75rem", display: "grid", gap: "0.75rem" }}>
            <p className="muted" style={{ fontSize: "0.85rem", margin: 0 }}>
              Your Alpaca Paper Trading account equity, buying power, open
              positions, and recent simulated orders.
            </p>
            <div className="chip-row" style={{ alignItems: "center" }}>
              <button
                type="button"
                className="btn-secondary"
                onClick={() => void loadPaperAccount()}
                disabled={paperBusy}
              >
                {paperBusy ? "Refreshing…" : "Refresh Paper Account"}
              </button>
              {paperData?.account && (
                <>
                  <span className="chip mono">
                    Status: {paperData.account.status ?? "—"}
                  </span>
                  <span className="chip mono">
                    Equity: ${fmtCompact(Number(paperData.account.equity ?? 0))}
                  </span>
                  <span className="chip mono">
                    Buying Power: $
                    {fmtCompact(Number(paperData.account.buying_power ?? 0))}
                  </span>
                </>
              )}
            </div>

            {paperErr && <p className="muted">{paperErr}</p>}

            {paperData && (
              <div style={{ overflowX: "auto" }}>
                <h4 style={{ margin: "0 0 0.35rem" }}>
                  Open Positions ({paperData.positions.length})
                </h4>
                <table className="data-table screener-table">
                  <thead>
                    <tr>
                      <th>Symbol</th>
                      <th>Qty</th>
                      <th>Side</th>
                      <th>Avg Entry</th>
                      <th>Current</th>
                      <th>Unrealized P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody>
                    {paperData.positions.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="muted">
                          No open paper positions. Click any UOA contract to paper trade it.
                        </td>
                      </tr>
                    ) : (
                      paperData.positions.map((pos) => (
                        <tr key={pos.symbol}>
                          <td className="mono">
                            <div>{formatOccLabel(pos.symbol).title}</div>
                            {formatOccLabel(pos.symbol).subtitle && (
                              <div className="muted" style={{ fontSize: "0.72rem" }}>
                                {pos.symbol}
                              </div>
                            )}
                          </td>
                          <td className="mono">{pos.qty}</td>
                          <td className="mono">{pos.side}</td>
                          <td className="mono">${pos.avg_entry_price}</td>
                          <td className="mono">${pos.current_price}</td>
                          <td className="mono">${pos.unrealized_pl}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>

                <h4 style={{ margin: "0.9rem 0 0.35rem" }}>
                  Recent Orders ({paperData.orders.length})
                </h4>
                <table className="data-table screener-table">
                  <thead>
                    <tr>
                      <th>Symbol</th>
                      <th>Side</th>
                      <th>Qty</th>
                      <th>Type</th>
                      <th>Status</th>
                      <th>Fill Avg</th>
                    </tr>
                  </thead>
                  <tbody>
                    {paperData.orders.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="muted">
                          No recent paper orders.
                        </td>
                      </tr>
                    ) : (
                      paperData.orders.map((ord) => (
                        <tr key={ord.id}>
                          <td className="mono">
                            <div>{formatOccLabel(ord.symbol).title}</div>
                            {formatOccLabel(ord.symbol).subtitle && (
                              <div className="muted" style={{ fontSize: "0.72rem" }}>
                                {ord.symbol}
                              </div>
                            )}
                          </td>
                          <td className="mono">{ord.side}</td>
                          <td className="mono">{ord.qty}</td>
                          <td className="mono">{ord.type}</td>
                          <td className="mono">{ord.status}</td>
                          <td className="mono">
                            {ord.filled_avg_price ? `$${ord.filled_avg_price}` : "—"}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
