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

## How it works

The assistant runs as **two phases, once a week**. Research uses Monday's
closing data, and the proposals use fresh prices just after Tuesday's US open,
so trades are never based on a stale price. Once a week is deliberate: it
keeps turnover and fees low on a 2-5 year horizon.

```mermaid
graph TD
    ET[eToro connector, read-only] -- portfolios, quotes, weekly candles --> A[Phase A: Screen and thesis]
    WEB[Web research] --> A
    A -- one thesis per stock or ETF --> P[pending_proposals.jsonl]
    P --> B[Phase B: Re-verify and plan]
    RR[risk_rules.json] -- limits --> S[etoro_trader/*.py, deterministic risk math]
    ET -- fresh prices at the open --> B
    S -- orders, rejections, warnings --> B
    B -- real account --> T[Order tickets for the owner to approve and place by hand]
    B -- demo account --> PL[Paper ledger: simulated fills incl. spread and fees]
    B -- every decision --> L[decision_log.jsonl, append-only]
```

Only one step involves judgment: the Phase A thesis. Its conviction level is a label from a fixed rubric, not a calibrated probability of success. Every filter, size, stop
and fee check comes from a deterministic Python script. Same inputs, same numbers.

**Phase A: screen and write a thesis** (Monday ~22:22 Amsterdam, after the US
close; spec `PHASE_A_TASK.md`). Places no orders.

1. **Universe.** Every holding in the real and demo accounts, plus the eToro
   watchlists. Only stocks and the owner-approved broad index UCITS ETFs (S&P 500, MSCI World, FTSE All-World) pass. Leveraged, inverse,
   volatility and crypto ETFs, US-listed ETFs (an EU account gets those only as
   CFDs), crypto, indices, commodities and CFDs are dropped.
2. **Data.** For each name the eToro connector gives the live bid/ask, the
   instrument type and industry, and about 41 weeks of weekly closes.
3. **Thesis.** Claude researches each name on the web and writes one line to
   `pending_proposals.jsonl`. Each line has a `direction` (`long` / `hold` /
   `avoid` / `exit_existing`), a `conviction` (`high` / `medium` / `low`, set by
   a fixed rubric), the thesis, what would prove it wrong, `risk_flags`, the
   price at the time, and sources.

**Phase B: re-verify and plan** (Tuesday ~15:35 Amsterdam, just after the US
open; spec `PHASE_B_TASK.md`).

1. **Refresh.** New quotes and the current portfolios from eToro.
2. **Hard-rule check on holdings.** Anything that breaks the hard rules is
   proposed for sale (for example a leveraged ETF or a leveraged position).
3. **Risk sells first.**
   - *Stop-loss:* 3x the weekly volatility, held between 10% and 20%. It is
     measured from the average cost, and trails from the highest weekly close
     once the position is up 20%.
   - *Take-profit:* sell 25% at +50% and another 25% at +100%, within the
     30-day turnover budget (a take-profit sale is cut or skipped once it is used).
   - *Concentration trim:* a stock above 13.5% of the account is trimmed back
     to 12%. A broad ETF above 28% is trimmed back to 25%.
   - *Thesis exit:* if Phase A says the case is broken.
   - *Drawdown brake:* at -10% from the account's peak there are no new buys.
     At -15% cash is raised to 50%. The drawdown is measured on a unitized NAV
     (as funds do): a deposit or withdrawal, recorded with `record-cashflow`,
     buys or redeems units at that moment's price, so moving money never looks
     like a gain or a loss.
4. **Buy gate.** A candidate is skipped this week if the spread is over 1%,
   the price has run more than 3% above the thesis price, it trades below its
   40-week average or more than 10% above its 10-week average, earnings are
   due within 7 days, or it was sold in the last 30 days.
5. **Rank and size.** Candidates are ranked by conviction, then fewer risk
   flags, then distance below their 52-week high. Size targets: high
   conviction 10%, medium 7% for a stock; a broad UCITS ETF can be a core holding of 20% (high) or 10% (medium). Each buy is limited by the 12% cap, the 5% cash
   floor, 15% of the account per week, 30% per industry (pending buy orders
   count), 8 holdings, 2 new positions per week, and 25% discretionary turnover
   per 30 days (pending buys in new names take a slot). Buys are paid only from cash already in the account: money from
   a sale proposed in the same week is not spent until the sale has filled, and
   the buy fee is kept on top of the 5% cash floor.
