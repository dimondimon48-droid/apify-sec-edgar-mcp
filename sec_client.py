"""Pure-stdlib, rate-limited SEC EDGAR client optimized for AI agents & MCP tools."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_CONTACT = "contact@secedgar-research.org"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik10}.json"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"
EFTS_SEARCH_URL = "https://efts.sec.gov/LATEST/search-index"

# XBRL GAAP tag priority lists (most modern/common first)
FINANCIAL_TAGS: dict[str, tuple[list[str], str]] = {
    "revenue": (
        [
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
        ],
        "USD",
    ),
    "net_income": (["NetIncomeLoss", "ProfitLoss"], "USD"),
    "total_assets": (["Assets"], "USD"),
    "cash_and_equivalents": (
        [
            "CashAndCashEquivalentsAtCarryingValue",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        ],
        "USD",
    ),
    "long_term_debt": (
        ["LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"],
        "USD",
    ),
    "eps_diluted": (["EarningsPerShareDiluted"], "USD/shares"),
}

_last_request_ts = 0.0


def build_user_agent(contact_email: str = "") -> str:
    contact = (contact_email or "").strip() or os.environ.get("SEC_CONTACT_EMAIL", "").strip() or DEFAULT_CONTACT
    return f"SecEdgarMcpIntelligence/1.0 ({contact})"


def _http_get_json(url: str, user_agent: str, retries: int = 4) -> dict[str, Any]:
    """Rate-limited GET with exponential backoff for SEC 429/5xx compliance."""
    global _last_request_ts
    for attempt in range(retries):
        elapsed = time.monotonic() - _last_request_ts
        if elapsed < 0.22:
            time.sleep(0.22 - elapsed)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
        )
        _last_request_ts = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(0.8 * (2**attempt))
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries - 1:
                time.sleep(0.8 * (2**attempt))
                continue
            raise
    raise RuntimeError(f"Failed to fetch {url} after {retries} retries")


def load_ticker_map(user_agent: str) -> dict[str, dict[str, str]]:
    """Map uppercase ticker and zero-padded CIK10 to canonical SEC metadata."""
    raw = _http_get_json(TICKERS_URL, user_agent)
    mapping: dict[str, dict[str, str]] = {}
    for entry in raw.values():
        cik10 = str(entry["cik_str"]).zfill(10)
        ticker = str(entry["ticker"]).upper().strip()
        info = {
            "cik10": cik10,
            "ticker": ticker,
            "title": str(entry["title"]).strip(),
        }
        mapping[ticker] = info
        mapping[cik10] = info
        mapping[str(int(cik10))] = info
    return mapping


def resolve_cik(identifier: str, ticker_map: dict[str, dict[str, str]]) -> dict[str, str] | None:
    key = identifier.strip().upper()
    if not key:
        return None
    if key in ticker_map:
        return ticker_map[key]
    if key.isdigit():
        cik10 = key.zfill(10)
        return ticker_map.get(cik10, {"cik10": cik10, "ticker": "", "title": ""})
    return None


def _extract_latest_metric(
    us_gaap: dict[str, Any], tags: list[str], unit: str, allowed_forms: set[str]
) -> dict[str, Any] | None:
    candidates: list[tuple[str, str, int, dict[str, Any]]] = []
    for priority, tag in enumerate(tags):
        node = us_gaap.get(tag)
        if not node:
            continue
        entries = (node.get("units") or {}).get(unit) or []
        for row in entries:
            form = str(row.get("form", ""))
            if form not in allowed_forms:
                continue
            end_date = row.get("end") or ""
            filed = row.get("filed") or ""
            val = row.get("val")
            if val is None or not end_date:
                continue
            candidates.append(
                (
                    end_date,
                    filed,
                    -priority,
                    {
                        "tag": tag,
                        "value": val,
                        "unit": unit,
                        "end_date": end_date,
                        "filed": filed,
                        "form": form,
                        "fiscal_year": row.get("fy"),
                        "fiscal_period": row.get("fp"),
                    },
                )
            )
    if not candidates:
        return None
    candidates.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)
    return candidates[0][3]


def _parse_financials(companyfacts: dict[str, Any]) -> dict[str, Any]:
    us_gaap = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    annual: dict[str, Any] = {}
    latest_any: dict[str, Any] = {}
    for metric_name, (tags, unit) in FINANCIAL_TAGS.items():
        ann = _extract_latest_metric(us_gaap, tags, unit, {"10-K", "10-K/A", "20-F"})
        lat = _extract_latest_metric(us_gaap, tags, unit, {"10-K", "10-K/A", "10-Q", "10-Q/A", "20-F"})
        if ann is not None:
            annual[metric_name] = ann
        if lat is not None:
            latest_any[metric_name] = lat
    return {"latest_annual": annual, "latest_reported": latest_any}


def _fmt_money(metric: dict[str, Any] | None) -> str:
    if not metric:
        return "N/A"
    val = metric["value"]
    unit = metric.get("unit", "USD")
    if unit != "USD":
        return f"{val} {unit} ({metric.get('fiscal_period') or ''} {metric['end_date']})".strip()
    abs_v = abs(val)
    if abs_v >= 1e9:
        num = f"${val / 1e9:,.2f}B"
    elif abs_v >= 1e6:
        num = f"${val / 1e6:,.2f}M"
    else:
        num = f"${val:,.0f}"
    return f"{num} ({metric.get('form', '')} ending {metric['end_date']})"


def _build_company_markdown(profile: dict[str, Any]) -> str:
    lines = [
        f"## {profile['company_name']} ({profile.get('ticker') or 'N/A'}) — CIK `{profile['cik']}`",
        f"- **Sector (SIC):** {profile.get('sic_description') or 'N/A'} | **State:** {profile.get('state_of_incorporation') or 'N/A'}",
    ]
    fin = profile.get("financials") or {}
    ann = fin.get("latest_annual") or {}
    lat = fin.get("latest_reported") or {}
    if ann or lat:
        lines.append("- **Latest Annual / Balance Metrics:**")
        for key, label in (
            ("revenue", "Revenue"),
            ("net_income", "Net Income"),
            ("total_assets", "Total Assets"),
            ("cash_and_equivalents", "Cash & Equiv"),
            ("long_term_debt", "Long-Term Debt"),
            ("eps_diluted", "Diluted EPS"),
        ):
            m = ann.get(key) or lat.get(key)
            if m:
                lines.append(f"  - {label}: {_fmt_money(m)}")
    filings = profile.get("recent_filings") or []
    if filings:
        lines.append(f"- **Recent Filings ({len(filings)}):**")
        for f in filings[:8]:
            lines.append(
                f"  - `{f['form']}` ({f['filing_date']}) — {f.get('description') or f['primary_document']} — {f['document_url']}"
            )
    return "\n".join(lines)


def fetch_company_profile(
    cik10: str,
    ticker_hint: str = "",
    form_types: list[str] | None = None,
    max_filings: int = 10,
    include_financials: bool = True,
    include_markdown: bool = True,
    user_agent: str = "",
) -> dict[str, Any]:
    """Fetch normalized company metadata, recent filings, and optional XBRL financials."""
    ua = user_agent or build_user_agent()
    cik_num = int(cik10)
    sub = _http_get_json(SUBMISSIONS_URL.format(cik10=cik10), ua)

    wanted_forms = {f.strip().upper() for f in (form_types or []) if f.strip()}
    recent = (sub.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    report_dates = recent.get("reportDate") or []
    accessions = recent.get("accessionNumber") or []
    primary_docs = recent.get("primaryDocument") or []
    descriptions = recent.get("primaryDocDescription") or []

    filings_out: list[dict[str, Any]] = []
    for i, form in enumerate(forms):
        form_up = str(form).upper()
        if wanted_forms and form_up not in wanted_forms:
            continue
        acc = accessions[i] if i < len(accessions) else ""
        acc_nodash = acc.replace("-", "")
        doc = primary_docs[i] if i < len(primary_docs) else ""
        doc_url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_nodash}/{doc}"
            if acc_nodash and doc
            else f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_nodash}/"
        )
        filings_out.append(
            {
                "form": form,
                "filing_date": dates[i] if i < len(dates) else "",
                "report_date": report_dates[i] if i < len(report_dates) else "",
                "accession_number": acc,
                "primary_document": doc,
                "description": descriptions[i] if i < len(descriptions) else "",
                "document_url": doc_url,
            }
        )
        if len(filings_out) >= max_filings:
            break

    tickers_list = sub.get("tickers") or []
    profile: dict[str, Any] = {
        "record_type": "company_profile",
        "cik": cik10,
        "ticker": ticker_hint or (tickers_list[0] if tickers_list else ""),
        "tickers": tickers_list,
        "company_name": sub.get("name") or "",
        "sic": sub.get("sic") or "",
        "sic_description": sub.get("sicDescription") or "",
        "state_of_incorporation": sub.get("stateOfIncorporation") or "",
        "fiscal_year_end": sub.get("fiscalYearEnd") or "",
        "exchanges": sub.get("exchanges") or [],
        "recent_filings_count": len(filings_out),
        "recent_filings": filings_out,
        "source_url": f"https://www.sec.gov/edgar/browse/?CIK={cik10}",
    }

    if include_financials:
        facts = _http_get_json(COMPANYFACTS_URL.format(cik10=cik10), ua)
        profile["financials"] = _parse_financials(facts)

    if include_markdown:
        profile["markdown_summary"] = _build_company_markdown(profile)

    return profile


def search_efts(
    query: str,
    form_types: list[str] | None = None,
    max_results: int = 20,
    include_markdown: bool = True,
    user_agent: str = "",
) -> list[dict[str, Any]]:
    """Query SEC EFTS full-text filing search index and normalize hits."""
    ua = user_agent or build_user_agent()
    params: dict[str, str] = {"q": query.strip()}
    clean_forms = [f.strip().upper() for f in (form_types or []) if f.strip()]
    if clean_forms:
        params["forms"] = ",".join(clean_forms)

    url = f"{EFTS_SEARCH_URL}?{urllib.parse.urlencode(params)}"
    raw = _http_get_json(url, ua)
    hits = ((raw.get("hits") or {}).get("hits")) or []
    results: list[dict[str, Any]] = []

    for hit in hits[:max_results]:
        src = hit.get("_source") or {}
        ciks = src.get("ciks") or []
        cik10 = str(ciks[0]).zfill(10) if ciks else ""
        names = src.get("display_names") or []
        entity_name = str(names[0]) if names else ""
        hit_id = str(hit.get("_id") or "")
        # EFTS _id format is typically "<accession>:<filename>"
        if ":" in hit_id:
            acc, fname = hit_id.split(":", 1)
        else:
            acc, fname = hit_id, ""
        acc_nodash = acc.replace("-", "")
        cik_int = str(int(cik10)) if cik10.isdigit() else ""
        doc_url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{fname}"
            if cik_int and acc_nodash and fname
            else f"https://www.sec.gov/edgar/browse/?CIK={cik10}"
        )
        form = str(src.get("form") or "")
        file_date = str(src.get("file_date") or "")
        item: dict[str, Any] = {
            "record_type": "filing_search_hit",
            "query": query.strip(),
            "entity_name": entity_name,
            "cik": cik10,
            "form": form,
            "file_date": file_date,
            "accession_number": acc,
            "document_name": fname,
            "document_url": doc_url,
        }
        if include_markdown:
            item["markdown_summary"] = (
                f"**{entity_name}** — `{form}` filed `{file_date}` (CIK `{cik10}`) — {doc_url}"
            )
        results.append(item)

    return results


def _cli() -> int:
    parser = argparse.ArgumentParser(description="Live test CLI for SEC EDGAR MCP Intelligence.")
    parser.add_argument("--tickers", nargs="+", default=["AAPL", "NVDA"])
    parser.add_argument("--forms", nargs="+", default=["10-K", "10-Q", "8-K"])
    parser.add_argument("--max-filings", type=int, default=3)
    parser.add_argument("--search", type=str, default="")
    parser.add_argument("--max-results", type=int, default=5)
    parser.add_argument("--email", type=str, default="")
    args = parser.parse_args()

    ua = build_user_agent(args.email)
    if args.search:
        hits = search_efts(args.search, args.forms, args.max_results, True, ua)
        print(json.dumps({"mode": "search", "count": len(hits), "results": hits}, indent=2))
        return 0

    tmap = load_ticker_map(ua)
    profiles = []
    for sym in args.tickers:
        meta = resolve_cik(sym, tmap)
        if not meta:
            print(f"WARN: could not resolve {sym}", file=sys.stderr)
            continue
        prof = fetch_company_profile(
            meta["cik10"],
            meta["ticker"],
            args.forms,
            args.max_filings,
            True,
            True,
            ua,
        )
        profiles.append(prof)
    print(json.dumps({"mode": "company", "count": len(profiles), "profiles": profiles}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
