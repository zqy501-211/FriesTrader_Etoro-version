# Response to the second independent review (2026-12-09)

Each finding is classified as **confirmed defect**, **potential weakness**,
**investment-policy preference** or **API limitation**, with the code evidence
behind it. Line references are to commit `5c25646` (before these fixes).

Numbers use the current rules: stock commission $1.77 to open and $1.14 to close
(EUR 1.62 / EUR 1.05 from the owner's order screen), a 3% round-trip cost limit,
and a ~$1,000 account.

| # | Finding | Classification | Action |
|---|---------|----------------|--------|
| 1 | Sizing vs fees in a small account | Confirmed conflict (policy fix needed) | Owner approved option (a), done |
| 2 | Real shares not verified before a buy | Confirmed weakness. The API *can* verify it, so this is not an API limit | Fixed |
| 3 | Drawdown adjusted in dollars, not units | Confirmed weakness | Fixed (unitized NAV) |
| 4 | Incomplete numerical validation | Partly confirmed defect | Fixed |
| 5a | Pending new buys not in the position count | Confirmed defect | Fixed |
| 5b | Discretionary sells not capped by turnover | Policy preference (partly disagree) | Owner approved capping take-profit only, done |
| 5c | Duplicate sell while a close order is pending | Confirmed defect | Fixed |
| 5d | Fills not reconciled with the log | Potential weakness | Fixed (warning) |
| 6 | Defensive cash counts gross, not net, proceeds | Confirmed defect | Fixed |
| 7 | Rule interactions untested | Potential weakness | Scenario tests added, findings below |
| 8 | Research quality | Potential weakness | Phase A spec and proposal checks tightened |
| 9 | ETF quality (thematic, synthetic) | Potential weakness (policy) | Owner approved an ETF allowlist, done |
| 10 | Tests and security | Partly confirmed | Fixed where code can help; limits stated |

## 1. Position sizing vs trading costs: confirmed

`rules.round_trip_cost_pct()` = (1.77 + 1.14) / amount + spread. With a 3% limit:

- A $100 buy passes only if the spread is ≤ 0.09% (3% − 2.91%).
- At a 0.3% spread, the smallest eligible buy is 2.91 / (0.03 − 0.003) = **$107.78**.
- Spreads seen on 2026-12-09: LLY 0.06%, MSFT 0.26%, META 0.28%, TXN 0.35%.
- The high-conviction target in a $1,000 account is 10% = $100. So almost no new
  stock buy can pass. Medium conviction (7% = $71) is also under the $100 minimum.

Nothing is silently relaxed today: the buys are rejected and logged. But in
practice the policy and the costs contradict each other.

**Options for the owner:**

- (a) **Round up to the smallest economic size, but only for high conviction and only within the
  12% cap.** All budgets still apply. In a $1,000 account that means a buy of
  about $108-$115 (10.8-11.5%). Medium conviction stays skipped.
- (b) **Keep as is.** In a small account, new money goes to UCITS ETFs (no
  commission) until the account is large enough (~$1,100+) for 10% to clear the
  cost limit.
- (c) **Raise the cost limit.** Not recommended.

## 2. Real shares before a buy: confirmed, and fixable

The reviewer assumed no pre-trade data exists. It does: `POST
/api/v2/trading/info/eligibility` (read-only) returns `leverageConfigs` with
the `settlementType` for each direction and leverage. On 2026-12-09:

| Instrument | Long x1 offered as |
|------------|--------------------|
| LLY, TXN | `real` |
| CSPX.L, SXR8.DE | `real` |
| SPY | `cfd` only |

**Fix:** market.json now carries `long_x1_settlement`. A buy is blocked unless
it is `real`. A missing value blocks the buy too (fail closed). Held positions
are still checked against `settlementTypeID`.

The eligibility shows what eToro *offers*, not what a specific order will
fill as. So every buy ticket also tells the owner to check, on the order
screen, that it is not marked CFD. The report never says "verified" for an
order that has not filled yet.

## 3. Drawdown and cash flows: confirmed weakness

The old code moved the high-water mark (HWM) by the same number of dollars as
each deposit or withdrawal.

Example: the HWM is $10,000, the value is $9,000 (a 10% drawdown), and the owner
withdraws $3,000.

- Dollar method: HWM $7,000, value $6,000, so the drawdown shows as **14.3%**.
- Correct: the investments lost 10% and still have, so **10%**.

**Fix:** the drawdown is now measured on a unitized NAV, the method funds use.

- `record-cashflow` now requires `--account-value`, the eToro value right after
  the flow.
- A deposit or withdrawal buys or redeems units at the NAV per unit of that
  moment. The drawdown is measured on NAV per unit.

## 4. Numerical validation: partly confirmed

Already in place: quotes must be finite and positive with ask ≥ bid, the
leverage information must exist, and thesis dates must be valid.

Missing before this fix:

- Account totals, cash, units and average costs were not checked when data was
  loaded.
- Fees in the config were not checked.
- Quote age was not checked.

**Fix:**

- `snapshot` rejects non-finite or negative totals, cash, units, prices and
  values, and malformed dates.
- `risk_rules.json` costs must be finite and ≥ 0.
- Each quote carries `quote_as_of`. A buy is skipped if its quote is older than
  `entry_gate.max_quote_age_minutes` (60).
- `validate_order()` re-checks every amount, unit count and fee.

## 5. Pending orders, turnover, duplicates, reconciliation

- **5a, confirmed:** `held_count` counted only filled positions, so a pending
  buy in a new name did not use up one of the 8 slots. **Fixed.**
- **5b, policy:**
  - Take-profit and rebalancing sells are counted in turnover but not capped.
  - Concentration trims and stop-losses are risk controls. Capping them would
    let risk grow just to save turnover, so I disagree with capping those.
  - Capping only the take-profit sells is the owner's call.
- **5c, confirmed:** a test cycle proposed selling a stock again while eToro
  already had a close order pending for it (`waitingForMarket`). **Fixed:**
  - No new order for a symbol that has a pending close or sell order.
  - A buy and a sell of the same symbol in one cycle remain impossible.
- **5d, potential:** fills logged by hand can drift from eToro. **Fixed:** the
  plan warns when the units logged since the last cycle don't match the change
  eToro shows.

## 6. Defensive cash: confirmed

The old loop did `need -= take`, using the *gross* amount it asked for. It did
this even when `add_sell()` dropped the sale (fee too high), and it ignored the
rounding of units and the commission.

**Fix:**

- `need` is recomputed from the cash after real net proceeds, after each sale.
- If the target can't be reached, the report says so and gives the shortfall
  in dollars.

## 7. How the rules interact: potential weakness

`tests/test_scenarios.py` runs the real planner and paper broker every week
on synthetic prices.

**Setup:**

- $10,000 account, six correlated stocks, all high conviction.
- 60 weeks of uptrend first, so the 40-week trend filter can pass.
- The comparison ("hold") buys the same first lots and never trades again.

| Scenario | Rules end value | Hold end value | Stop-outs | Worst NAV drawdown |
|----------|-----------------|----------------|-----------|--------------------|
| V-shaped crash (−25% in 3 weeks, +12% in 8) | $9,218 | $11,091 | 6 | 12.5% |
| Bear market (−40% over 40 weeks) | $9,314 | $8,235 | 6 | 11.6% |
| Sideways (±8% swings, 30 weeks) | $9,865 | $9,992 | 1 | 10.7% |

**What the numbers show:**

- **V-shaped crash: the rules end about 17% behind holding.**
  - The stops sell every stock near the low.
  - The −10% drawdown brake stops new buys.
  - The 30-day re-entry lock and the 40-week trend filter keep the money in
    cash while prices recover.
- **Bear market: the rules end about 13% ahead.** Stops plus the brake keep the
  drawdown near 12% while the market falls 40%.
- **Sideways market: about 1% behind holding.** There is one stop-out, and
  fees are under $20.

So stricter rules are not better everywhere. They buy protection in a long
decline and pay for it in a fast rebound. These are synthetic paths, not
history, so they show how the rules interact, not how often each case happens.

No rule was changed. Possible changes, all of them owner policy decisions:

- Let the re-entry lock end once the price is back above its 10-week average.
- Use the drawdown brake as an alert, not a sell proposal.
- Rely on broker-side stops only.

## 8. Research quality: potential weakness

The Phase A spec now requires, for every `long` thesis:

- Fundamentals with sources: revenue growth, free-cash-flow margin, net debt or
  EBITDA, ROIC, and forward P/E or FCF yield.
- A bull, base and bear case, each with a price.
- Invalidation conditions.
- Dated sources.

`entry_gate()` rejects a long proposal that is missing any of these (fail
closed). The conviction level is a label from a rubric. It is not a probability
of success, and the README says so.

## 9. ETF quality: potential weakness (policy)

A "UCITS" name is necessary, but it is not enough:

- A thematic UCITS ETF passes today.
- A synthetic (swap-based) one also passes, unless its name says "swap".

**Option:** allow only broad, physical index UCITS ETFs from an owner-approved
list, for example S&P 500, MSCI World and FTSE All-World. Overlap: an S&P 500
ETF already holds about 30% tech. This matters next to the tech stocks, but the
code does not yet look through an ETF to its holdings.

## 10. Testing and security

- **Read-only:**
  - The eToro connector has no write tool.
  - The token's scopes are read-only (checked with `get-my-profile-and-scopes`).
  - The code has no order-placing path.
  - Real plans are proposals only.
- **Rules cannot be changed by research:**
  - Phase A and Phase B must never edit `risk_rules.json`.
  - Phase B now compares the SHA-256 of the local `risk_rules.json` with the
    copy on GitHub `main`, and stops if they differ.
  - Limit: an agent that can push to GitHub could change both. Every change
    stays visible in the Git history.
- **Data leakage:**
  - `.gitignore` keeps all account data out of the public repo.
  - A test fails if a tracked file contains an account file name or a
    position id.
- **Regression tests:** there is one test for every defect above.

## Owner decisions (2026-12-09)

The owner approved all three policy changes, and they are now implemented.

1. **Round-up sizing.**
   - A *new* high-conviction position may round up to `rules.economic_min()`, the
     smallest buy whose fees fit the 3% limit.
   - It can never go past the 12% cap or any cash, deploy, turnover or industry
     budget.
   - Example: $1,000 account, 0.3% spread → the buy is $107.79. An $800 account
     → skipped, because the 12% cap is $96.
   - Config: `allocation.round_up_to_economic_size`.
2. **Take-profit sales count toward the 30-day turnover limit.**
   - They are cut to the budget that is left, or skipped if what is left is
     under the minimum order.
   - Stop-losses, hard-rule exits and concentration trims are not capped.
   - Config: `take_profit.cap_by_turnover`.
3. **ETF allowlist** (`hard_rules.allowed_etfs`).
   - Only broad, physically replicated index UCITS ETFs:
     - S&P 500: CSPX.L, SXR8.DE, VUSA.L, VUAA.L
     - MSCI World: IWDA.L, SWDA.L, EUNL.DE
     - FTSE All-World: VWRL.L, VWRA.L, VWCE.DE
   - Every other ETF is blocked. A held ETF that is not on the list is proposed
     for sale.
   - Looking through an ETF to its holdings is not implemented. An S&P 500 ETF
     is ~30% tech, so it adds to the tech exposure of the stock holdings.
