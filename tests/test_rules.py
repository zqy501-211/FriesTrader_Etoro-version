import json
import unittest
from datetime import date
from pathlib import Path

from etoro_trader import engine, paper, rules as R

RULES = json.loads((Path(__file__).resolve().parent.parent / "risk_rules.json").read_text())
TODAY = date(2026, 12, 9)


def weekly(price, n=52, drift=0.003, wiggle=0.02):
    out, p = [], price / ((1 + drift) ** n)
    for i in range(n):
        p *= 1 + drift + (wiggle if i % 2 else -wiggle)
        out.append([f"2026-{1 + i // 5:02d}-{1 + (i % 5) * 5:02d}" if i < 60 else "2026-12-01", round(p, 4)])
    out[-1][1] = price
    return out


def inst(price, type_id=5, iid=1, industry=8, spread=0.001, **kw):
    d = {"instrument_id": iid, "type_id": type_id, "industry_id": industry,
         "bid": price, "ask": round(price * (1 + spread), 4), "allow_open": True, "min_exposure": 10,
         "allowed_leverages_long": [1, 2, 5], "weekly": weekly(price), "next_earnings_date": None,
         "long_x1_settlement": "real", "quote_as_of": "2026-12-09T15:00:00Z"}
    d.update(kw)
    return d


def snap(cash, positions, market, account="paper"):
    total = cash + sum(p["value"] for p in positions)
    return {"account": account, "as_of": "2026-12-09T15:30:00Z", "total_value": total, "cash_available": cash,
            "positions": positions, "pending_orders": [], "market": market}


def pos(sym, units, cost, price, **kw):
    d = {"symbol": sym, "instrument_id": 1, "units": units, "avg_open_rate": cost,
         "value": units * price, "leverage": 1, "direction": "long", "opened": "2026-01-01"}
    d.update(kw)
    return d


def prop(sym, conviction="high", price=None, **kw):
    d = {"symbol": sym, "date": "2026-12-08", "direction": "long", "conviction": conviction,
         "thesis": "t", "invalidation": "i", "risk_flags": [], "thesis_price": price,
         "sources": ["https://example.com/10-K"],
         "fundamentals": {"revenue_growth": 0.1, "fcf_margin": 0.2, "net_debt_to_ebitda": 0.5,
                          "roic": 0.15, "valuation": "forward P/E 20"},
         "scenarios": {"bull": {"price": 130}, "base": {"price": 110}, "bear": {"price": 80}}}
    d.update(kw)
    return d


class HardRules(unittest.TestCase):
    def test_plain_etf_ok_leveraged_inverse_crypto_not(self):
        self.assertFalse(R.instrument_eligibility("CSPX.L", inst(100, type_id=6, name="iShares Core S&P 500 UCITS ETF"), RULES))
        self.assertTrue(R.instrument_eligibility("SPY", inst(100, type_id=6, name="SPDR S&P 500 ETF"), RULES))  # US ETF = CFD in EU
        self.assertTrue(R.instrument_eligibility("TQQQ", inst(100, type_id=6, name="ProShares UltraPro QQQ"), RULES))
        self.assertTrue(R.instrument_eligibility("XYZ", inst(100, type_id=6, name="Direxion Daily Semis Bear 3X"), RULES))
        self.assertTrue(R.instrument_eligibility("IBIT", inst(100, type_id=6, name="iShares Bitcoin Trust"), RULES))
        self.assertTrue(R.instrument_eligibility("SPY", inst(100, type_id=6), RULES))  # unknown name -> blocked
        self.assertTrue(R.instrument_eligibility("BTC", inst(100, type_id=10), RULES))
        self.assertTrue(R.instrument_eligibility("NVDA.RTH", inst(100), RULES))
        self.assertFalse(R.instrument_eligibility("MSFT", inst(100), RULES))

    def test_config_cannot_allow_crypto(self):
        loose = json.loads(json.dumps(RULES))
        loose["hard_rules"]["allowed_instrument_type_ids"] = [5, 6, 10]
        self.assertTrue(R.instrument_eligibility("BTC", inst(100, type_id=10), loose))

    def test_validate_rejects_leverage_unfunded_short(self):
        i = inst(100)
        with self.assertRaises(R.HardRuleViolation):
            R.validate_order({"side": "buy", "symbol": "X", "amount_usd": 50, "leverage": 2}, i, 1000, 0, RULES)
        with self.assertRaises(R.HardRuleViolation):
            R.validate_order({"side": "buy", "symbol": "X", "amount_usd": 500}, i, 100, 0, RULES)
        with self.assertRaises(R.HardRuleViolation):
            R.validate_order({"side": "sell", "symbol": "X", "units": 2}, i, 0, 1, RULES)

    def test_held_plain_etf_kept_leveraged_exited(self):
        m = {"CSPX.L": inst(700, type_id=6, name="iShares Core S&P 500 UCITS ETF")}
        plan = engine.plan_cycle(snap(1000, [pos("CSPX.L", 0.3, 700, 700)], m), [], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])  # 17% < 28% ETF trim trigger
        m = {"TQQQ": inst(70, type_id=6, name="ProShares UltraPro QQQ")}
        plan = engine.plan_cycle(snap(1000, [pos("TQQQ", 3, 70, 70)], m), [], RULES, [], TODAY)
        self.assertEqual(plan["orders"][0]["reason"], "hard_rule_exit")

    def test_paper_refuses_real_plan(self):
        with self.assertRaises(PermissionError):
            paper.apply_plan({"cash": 0, "positions": {}}, {"account": "real", "orders": []}, {}, RULES)

    def test_seed_only_from_demo(self):
        with self.assertRaises(ValueError):
            paper.seed_ledger({"account": "real"})


