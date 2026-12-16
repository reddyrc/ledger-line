import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  Brush,
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { fetchValuationHistory } from "../api/client";
import { fmtCompact, fmtNum, fmtPrice } from "../lib/format";
import { useSeo } from "../lib/seo";
import type { ValuationHistoryResponse } from "../types/api";

interface HistoricalSummary {
  start_date: string;
  end_date: string;
  last_close: number;
  trading_days: number;
  total_return_pct: number;
  cagr_pct: number;
  max_drawdown_pct: number;
  ann_vol_pct: number;
  sharpe: number;
  sortino: number;
  calmar: number;
  profit_factor: number;
  win_rate_pct: number;
  avg_up_day_pct: number;
  avg_down_day_pct: number;
  max_win_streak: number;
  max_loss_streak: number;
  sma_50: number | null;
  sma_200: number | null;
  rsi_14: number | null;
  high_52w: number;
  low_52w: number;
  pct_from_52w_high: number | null;
  best_day: { date: string; ret_pct: number } | null;
  worst_day: { date: string; ret_pct: number } | null;
}

interface CurvePoint {
  date: string;
  close: number;
  return_pct: number;
  drawdown_pct: number;
  bench_return_pct: number | null;
}

interface RollingPoint {
  date: string;
  rolling_ret_1y: number;
  rolling_vol_1y: number;
  rolling_sharpe_1y: number;
}

interface DrawdownEpisode {
  peak_date: string;
  trough_date: string;
  recovery_date: string | null;
  depth_pct: number;
  to_trough_days: number;
  recovery_days: number | null;
  total_days: number;
}

interface ExtremeDay {
  date: string;
  ret_pct: number;
  close: number;
  volume: number;
}

interface ConditionalStat {
  condition: string;
  occurrences: number;
  next_avg_pct: number | null;
  next_win_pct: number | null;
}

interface HeatmapRow {
  year: string;
  months: Record<string, number | null>;
  year_total_pct: number | null;
}

interface MonthSummary {
  month: string;
  label: string;
  avg_pct: number | null;
  win_rate_pct: number | null;
}

interface HistoricalPayload {
  symbol: string;
  benchmark: string;
  years: number;
  summary: HistoricalSummary | null;
  equity_curve: CurvePoint[];
  rolling_1y: RollingPoint[];
  monthly_heatmap: {
    rows: HeatmapRow[];
    month_summary: MonthSummary[];
  };
  drawdowns: DrawdownEpisode[];
  best_days: ExtremeDay[];
  worst_days: ExtremeDay[];
  conditional_stats: ConditionalStat[];
  weekday_stats: Array<{
    day: string;
    avg_ret_pct: number;
    green_pct: number;
    samples: number;
  }>;
  return_histogram: Array<{
    bucket: string;
    count: number;
  }>;
}

interface TickMicroPayload {
  symbol: string;
  summary: {
    trade_prints: number;
    total_shares: number;
    vwap: number | null;
    odd_lot_pct: number | null;
    block_prints_100plus: number;
    quote_updates: number;
    avg_spread_cents: number | null;
    avg_spread_bps: number | null;
    avg_bid_size: number | null;
    avg_ask_size: number | null;
    quote_imbalance_pct: number | null;
  };
  venues: Array<{
    exchange: string;
    prints: number;
    shares: number;
    share_pct: number;
  }>;
  trade_series: Array<{ t: string; price: number; size: number; exchange: string }>;
  quote_series: Array<{ t: string; bid: number; ask: number; spread_bps: number }>;
  recent_trades: Array<{ t: string; price: number; size: number; exchange: string }>;
}

const EXCHANGE_NAMES: Record<string, string> = {
  A: "NYSE American",
  B: "Nasdaq BX",
  C: "NYSE National",
  D: "FINRA ADF",
  H: "MIAX Pearl",
  J: "Cboe EDGA",
  K: "Cboe EDGX",
  L: "LTSE",
  M: "NYSE Chicago",
  N: "NYSE",
  P: "NYSE Arca",
  Q: "Nasdaq",
  U: "MEMX",
  V: "IEX",
  X: "Nasdaq PSX",
  Y: "Cboe BYX",
  Z: "Cboe BZX",
};

function fmtExch(code?: string): string {
  const c = (code || "").trim().toUpperCase();
  if (!c || c === "—") return "—";
  return EXCHANGE_NAMES[c] ?? c;
}

