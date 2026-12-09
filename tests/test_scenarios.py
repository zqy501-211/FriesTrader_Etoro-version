"""Scenario tests: run the weekly planner + paper broker through synthetic markets.

These do not prove the strategy is good. They document how the rules interact
(stop-loss, drawdown brake, 30-day re-entry lock, 40-week trend filter) in a
V-shaped crash, a long bear market and a sideways market, against simply
holding the same positions. See docs/review-2-response.md, finding 7.
"""
import json
import unittest
from datetime import date, timedelta
from pathlib import Path

from etoro_trader import engine, paper, snapshot

RULES = json.loads((Path(__file__).resolve().parent.parent / "risk_rules.json").read_text())
N_STOCKS = 6
START = date(2025, 1, 6)


def warmup(n=60, start=70.0, end=100.0):
    return [start * (end / start) ** (i / (n - 1)) for i in range(n)]


def wiggle(i, k):
    # small deterministic per-stock noise so the six names are not identical
    return 1 + 0.01 * (((i * 7 + k * 3) % 5) - 2) / 2


def run(path, weeks_after=0):
    """path: weekly price multipliers applied after warm-up (1.0 = 100)."""
    base = warmup() + [100.0 * m for m in path] + [100.0 * path[-1]] * weeks_after
    ledger = {"cash": 10000.0, "positions": {}}
    log, history = [], {f"S{k}": [] for k in range(N_STOCKS)}
    first_buy = {}
    stats = {"stop_outs": 0, "trades": 0, "fees": 0.0, "max_dd_nav": 0.0}
    peak_nav = None
    for i, p0 in enumerate(base):
        day = START + timedelta(weeks=i)
        as_of = f"{day.isoformat()}T15:30:00Z"
        market = {"as_of": as_of, "instruments": {}}
        for k in range(N_STOCKS):
            sym = f"S{k}"
            px = round(p0 * wiggle(i, k), 4)
            history[sym].append([day.isoformat(), px])
            market["instruments"][sym] = {
                "instrument_id": 100 + k, "type_id": 5, "industry_id": 10 + k, "bid": px,
                "ask": round(px * 1.001, 4), "allow_open": True, "min_exposure": 10,
                "allowed_leverages_long": [1], "long_x1_settlement": "real", "quote_as_of": as_of,
                "weekly": list(history[sym][-41:]), "next_earnings_date": None, "name": sym}
        if i < 41:  # need 40 weeks of history before the trend filter can pass
            continue
        snap = snapshot.from_ledger(ledger, market)
        proposals = [{"symbol": f"S{k}", "date": day.isoformat(), "direction": "long", "conviction": "high",
                      "thesis": "t", "invalidation": "i", "risk_flags": [], "sources": ["s"],
                      "thesis_price": market["instruments"][f"S{k}"]["ask"],
                      "fundamentals": {"revenue_growth": 1, "fcf_margin": 1, "net_debt_to_ebitda": 1,
                                       "roic": 1, "valuation": "v"},
                      "scenarios": {"bull": {"price": 1}, "base": {"price": 1}, "bear": {"price": 1}}}
                     for k in range(N_STOCKS)]
        plan = engine.plan_cycle(snap, proposals, RULES, log, day)
        log.append({"account": "paper", "stage": "cycle", "date": day.isoformat(), "total_value": snap["total_value"],
                    "positions": {p["symbol"]: p["units"] for p in snap["positions"]}})
        fills = paper.apply_plan(ledger, plan, market["instruments"], RULES)
        for f in fills:
            log.append({"account": "paper", "stage": "fill", "date": day.isoformat(), **f})
            stats["trades"] += 1
            stats["fees"] += f["fee_usd"]
            stats["stop_outs"] += f["reason"] == "stop_loss"
            if f["side"] == "buy" and f["symbol"] not in first_buy:
                first_buy[f["symbol"]] = (f["units"], f["amount_usd"] + f["fee_usd"])
        nav = snapshot.from_ledger(ledger, market)["total_value"]
        peak_nav = nav if peak_nav is None else max(peak_nav, nav)
        stats["max_dd_nav"] = max(stats["max_dd_nav"], 1 - nav / peak_nav)
    final = snapshot.from_ledger(ledger, market)["total_value"]
    # benchmark: buy the same first lots and never trade again
    spent = sum(c for _, c in first_buy.values())
    hold = 10000.0 - spent + sum(u * market["instruments"][s]["bid"] for s, (u, _) in first_buy.items())
    return final, hold, stats


class Scenarios(unittest.TestCase):
    def test_v_shaped_crash_and_fast_recovery(self):
        path = [1.0] * 6 + [0.9, 0.8, 0.75] + [0.8, 0.88, 0.95, 1.0, 1.05, 1.08, 1.1, 1.12] + [1.12] * 4
        final, hold, st = run(path)
        # Documented trade-off: stops sell near the low, the re-entry lock and trend filter
        # keep the money out during the rebound, so the rules lag simply holding.
        self.assertGreater(st["stop_outs"], 0)
        self.assertLess(final, hold)

    def test_prolonged_bear_market(self):
        path = [1.0] * 6 + [1.0 - 0.01 * w for w in range(1, 41)]  # -40% over 40 weeks
        final, hold, st = run(path)
        # Stops plus the no-buy brake cap the loss well below holding.
        self.assertGreater(final, hold)
        self.assertLess(st["max_dd_nav"], 0.15)

    def test_sideways_market_does_not_churn(self):
        path = [1.0] * 6 + [1.0 + 0.08 * ((-1) ** w) * (w % 3) / 2 for w in range(30)]
        final, hold, st = run(path)
        # +-8% swings: at most one stop-out, little churn, close to holding
        self.assertLessEqual(st["stop_outs"], 1)
        self.assertLess(st["fees"], 0.005 * 10000)  # fees under 0.5% of the account
        self.assertGreater(final, hold * 0.97)


if __name__ == "__main__":
    unittest.main()