class Risk(unittest.TestCase):
    def test_stop_loss_triggers(self):
        m = {"TSM": inst(340)}
        plan = engine.plan_cycle(snap(10000, [pos("TSM", 1, 417, 340)], m), [], RULES, [], TODAY)
        self.assertEqual([o["reason"] for o in plan["orders"]], ["stop_loss"])

    def test_concentration_trim(self):
        m = {"A": inst(100)}
        # 20 units * 100 = 2000 of 10000 = 20% -> trim to 12%
        plan = engine.plan_cycle(snap(8000, [pos("A", 20, 100, 100)], m), [], RULES, [], TODAY)
        o = plan["orders"][0]
        self.assertEqual(o["reason"], "concentration_trim")
        self.assertAlmostEqual(o["units"], 8, places=3)

    def test_small_drift_not_trimmed(self):
        m = {"A": inst(100)}
        plan = engine.plan_cycle(snap(8700, [pos("A", 13, 100, 100)], m), [], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])

    def test_take_profit_fires_once(self):
        m = {"A": inst(160)}
        s = snap(20000, [pos("A", 5, 100, 160)], m)
        plan = engine.plan_cycle(s, [], RULES, [], TODAY)
        self.assertEqual([o["reason"] for o in plan["orders"]], ["take_profit"])
        log = [{"account": "paper", "stage": "fill", "symbol": "A", "side": "sell", "date": "2026-12-01",
                "reason": "take_profit", "tier": 0, "amount_usd": 200}]
        plan2 = engine.plan_cycle(s, [], RULES, log, TODAY)
        self.assertEqual(plan2["orders"], [])


