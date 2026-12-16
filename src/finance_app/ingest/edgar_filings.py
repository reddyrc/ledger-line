"""SEC EDGAR recent filings (10-K, 10-Q, 8-K) and Form 4 insider transactions."""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from finance_app.ingest.edgar import _headers, fetch_ticker_cik_map
from finance_app.ingest.http import get_shared_client, get_with_retry

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
ARCHIVES_BASE = "https://www.sec.gov/Archives/edgar/data"

CORE_FORMS = frozenset({"10-K", "10-Q", "8-K", "10-K/A", "10-Q/A", "8-K/A", "DEF 14A"})


def _float(text: Optional[str]) -> Optional[float]:
    if not text:
        return None
    try:
        return float(text.strip())
    except ValueError:
        return None


def _text(el: Optional[ET.Element], path: str) -> str:
    if el is None:
        return ""
    found = el.find(path)
    return (found.text or "").strip() if found is not None and found.text else ""


def _bool_flag(el: Optional[ET.Element], path: str) -> bool:
    v = _text(el, path).lower()
    return v in ("1", "true", "yes")


def _strip_xsl_prefix(primary_doc: str) -> str:
    """SEC submissions primaryDocument for Form 4 often has 'xslF345X05/form4.xml'."""
    parts = primary_doc.split("/")
    if len(parts) > 1 and parts[0].lower().startswith("xsl"):
        return "/".join(parts[1:])
    return primary_doc


def parse_form4_xml(xml_text: str, *, filing_url: str, accession: str) -> list[dict[str, Any]]:
    """Extract non-derivative open-market / award transactions from a Form 4 XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    owner = root.find(".//reportingOwner")
    owner_name = _text(owner, ".//rptOwnerName") or "Unknown"
    is_director = _bool_flag(owner, ".//isDirector")
    is_officer = _bool_flag(owner, ".//isOfficer")
    officer_title = _text(owner, ".//officerTitle")
    role = officer_title or ("Director" if is_director else ("Officer" if is_officer else "10% Owner"))

    out: list[dict[str, Any]] = []
    for tx in root.findall(".//nonDerivativeTable/nonDerivativeTransaction"):
        tx_date = _text(tx, ".//transactionDate/value")
        code = _text(tx, ".//transactionCoding/transactionCode").upper()
        shares = _float(_text(tx, ".//transactionAmounts/transactionShares/value"))
        price = _float(_text(tx, ".//transactionAmounts/transactionPricePerShare/value"))
        acq_disp = _text(tx, ".//transactionAmounts/transactionAcquiredDisposedCode/value").upper()
        if not tx_date or not code or shares is None:
            continue
        value = (shares * price) if (price is not None and price > 0) else None
        out.append(
            {
                "date": tx_date[:10],
                "insider": owner_name,
                "role": role,
                "code": code,
                "acq_disp": acq_disp,
                "shares": round(shares, 2),
                "price": round(price, 4) if price is not None else None,
                "value": round(value, 2) if value is not None else None,
                "accession": accession,
                "url": filing_url,
            }
        )
    return out


def fetch_sec_filings_and_insiders(
    ticker: str,
    *,
    max_filings: int = 15,
    max_form4: int = 8,
) -> dict[str, Any]:
    """Fetch recent core SEC filings + parsed Form 4 insider transactions."""
    symbol = ticker.upper().strip()
    client = get_shared_client(30.0)
    mapping = fetch_ticker_cik_map(client)
    cik = mapping.get(symbol)
    if not cik:
        return {
            "symbol": symbol,
            "cik": None,
            "filings": [],
            "insider_trades": [],
            "insider_summary": {
                "buy_count": 0,
                "sell_count": 0,
                "net_shares_purchased": 0.0,
                "net_value_purchased": 0.0,
                "cluster_buy": False,
            },
            "error": f"No SEC CIK found for {symbol}",
        }

    url = SUBMISSIONS_URL.format(cik=cik.zfill(10))
    resp = get_with_retry(client, url, headers=_headers("data.sec.gov"))
    resp.raise_for_status()
    data = resp.json()

    recent = (data.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    report_dates = recent.get("reportDate") or []
    accessions = recent.get("accessionNumber") or []
    primary_docs = recent.get("primaryDocument") or []
    descriptions = recent.get("primaryDocDescription") or []

    cik_int = str(int(cik))
    filings: list[dict[str, Any]] = []
    form4_candidates: list[tuple[str, str, str]] = []

    n = min(len(forms), len(dates), len(accessions), len(primary_docs))
    for i in range(n):
        form = str(forms[i] or "").strip()
        fdate = str(dates[i] or "")[:10]
        acc = str(accessions[i] or "").strip()
        doc = str(primary_docs[i] or "").strip()
        if not acc or not doc:
            continue
        acc_nodash = acc.replace("-", "")
        doc_url = f"{ARCHIVES_BASE}/{cik_int}/{acc_nodash}/{doc}"

        if form in CORE_FORMS and len(filings) < max_filings:
            rdate = str(report_dates[i] or "")[:10] if i < len(report_dates) else ""
            desc = str(descriptions[i] or "") if i < len(descriptions) else ""
            filings.append(
                {
                    "form": form,
                    "filing_date": fdate,
                    "report_date": rdate or None,
                    "description": desc or form,
                    "accession": acc,
                    "url": doc_url,
                }
            )
        elif form in ("4", "4/A") and len(form4_candidates) < max_form4:
            raw_doc = _strip_xsl_prefix(doc)
            if raw_doc.lower().endswith(".xml"):
                raw_url = f"{ARCHIVES_BASE}/{cik_int}/{acc_nodash}/{raw_doc}"
                form4_candidates.append((acc, raw_url, doc_url))

    insider_trades: list[dict[str, Any]] = []
    for idx, (acc, raw_url, html_url) in enumerate(form4_candidates):
        if idx > 0:
            time.sleep(0.12)
        try:
            r4 = get_with_retry(client, raw_url, headers=_headers("www.sec.gov"))
            if r4.status_code == 200 and r4.text:
                insider_trades.extend(
                    parse_form4_xml(r4.text, filing_url=html_url, accession=acc)
                )
        except httpx.HTTPError:
            continue

    insider_trades.sort(key=lambda x: x.get("date", ""), reverse=True)

    # Summarize open-market buys (P) vs sales (S)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")
    buys_90d = [t for t in insider_trades if t["code"] == "P" and t["date"] >= cutoff]
    sells_90d = [t for t in insider_trades if t["code"] == "S" and t["date"] >= cutoff]
    buy_insiders = {t["insider"] for t in buys_90d}
    net_shares = sum(t["shares"] for t in buys_90d) - sum(t["shares"] for t in sells_90d)
    net_value = sum(t["value"] or 0.0 for t in buys_90d) - sum(
        t["value"] or 0.0 for t in sells_90d
    )

    return {
        "symbol": symbol,
        "cik": cik.zfill(10),
        "entity_name": data.get("name"),
        "filings": filings,
        "insider_trades": insider_trades[:30],
        "insider_summary": {
            "window_days": 90,
            "buy_count": len(buys_90d),
            "sell_count": len(sells_90d),
            "distinct_buyers": len(buy_insiders),
            "net_shares_purchased": round(net_shares, 2),
            "net_value_purchased": round(net_value, 2),
            "cluster_buy": len(buy_insiders) >= 2,
        },
        "disclaimer": (
            "Filings and Form 4 insider transactions are sourced from SEC EDGAR. "
            "Code P = open-market purchase; S = open-market sale; A/M = grant/exercise."
        ),
    }
