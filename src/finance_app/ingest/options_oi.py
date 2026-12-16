from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

import yfinance as yf

logger = logging.getLogger(__name__)

_OI_TTL_SEC = 6 * 3600.0
_oi_cache: dict[str, tuple[float, dict[str, int]]] = {}


def _fetch_oi_sync(symbol: str, max_expirations: int = 4) -> dict[str, int]:
    """Fetch Open Interest for nearest expirations via yfinance (best-effort)."""
    sym = symbol.strip().upper()
    out: dict[str, int] = {}
    try:
        ticker = yf.Ticker(sym)
        exps = list(ticker.options or [])[:max_expirations]
        for exp in exps:
            chain = ticker.option_chain(exp)
            for df in (chain.calls, chain.puts):
                if df is None or df.empty:
                    continue
                for row in df.itertuples(index=False):
                    csym = getattr(row, "contractSymbol", None)
                    oi_val = getattr(row, "openInterest", None)
                    if csym and oi_val is not None:
                        try:
                            oi_int = int(oi_val)
                            if oi_int >= 0:
                                out[str(csym).upper()] = oi_int
                        except (TypeError, ValueError):
                            pass
    except Exception as exc:
        logger.debug("OI fetch failed for %s: %s", sym, exc)
    return out


async def get_open_interest_map(symbol: str) -> dict[str, int]:
    """Return cached OCC contract -> Open Interest map for an underlying."""
    sym = symbol.strip().upper()
    now = time.monotonic()
    cached = _oi_cache.get(sym)
    if cached and (now - cached[0]) < _OI_TTL_SEC:
        return cached[1]
    oi_map = await asyncio.to_thread(_fetch_oi_sync, sym)
    if oi_map:
        _oi_cache[sym] = (now, oi_map)
        return oi_map
    return cached[1] if cached else {}