class Buying(unittest.TestCase):
    def test_buys_respect_cash_floor_and_cycle_limits(self):
        m = {s: inst(100, iid=i, industry=i) for i, s in enumerate("ABCD")}
        plan = engine.plan_cycle(snap(10000, [], m), [prop(s, price=100) for s in "ABCD"], RULES, [], TODAY)
        buys = [o for o in plan["orders"] if o["side"] == "buy"]
        self.assertEqual(len(buys), 2)  # max_new_positions_per_cycle
        self.assertLessEqual(sum(o["amount_usd"] for o in buys), 1500 + 1e-6)  # 15% deploy budget
        self.assertGreaterEqual(plan["cash_pct_after"], RULES["allocation"]["cash_floor_pct"])

    def test_no_buy_below_cash_floor(self):
        m = {"A": inst(100, iid=1), "B": inst(100, iid=2, industry=9)}
        plan = engine.plan_cycle(snap(400, [pos("A", 96, 100, 100, instrument_id=1)], m),
                                 [prop("B", price=100)], RULES, [], TODAY)
        self.assertFalse([o for o in plan["orders"] if o["side"] == "buy"])

    def test_drawdown_halts_buys(self):
        m = {"B": inst(100)}
        log = [{"account": "paper", "stage": "cycle", "total_value": 11500}]
        plan = engine.plan_cycle(snap(10000, [], m), [prop("B", price=100)], RULES, log, TODAY)
        self.assertEqual(plan["status"], "halt_new_buys")
        self.assertEqual(plan["orders"], [])

    def test_entry_gate_gap_spread_earnings(self):
        p = prop("A", price=90)
        self.assertTrue(any("price_gap" in r for r in R.entry_gate("A", inst(100), p, TODAY, None, RULES)))
        self.assertTrue(any("spread" in r for r in R.entry_gate("A", inst(100, spread=0.04), prop("A"), TODAY, None, RULES)))
        e = inst(100, next_earnings_date="2026-12-12")
        self.assertTrue(any("earnings" in r for r in R.entry_gate("A", e, prop("A"), TODAY, None, RULES)))
        self.assertIn("reentry_lock", R.entry_gate("A", inst(100), prop("A"), TODAY, date(2026, 12, 1), RULES))

    def test_pending_order_counts_toward_cap(self):
        m = {"A": inst(100)}
        s = snap(10000, [pos("A", 5, 100, 100)], m)
        s["pending_orders"] = [{"symbol": "A", "side": "buy", "amount": 800, "type": "mit"}]
        plan = engine.plan_cycle(s, [prop("A", price=100)], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])  # 500 held + 800 pending already above 10% target

    def test_fees_counted_and_small_buys_skipped(self):
        m = {"A": inst(100)}
        plan = engine.plan_cycle(snap(10000, [], m), [prop("A", price=100)], RULES, [], TODAY)
        o = plan["orders"][0]
        self.assertEqual(o["est_fee_usd"], RULES["costs"]["stock_commission_open_usd"])
        self.assertAlmostEqual(plan["cash_after"], 10000 - o["amount_usd"] - o["est_fee_usd"], places=2)
        # $80 target on a $1,000 account is below the $100 stock minimum
        plan = engine.plan_cycle(snap(1000, [], m), [prop("A", "medium", 100)], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])

    def test_tiny_trim_skipped_for_fees(self):
        m = {"A": inst(100)}
        # 14 of 100 = 14% > 13.5% trigger; trim of $2 would be eaten by the fee
        plan = engine.plan_cycle(snap(86, [pos("A", 0.14, 100, 100)], m), [], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])
        self.assertIn("fee", plan["rejected"][0]["reason"])

    def test_paper_fill_charges_fee(self):
        m = {"A": inst(100)}
        ledger = {"cash": 1000.0, "positions": {}}
        plan = {"account": "paper", "date": "2026-12-09", "orders": [
            {"side": "buy", "symbol": "A", "instrument_id": 1, "amount_usd": 200.0, "est_fee_usd": 1.77, "reason": "new_position"}]}
        paper.apply_plan(ledger, plan, m, RULES)
        self.assertAlmostEqual(ledger["cash"], 1000 - 200 - RULES["costs"]["stock_commission_open_usd"])

    def test_low_conviction_never_bought(self):
        m = {"A": inst(100)}
        plan = engine.plan_cycle(snap(10000, [], m), [prop("A", "low", 100)], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])


