"""Apify Store Actor entrypoint with Pay-Per-Event (PPE) charging."""
from __future__ import annotations

import asyncio

from apify import Actor

from sec_client import (
    build_user_agent,
    fetch_company_profile,
    load_ticker_map,
    resolve_cik,
    search_efts,
)


async def _safe_charge(event_name: str, count: int = 1) -> None:
    """Charge PPE events safely (no-op when run locally outside PPE)."""
    if count <= 0:
        return
    try:
        await Actor.charge(event_name=event_name, count=count)
    except Exception as exc:  # pragma: no cover - local env compatibility
        Actor.log.debug(f"Skipping charge({event_name}, {count}): {exc}")


async def main() -> None:
    async with Actor:
        inp = await Actor.get_input() or {}
        mode = str(inp.get("mode", "company")).strip().lower()
        form_types = inp.get("formTypes") or ["10-K", "10-Q", "8-K"]
        include_markdown = bool(inp.get("includeMarkdownSummary", True))
        user_agent = build_user_agent(str(inp.get("contactEmail", "")))

        await _safe_charge("actor-start", 1)

        if mode == "search":
            query = str(inp.get("searchQuery", "")).strip()
            if not query:
                raise ValueError("searchQuery is required when mode is 'search'.")
            max_results = max(1, min(100, int(inp.get("maxSearchResults", 20))))
            Actor.log.info(f"Running SEC EFTS search for query={query!r}, max={max_results}")
            hits = search_efts(
                query=query,
                form_types=form_types,
                max_results=max_results,
                include_markdown=include_markdown,
                user_agent=user_agent,
            )
            if hits:
                await Actor.push_data(hits)
                await _safe_charge("filing-record", len(hits))
            Actor.log.info(f"Pushed {len(hits)} SEC search hits.")
            return

        tickers = inp.get("tickers") or ["AAPL"]
        max_filings = max(1, min(50, int(inp.get("maxFilingsPerCompany", 10))))
        include_financials = bool(inp.get("includeFinancials", True))

        Actor.log.info(f"Loading SEC ticker directory for {len(tickers)} identifier(s)...")
        ticker_map = load_ticker_map(user_agent)

        pushed = 0
        for raw_id in tickers:
            ident = str(raw_id).strip()
            if not ident:
                continue
            meta = resolve_cik(ident, ticker_map)
            if not meta:
                Actor.log.warning(f"Could not resolve ticker/CIK: {ident}")
                continue
            try:
                profile = fetch_company_profile(
                    cik10=meta["cik10"],
                    ticker_hint=meta["ticker"],
                    form_types=form_types,
                    max_filings=max_filings,
                    include_financials=include_financials,
                    include_markdown=include_markdown,
                    user_agent=user_agent,
                )
            except Exception as exc:
                Actor.log.error(f"Failed fetching {ident} (CIK {meta['cik10']}): {exc}")
                continue

            await Actor.push_data(profile)
            await _safe_charge("company-profile", 1)
            pushed += 1
            Actor.log.info(
                f"Pushed {profile['company_name']} ({profile['ticker']}) "
                f"with {profile['recent_filings_count']} filings."
            )

        Actor.log.info(f"Completed SEC company run: {pushed}/{len(tickers)} profiles pushed.")


if __name__ == "__main__":
    asyncio.run(main())