6. **Fees.** Every order shows eToro's commission, as eToro's order screen
   showed it: EUR 1.62 (about $1.77) to open a stock and EUR 1.05 (about
   $1.14) to close it, $0 for ETFs. The smallest stock trade is $100. A buy is
   skipped if fees plus spread would cost more than 3% of it, which in practice
   means stock buys of about $110 or more. A small trim is skipped if its fee
   would be more than 3% of what it brings in. Stop-loss sales always go ahead.
7. **Missing data blocks, it never passes.** A buy is skipped if eToro gives
   no leverage information, no valid bid/ask, a quote older than 60 minutes,
   or does not offer long x1 as real shares (`settlementType` from eToro's
   eligibility check), or if the thesis has no valid date, fundamentals, bull/
   base/bear prices, invalidation or sources. Non-finite or negative numbers
   stop the run. If any holding lacks price data, its stop-loss cannot be
   checked, so the whole cycle proposes no buys until the data is fetched. A
   symbol with a sell/close order already pending in eToro gets no new order.
8. **Final hard-rule check.** `validate_order()` re-checks every order: long
   only, x1 leverage, allowed instrument, fully funded including the fee. Any
   order that fails is dropped.
9. **Output.**
   - **Real account:** a report of order tickets. **Nothing is placed.** The
     owner approves each ticket and places it in eToro by hand. Placed trades
     are then logged with `record-fill`, so that stops, re-entry locks and
     turnover limits know about them. The report also lists a **stop-loss
     price for each holding**, for the owner to set on the position in eToro,
     so eToro itself sells if the price falls between the weekly checks.
   - **Demo account:** the same plan is filled in a local paper ledger at
     bid/ask with fees subtracted, to test the rules without real money.

Some weeks it proposes nothing. That is expected: cash is a position too.

**Example.** A $1,000 account. A stock has high conviction and passes every
gate, so its target is 10%, which is $100. Opening and closing cost about
$2.91, plus spread, so more than 3% of $100: the buy is skipped and the reason
is logged. In a $2,000 account the same target is $200, the costs are about
1.6%, and the buy is proposed. Small accounts therefore buy few new stocks;
fees would eat too much of the return.

## Hard rules (in code, not only in config)

Stocks and owner-approved broad index UCITS ETFs only (eToro instrumentTypeID 5 and 6, `hard_rules.allowed_etfs`; no leveraged,
inverse, volatility or crypto ETFs, no crypto, indices, commodities, CFDs,
options, futures), long only, leverage x1, every buy fully funded by cash,
no `.RTH` extended-hours variants. Each held position's eToro
`settlementTypeID` is checked (0 = CFD, 1 = real shares); anything not held as
real shares is proposed for sale. `rules.validate_order()` re-checks each order
and drops any that breaks these, and loosening `risk_rules.json` cannot unlock them.

## Current limits (risk_rules.json)

| Rule | Value |
|---|---|
| Cash target / floor | 5-10% / 5% |
| Max per stock / per ETF | 12% (trim above 13.5%) / 25% (trim above 28%) |
| Target size (high / medium conviction) | stock 10% / 7%; broad UCITS ETF 20% / 10% |
| Target size | high conviction 10%, medium 7%, low 0% |
| Max stocks / per industry | 8 / 30% |
| New positions per cycle / cash deployed per cycle | 2 / 15% of account |
| Fees | stock ~$1.77 (EUR 1.62) to open, ~$1.14 (EUR 1.05) to close; ETFs $0; min stock trade $100; skip buys whose round-trip cost is over 3% and trims whose fee is over 3% |
| Discretionary turnover | 25% of account per rolling 30 days |
| Stop-loss | 3x weekly volatility, clamped 10-20%; trails from the high after +20% |
| Take-profit | sell 25% at +50%, another 25% at +100%; capped by the 30-day turnover budget |
| Small-account sizing | a new high-conviction stock may round up to the smallest size whose fees fit the 3% limit (~$108-115), never past 12% or any budget |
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
python3 -m etoro_trader.cli record-cashflow --amount -200 --account-value 800   # + deposit, - withdrawal
python3 -m etoro_trader.cli verify-rules --reference approved_rules.json        # rules unchanged vs GitHub main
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