class ReviewFixes(unittest.TestCase):
    """Fixes from the December 2026 outside review."""

    def test_missing_leverage_info_blocks_buy(self):
        self.assertIn("leverage_info_missing (fail closed)",
                      R.instrument_eligibility("A", inst(100, allowed_leverages_long=None), RULES))

    def test_missing_or_bad_thesis_date_blocks_buy(self):
        for d in (None, "", "not-a-date", "2027-01-01"):
            why = R.entry_gate("A", inst(100), prop("A", price=100, date=d), TODAY, None, RULES)
            self.assertTrue(any("thesis_date" in w for w in why), (d, why))

    def test_bad_quote_blocks_buy(self):
        for b, a in ((0, 1), (-1, 1), (float("nan"), 1), (101, 100)):
            why = R.entry_gate("A", inst(100, bid=b, ask=a), prop("A", price=100), TODAY, None, RULES)
            self.assertIn("no_valid_live_quote", why)

    def test_held_without_data_blocks_all_buys(self):
        m = {"B": inst(100)}
        plan = engine.plan_cycle(snap(10000, [pos("A", 10, 100, 100)], m), [prop("B", price=100)], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])
        self.assertEqual(plan["data_gaps"], ["A"])

    def test_buys_do_not_use_unfilled_sale_proceeds(self):
        # A is 30% of the account and gets trimmed; cash is only 5%, so B cannot be bought from
        # the trim proceeds in the same cycle.
        m = {"A": inst(100, iid=1, industry=1), "B": inst(100, iid=2, industry=2)}
        s = snap(500, [pos("A", 30, 100, 100), pos("C", 65, 100, 100, instrument_id=3)],
                 dict(m, C=inst(100, iid=3, industry=3)))
        plan = engine.plan_cycle(s, [prop("B", price=100)], RULES, [], TODAY)
        self.assertTrue(any(o["side"] == "sell" for o in plan["orders"]))
        self.assertFalse(any(o["side"] == "buy" for o in plan["orders"]))

    def test_cash_floor_keeps_room_for_fee(self):
        m = {"B": inst(100, iid=99, industry=20)}
        held = []
        for i in range(7):
            sym = f"H{i}"
            m[sym] = inst(100, iid=10 + i, industry=10 + i)
            held.append(pos(sym, 9000 / 7 / 100, 100, 100, instrument_id=10 + i))
        plan = engine.plan_cycle(snap(1000, held, m), [prop("B", price=100)], RULES, [], TODAY)
        buys = [o for o in plan["orders"] if o["side"] == "buy"]
        self.assertEqual(len(buys), 1, plan["rejected"])
        spent = buys[0]["amount_usd"] + buys[0]["est_fee_usd"]
        self.assertAlmostEqual(1000 - spent, RULES["allocation"]["cash_floor_pct"] * 10000, places=2)

    def test_pending_buys_count_toward_industry(self):
        m = {"A": inst(100, iid=1, industry=8), "B": inst(100, iid=2, industry=8)}
        s = snap(7500, [pos("A", 10, 100, 100)], m)
        s["pending_orders"] = [{"symbol": "Z", "side": "buy", "amount": 2000, "leverage": 1}]
        s["market"]["Z"] = inst(100, iid=9, industry=8)
        plan = engine.plan_cycle(s, [prop("B", price=100)], RULES, [], TODAY)
        # 1000 held + 2000 pending = 3000 = the 30% industry cap on 8500 -> nothing left
        self.assertFalse(any(o["side"] == "buy" for o in plan["orders"]))

    def test_withdrawal_is_not_a_loss(self):
        m = {"B": inst(100)}
        log = [{"account": "paper", "stage": "cycle", "total_value": 12500},
               {"account": "paper", "stage": "cash_flow", "amount_usd": -2500}]
        plan = engine.plan_cycle(snap(10000, [], m), [prop("B", price=100)], RULES, log, TODAY)
        self.assertEqual(plan["status"], "ok")
        self.assertAlmostEqual(plan["drawdown_from_hwm"], 0.0)

    def test_stop_levels_listed(self):
        m = {"A": inst(100)}
        plan = engine.plan_cycle(snap(9000, [pos("A", 10, 100, 100)], m), [], RULES, [], TODAY)
        self.assertEqual([x["symbol"] for x in plan["stop_levels"]], ["A"])
        self.assertLess(plan["stop_levels"][0]["stop_price"], 100)


    def test_cfd_holding_is_exited(self):
        m = {"A": inst(100)}
        plan = engine.plan_cycle(snap(9000, [pos("A", 10, 100, 100, settlement_types=[0])], m), [], RULES, [], TODAY)
        self.assertEqual(plan["orders"][0]["reason"], "hard_rule_exit")
        plan = engine.plan_cycle(snap(9000, [pos("A", 10, 100, 100, settlement_types=[1])], m), [], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])

    def test_settlement_parsed_from_raw_portfolio(self):
        from etoro_trader import snapshot
        raw = {"clientPortfolio": {"positions": [
            {"instrumentID": 3000, "settlementTypeID": 0}, {"instrumentID": 3000, "settlementTypeID": 0},
            {"instrumentID": 1003, "settlementTypeID": 1}]}}
        self.assertEqual(snapshot.settlement_by_instrument(raw), {3000: [0], 1003: [1]})


    def test_broad_ucits_etf_sized_as_core(self):
        m = {"CSPX.L": inst(100, type_id=6, name="iShares Core S&P 500 UCITS ETF")}
        self.assertEqual(R.target_pct(m["CSPX.L"], "high", RULES), RULES["allocation"]["target_etf_position_pct"]["high"])
        self.assertEqual(R.target_pct(inst(100), "high", RULES), RULES["allocation"]["target_position_pct"]["high"])


