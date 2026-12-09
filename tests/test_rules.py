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
         "allowed_leverages_long": [1, 2, 5], "weekly": weekly(price), "next_earnings_date": None}
    d.update(kw)
    return d


def snap(cash, positions, market, account="paper"):
    total = cash + sum(p["value"] for p in positions)
    return {"account": account, "as_of": "t", "total_value": total, "cash_available": cash,
            "positions": positions, "pending_orders": [], "market": market}


def pos(sym, units, cost, price, **kw):
    d = {"symbol": sym, "instrument_id": 1, "units": units, "avg_open_rate": cost,
         "value": units * price, "leverage": 1, "direction": "long", "opened": "2026-01-01"}
    d.update(kw)
    return d


def prop(sym, conviction="high", price=None, **kw):
    d = {"symbol": sym, "date": "2026-12-08", "direction": "long", "conviction": conviction,
         "thesis": "t", "invalidation": "i", "risk_flags": [], "thesis_price": price}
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


if __name__ == "__main__":
    unittest.main()
