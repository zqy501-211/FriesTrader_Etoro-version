# Phase A: screen and write theses (Claude, no orders)

1. Read `risk_rules.json` fresh. Read the real and demo portfolios with the eToro
   connector (`get-my-portfolio-summary`, `get-my-positions-and-orders`, both
   accounts).
2. Universe: every held stock (both accounts) + the "Potential to invest" and
   "My Watchlist" watchlists, stocks and plain UCITS ETFs only (instrumentTypeID 5 or 6,
   no leveraged, inverse, volatility or crypto ETFs, no US-listed ETFs: an EU
   account gets those only as CFDs). Drop everything else. At most ~12 names per cycle.
3. For each candidate fetch, in one batch where possible:
   - `get-instruments-overview` (bid, ask, eligibility)
   - `/api/v1/market-data/instruments?instrumentIds=...` (instrumentTypeID, stocksIndustryID, instrumentDisplayName -> "name" in market.json; ETFs need it)
   - `/api/v1/market-data/instruments/{id}/history/candles/asc/OneWeek/41`
   Save to `data/market.json` (format in `etoro_trader/snapshot.py`).
4. Research each candidate with web search (recent results, guidance, news, next
   earnings date). Separate facts from opinions. Write one line per symbol to
   `pending_proposals.jsonl` (overwrite the file):
   `date, symbol, direction (long | hold | avoid | exit_existing), conviction
   (high | medium | low), thesis, invalidation, risk_flags, thesis_price (ask),
   pct_below_52wk_high, next_earnings_date, sources, new_fact_date (exits only)`.
   Conviction rubric: high = durable moat, net cash or low debt, growing
   earnings, no open red flags; medium = good business with one open question;
   low = anything else. Every held stock gets a thesis.
5. Never place, modify or cancel any order. Never edit `risk_rules.json`.
