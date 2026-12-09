"""Paper broker for the demo test.

The eToro connector is read-only, so demo orders cannot be placed through it.
Instead the demo account is copied once into paper_ledger.json and plans are
filled there at the live bid (sells) and ask (buys), and the eToro commission
from risk_rules.json "costs" is subtracted from cash on every fill.
"""
from __future__ import annotations

from . import rules as R


def seed_ledger(demo_snapshot: dict) -> dict:
    if demo_snapshot["account"] != "demo":
        raise ValueError("paper ledger can only be seeded from the demo account")
    return {
        "seeded_from": f"eToro demo account, {demo_snapshot['as_of']}",
        "cash": round(demo_snapshot["cash_available"], 2),
        "positions": {p["symbol"]: {"instrument_id": p["instrument_id"], "units": p["units"],
                                    "avg_open_rate": p["avg_open_rate"], "opened": p.get("opened")}
                      for p in demo_snapshot["positions"]},
    }


def apply_plan(ledger: dict, plan: dict, market: dict, rules: dict) -> list[dict]:
    """Fill orders in the ledger. Returns fill records for the decision log."""
    if plan["account"] != "paper":
        raise PermissionError("refusing to execute a plan that is not for the paper account")
    fills = []
    orders = [o for o in plan["orders"] if o["side"] == "sell"] + \
             [o for o in plan["orders"] if o["side"] == "buy"]
    for o in orders:
        sym, inst = o["symbol"], market[o["symbol"]]
        pos = ledger["positions"].get(sym)
        held = pos["units"] if pos else 0.0
        R.validate_order(o, inst, ledger["cash"], held, rules)  # re-check at fill time
        if o["side"] == "sell":
            units = min(o["units"], held)
            proceeds = round(units * inst["bid"], 2)
            fee = R.commission(inst, rules, "sell")
            pos["units"] = round(held - units, 6)
            ledger["cash"] = round(ledger["cash"] + proceeds - fee, 2)
            ledger["fees_paid"] = round(ledger.get("fees_paid", 0) + fee, 2)
            closed = pos["units"] <= 1e-6
            if closed:
                del ledger["positions"][sym]
            fills.append({"symbol": sym, "side": "sell", "units": units, "price": inst["bid"],
                          "amount_usd": proceeds, "fee_usd": fee, "reason": o["reason"], "tier": o.get("tier"),
                          "closed_position": closed})
        else:
            amt = o["amount_usd"]
            units = R.floor_units(amt / inst["ask"])
            if pos:
                new_units = pos["units"] + units
                pos["avg_open_rate"] = round((pos["avg_open_rate"] * pos["units"] + amt) / new_units, 4)
                pos["units"] = round(new_units, 6)
            else:
                ledger["positions"][sym] = {"instrument_id": o["instrument_id"], "units": units,
                                            "avg_open_rate": inst["ask"], "opened": plan["date"]}
            fee = R.commission(inst, rules, "buy")
            ledger["cash"] = round(ledger["cash"] - amt - fee, 2)
            ledger["fees_paid"] = round(ledger.get("fees_paid", 0) + fee, 2)
            fills.append({"symbol": sym, "side": "buy", "units": units, "price": inst["ask"],
                          "amount_usd": amt, "fee_usd": fee, "reason": o["reason"], "closed_position": False})
    return fills
