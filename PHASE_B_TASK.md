# Phase B: re-verify and plan (Claude, during US market hours)

1. Refresh quotes for every held and proposed symbol (`get-instruments-overview`)
   and update bid/ask in `data/market.json`. Re-read both portfolios and save
   them to `data/real/portfolio.json` and `data/demo/portfolio.json`.
2. Real account:
   `python3 -m etoro_trader.cli snapshot --account real ...` then
   `python3 -m etoro_trader.cli plan --snapshot data/real/snapshot.json`.
   Show the report to the owner. Every order is a proposal. Do not place anything.
   Only after the owner approves a specific ticket and places it, record it with
   `record-fill`.
3. Demo test: `python3 -m etoro_trader.cli paper-cycle`. Report paper results
   against SPY / MSCI World over the same period.
4. Read the numbers from the script output. Never recompute or override them in
   prose, and never loosen a rule to let a trade through.
5. Never place, modify or cancel any order in the real account.
