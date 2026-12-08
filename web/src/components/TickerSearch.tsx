import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useNavigate } from "react-router-dom";

import { useSymbolSearch } from "../api/hooks";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { normalizeTicker } from "../lib/format";

type Props = {
  compact?: boolean;
  autofocus?: boolean;
};

export function TickerSearch({ compact, autofocus }: Props) {
  const [value, setValue] = useState("");
  const [open, setOpen] = useState(false);
  const [activeIdx, setActiveIdx] = useState(-1);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const navigate = useNavigate();

  const debounced = useDebouncedValue(value.trim(), 150);
  const search = useSymbolSearch(debounced, open && debounced.length > 0);
  const results = search.data?.results ?? [];
  const showDropdown = open && debounced.length > 0 && results.length > 0;

  useEffect(() => {
    setActiveIdx(-1);
  }, [debounced]);

  useEffect(() => {
    function onDocClick(e: MouseEvent) {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  function go(ticker: string) {
    const t = normalizeTicker(ticker);
    if (!t) return;
    setOpen(false);
    setValue("");
    navigate(`/s/${t}`);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (showDropdown && activeIdx >= 0 && results[activeIdx]) {
      go(results[activeIdx].ticker);
      return;
    }
    go(value);
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (!showDropdown) {
      if (e.key === "Escape") setOpen(false);
      return;
    }
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIdx((i) => (i + 1) % results.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIdx((i) => (i <= 0 ? results.length - 1 : i - 1));
    } else if (e.key === "Escape") {
      setOpen(false);
    }
  }

  return (
    <div className="search-wrap" ref={wrapRef}>
      <form className={compact ? "search search-compact" : "search"} onSubmit={onSubmit}>
        <label className="sr-only" htmlFor={compact ? "ticker-nav" : "ticker-hero"}>
          Ticker symbol
        </label>
        <input
          id={compact ? "ticker-nav" : "ticker-hero"}
          value={value}
          onChange={(e) => {
            setValue(e.target.value.toUpperCase());
            setOpen(true);
          }}
          onFocus={() => setOpen(true)}
          onKeyDown={onKeyDown}
          placeholder={compact ? "Ticker…" : "Enter a ticker or company (e.g. INTC)"}
          autoFocus={autofocus}
          autoComplete="off"
          spellCheck={false}
          role="combobox"
          aria-expanded={showDropdown}
          aria-autocomplete="list"
        />
        <button type="submit">Open</button>
      </form>
      {showDropdown && (
        <ul className="search-dropdown" role="listbox">
          {results.map((item, idx) => (
            <li
              key={item.ticker}
              role="option"
              aria-selected={idx === activeIdx}
              className={idx === activeIdx ? "search-option active" : "search-option"}
              onMouseEnter={() => setActiveIdx(idx)}
              onMouseDown={(e) => {
                e.preventDefault();
                go(item.ticker);
              }}
            >
              <span className="search-opt-ticker mono">{item.ticker}</span>
              <span className="search-opt-name">{item.name || item.sector || "Cached symbol"}</span>
              {item.sector && <span className="search-opt-sector muted">{item.sector}</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
