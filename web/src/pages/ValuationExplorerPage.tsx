import { useQueries } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { ApiError, fetchMultiples } from "../api/client";
import { fmtCompact, fmtPrice, normalizeTicker } from "../lib/format";
import type {
  MultipleKey,
  MultiplesBasis,
  MultiplesReport,
  MultiplesResponse,
  MultiplesRow,
} from "../types/api";

// ---------------------------------------------------------------- constants

const METRICS: Array<{ key: MultipleKey; label: string; what: string }> = [
  { key: "pe", label: "P/E", what: "price ÷ trailing-12-month diluted EPS" },
  { key: "ps", label: "P/S", what: "market cap ÷ trailing-12-month revenue" },
  { key: "pb", label: "P/B", what: "market cap ÷ book equity at quarter end" },
  {
    key: "pfcf",
    label: "P/FCF",
    what: "market cap ÷ trailing-12-month operating cash flow minus capex",
  },
];

const BASES: Array<{ key: MultiplesBasis; label: string; what: string }> = [
  {
    key: "release",
    label: "Release date",
    what: "Each quarter counts from the trading day after its earnings release, so every day shows what investors could actually see.",
  },
  {
    key: "period",
    label: "Quarter end",
    what: "Each quarter counts from the last day of the quarter it covers, a hindsight view that uses figures weeks before they were published.",
  },
];

const PERIODS = [
  "1M",
  "3M",
  "6M",
  "YTD",
  "1Y",
  "3Y",
  "5Y",
  "10Y",
  "custom",
] as const;
type Period = (typeof PERIODS)[number];
const PERIOD_MONTHS: Partial<Record<Period, number>> = {
  "1M": 1,
  "3M": 3,
  "6M": 6,
  "1Y": 12,
  "3Y": 36,
  "5Y": 60,
  "10Y": 120,
};
const MAX_TICKERS = 8;
const MAX_POINTS = 650; // per chart; keeps long ranges smooth
const SERIES = Array.from({ length: 8 }, (_, i) => `var(--series-${i + 1})`);

// ---------------------------------------------------------------- helpers

