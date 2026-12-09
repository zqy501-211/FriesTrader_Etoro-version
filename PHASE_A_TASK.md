# Phase A: screen and write theses (Claude, no orders)

1. Read `risk_rules.json` fresh. Read the real and demo portfolios with the eToro
   connector (`get-my-portfolio-summary`, `get-my-positions-and-orders`, both
   accounts).
2. Universe: every held stock (both accounts) + the "Potential to invest" and
   "My Watchlist" watchlists, stocks and plain UCITS ETFs only (instrumentTypeID 5 or 6,
   no leveraged, inverse, volatility or crypto ETFs, no US-listed ETFs: an EU
   account gets those only as CFDs). Drop everything else. At most ~12 names per cycle.
3. For each candidate fetch, in one batch where possible:
   - `get-instruments-overview` (bid, ask, eligibility; quote.asOf -> "quote_as_of")
   - `execute-read` POST `/api/v2/trading/info/eligibility` with the instrument ids:
     the `settlementType` of the long x1 `leverageConfigs` entry -> "long_x1_settlement"
     (`real` or `cfd`). A buy is blocked unless it is `real`.
   - `/api/v1/market-data/instruments?instrumentIds=...` (instrumentTypeID, stocksIndustryID, instrumentDisplayName -> "name" in market.json; ETFs need it)
   - `/api/v1/market-data/instruments/{id}/history/candles/asc/OneWeek/41`
   Save to `data/market.json` (format in `etoro_trader/snapshot.py`).
4. Research each candidate with web search (recent results, guidance, news, next
   earnings date). Separate facts from opinions. Write one line per symbol to
   `pending_proposals.jsonl` (overwrite the file):
   `date, symbol, direction (long | hold | avoid | exit_existing), conviction
   (high | medium | low), thesis, invalidation, risk_flags, thesis_price (ask),
   pct_below_52wk_high, next_earnings_date, sources, new_fact_date (exits only)`.
   Every `long` line must also carry, or the code rejects the buy:
   - `fundamentals`: `revenue_growth`, `fcf_margin`, `net_debt_to_ebitda`, `roic`,
     `valuation` (forward P/E or FCF yield vs. its own history and peers), each
     taken from a filing or other primary source listed in `sources` (not needed
     for a broad index ETF);
   - `scenarios`: `bull`, `base`, `bear`, each with a 12-month `price` and one
     line of reasoning. The bear case must be written first and taken seriously;
   - `invalidation`: concrete, checkable conditions that would end the thesis;
   - `sources`: dated URLs. Facts and opinions are kept apart.
   Conviction rubric: high = durable moat, net cash or low debt, growing
   earnings, no open red flags, base case above the price; medium = good business
   with one open question; low = anything else. Conviction is a label from this
   rubric, not a probability of success. Every held stock gets a thesis.
5. Never place, modify or cancel any order. Never edit `risk_rules.json`.
