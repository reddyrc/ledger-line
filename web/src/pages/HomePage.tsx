import { useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { fetchHistory, fetchMetrics } from "../api/client";
import { startForPreset, usePricePrimaryPreference } from "../api/hooks";
import { TickerSearch } from "../components/TickerSearch";
import { useSeo } from "../lib/seo";

const SUGGESTIONS = ["INTC", "AAPL", "MSFT", "NVDA", "SPY", "QQQ"];

export function HomePage() {
  useSeo();
  const qc = useQueryClient();
  const [pricePrimary] = usePricePrimaryPreference();

  function prefetchTicker(symbol: string) {
    const start = startForPreset("5Y") ?? null;
    void qc.prefetchQuery({
      queryKey: ["history", symbol, start, null, pricePrimary],
      queryFn: ({ signal }) =>
        fetchHistory(symbol, { start: start ?? undefined, price_source: pricePrimary }, signal),
      staleTime: 60_000,
    });
    void qc.prefetchQuery({
      queryKey: ["metrics", symbol, start, null, "SPY", pricePrimary],
      queryFn: ({ signal }) =>
        fetchMetrics(
          symbol,
          { start: start ?? undefined, benchmark: "SPY", price_source: pricePrimary },
          signal,
        ),
      staleTime: 60_000,
    });
  }

  return (
    <section className="hero">
      <div className="hero-atmosphere" aria-hidden />
      <div className="hero-content">
        <p className="eyebrow">Historical quant metrics</p>
        <h1 className="hero-brand">Ledgerline</h1>
        <p className="hero-lede">
          Free-market history turned into Sharpe, drawdown, beta, and EDGAR
          fundamentals — look up any US equity or ETF.
        </p>
        <TickerSearch autofocus />
        <div className="suggest-row">
          {SUGGESTIONS.map((t) => (
            <Link
              key={t}
              to={`/s/${t}`}
              className="suggest"
              onMouseEnter={() => prefetchTicker(t)}
              onFocus={() => prefetchTicker(t)}
            >
              {t}
            </Link>
          ))}
        </div>
      </div>
    </section>
  );
}