function iso(d: Date): string {
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${m}-${day}`;
}

function monthsAgo(n: number): string {
  const d = new Date();
  d.setMonth(d.getMonth() - n);
  return iso(d);
}

function periodRange(
  period: Period,
  from: string,
  to: string,
): { start: string; end: string } {
  const today = iso(new Date());
  if (period === "custom")
    return { start: from || monthsAgo(12), end: to || today };
  if (period === "YTD")
    return { start: `${new Date().getFullYear() - 1}-12-31`, end: today };
  return { start: monthsAgo(PERIOD_MONTHS[period] ?? 12), end: today };
}

function fmtDate(s: string): string {
  const [y, m, d] = s.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  });
}

const fmtX = (v: number | null | undefined) =>
  v == null ? "—" : `${v.toFixed(1)}×`;
const fmtUsd = (v: number | null | undefined) =>
  v == null ? "—" : `$${fmtPrice(v)}`;
const fmtSignedPct = (v: number | null | undefined) =>
  v == null
    ? "—"
    : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(1)}%`;

/** Keep at most ~MAX_POINTS rows, always keeping the last row and any `keep` dates. */
function thin<T extends { date: string }>(
  rows: T[],
  keep: Set<string> = new Set(),
): T[] {
  if (rows.length <= MAX_POINTS) return rows;
  const step = Math.ceil(rows.length / MAX_POINTS);
  return rows.filter(
    (r, i) => i % step === 0 || i === rows.length - 1 || keep.has(r.date),
  );
}

type Stats = {
  first: number;
  latest: number;
  median: number;
  low: number;
  high: number;
} | null;

function stats(rows: MultiplesRow[], key: MultipleKey): Stats {
  const vals = rows.map((r) => r[key]).filter((v): v is number => v != null);
  if (!vals.length) return null;
  const sorted = [...vals].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return {
    first: vals[0],
    latest: vals[vals.length - 1],
    median:
      sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2,
    low: sorted[0],
    high: sorted[sorted.length - 1],
  };
}

/** Reports in effect during [start, end]: the one already counting at the start, then new ones. */
function reportsIn(
  reports: MultiplesReport[],
  start: string,
  end: string,
): MultiplesReport[] {
  const before = reports.filter((r) => !r.effective || r.effective <= start);
  const during = reports.filter(
    (r) => r.effective && r.effective > start && r.effective <= end,
  );
  return [...before.slice(-1), ...during];
}

function downloadCsv(symbol: string, rows: MultiplesRow[]) {
  const head = "date,close,pe,ps,pb,pfcf,market_cap,ttm_eps,fundamentals_as_of";
  const lines = rows.map((r) =>
    [
      r.date,
      r.close,
      r.pe,
      r.ps,
      r.pb,
      r.pfcf,
      r.market_cap,
      r.ttm_eps,
      r.as_of,
    ]
      .map((v) => (v == null ? "" : String(v)))
      .join(","),
  );
  const url = URL.createObjectURL(
    new Blob([[head, ...lines].join("\n")], { type: "text/csv" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = `${symbol}_multiples_${rows[0]?.date ?? ""}_${rows[rows.length - 1]?.date ?? ""}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---------------------------------------------------------------- charts

const axisTick = { fill: "var(--muted)", fontSize: 11 };
const tooltipBox = {
  background: "var(--panel)",
  border: "1px solid var(--border)",
  borderRadius: 8,
  padding: "8px 10px",
  fontSize: 12,
};

function RowTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ payload: MultiplesRow }>;
}) {
  if (!active || !payload?.length) return null;
  const r = payload[0].payload;
  return (
    <div style={tooltipBox} className="mono">
      <div style={{ fontWeight: 600, marginBottom: 2 }}>{fmtDate(r.date)}</div>
      <div>Price {fmtUsd(r.close)}</div>
      {METRICS.map((m) => (
        <div key={m.key} className="muted">
          {m.label} {fmtX(r[m.key])}
        </div>
      ))}
      <div className="muted small">
        {r.as_of ? `Fundamentals through ${r.as_of}` : "No fundamentals yet"}
      </div>
    </div>
  );
}

function StockCharts({
  data,
  rows,
  metric,
  color,
}: {
  data: MultiplesResponse;
  rows: MultiplesRow[];
  metric: MultipleKey;
  color: string;
}) {
  const first = rows[0]?.date ?? "";
  const last = rows[rows.length - 1]?.date ?? "";
  const marks = data.reports
    .map((r) => r.effective)
    .filter((d): d is string => !!d && d > first && d <= last);
  const shown = useMemo(() => thin(rows, new Set(marks)), [rows, marks]);
  const label = METRICS.find((m) => m.key === metric)?.label ?? metric;
  const hasMetric = rows.some((r) => r[metric] != null);
  const syncId = `vx-${data.symbol}`;
  const refs = marks.map((d) => (
    <ReferenceLine
      key={d}
      x={d}
      stroke="var(--muted)"
      strokeDasharray="3 3"
      strokeOpacity={marks.length > 12 ? 0.3 : 0.55}
    />
  ));
  const dateAxis = (
    <XAxis
      dataKey="date"
      tick={axisTick}
      tickFormatter={(d: string) => fmtDate(d)}
      minTickGap={56}
      axisLine={false}
      tickLine={false}
    />
  );

  return (
    <div className="vx-charts">
      <div className="vx-chart-label muted small">Price</div>
      <ResponsiveContainer width="100%" height={200}>
        <LineChart
          data={shown}
          syncId={syncId}
          margin={{ top: 4, right: 12, left: 0, bottom: 0 }}
        >
          <CartesianGrid stroke="var(--grid)" vertical={false} />
          {hasMetric ? <XAxis dataKey="date" hide /> : dateAxis}
          <YAxis
            domain={["auto", "auto"]}
            tick={axisTick}
            width={60}
            axisLine={false}
            tickLine={false}
            tickFormatter={(v: number) => `$${fmtCompact(v)}`}
          />
          <Tooltip content={<RowTooltip />} />
          {refs}
          <Line
            type="linear"
            dataKey="close"
            stroke={color}
            strokeWidth={1.75}
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
      {!hasMetric && (
        <p className="muted small vx-chart-label">
          {label} isn't available for this ticker.
        </p>
      )}
      {hasMetric && (
        <>
          <div className="vx-chart-label muted small">{label}</div>
          <ResponsiveContainer width="100%" height={150}>
            <LineChart
              data={shown}
              syncId={syncId}
              margin={{ top: 4, right: 12, left: 0, bottom: 0 }}
            >
              <CartesianGrid stroke="var(--grid)" vertical={false} />
              {dateAxis}
              <YAxis
                domain={["auto", "auto"]}
                tick={axisTick}
                width={60}
                axisLine={false}
                tickLine={false}
                tickFormatter={(v: number) => `${fmtCompact(v)}×`}
              />
              <Tooltip content={() => null} />
              {refs}
              <Line
                type="linear"
                dataKey={metric}
                stroke={color}
                strokeWidth={1.75}
                dot={false}
                isAnimationActive={false}
              />
            </LineChart>
          </ResponsiveContainer>
        </>
      )}
    </div>
  );
}

function CompareChart({
  series,
  metric,
}: {
  series: Array<{ symbol: string; color: string; rows: MultiplesRow[] }>;
  metric: MultipleKey | "change";
}) {
  const data = useMemo(() => {
    const byDate = new Map<string, Record<string, number | string | null>>();
    for (const s of series) {
      const base = s.rows[0]?.close;
      for (const r of s.rows) {
        const row = byDate.get(r.date) ?? { date: r.date };
        row[s.symbol] =
          metric === "change"
            ? base
              ? (r.close / base - 1) * 100
              : null
            : r[metric];
        byDate.set(r.date, row);
      }
    }
    const merged = [...byDate.values()].sort((a, b) =>
      String(a.date).localeCompare(String(b.date)),
    );
    return thin(
      merged as Array<
        { date: string } & Record<string, number | string | null>
      >,
    );
  }, [series, metric]);
  const fmt = (v: number) => (metric === "change" ? fmtSignedPct(v) : fmtX(v));

  return (
    <ResponsiveContainer width="100%" height={260}>
      <LineChart data={data} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
        <CartesianGrid stroke="var(--grid)" vertical={false} />
        <XAxis
          dataKey="date"
          tick={axisTick}
          tickFormatter={(d: string) => fmtDate(d)}
          minTickGap={64}
          axisLine={false}
          tickLine={false}
        />
        <YAxis
          domain={["auto", "auto"]}
          tick={axisTick}
          width={60}
          axisLine={false}
          tickLine={false}
          tickFormatter={(v: number) =>
            metric === "change" ? `${Math.round(v)}%` : `${fmtCompact(v)}×`
          }
        />
        {metric === "change" && (
          <ReferenceLine y={0} stroke="var(--muted)" strokeOpacity={0.6} />
        )}
        <Tooltip
          contentStyle={tooltipBox}
          labelFormatter={(d) => fmtDate(String(d))}
          formatter={(v, name) => [fmt(Number(v)), String(name)]}
        />
        {series.map((s) => (
          <Line
            key={s.symbol}
            type="linear"
            dataKey={s.symbol}
            name={s.symbol}
            stroke={s.color}
            strokeWidth={1.75}
            dot={false}
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}

function Legend({
  series,
}: {
  series: Array<{ symbol: string; color: string }>;
}) {
  return (
    <div className="vx-legend">
      {series.map((s) => (
        <span key={s.symbol}>
          <i style={{ background: s.color }} />
          {s.symbol}
        </span>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- card

function StockCard({
  symbol,
  color,
  data,
  loading,
  error,
  range,
  metric,
  onRemove,
}: {
  symbol: string;
  color: string;
  data?: MultiplesResponse;
  loading: boolean;
  error: unknown;
  range: { start: string; end: string };
  metric: MultipleKey;
  onRemove: () => void;
}) {
  const rows = useMemo(
    () =>
      (data?.rows ?? []).filter(
        (r) => r.date >= range.start && r.date <= range.end,
      ),
    [data, range.start, range.end],
  );
  const label = METRICS.find((m) => m.key === metric)?.label ?? metric;
  const st = stats(rows, metric);
  const first = rows[0];
  const last = rows[rows.length - 1];
  const change = first && last ? (last.close / first.close - 1) * 100 : null;
  const reports = data
    ? reportsIn(
        data.reports,
        first?.date ?? range.start,
        last?.date ?? range.end,
      )
    : [];

  return (
    <section className="panel vx-card" id={`vx-${symbol}`}>
      <div className="panel-head">
        <h3 className="vx-ticker">
          <i style={{ background: color }} />
          {symbol}
        </h3>
        <button
          type="button"
          className="btn-text"
          onClick={onRemove}
          aria-label={`Remove ${symbol}`}
        >
          Remove
        </button>
      </div>

      {loading && <div className="chart-skeleton skeleton-block" />}
      {!loading && error != null && (
        <p className="vx-error">
          {error instanceof ApiError
            ? error.message
            : "Couldn't load this ticker."}
        </p>
      )}
      {!loading && data && !rows.length && (
        <div className="empty-panel">No prices in this period.</div>
      )}

      {!loading && data && rows.length > 0 && (
        <>
          <div className="chip-row">
            <span className="chip">
              {fmtUsd(last?.close)}{" "}
              <span className="muted">{fmtSignedPct(change)}</span>
            </span>
            {st && (
              <>
                <span className="chip">
                  {label} {fmtX(st.latest)}{" "}
                  <span className="muted">from {fmtX(st.first)}</span>
                </span>
                <span className="chip chip-median">
                  Median {fmtX(st.median)}
                </span>
                <span className="chip muted-chip">
                  Range {fmtX(st.low)} – {fmtX(st.high)}
                </span>
              </>
            )}
            {last?.as_of && (
              <span className="chip muted-chip">
                Fundamentals through {last.as_of}
              </span>
            )}
          </div>

          {data.warnings.map((w) => (
            <div key={w} className="banner warn small">
              {w}
            </div>
          ))}

          <StockCharts data={data} rows={rows} metric={metric} color={color} />

          {reports.length > 0 && (
            <details className="vx-details">
              <summary className="muted small">
                Quarterly figures used ({reports.length})
              </summary>
              <div className="vx-table-wrap">
                <table className="vx-table mono">
                  <thead>
                    <tr>
                      <th>Quarter</th>
                      <th>Released</th>
                      <th>Counts from</th>
                      <th className="n">TTM EPS</th>
                      <th className="n">TTM revenue</th>
                      <th className="n">Book equity</th>
                      <th className="n">TTM FCF</th>
                      <th className="n">Diluted shares</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reports.map((r) => (
                      <tr key={r.period_end}>
                        <td>{r.label}</td>
                        <td>
                          {fmtDate(r.release)}
                          {r.release_source !== "8-K" && (
                            <span className="muted"> ({r.release_source})</span>
                          )}
                        </td>
                        <td>
                          {r.effective
                            ? fmtDate(r.effective)
                            : "already counting"}
                        </td>
                        <td className="n">
                          {r.ttm_eps == null ? "—" : r.ttm_eps.toFixed(2)}
                        </td>
                        <td className="n">
                          {r.ttm_revenue == null
                            ? "—"
                            : `$${fmtCompact(r.ttm_revenue)}`}
                        </td>
                        <td className="n">
                          {r.equity == null ? "—" : `$${fmtCompact(r.equity)}`}
                        </td>
                        <td className="n">
                          {r.ttm_fcf == null
                            ? "—"
                            : `$${fmtCompact(r.ttm_fcf)}`}
                        </td>
                        <td className="n">
                          {r.shares == null ? "—" : fmtCompact(r.shares)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
          <button
            type="button"
            className="btn-text small"
            onClick={() => downloadCsv(symbol, rows)}
          >
            Download daily data (CSV)
          </button>
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- page

export function ValuationExplorerPage() {
  const [params, setParams] = useSearchParams();
  const tickers = useMemo(
    () =>
      [
        ...new Set(
          (params.get("t") ?? "AMZN,GOOG")
            .split(",")
            .map(normalizeTicker)
            .filter(Boolean),
        ),
      ].slice(0, MAX_TICKERS),
    [params],
  );
  const metric = (
    METRICS.some((m) => m.key === params.get("m")) ? params.get("m") : "pe"
  ) as MultipleKey;
  const period = (
    PERIODS.includes(params.get("p") as Period) ? params.get("p") : "YTD"
  ) as Period;
  const basis: MultiplesBasis =
    params.get("b") === "period" ? "period" : "release";
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";
  const range = periodRange(period, from, to);
  const [draft, setDraft] = useState(tickers.join(", "));

  // Load ten years once per ticker; periods and ratios then switch without a new request.
  const fetchStart = [monthsAgo(120), range.start].sort()[0];
  const queries = useQueries({
    queries: tickers.map((sym) => ({
      queryKey: ["multiples", sym, fetchStart, basis],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        fetchMultiples(sym, { start: fetchStart, basis }, signal),
      // Keep showing this ticker's chart while the other basis loads.
      placeholderData: (prev: MultiplesResponse | undefined) =>
        prev?.symbol === sym ? prev : undefined,
      staleTime: 30 * 60_000,
      retry: 0,
    })),
  });

  function update(next: Record<string, string | null>) {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) {
      if (v == null || v === "") p.delete(k);
      else p.set(k, v);
    }
    setParams(p, { replace: true });
  }

  function applyTickers(raw: string) {
    const list = [
      ...new Set(
        raw
          .split(/[\s,;]+/)
          .map(normalizeTicker)
          .filter(Boolean),
      ),
    ].slice(0, MAX_TICKERS);
    setDraft(list.join(", "));
    update({ t: list.join(",") });
  }

  const loaded = tickers
    .map((symbol, i) => ({
      symbol,
      color: SERIES[i % SERIES.length],
      data: queries[i]?.data,
    }))
    .filter(
      (s): s is { symbol: string; color: string; data: MultiplesResponse } =>
        !!s.data,
    )
    .map((s) => ({
      ...s,
      rows: s.data.rows.filter(
        (r) => r.date >= range.start && r.date <= range.end,
      ),
    }))
    .filter((s) => s.rows.length > 0);
  const metricInfo = METRICS.find((m) => m.key === metric)!;

  return (
    <div className="vx-page fade-in">
      <div className="symbol-header">
        <div>
          <h1 className="page-title">Valuation explorer</h1>
          <p className="muted small">
            Price against P/E, P/S, P/B and P/FCF, using only the quarterly
            results that had been published on each day.
          </p>
        </div>
      </div>

      <div className="panel vx-controls">
        <form
          className="vx-form"
          onSubmit={(e) => {
            e.preventDefault();
            applyTickers(draft);
          }}
        >
          <input
            className="vx-input mono"
            value={draft}
            onChange={(e) => setDraft(e.target.value.toUpperCase())}
            aria-label="Tickers"
            placeholder="AMZN, GOOG, NVDA…"
          />
          <button className="btn-secondary" type="submit">
            Show
          </button>
        </form>
        <div className="vx-control-row">
          <span className="muted small">Count results from</span>
          <div
            className="segmented"
            role="group"
            aria-label="Count results from"
          >
            {BASES.map((b) => (
              <button
                key={b.key}
                type="button"
                className={basis === b.key ? "active" : ""}
                title={b.what}
                onClick={() =>
                  update({ b: b.key === "release" ? null : b.key })
                }
              >
                {b.label}
              </button>
            ))}
          </div>
        </div>
        <div className="vx-control-row">
          <div className="segmented" role="group" aria-label="Ratio">
            {METRICS.map((m) => (
              <button
                key={m.key}
                type="button"
                className={metric === m.key ? "active" : ""}
                title={m.what}
                onClick={() => update({ m: m.key })}
              >
                {m.label}
              </button>
            ))}
          </div>
          <div className="segmented" role="group" aria-label="Period">
            {PERIODS.map((p) => (
              <button
                key={p}
                type="button"
                className={period === p ? "active" : ""}
                onClick={() =>
                  p === "custom"
                    ? update({
                        p,
                        from: from || range.start,
                        to: to || range.end,
                      })
                    : update({ p, from: null, to: null })
                }
              >
                {p === "custom" ? "Custom" : p}
              </button>
            ))}
          </div>
          {period === "custom" && (
            <span className="vx-dates">
              <input
                type="date"
                value={range.start}
                aria-label="From"
                onChange={(e) => update({ from: e.target.value })}
              />
              <span className="muted">to</span>
              <input
                type="date"
                value={range.end}
                aria-label="To"
                onChange={(e) => update({ to: e.target.value })}
              />
            </span>
          )}
        </div>
        <p className="muted small vx-what">
          {metricInfo.label} = {metricInfo.what}. {fmtDate(range.start)} –{" "}
          {fmtDate(range.end)}. {BASES.find((b) => b.key === basis)?.what}
        </p>
      </div>

      {loaded.length >= 2 && (
        <div className="vx-compare">
          <section className="panel">
            <div className="panel-head">
              <h3>{metricInfo.label}</h3>
            </div>
            <Legend series={loaded} />
            <CompareChart series={loaded} metric={metric} />
          </section>
          <section className="panel">
            <div className="panel-head">
              <h3>Price change over the period</h3>
            </div>
            <Legend series={loaded} />
            <CompareChart series={loaded} metric="change" />
          </section>
        </div>
      )}

      <div className="vx-cards">
        {tickers.map((sym, i) => (
          <StockCard
            key={sym}
            symbol={sym}
            color={SERIES[i % SERIES.length]}
            data={queries[i]?.data}
            loading={!!queries[i]?.isLoading}
            error={queries[i]?.error}
            range={range}
            metric={metric}
            onRemove={() => {
              const rest = tickers.filter((t) => t !== sym);
              setDraft(rest.join(", "));
              update({ t: rest.join(",") });
            }}
          />
        ))}
      </div>

      <details className="vx-method muted small">
        <summary>How the numbers are worked out</summary>
        <p>
          Prices are daily closes adjusted for stock splits (not dividends).
          Fundamentals come from each company's 10-Q and 10-K filings with the
          SEC, as first reported, scaled for later splits.
        </p>
        <p>
          <b>Release date</b> (default): a quarter's figures count from the
          trading day after its earnings release (the earnings 8-K; failing that
          the earnings calendar or the filing date); releases before the open
          count the same day. Every day shows only what had been published.{" "}
          <b>Quarter end</b>: a quarter's figures count from the last day of the
          quarter they cover. That lines results up with the period that earned
          them, but for the weeks between quarter end and release it uses
          numbers nobody had seen yet.
        </p>
        <p>
          P/E uses trailing-12-month diluted EPS. P/S, P/B and P/FCF use market
          cap = price × the quarter's diluted weighted-average shares, against
          trailing-12-month revenue, book equity at quarter end, and
          trailing-12-month operating cash flow minus capital spending. A ratio
          is left blank while its denominator is zero or negative. GAAP figures
          include one-off items such as investment gains. ETFs, funds and
          foreign 20-F filers show price only.
        </p>
      </details>
    </div>
  );
}
