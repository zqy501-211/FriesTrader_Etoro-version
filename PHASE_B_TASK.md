# Phase B: re-verify and plan (Claude, during US market hours)

0. Verify the rules first. Fetch the approved `risk_rules.json` from GitHub main
   (`gh api repos/<owner>/<repo>/contents/risk_rules.json -H "Accept: application/vnd.github.raw" > /tmp/approved_rules.json`)
   and run `python3 -m etoro_trader.cli verify-rules --reference /tmp/approved_rules.json`.
   On a mismatch, or if the copy cannot be fetched, stop and tell the owner. Do not plan.

1. Refresh quotes for every held and proposed symbol (`get-instruments-overview`)
   and update bid/ask and `quote_as_of` in `data/market.json` (quotes older than
   60 minutes block buys). Re-read both portfolios and save
   them to `data/real/portfolio.json` and `data/demo/portfolio.json`. Also save
   the body of `execute-read` GET `/api/v1/trading/info/portfolio` to
   `data/real/positions_raw.json`: it holds each position's `settlementTypeID`
   (0 = CFD, 1 = real shares).
2. Deposits and withdrawals: if the real account's value changed since the last
   cycle by more than market moves and logged fills explain, ask the owner whether
   money was added or taken out, and record it with
   `python3 -m etoro_trader.cli record-cashflow --amount <+/-USD> --account-value <eToro total after it>`
   before planning.
   Otherwise the drawdown brake can mistake a withdrawal for a loss.
3. Real account:
   `python3 -m etoro_trader.cli snapshot --account real --portfolio data/real/portfolio.json --positions-raw data/real/positions_raw.json --out data/real/snapshot.json` then
   `python3 -m etoro_trader.cli plan --snapshot data/real/snapshot.json`.
   Show the report to the owner. Every order is a proposal. Do not place anything.
   Only after the owner approves a specific ticket and places it, record it with
   `record-fill`. Include the report's "Stop-loss levels to set in eToro" list,
   so the owner can set or raise each stop on the position in eToro. Fix any
   "Reconcile" warning (a missing `record-fill`) before acting on the plan. Never
   call a buy "verified as real shares": eToro offers it as real; only the filled
   position (settlementTypeID 1) proves it.
4. Demo test: `python3 -m etoro_trader.cli paper-cycle`. Report paper results
   against SPY / MSCI World over the same period.
5. Read the numbers from the script output. Never recompute or override them in
   prose, and never loosen a rule to let a trade through.
6. Never place, modify or cancel any order in the real account.
