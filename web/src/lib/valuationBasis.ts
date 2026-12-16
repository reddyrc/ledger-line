import type { MultiplesBasis } from "../types/api";

const STORAGE_KEY = "ledgerline.valuationBasis";

/** When a quarter's figures start counting in valuation charts. */
export const BASIS_OPTIONS: Array<{
  key: MultiplesBasis;
  label: string;
  what: string;
}> = [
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

export function readStoredBasis(): MultiplesBasis {
  try {
    return localStorage.getItem(STORAGE_KEY) === "period"
      ? "period"
      : "release";
  } catch {
    return "release";
  }
}

export function writeStoredBasis(value: MultiplesBasis) {
  try {
    localStorage.setItem(STORAGE_KEY, value);
  } catch {
    /* ignore */
  }
}