class SecondReviewRegressions(unittest.TestCase):
    """One test per defect confirmed in docs/review-2-response.md."""

    def test_buy_needs_real_settlement_offer(self):
        self.assertIn("long_x1_offered_as_cfd_not_real_shares",
                      R.instrument_eligibility("SPY", inst(100, long_x1_settlement="cfd"), RULES))
        self.assertTrue(any("settlement_unknown" in r for r in
                            R.instrument_eligibility("A", inst(100, long_x1_settlement=None), RULES)))

    def test_stale_or_missing_quote_time_blocks_buy(self):
        now = R.parse_ts("2026-12-09T15:30:00Z")
        old = R.entry_gate("A", inst(100, quote_as_of="2026-12-09T13:00:00Z"), prop("A", price=100), TODAY, None, RULES, now)
        self.assertTrue(any(r.startswith("quote_stale") for r in old))
        none = R.entry_gate("A", inst(100, quote_as_of=None), prop("A", price=100), TODAY, None, RULES, now)
        self.assertTrue(any("quote_time_missing" in r for r in none))

    def test_incomplete_research_blocks_buy(self):
        now = R.parse_ts("2026-12-09T15:30:00Z")
        for k in ("sources", "fundamentals", "scenarios", "invalidation"):
            why = R.entry_gate("A", inst(100), prop("A", price=100, **{k: None}), TODAY, None, RULES, now)
            self.assertTrue(any("thesis_incomplete" in r for r in why), k)
        etf = inst(100, type_id=6, name="iShares Core S&P 500 UCITS ETF")
        why = R.entry_gate("CSPX.L", etf, prop("CSPX.L", price=100, fundamentals=None), TODAY, None, RULES, now)
        self.assertFalse(any("thesis_incomplete" in r for r in why))  # ETFs need no company fundamentals

    def test_bad_numbers_rejected_at_input_and_order(self):
        for bad in ({"total_value": float("nan")}, {"total_value": -5}, {"cash_available": float("inf")},
                    {"as_of": "yesterday"}):
            s = snap(1000, [], {"A": inst(100)}); s.update(bad)
            with self.assertRaises(ValueError):
                engine.plan_cycle(s, [], RULES, [], TODAY)
        s = snap(1000, [pos("A", -1, 100, 100)], {"A": inst(100)})
        with self.assertRaises(ValueError):
            engine.plan_cycle(s, [], RULES, [], TODAY)
        s = snap(1000, [pos("A", 1, 100, 100, opened="12/01/2026")], {"A": inst(100)})
        with self.assertRaises(ValueError):
            engine.plan_cycle(s, [], RULES, [], TODAY)
        neg = json.loads(json.dumps(RULES)); neg["costs"]["stock_commission_open_usd"] = -1
        with self.assertRaises(ValueError):
            engine.plan_cycle(snap(1000, [], {"A": inst(100)}), [], neg, [], TODAY)
        with self.assertRaises(R.HardRuleViolation):
            R.validate_order({"side": "buy", "symbol": "A", "amount_usd": float("nan")}, inst(100), 1000, 0, RULES)

    def test_unitized_nav_withdrawal_in_drawdown(self):
        # peak 10,000, value 9,000 (-10%), then 3,000 withdrawn -> 6,000. Still -10%, not -14.3%.
        log = [{"account": "paper", "stage": "cycle", "total_value": 10000},
               {"account": "paper", "stage": "cycle", "total_value": 9000},
               {"account": "paper", "stage": "cash_flow", "amount_usd": -3000, "account_value": 6000}]
        plan = engine.plan_cycle(snap(6000, [], {"A": inst(100)}), [], RULES, log, TODAY)
        self.assertAlmostEqual(plan["drawdown_from_hwm"], 0.10, places=4)

    def test_unitized_nav_deposit_does_not_hide_loss(self):
        log = [{"account": "paper", "stage": "cycle", "total_value": 10000},
               {"account": "paper", "stage": "cycle", "total_value": 8800},
               {"account": "paper", "stage": "cash_flow", "amount_usd": 5000, "account_value": 13800}]
        plan = engine.plan_cycle(snap(13800, [], {"A": inst(100)}), [], RULES, log, TODAY)
        self.assertAlmostEqual(plan["drawdown_from_hwm"], 0.12, places=4)
        self.assertEqual(plan["status"], "halt_new_buys")

    def test_pending_new_buys_use_position_slots(self):
        m = {f"H{i}": inst(100, iid=10 + i, industry=10 + i) for i in range(7)}
        m["Z"] = inst(100, iid=50, industry=50); m["B"] = inst(100, iid=51, industry=51)
        held = [pos(f"H{i}", 5, 100, 100, instrument_id=10 + i) for i in range(7)]
        s = snap(6500, held, m)
        s["pending_orders"] = [{"symbol": "Z", "side": "buy", "amount": 100, "leverage": 1}]
        plan = engine.plan_cycle(s, [prop("B", price=100)], RULES, [], TODAY)
        self.assertIn({"symbol": "B", "side": "buy", "reason": "max_positions"}, plan["rejected"])

    def test_no_duplicate_sell_while_close_pending(self):
        m = {"A": inst(70)}
        s = snap(9000, [pos("A", 10, 100, 70)], m)  # -30%: stop-loss would fire
        s["pending_orders"] = [{"symbol": "A", "side": "sell", "amount": 0, "leverage": 1}]
        plan = engine.plan_cycle(s, [prop("A", price=70)], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])
        self.assertTrue(any("already pending" in r["reason"] for r in plan["rejected"]))

    def test_defensive_cash_uses_net_proceeds(self):
        # cash 1% of 10,000; one big holding over target: sell enough that NET cash reaches the 5% floor
        m = {"A": inst(100, iid=1, industry=1)}
        plan = engine.plan_cycle(snap(100, [pos("A", 99, 100, 100)], m), [], RULES, [], TODAY)
        self.assertGreaterEqual(plan["cash_after"], RULES["allocation"]["cash_floor_pct"] * 10000 - 1)

    def test_defensive_shortfall_reported(self):
        # all holdings at/below target: floor cannot be restored -> explicit warning with the dollar gap
        m = {f"H{i}": inst(100, iid=10 + i, industry=10 + i) for i in range(10)}
        held = [pos(f"H{i}", 0.99, 100, 100, instrument_id=10 + i) for i in range(10)]  # 9.9% each
        s = snap(10, held, m)
        props_ = [prop(f"H{i}", conviction="high", price=100) for i in range(10)]
        plan = engine.plan_cycle(s, props_, RULES, [], TODAY)
        self.assertTrue(any(w.startswith("Cash target NOT reached") for w in plan["warnings"]))

    def test_reconcile_warns_on_unlogged_fill(self):
        log = [{"account": "paper", "stage": "cycle", "total_value": 1000, "positions": {"A": 5.0}}]
        plan = engine.plan_cycle(snap(800, [pos("A", 2.0, 100, 100)], {"A": inst(100)}), [], RULES, log, TODAY)
        self.assertTrue(any(w.startswith("Reconcile A") for w in plan["warnings"]))
        log.append({"account": "paper", "stage": "fill", "symbol": "A", "side": "sell", "units": 3.0,
                    "date": "2026-12-09", "reason": "concentration_trim"})
        plan = engine.plan_cycle(snap(800, [pos("A", 2.0, 100, 100)], {"A": inst(100)}), [], RULES, log, TODAY)
        self.assertFalse(any(w.startswith("Reconcile") for w in plan["warnings"]))


