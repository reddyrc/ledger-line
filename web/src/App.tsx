import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";

import { Layout } from "./components/Layout";
import { ThemeProvider } from "./theme/ThemeProvider";

const HomePage = lazy(() =>
  import("./pages/HomePage").then((m) => ({ default: m.HomePage })),
);
const SymbolPage = lazy(() =>
  import("./pages/SymbolPage").then((m) => ({ default: m.SymbolPage })),
);
const OptionsPage = lazy(() =>
  import("./pages/OptionsPage").then((m) => ({ default: m.OptionsPage })),
);
const StrategyDetailPage = lazy(() =>
  import("./pages/StrategyDetailPage").then((m) => ({
    default: m.StrategyDetailPage,
  })),
);
const StrategiesPage = lazy(() =>
  import("./pages/StrategiesPage").then((m) => ({ default: m.StrategiesPage })),
);
const EarningsPage = lazy(() =>
  import("./pages/EarningsPage").then((m) => ({ default: m.EarningsPage })),
);
const McapDeltaPage = lazy(() =>
  import("./pages/McapDeltaPage").then((m) => ({ default: m.McapDeltaPage })),
);
const ScreenerPage = lazy(() =>
  import("./pages/ScreenerPage").then((m) => ({ default: m.ScreenerPage })),
);
const MacroPage = lazy(() =>
  import("./pages/MacroPage").then((m) => ({ default: m.MacroPage })),
);
const LiveScannerPage = lazy(() =>
  import("./pages/LiveScannerPage").then((m) => ({ default: m.LiveScannerPage })),
);
const HistoricalPage = lazy(() =>
  import("./pages/HistoricalPage").then((m) => ({ default: m.HistoricalPage })),
);

const ValuationExplorerPage = lazy(() =>
  import("./pages/ValuationExplorerPage").then((m) => ({
    default: m.ValuationExplorerPage,
  })),
);

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 60_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

function RouteFallback() {
  return (
    <div className="panel muted" style={{ padding: "2rem", textAlign: "center" }}>
      Loading…
    </div>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          <Suspense fallback={<RouteFallback />}>
            <Routes>
              <Route element={<Layout />}>
                <Route index element={<HomePage />} />
                <Route path="s/:symbol" element={<SymbolPage />} />
                <Route path="s/:symbol/options" element={<OptionsPage />} />
                <Route
                  path="s/:symbol/strategies/:ideaId"
                  element={<StrategyDetailPage />}
                />
                <Route path="strategies" element={<StrategiesPage />} />
                <Route path="earnings" element={<EarningsPage />} />
                <Route path="mcap" element={<McapDeltaPage />} />
                <Route path="screen" element={<ScreenerPage />} />
                <Route path="macro" element={<MacroPage />} />
                <Route path="live" element={<LiveScannerPage />} />
                <Route path="historical" element={<HistoricalPage />} />
                <Route path="valuation" element={<ValuationExplorerPage />} />
                <Route path="*" element={<Navigate to="/" replace />} />
              </Route>
            </Routes>
          </Suspense>
        </BrowserRouter>
      </QueryClientProvider>
    </ThemeProvider>
  );
}
