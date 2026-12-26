# SEC EDGAR Filings, Financials & Search (MCP-Ready)

Fast, lightweight (`128 MB` RAM, **zero browser / zero proxies**) Python Actor that turns raw US **SEC EDGAR** JSON/XBRL feeds into clean, normalized financial metrics, direct filing URLs, full-text EFTS search hits, and compact Markdown summaries ready for **AI agents & MCP** (Claude, Cursor, LangGraph, CrewAI, n8n).

## Why Use This Instead of Raw SEC JSON?
- Raw SEC `companyfacts` JSON files are **10–25 MB** per company — blowing out LLM context windows.
- This Actor extracts only the **latest annual & latest reported metrics** (`revenue`, `net_income`, `total_assets`, `cash_and_equivalents`, `long_term_debt`, `eps_diluted`) with fiscal period, form, and end date.
- Automatically resolves **stock tickers → 10-digit CIKs**, filters filings by form (`10-K`, `10-Q`, `8-K`, `4`, `D`, `S-1`, etc.), builds direct clickable `sec.gov/Archives/...` URLs, and handles SEC rate limiting (`HTTP 429`) with exponential backoff.

## Modes
1. **`company` (default):** Fetch company metadata + normalized XBRL financials + recent filings for one or more tickers/CIKs.
2. **`search`:** Full-text keyword search across SEC EDGAR filings using the official **EFTS** search index.

## Example Input (Company Mode)
```json
{
  "mode": "company",
  "tickers": ["AAPL", "NVDA"],
  "formTypes": ["10-K", "10-Q", "8-K"],
  "maxFilingsPerCompany": 10,
  "includeFinancials": true,
  "includeMarkdownSummary": true
}
```

## Example Input (Search Mode)
```json
{
  "mode": "search",
  "searchQuery": "artificial intelligence",
  "formTypes": ["10-K", "8-K"],
  "maxSearchResults": 20
}
```

## Transparent Pay-Per-Event (PPE) Pricing
| Event | Price | When Charged |
| --- | --- | --- |
| `actor-start` | `$0.001` | Once per run |
| `company-profile` | `$0.01` | Per successfully resolved company profile (+ normalized XBRL financials) |
| `filing-record` | `$0.002` | Per filing returned in `search` mode |

Failed lookups are **never** charged.

## Data Compliance
Uses official public US SEC EDGAR endpoints (`data.sec.gov`, `www.sec.gov/files/company_tickers.json`, `efts.sec.gov`) with polite rate-limiting and a compliant `User-Agent` header.
