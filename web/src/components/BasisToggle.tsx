import { BASIS_OPTIONS } from "../lib/valuationBasis";
import type { MultiplesBasis } from "../types/api";

type Props = {
  value: MultiplesBasis;
  onChange: (next: MultiplesBasis) => void;
  /** Show the "Count results from" label before the buttons. */
  showLabel?: boolean;
};

/** Release date vs quarter end: when a quarter's figures start counting. */
export function BasisToggle({ value, onChange, showLabel = true }: Props) {
  return (
    <span className="basis-toggle">
      {showLabel && <span className="muted small">Count results from</span>}
      <span
        className="segmented segmented-sm"
        role="group"
        aria-label="Count results from"
      >
        {BASIS_OPTIONS.map((b) => (
          <button
            key={b.key}
            type="button"
            className={value === b.key ? "active" : ""}
            title={b.what}
            aria-pressed={value === b.key}
            onClick={() => onChange(b.key)}
          >
            {b.label}
          </button>
        ))}
      </span>
    </span>
  );
}
