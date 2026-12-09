# FriesTrader, eToro version (rule-based, conservative)

> Based on [FriesTrader](https://github.com/YizhiSong/FriesTrader) by Yizhi Song
> (MIT License, see LICENSE). The original targets Robinhood's Agentic Trading MCP
> and trades autonomously. This fork is rewritten for eToro and never places orders.

A small, auditable portfolio assistant for a personal eToro account. It keeps the original's core ideas (deterministic
risk scripts, a screen/thesis phase, a re-verify phase, an append-only log), but
rebuilt for eToro and for a very conservative, 2-5 year, low-turnover profile.

## What it can and cannot do

- **It never places orders.** The eToro connector Claude uses is read-only (no
  trading scopes, no write tool). So:
  - **Real account: proposal only.** Each cycle produces order tickets. Nothing
    happens until you approve a ticket and place it yourself in eToro. The code
    refuses to simulate or execute a `real` plan.
  - **Demo (virtual) account: paper trading.** The demo portfolio is copied once
    into `paper_ledger.json`, and plans are filled there at live bid/ask. You can
    also place the same tickets by hand in the eToro virtual portfolio if you want
    the demo account itself to follow along.
- Python cannot call the eToro connector; Claude fetches the data each cycle
  and saves it to `data/`, then runs the scripts.

## Hard rules (in code, not only in config)

Stocks and plain ETFs only (eToro instrumentTypeID 5 and 6; no leveraged,
inverse, volatility or crypto ETFs, no crypto, indices, commodities, CFDs,
options, futures), long only, leverage x1, every buy fully funded by cash,
no `.RTH` extended-hours variants. `rules.validate_order()` re-checks each order
and drops any that breaks these, and loosening `risk_rules.json` cannot unlock them.

## Conservative profile (risk_rules.json)

| Rule | Value |
|---|---|
| Cash target / floor | 5-10% / 5% |
| Max per stock / per ETF | 12% (trim above 13.5%) / 25% (trim above 28%) |
| Target size | high conviction 10%, medium 7%, low 0% |
| Max stocks / per industry | 8 / 30% |
| New positions per cycle / cash deployed per cycle | 2 / 15% of account |
| Fees | $2 per stock order to open and $2 to close (ETFs $0); min stock trade $100; skip buys whose round-trip cost is over 5% and trims whose fee is over 5% |
| Discretionary turnover | 25% of account per rolling 30 days |
| Stop-loss | 3x weekly volatility, clamped 10-20%; trails from the high after +20% |
| Take-profit | sell 25% at +50%, another 25% at +100% |
| Portfolio drawdown | -10% from peak: no buys. -15%: raise cash to 50% |
| Buy gates | spread <= 1%, price <= 3% above thesis price, above 40-week average, <= 10% above 10-week average, no earnings within 7 days, no re-buy within 30 days of a sale |

## Setup

1. Copy this repo, keep it private if it will hold your logs, and set `profile.owner` in `risk_rules.json`.
2. Connect the eToro connector to Claude (OAuth). Read access to your real and demo accounts is enough.
3. Your own account data (`data/`, `out/`, `paper_ledger.json`, `decision_log.jsonl`,
   `pending_proposals.jsonl`) is git-ignored so it stays out of the repo.

## Layout

```
risk_rules.json          hard limits (only you edit this)
pending_proposals.jsonl  Phase A theses (overwritten each Phase A)
decision_log.jsonl       append-only log of every cycle, order, rejection, fill
paper_ledger.json        demo paper portfolio
data/market.json         quotes, instrument type, weekly closes (from Claude)
data/{real,demo}/        raw portfolio files and snapshots (from Claude)
out/                     latest plan_*.json and report_*.md
etoro_trader/            rules.py (risk math), engine.py (planner),
                         paper.py (paper broker), snapshot.py, cli.py
tests/                   python3 -m unittest discover -s tests
PHASE_A_TASK.md          screen + thesis instructions for Claude
PHASE_B_TASK.md          re-verify + plan instructions for Claude
```

## Commands (Python 3.10+, stdlib only)

```
python3 -m etoro_trader.cli snapshot --account real --portfolio data/real/portfolio.json --out data/real/snapshot.json
python3 -m etoro_trader.cli plan --snapshot data/real/snapshot.json          # real: tickets only
python3 -m etoro_trader.cli seed-paper --demo-snapshot data/demo/snapshot.json  # once
python3 -m etoro_trader.cli paper-cycle                                       # demo paper trading
python3 -m etoro_trader.cli record-fill --symbol TSM --side sell --units 0.449 --price 341.15 --reason concentration_trim
```

One cycle per account per day (`--force` overrides). After you place an approved
real trade, record it with `record-fill` so stops, re-entry locks and turnover
limits know about it.

## Limits to keep in mind

- Thesis quality is the weak link: it is news-based judgment and cannot be
  backtested honestly. The rules, not the thesis, are the safety mechanism.
- Weekly candles from eToro start ~41 weeks back, so trailing highs for older
  positions only see that window.
- Prices outside US market hours (15:30-22:00 Amsterdam) have wide spreads; run
  Phase B during market hours.
- Earnings dates are not in the eToro API; Phase A must look them up.
- Not financial advice. You decide every real trade.
