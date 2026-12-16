import { useState } from "react";

import type { FilingsResponse } from "../types/api";
import { fmtCompact, fmtPrice } from "../lib/format";

type Props = {
  data?: FilingsResponse;
  loading?: boolean;
};

const CODE_LABELS: Record<string, string> = {
  P: "Buy",
  S: "Sell",
  M: "Exercise",
  A: "Award",
  F: "Tax",
  G: "Gift",
};

export function FilingsPanel({ data, loading }: Props) {
  const [tab, setTab] = useState<"insiders" | "filings">("insiders");

  if (loading) {
    return (
      <div className="panel skeleton-block">
        <h3>SEC Filings &amp; Insiders</h3>
        <p className="muted">Loading SEC EDGAR submissions…</p>
      </div>
    );
  }

  if (!data || data.error) {
    return (
      <div className="panel">
        <h3>SEC Filings &amp; Insiders</h3>
        <p className="muted">{data?.error ?? "No SEC filings loaded."}</p>
      </div>
    );
  }

  const summary = data.insider_summary;
  const trades = data.insider_trades ?? [];
  const filings = data.filings ?? [];

  return (
    <div className="panel fade-in">
      <div className="panel-head">
        <div>
          <h3>SEC Filings &amp; Insiders</h3>
          <span className="muted small">
            {data.entity_name ? `${data.entity_name} · ` : ""}
            {data.cik ? `CIK ${data.cik}` : "SEC EDGAR"}
          </span>
        </div>
        <div className="pill-row">
          <button
            type="button"
            className={tab === "insiders" ? "pill active" : "pill"}
            onClick={() => setTab("insiders")}
          >
            Insider trades ({trades.length})
          </button>
          <button
            type="button"
            className={tab === "filings" ? "pill active" : "pill"}
            onClick={() => setTab("filings")}
          >
            Filings ({filings.length})
          </button>
        </div>
      </div>

      {tab === "insiders" && (
        <>
          <div className="ratio-grid" style={{ marginTop: "0.75rem" }}>
            <div className="ratio-cell">
              <span className="metric-label">90d Open-Mkt Buys</span>
              <span className="metric-value mono">
                {summary.buy_count}
                {summary.cluster_buy ? " (Cluster)" : ""}
              </span>
            </div>
            <div className="ratio-cell">
              <span className="metric-label">90d Open-Mkt Sales</span>
              <span className="metric-value mono">{summary.sell_count}</span>
            </div>
            <div className="ratio-cell">
              <span className="metric-label">Net Shares (90d)</span>
              <span className="metric-value mono">
                {summary.net_shares_purchased >= 0 ? "+" : ""}
                {fmtCompact(summary.net_shares_purchased)}
              </span>
            </div>
            <div className="ratio-cell">
              <span className="metric-label">Net Value (90d)</span>
              <span className="metric-value mono">
                {summary.net_value_purchased >= 0 ? "+" : ""}
                {fmtCompact(summary.net_value_purchased)}
              </span>
            </div>
          </div>

          {trades.length === 0 ? (
            <p className="muted small" style={{ marginTop: "0.75rem" }}>
              No recent Form 4 transactions found.
            </p>
          ) : (
            <div className="table-scroll" style={{ marginTop: "0.75rem" }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Date</th>
                    <th>Insider</th>
                    <th>Type</th>
                    <th>Shares</th>
                    <th>Price</th>
                    <th>Value</th>
                  </tr>
                </thead>
                <tbody>
                  {trades.slice(0, 15).map((t, i) => (
                    <tr key={`${t.accession}-${t.date}-${i}`}>
                      <td className="mono">{t.date}</td>
                      <td>
                        <a href={t.url} target="_blank" rel="noreferrer">
                          {t.insider}
                        </a>
                        <div className="muted small">{t.role}</div>
                      </td>
                      <td>
                        <span
                          className={
                            t.code === "P"
                              ? "pos"
                              : t.code === "S"
                                ? "neg"
                                : "muted"
                          }
                        >
                          {CODE_LABELS[t.code] ?? t.code}
                        </span>
                      </td>
                      <td className="mono">{fmtCompact(t.shares)}</td>
                      <td className="mono">{fmtPrice(t.price)}</td>
                      <td className="mono">{fmtCompact(t.value)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      {tab === "filings" && (
        <div className="table-scroll" style={{ marginTop: "0.75rem" }}>
          {filings.length === 0 ? (
            <p className="muted small">No recent 10-K, 10-Q, or 8-K filings found.</p>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>Filed</th>
                  <th>Form</th>
                  <th>Period</th>
                  <th>Document</th>
                </tr>
              </thead>
              <tbody>
                {filings.map((f) => (
                  <tr key={f.accession}>
                    <td className="mono">{f.filing_date}</td>
                    <td className="mono">{f.form}</td>
                    <td className="mono">{f.report_date ?? "—"}</td>
                    <td>
                      <a href={f.url} target="_blank" rel="noreferrer">
                        {f.description || f.form}
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {data.disclaimer && <p className="disclaimer">{data.disclaimer}</p>}
    </div>
  );
}