class Security(unittest.TestCase):
    ROOT = Path(__file__).resolve().parent.parent

    def tracked(self):
        import subprocess
        try:
            out = subprocess.run(["git", "ls-files"], cwd=self.ROOT, capture_output=True, text=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        return [l for l in out.splitlines() if l]

    def test_no_account_data_tracked(self):
        for f in self.tracked():
            self.assertFalse(f.startswith(("data/", "out/")) or f.endswith(".jsonl") or "ledger" in f, f)

    def test_no_position_or_order_ids_in_tracked_files(self):
        import re
        for f in self.tracked():
            if f.startswith("tests/") or not f.endswith((".py", ".md", ".json")):
                continue
            text = (self.ROOT / f).read_text(errors="ignore")
            self.assertIsNone(re.search(r"(?<![\d.])\d{10}(?![\d.])", text), f)

    def test_verify_rules_detects_change(self):
        import tempfile
        from etoro_trader import cli
        with tempfile.TemporaryDirectory() as d:
            ref = Path(d) / "ref.json"
            changed = json.loads(json.dumps(RULES)); changed["profile"]["owner"] = "someone"
            ref.write_text(json.dumps(changed))
            cli.main(["--rules", str(self.ROOT / "risk_rules.json"), "verify-rules", "--reference", str(ref)])  # owner ignored
            changed["allocation"]["max_position_pct"] = 0.5
            ref.write_text(json.dumps(changed))
            with self.assertRaises(SystemExit):
                cli.main(["--rules", str(self.ROOT / "risk_rules.json"), "verify-rules", "--reference", str(ref)])

    def test_code_has_no_order_or_network_path(self):
        for f in (self.ROOT / "etoro_trader").glob("*.py"):
            text = f.read_text()
            for banned in ("import requests", "urllib", "http.client", "socket", "place_order", "open_position"):
                self.assertNotIn(banned, text, f"{f.name}: {banned}")


class ApprovedPolicyChanges(unittest.TestCase):
    """Owner-approved 2026-12-09: economic round-up, take-profit turnover cap, ETF allowlist."""

    def test_small_account_high_conviction_rounds_up(self):
        m = {"A": inst(100, spread=0.003)}
        plan = engine.plan_cycle(snap(1000, [], m), [prop("A", price=100.3)], RULES, [], TODAY)
        buys = [o for o in plan["orders"] if o["side"] == "buy"]
        self.assertEqual(len(buys), 1, plan["rejected"])
        econ = R.economic_min(m["A"], RULES)
        self.assertAlmostEqual(econ, 107.79, delta=0.05)  # 2.91 / (3% - 0.3%), rounded up
        self.assertAlmostEqual(buys[0]["amount_usd"], econ, places=2)
        self.assertLessEqual(buys[0]["amount_usd"], RULES["allocation"]["max_position_pct"] * 1000)
        self.assertLessEqual(buys[0]["round_trip_cost_pct"], RULES["costs"]["max_round_trip_cost_pct"])

    def test_medium_conviction_not_rounded_up(self):
        m = {"A": inst(100, spread=0.003)}
        plan = engine.plan_cycle(snap(1000, [], m), [prop("A", conviction="medium", price=100.3)], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])

    def test_round_up_never_breaks_cap(self):
        # $800 account: cap 12% = $96 < economic minimum -> skipped, not rounded past the cap
        m = {"A": inst(100, spread=0.003)}
        plan = engine.plan_cycle(snap(800, [], m), [prop("A", price=100.3)], RULES, [], TODAY)
        self.assertEqual(plan["orders"], [])

    def test_take_profit_capped_by_turnover(self):
        m = {"A": inst(200)}
        log = [{"account": "paper", "stage": "fill", "symbol": "X", "side": "buy", "units": 1,
                "amount_usd": 2450, "date": "2026-12-01", "reason": "new_position"}]
        plan = engine.plan_cycle(snap(9000, [pos("A", 5, 100, 200)], m), [], RULES, log, TODAY)
        tp = [o for o in plan["orders"] if o["reason"] == "take_profit"]
        self.assertEqual(tp, [])  # 2,450 of the 2,500 budget used: $50 < $100 minimum
        self.assertTrue(any("turnover budget used" in r["reason"] for r in plan["rejected"]))

    def test_etf_allowlist(self):
        ok = inst(100, type_id=6, name="iShares Core MSCI World UCITS ETF")
        self.assertFalse(R.instrument_eligibility("IWDA.L", ok, RULES))
        themed = inst(100, type_id=6, name="iShares Global Clean Energy UCITS ETF")
        self.assertTrue(any("approved_list" in r for r in R.instrument_eligibility("INRG.L", themed, RULES)))


if __name__ == "__main__":
    unittest.main()