function shiftHhmm(hhmm: string, deltaMin: number): string {
  const [hStr, mStr] = (hhmm || "09:30").split(":");
  const total = Math.max(
    4 * 60,
    Math.min(20 * 60, Number(hStr || 9) * 60 + Number(mStr || 30) + deltaMin),
  );
  return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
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

const QUICK_TICKERS = ["SPY", "QQQ", "NVDA", "AAPL", "AMD", "TSLA"];
const YEAR_OPTIONS = [1, 3, 5, 9] as const;

function getApiBase(): string {
  return import.meta.env.VITE_API_URL ?? "http://localhost:8000/api/v1";
}

function heatCellBg(val: number | null | undefined): string {
  if (val === null || val === undefined) return "transparent";
  const intensity = Math.min(Math.abs(val) / 12, 1) * 0.45 + 0.08;
  return val >= 0
    ? `rgba(34, 197, 94, ${intensity.toFixed(2)})`
    : `rgba(239, 68, 68, ${intensity.toFixed(2)})`;
}

export function HistoricalPage() {
  useSeo(
    "Historical Lab — Multi-Year Quant Risk, Drawdowns & Seasonality",
    "Explore up to 9+ years of historical equity returns, rolling Sharpe/vol, drawdown episodes, monthly seasonality heatmaps, conditional edges, and extreme days.",
  );

  const [symbol, setSymbol] = useState("NVDA");
  const [symbolInput, setSymbolInput] = useState("NVDA");
  const [benchmark, setBenchmark] = useState("SPY");
  const [years, setYears] = useState<number>(5);
  const [startDate, setStartDate] = useState<string>("");
  const [endDate, setEndDate] = useState<string>("");
  const [showPe, setShowPe] = useState(true);
  const [showPb, setShowPb] = useState(true);
  const [showPs, setShowPs] = useState(true);

  const [tickDate, setTickDate] = useState<string>("");
  const [tickStartTime, setTickStartTime] = useState<string>("09:30");
  const [tickEndTime, setTickEndTime] = useState<string>("16:00");
  const [tickLimit, setTickLimit] = useState<number>(300);
  const [tickMinSize, setTickMinSize] = useState<number>(1);
  const [tickBusy, setTickBusy] = useState(false);

  const [data, setData] = useState<HistoricalPayload | null>(null);
  const [valData, setValData] = useState<ValuationHistoryResponse | null>(null);
  const [tickData, setTickData] = useState<TickMicroPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const loadTicks = useCallback(
    async (
      sym: string,
      opts: { date: string; startTime: string; endTime: string; limit: number; minSize: number },
    ) => {
      setTickBusy(true);
      try {
        const sp = new URLSearchParams({
          limit: String(opts.limit),
          min_size: String(opts.minSize),
        });
        if (opts.date.trim()) {
          sp.set("date", opts.date.trim());
          sp.set("start_time", opts.startTime || "09:30");
          sp.set("end_time", opts.endTime || "16:00");
        }
        const res = await fetch(
          `${getApiBase()}/live/ticks/${encodeURIComponent(sym)}?${sp.toString()}`,
        );
        if (res.ok) {
          setTickData((await res.json()) as TickMicroPayload);
        }
      } catch {
        /* ignore */
      } finally {
        setTickBusy(false);
      }
    },
    [],
  );

  const loadData = useCallback(
    async (sym: string, yrs: number, bench: string, sDate: string, eDate: string) => {
      setLoading(true);
      setErr(null);
      try {
        const effectiveStart =
          sDate.trim() ||
          new Date(Date.now() - yrs * 365 * 86400 * 1000).toISOString().slice(0, 10);
        const histParams = new URLSearchParams({
          years: String(yrs),
          benchmark: bench,
        });
        if (sDate.trim()) histParams.set("start", sDate.trim());
        if (eDate.trim()) histParams.set("end", eDate.trim());

        const [histRes, valRes] = await Promise.all([
          fetch(`${getApiBase()}/live/historical/${encodeURIComponent(sym)}?${histParams.toString()}`),
          fetchValuationHistory(sym, {
            start: effectiveStart,
            end: eDate.trim() || undefined,
          }).catch(() => null),
        ]);
        if (!histRes.ok) {
          const body = (await histRes.json().catch(() => ({}))) as { detail?: string };
          throw new Error(body.detail || `HTTP ${histRes.status}`);
        }
        const json = (await histRes.json()) as HistoricalPayload;
        setData(json);
        setValData(valRes);
      } catch (e) {
        setErr(e instanceof Error ? e.message : String(e));
      } finally {
        setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    void loadData(symbol, years, benchmark, startDate, endDate);
  }, [symbol, years, benchmark, startDate, endDate, loadData]);

  useEffect(() => {
    void loadTicks(symbol, {
      date: tickDate,
      startTime: tickStartTime,
      endTime: tickEndTime,
      limit: tickLimit,
      minSize: tickMinSize,
    });
  }, [symbol, tickDate, tickStartTime, tickEndTime, tickLimit, tickMinSize, loadTicks]);

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const clean = symbolInput.trim().toUpperCase();
    if (clean) setSymbol(clean);
  }

  const s = data?.summary;
  const heatmap = data?.monthly_heatmap;

  return (
    <div style={{ display: "grid", gap: "1rem" }}>
      <section className="panel">
        <div className="panel-head">
          <div>
            <h2 style={{ margin: 0 }}>Historical Lab (Alpaca 9+ Year Data)</h2>
            <p className="panel-sub" style={{ margin: "0.25rem 0 0" }}>
              Quant risk ratios, rolling 1Y regime, drawdown episodes, monthly
              seasonality heatmap, conditional next-day edges, and tail days.
            </p>
          </div>
          <div className="chip-row">
            {YEAR_OPTIONS.map((y) => (
              <button
                key={y}
                type="button"
                className="btn-secondary"
                onClick={() => {
                  setStartDate("");
                  setEndDate("");
                  setYears(y);
                }}
                style={{
                  fontWeight: years === y && !startDate ? 700 : 400,
                  opacity: years === y && !startDate ? 1 : 0.7,
                }}
              >
                {y}Y
              </button>
            ))}
          </div>
        </div>

        <form
          onSubmit={handleSubmit}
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
            value={symbolInput}
            onChange={(e) => setSymbolInput(e.target.value)}
            placeholder="Ticker (e.g. NVDA)"
            className="mono"
            style={{
              width: "8rem",
              padding: "0.45rem 0.65rem",
              borderRadius: "6px",
              border: "1px solid var(--border, #333)",
              background: "var(--bg-elevated, transparent)",
              color: "inherit",
            }}
          />
          <button type="submit" className="btn-secondary" disabled={loading}>
            {loading ? "Loading…" : "Load"}
          </button>
          <span className="muted" style={{ fontSize: "0.82rem" }}>
            Benchmark:
          </span>
          <select
            value={benchmark}
            onChange={(e) => setBenchmark(e.target.value)}
            className="options-exp-select mono"
          >
            <option value="SPY">SPY</option>
            <option value="QQQ">QQQ</option>
            <option value="IWM">IWM</option>
          </select>
          <span className="muted" style={{ fontSize: "0.82rem" }}>
            From:
          </span>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            aria-label="Start date"
            className="options-exp-select mono"
          />
          <span className="muted" style={{ fontSize: "0.82rem" }}>
            To:
          </span>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            aria-label="End date"
            className="options-exp-select mono"
          />
          <div className="chip-row" style={{ marginLeft: "auto" }}>
            {QUICK_TICKERS.map((t) => (
              <button
                key={t}
                type="button"
                className="btn-secondary mono"
                onClick={() => {
                  setSymbolInput(t);
                  setSymbol(t);
                }}
                style={{
                  padding: "0.25rem 0.55rem",
                  fontSize: "0.78rem",
                  opacity: symbol === t ? 1 : 0.7,
                }}
              >
                {t}
              </button>
            ))}
          </div>
        </form>

        {err && (
          <p className="muted" style={{ marginTop: "0.75rem" }}>
            {err}
          </p>
        )}

        {s && (
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))",
              gap: "0.5rem",
              marginTop: "0.9rem",
            }}
          >
            {[
              { label: "Window", val: `${s.start_date} → ${s.end_date}` },
              { label: "Last Close", val: fmtPrice(s.last_close) },
              {
                label: "Total Return",
                val: `${s.total_return_pct > 0 ? "+" : ""}${fmtNum(s.total_return_pct, 1)}%`,
              },
              {
                label: "CAGR",
                val: `${s.cagr_pct > 0 ? "+" : ""}${fmtNum(s.cagr_pct, 1)}%`,
              },
              { label: "Max Drawdown", val: `${fmtNum(s.max_drawdown_pct, 1)}%` },
              { label: "Ann. Volatility", val: `${fmtNum(s.ann_vol_pct, 1)}%` },
              { label: "Sharpe / Sortino", val: `${fmtNum(s.sharpe, 2)} / ${fmtNum(s.sortino, 2)}` },
              { label: "Calmar / PF", val: `${fmtNum(s.calmar, 2)} / ${fmtNum(s.profit_factor, 2)}` },
              { label: "Daily Win Rate", val: `${fmtNum(s.win_rate_pct, 1)}% (${s.trading_days}d)` },
              {
                label: "Avg Up / Down",
                val: `+${fmtNum(s.avg_up_day_pct, 2)}% / ${fmtNum(s.avg_down_day_pct, 2)}%`,
              },
              { label: "Max Streaks (W/L)", val: `${s.max_win_streak}d / ${s.max_loss_streak}d` },
              {
                label: "52W High / Low",
                val: `${fmtPrice(s.high_52w)} / ${fmtPrice(s.low_52w)}`,
              },
              {
                label: "Off 52W High",
                val:
                  s.pct_from_52w_high !== null
                    ? `${fmtNum(s.pct_from_52w_high, 1)}%`
                    : "—",
              },
              {
                label: "SMA 50 / 200",
                val: `${s.sma_50 ? fmtPrice(s.sma_50) : "—"} / ${s.sma_200 ? fmtPrice(s.sma_200) : "—"}`,
              },
              { label: "RSI (14)", val: s.rsi_14 !== null ? fmtNum(s.rsi_14, 1) : "—" },
              ...(valData?.summary
                ? [
                    {
                      label: "Market Cap",
                      val: valData.summary.market_cap?.latest
                        ? `$${fmtCompact(valData.summary.market_cap.latest)}`
                        : "—",
                    },
                    {
                      label: "P/E (Cur / Med)",
                      val: `${valData.summary.pe?.latest ? fmtNum(valData.summary.pe.latest, 1) : "—"} / ${valData.summary.pe?.median ? fmtNum(valData.summary.pe.median, 1) : "—"}`,
                    },
                    {
                      label: "P/B (Cur / Med)",
                      val: `${valData.summary.pb?.latest ? fmtNum(valData.summary.pb.latest, 1) : "—"} / ${valData.summary.pb?.median ? fmtNum(valData.summary.pb.median, 1) : "—"}`,
                    },
                    {
                      label: "P/S (Cur / Med)",
                      val: `${valData.summary.ps?.latest ? fmtNum(valData.summary.ps.latest, 1) : "—"} / ${valData.summary.ps?.median ? fmtNum(valData.summary.ps.median, 1) : "—"}`,
                    },
                  ]
                : []),
            ].map((item) => (
              <div
                key={item.label}
                style={{
                  padding: "0.45rem 0.6rem",
                  borderRadius: "6px",
                  border: "1px solid var(--border, #2a2a2a)",
                }}
              >
                <div className="muted" style={{ fontSize: "0.72rem" }}>
                  {item.label}
                </div>
                <div className="mono" style={{ fontSize: "0.86rem", fontWeight: 600 }}>
                  {item.val}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {data && data.equity_curve.length > 0 && (
        <section className="panel" style={{ display: "grid", gap: "1rem" }}>
          <div>
            <h3 style={{ margin: "0 0 0.35rem" }}>
              Cumulative Return (%) — {data.symbol} vs. {data.benchmark}
            </h3>
            <div style={{ width: "100%", height: 240 }}>
              <ResponsiveContainer>
                <LineChart data={data.equity_curve}>
                  <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                  <XAxis dataKey="date" minTickGap={40} />
                  <YAxis tickFormatter={(v) => `${v}%`} />
                  <Tooltip
                    contentStyle={CHART_TOOLTIP_STYLE}
                    labelStyle={CHART_LABEL_STYLE}
                    formatter={(val, name) => [
                      `${Number(val) > 0 ? "+" : ""}${Number(val).toFixed(2)}%`,
                      String(name),
                    ]}
                  />
                  <ReferenceLine y={0} stroke="#888" strokeDasharray="3 3" />
                  <Line
                    type="monotone"
                    dataKey="return_pct"
                    name={data.symbol}
                    stroke="#22c55e"
                    strokeWidth={2}
                    dot={false}
                  />
                  {data.benchmark !== data.symbol && (
                    <Line
                      type="monotone"
                      dataKey="bench_return_pct"
                      name={data.benchmark}
                      stroke="#94a3b8"
                      strokeDasharray="5 3"
                      dot={false}
                    />
                  )}
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div>
            <h3 style={{ margin: "0 0 0.35rem" }}>
              Underwater Drawdown (%) — {data.symbol}
            </h3>
            <div style={{ width: "100%", height: 170 }}>
              <ResponsiveContainer>
                <AreaChart data={data.equity_curve}>
                  <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                  <XAxis dataKey="date" minTickGap={40} />
                  <YAxis tickFormatter={(v) => `${v}%`} />
                  <Tooltip
                    contentStyle={CHART_TOOLTIP_STYLE}
                    labelStyle={CHART_LABEL_STYLE}
                    formatter={(val) => [`${Number(val).toFixed(2)}%`, "Drawdown"]}
                  />
                  <ReferenceLine y={0} stroke="#888" />
                  <Area
                    type="monotone"
                    dataKey="drawdown_pct"
                    stroke="#ef4444"
                    fill="#ef4444"
                    fillOpacity={0.25}
                  />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </div>

          {data.rolling_1y.length > 0 && (
            <div>
              <h3 style={{ margin: "0 0 0.35rem" }}>
                Rolling 1-Year (252d) Return % &amp; Volatility %
              </h3>
              <div style={{ width: "100%", height: 210 }}>
                <ResponsiveContainer>
                  <LineChart data={data.rolling_1y}>
                    <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                    <XAxis dataKey="date" minTickGap={40} />
                    <YAxis tickFormatter={(v) => `${v}%`} />
                    <Tooltip
                      contentStyle={CHART_TOOLTIP_STYLE}
                      labelStyle={CHART_LABEL_STYLE}
                      formatter={(val, name) => [`${Number(val).toFixed(2)}%`, String(name)]}
                    />
                    <ReferenceLine y={0} stroke="#888" strokeDasharray="3 3" />
                    <Line
                      type="monotone"
                      dataKey="rolling_ret_1y"
                      name="Rolling 1Y Return"
                      stroke="#3b82f6"
                      strokeWidth={2}
                      dot={false}
                    />
                    <Line
                      type="monotone"
                      dataKey="rolling_vol_1y"
                      name="Rolling 1Y Vol"
                      stroke="#f59e0b"
                      dot={false}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </div>
          )}
        </section>
      )}

      {valData && valData.series.length > 0 && (
        <section
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
            gap: "1rem",
          }}
        >
          <div className="panel">
            <div className="panel-head">
              <h3 style={{ margin: 0 }}>Historical Multiples</h3>
              <div className="chip-row">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setShowPe((v) => !v)}
                  style={{ padding: "0.2rem 0.5rem", fontSize: "0.75rem", opacity: showPe ? 1 : 0.5 }}
                >
                  P/E
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setShowPb((v) => !v)}
                  style={{ padding: "0.2rem 0.5rem", fontSize: "0.75rem", opacity: showPb ? 1 : 0.5 }}
                >
                  P/B
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setShowPs((v) => !v)}
                  style={{ padding: "0.2rem 0.5rem", fontSize: "0.75rem", opacity: showPs ? 1 : 0.5 }}
                >
                  P/S
                </button>
                <Link className="btn-secondary" to={`/s/${data?.symbol || symbol}`}>
                  Full Fundamentals →
                </Link>
              </div>
            </div>
            <div style={{ width: "100%", height: 220, marginTop: "0.5rem" }}>
              <ResponsiveContainer>
                <LineChart data={valData.series}>
                  <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                  <XAxis dataKey="date" minTickGap={40} />
                  <YAxis />
                  <Tooltip
                    contentStyle={CHART_TOOLTIP_STYLE}
                    labelStyle={CHART_LABEL_STYLE}
                    formatter={(val, name) => [fmtNum(Number(val), 2), String(name)]}
                  />
                  {showPe && <Line type="monotone" dataKey="pe" name="P/E" stroke="#3b82f6" dot={false} />}
                  {showPb && <Line type="monotone" dataKey="pb" name="P/B" stroke="#f59e0b" dot={false} />}
                  {showPs && <Line type="monotone" dataKey="ps" name="P/S" stroke="#a855f7" dot={false} />}
                </LineChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="panel">
            <h3 style={{ margin: "0 0 0.5rem" }}>Historical Market Cap ($)</h3>
            <div style={{ width: "100%", height: 220 }}>
              <ResponsiveContainer>
                <AreaChart data={valData.series}>
                  <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                  <XAxis dataKey="date" minTickGap={40} />
                  <YAxis tickFormatter={(v) => `$${fmtCompact(Number(v))}`} />
                  <Tooltip
                    contentStyle={CHART_TOOLTIP_STYLE}
                    labelStyle={CHART_LABEL_STYLE}
                    formatter={(val) => [`$${fmtCompact(Number(val))}`, "Market Cap"]}
                  />
                  <Area
                    type="monotone"
                    dataKey="market_cap"
                    stroke="#22c55e"
                    fill="#22c55e"
                    fillOpacity={0.2}
                  />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </div>
        </section>
      )}

      {valData && valData.earnings.length > 0 && (
        <section className="panel">
          <h3 style={{ margin: "0 0 0.35rem" }}>
            EPS History &amp; Post-Earnings Moves ({valData.earnings.length} filings)
          </h3>
          <div style={{ overflowX: "auto" }}>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Period</th>
                  <th>Form</th>
                  <th>EPS</th>
                  <th>+1D Move</th>
                  <th>+5D Move</th>
                  <th>+1M Move</th>
                </tr>
              </thead>
              <tbody>
                {valData.earnings
                  .slice(-12)
                  .reverse()
                  .map((e, idx) => (
                    <tr key={`${e.date}-${idx}`}>
                      <td className="mono">{e.report_date || e.date}</td>
                      <td className="mono">
                        {e.fy ? `FY${e.fy} ${e.fp ?? ""}` : e.fp || "—"}
                      </td>
                      <td className="mono">{e.form || "—"}</td>
                      <td className="mono">
                        {e.eps !== null && e.eps !== undefined ? `$${fmtNum(e.eps, 2)}` : "—"}
                      </td>
                      <td className="mono">
                        {e.ret_1d !== null && e.ret_1d !== undefined
                          ? `${e.ret_1d > 0 ? "+" : ""}${fmtNum(e.ret_1d * 100, 1)}%`
                          : "—"}
                      </td>
                      <td className="mono">
                        {e.ret_5d !== null && e.ret_5d !== undefined
                          ? `${e.ret_5d > 0 ? "+" : ""}${fmtNum(e.ret_5d * 100, 1)}%`
                          : "—"}
                      </td>
                      <td className="mono">
                        {e.ret_1m !== null && e.ret_1m !== undefined
                          ? `${e.ret_1m > 0 ? "+" : ""}${fmtNum(e.ret_1m * 100, 1)}%`
                          : "—"}
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {heatmap && heatmap.rows.length > 0 && (
        <section className="panel">
          <h3 style={{ margin: "0 0 0.25rem" }}>
            Monthly Seasonality Heatmap (%) — {data?.symbol}
          </h3>
          <p className="muted" style={{ fontSize: "0.84rem", marginTop: 0 }}>
            Monthly % returns across each year, plus historical average return
            and win rate by calendar month.
          </p>
          <div style={{ overflowX: "auto" }}>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Year</th>
                  {heatmap.month_summary.map((m) => (
                    <th key={m.month}>{m.label}</th>
                  ))}
                  <th>Year Total</th>
                </tr>
              </thead>
              <tbody>
                {heatmap.rows.map((r) => (
                  <tr key={r.year}>
                    <td className="mono" style={{ fontWeight: 700 }}>
                      {r.year}
                    </td>
                    {heatmap.month_summary.map((m) => {
                      const val = r.months[m.month];
                      return (
                        <td
                          key={m.month}
                          className="mono"
                          style={{
                            background: heatCellBg(val),
                            textAlign: "right",
                            fontSize: "0.8rem",
                          }}
                        >
                          {val !== null && val !== undefined
                            ? `${val > 0 ? "+" : ""}${val.toFixed(1)}%`
                            : "—"}
                        </td>
                      );
                    })}
                    <td
                      className="mono"
                      style={{
                        fontWeight: 700,
                        background: heatCellBg(r.year_total_pct),
                        textAlign: "right",
                      }}
                    >
                      {r.year_total_pct !== null && r.year_total_pct !== undefined
                        ? `${r.year_total_pct > 0 ? "+" : ""}${r.year_total_pct.toFixed(1)}%`
                        : "—"}
                    </td>
                  </tr>
                ))}
                <tr>
                  <td className="mono" style={{ fontWeight: 700 }}>
                    Avg %
                  </td>
                  {heatmap.month_summary.map((m) => (
                    <td
                      key={`avg-${m.month}`}
                      className="mono"
                      style={{ textAlign: "right", fontSize: "0.8rem" }}
                    >
                      {m.avg_pct !== null
                        ? `${m.avg_pct > 0 ? "+" : ""}${m.avg_pct.toFixed(1)}%`
                        : "—"}
                    </td>
                  ))}
                  <td />
                </tr>
                <tr>
                  <td className="mono" style={{ fontWeight: 700 }}>
                    Win %
                  </td>
                  {heatmap.month_summary.map((m) => (
                    <td
                      key={`win-${m.month}`}
                      className="mono"
                      style={{ textAlign: "right", fontSize: "0.8rem" }}
                    >
                      {m.win_rate_pct !== null ? `${m.win_rate_pct.toFixed(0)}%` : "—"}
                    </td>
                  ))}
                  <td />
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      )}

      {data && data.drawdowns.length > 0 && (
        <section className="panel">
          <h3 style={{ margin: "0 0 0.35rem" }}>
            Top {data.drawdowns.length} Worst Drawdown Episodes
          </h3>
          <div style={{ overflowX: "auto" }}>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Peak Date</th>
                  <th>Trough Date</th>
                  <th>Recovery Date</th>
                  <th>Depth</th>
                  <th>To Trough</th>
                  <th>Recovery</th>
                  <th>Total Underwater</th>
                </tr>
              </thead>
              <tbody>
                {data.drawdowns.map((dd, i) => (
                  <tr key={`${dd.peak_date}-${i}`}>
                    <td className="mono">{dd.peak_date}</td>
                    <td className="mono">{dd.trough_date}</td>
                    <td className="mono">{dd.recovery_date ?? "Unrecovered"}</td>
                    <td className="mono">{fmtNum(dd.depth_pct, 2)}%</td>
                    <td className="mono">{dd.to_trough_days}d</td>
                    <td className="mono">
                      {dd.recovery_days !== null ? `${dd.recovery_days}d` : "—"}
                    </td>
                    <td className="mono">{dd.total_days}d</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {data && (
        <section
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
            gap: "1rem",
          }}
        >
          <div className="panel">
            <h3 style={{ margin: "0 0 0.35rem" }}>Next-Day Conditional Edge</h3>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Condition</th>
                  <th>Count</th>
                  <th>Next Avg</th>
                  <th>Next Win %</th>
                </tr>
              </thead>
              <tbody>
                {data.conditional_stats.map((c) => (
                  <tr key={c.condition}>
                    <td>{c.condition}</td>
                    <td className="mono">{c.occurrences}</td>
                    <td className="mono">
                      {c.next_avg_pct !== null
                        ? `${c.next_avg_pct > 0 ? "+" : ""}${fmtNum(c.next_avg_pct, 2)}%`
                        : "—"}
                    </td>
                    <td className="mono">
                      {c.next_win_pct !== null ? `${fmtNum(c.next_win_pct, 1)}%` : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3 style={{ margin: "0 0 0.35rem" }}>Day-of-Week Edge (Avg Return %)</h3>
            <div style={{ width: "100%", height: 210 }}>
              <ResponsiveContainer>
                <BarChart data={data.weekday_stats}>
                  <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                  <XAxis dataKey="day" />
                  <YAxis tickFormatter={(v) => `${v}%`} />
                  <Tooltip
                    contentStyle={CHART_TOOLTIP_STYLE}
                    labelStyle={CHART_LABEL_STYLE}
                    formatter={(val, _name, props) => [
                      `${Number(val) > 0 ? "+" : ""}${Number(val).toFixed(3)}% (Green ${props?.payload?.green_pct ?? 0}%)`,
                      "Avg Daily Return",
                    ]}
                  />
                  <ReferenceLine y={0} stroke="#888" />
                  <Bar dataKey="avg_ret_pct" fill="#3b82f6" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="panel">
            <h3 style={{ margin: "0 0 0.35rem" }}>Daily Return Distribution</h3>
            <div style={{ width: "100%", height: 210 }}>
              <ResponsiveContainer>
                <BarChart data={data.return_histogram}>
                  <CartesianGrid strokeDasharray="3 3" opacity={0.2} />
                  <XAxis dataKey="bucket" />
                  <YAxis />
                  <Tooltip
                    contentStyle={CHART_TOOLTIP_STYLE}
                    labelStyle={CHART_LABEL_STYLE}
                    formatter={(val) => [`${val} days`, "Count"]}
                  />
                  <Bar dataKey="count" fill="#22c55e" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>
        </section>
      )}

      {data && (data.best_days.length > 0 || data.worst_days.length > 0) && (
        <section
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
            gap: "1rem",
          }}
        >
          <div className="panel">
            <h3 style={{ margin: "0 0 0.35rem" }}>Top 10 Best Days</h3>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Return</th>
                  <th>Close</th>
                  <th>Volume</th>
                </tr>
              </thead>
              <tbody>
                {data.best_days.map((d) => (
                  <tr key={`best-${d.date}`}>
                    <td className="mono">{d.date}</td>
                    <td className="mono">+{fmtNum(d.ret_pct, 2)}%</td>
                    <td className="mono">{fmtPrice(d.close)}</td>
                    <td className="mono">{fmtCompact(d.volume)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="panel">
            <h3 style={{ margin: "0 0 0.35rem" }}>Top 10 Worst Days</h3>
            <table className="data-table screener-table">
              <thead>
                <tr>
                  <th>Date</th>
                  <th>Return</th>
                  <th>Close</th>
                  <th>Volume</th>
                </tr>
              </thead>
              <tbody>
                {data.worst_days.map((d) => (
                  <tr key={`worst-${d.date}`}>
                    <td className="mono">{d.date}</td>
                    <td className="mono">{fmtNum(d.ret_pct, 2)}%</td>
                    <td className="mono">{fmtPrice(d.close)}</td>
                    <td className="mono">{fmtCompact(d.volume)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <section className="panel" style={{ display: "grid", gap: "1rem" }}>
        <div className="panel-head">
          <div>
            <h3 style={{ margin: "0 0 0.25rem" }}>
              Tick Trades &amp; NBBO Spread Microstructure — {tickData?.symbol ?? symbol}
            </h3>
            <p className="muted" style={{ fontSize: "0.84rem", margin: 0 }}>
              {tickData
                ? `${tickData.summary.trade_prints} trade prints & ${tickData.summary.quote_updates} NBBO quote updates`
                : "Configure date, ET time window, limit, and min size."}
            </p>
          </div>
          <div className="chip-row" style={{ alignItems: "center" }}>
            <input
              type="date"
              value={tickDate}
              onChange={(e) => setTickDate(e.target.value)}
              aria-label="Tick date"
              className="options-exp-select mono"
            />
            <input
              type="time"
              step={60}
              value={tickStartTime}
              onChange={(e) => setTickStartTime(e.target.value)}
              aria-label="Tick start time ET"
              className="options-exp-select mono"
              disabled={!tickDate}
            />
            <input
              type="time"
              step={60}
              value={tickEndTime}
              onChange={(e) => setTickEndTime(e.target.value)}
              aria-label="Tick end time ET"
              className="options-exp-select mono"
              disabled={!tickDate}
            />
            <button
              type="button"
              className="btn-secondary mono"
              disabled={!tickDate}
              onClick={() => {
                setTickStartTime((s) => shiftHhmm(s, -5));
                setTickEndTime((e) => shiftHhmm(e, -5));
              }}
              style={{ padding: "0.25rem 0.5rem", fontSize: "0.75rem" }}
            >
              ◀ 5m
            </button>
            <button
              type="button"
              className="btn-secondary mono"
              disabled={!tickDate}
              onClick={() => {
                setTickStartTime((s) => shiftHhmm(s, 5));
                setTickEndTime((e) => shiftHhmm(e, 5));
              }}
              style={{ padding: "0.25rem 0.5rem", fontSize: "0.75rem" }}
            >
              5m ▶
            </button>
            {[
              { label: "1m", mins: 1 },
              { label: "5m", mins: 5 },
              { label: "15m", mins: 15 },
              { label: "1h", mins: 60 },
            ].map((w) => (
              <button
                key={w.label}
                type="button"
                className="btn-secondary mono"
                disabled={!tickDate}
                onClick={() => setTickEndTime(shiftHhmm(tickStartTime, w.mins))}
                style={{ padding: "0.25rem 0.45rem", fontSize: "0.75rem" }}
              >
                +{w.label}
              </button>
            ))}
            <select
              value={tickLimit}
              onChange={(e) => setTickLimit(Number(e.target.value))}
              className="options-exp-select mono"
              aria-label="Tick limit"
            >
              <option value={100}>100 ticks</option>
              <option value={300}>300 ticks</option>
              <option value={500}>500 ticks</option>
              <option value={1000}>1000 ticks</option>
            </select>
            <select
              value={tickMinSize}
              onChange={(e) => setTickMinSize(Number(e.target.value))}
              className="options-exp-select mono"
              aria-label="Min trade size"
            >
              <option value={1}>All sizes (1+)</option>
              <option value={25}>25+ shares</option>
              <option value={100}>Blocks (100+)</option>
              <option value={500}>500+ shares</option>
            </select>
            {tickBusy && <span className="muted mono">Loading…</span>}
          </div>
        </div>
        {tickData && (tickData.trade_series.length > 0 || tickData.quote_series.length > 0) ? (
          <>
            <div className="chip-row">
              <span className="chip mono">
                Tick VWAP: {tickData.summary.vwap ? fmtPrice(tickData.summary.vwap) : "—"}
              </span>
              <span className="chip mono">
                Odd-Lot (&lt;100sh):{" "}
                {tickData.summary.odd_lot_pct !== null ? `${tickData.summary.odd_lot_pct}%` : "—"}
              </span>
              <span className="chip mono">
                Blocks (≥100sh): {tickData.summary.block_prints_100plus}
              </span>
              <span className="chip mono">
                Avg Spread:{" "}
                {tickData.summary.avg_spread_cents !== null
                  ? `${tickData.summary.avg_spread_cents}¢ (${tickData.summary.avg_spread_bps} bps)`
                  : "—"}
              </span>
              <span className="chip mono">
                Quote Imbalance:{" "}
                {tickData.summary.quote_imbalance_pct !== null
                  ? `${tickData.summary.quote_imbalance_pct > 0 ? "+" : ""}${tickData.summary.quote_imbalance_pct}%`
                  : "—"}
              </span>
            </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
              gap: "1rem",
            }}
          >
            {tickData.trade_series.length > 0 && (
              <div>
                <div className="muted" style={{ fontSize: "0.82rem", marginBottom: "0.25rem" }}>
                  Tick-by-Tick Trade Price ($)
                </div>
                <div style={{ width: "100%", height: 235 }}>
                  <ResponsiveContainer>
                    <LineChart data={tickData.trade_series}>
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
                        formatter={(val) => [`$${Number(val).toFixed(2)}`, "Trade Price"]}
                        labelFormatter={(l) => new Date(String(l)).toLocaleTimeString()}
                      />
                      <Line type="monotone" dataKey="price" stroke="#22c55e" dot={false} />
                      <Brush
                        dataKey="t"
                        height={22}
                        stroke="#22c55e"
                        fill="#0c1110"
                        tickFormatter={(v) =>
                          new Date(String(v)).toLocaleTimeString([], {
                            hour: "2-digit",
                            minute: "2-digit",
                          })
                        }
                      />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
              </div>
            )}

            {tickData.quote_series.length > 0 && (
              <div>
                <div className="muted" style={{ fontSize: "0.82rem", marginBottom: "0.25rem" }}>
                  NBBO Bid–Ask Spread (bps)
                </div>
                <div style={{ width: "100%", height: 235 }}>
                  <ResponsiveContainer>
                    <AreaChart data={tickData.quote_series}>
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
                      <YAxis tickFormatter={(v) => `${v}`} />
                      <Tooltip
                        contentStyle={CHART_TOOLTIP_STYLE}
                        labelStyle={CHART_LABEL_STYLE}
                        formatter={(val) => [`${Number(val).toFixed(2)} bps`, "Spread"]}
                        labelFormatter={(l) => new Date(String(l)).toLocaleTimeString()}
                      />
                      <Area
                        type="monotone"
                        dataKey="spread_bps"
                        stroke="#f59e0b"
                        fill="#f59e0b"
                        fillOpacity={0.2}
                      />
                      <Brush
                        dataKey="t"
                        height={22}
                        stroke="#f59e0b"
                        fill="#0c1110"
                        tickFormatter={(v) =>
                          new Date(String(v)).toLocaleTimeString([], {
                            hour: "2-digit",
                            minute: "2-digit",
                          })
                        }
                      />
                    </AreaChart>
                  </ResponsiveContainer>
                </div>
              </div>
            )}
          </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
              gap: "1rem",
            }}
          >
            <div>
              <h4 style={{ margin: "0 0 0.35rem" }}>Venue Share Breakdown</h4>
              <table className="data-table screener-table">
                <thead>
                  <tr>
                    <th>Exchange</th>
                    <th>Prints</th>
                    <th>Shares</th>
                    <th>Share %</th>
                  </tr>
                </thead>
                <tbody>
                  {tickData.venues.map((v) => (
                    <tr key={v.exchange}>
                      <td>{fmtExch(v.exchange)}</td>
                      <td className="mono">{v.prints}</td>
                      <td className="mono">{v.shares.toLocaleString()}</td>
                      <td className="mono">{fmtNum(v.share_pct, 1)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div>
              <h4 style={{ margin: "0 0 0.35rem" }}>Recent Tick Prints</h4>
              <div style={{ maxHeight: 220, overflowY: "auto" }}>
                <table className="data-table screener-table">
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Price</th>
                      <th>Size</th>
                      <th>Exchange</th>
                    </tr>
                  </thead>
                  <tbody>
                    {tickData.recent_trades.map((tr, i) => (
                      <tr key={`${tr.t}-${i}`}>
                        <td className="mono" style={{ fontSize: "0.75rem" }}>
                          {new Date(tr.t).toLocaleTimeString()}
                        </td>
                        <td className="mono">{fmtPrice(tr.price)}</td>
                        <td className="mono">{tr.size.toLocaleString()}</td>
                        <td>{fmtExch(tr.exchange)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
          </>
        ) : (
          <p className="muted">
            No tick trades or quotes matched that date/time/size filter.
          </p>
        )}
      </section>
    </div>
  );
}
