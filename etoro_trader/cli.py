"""Command line entry point. Run `python3 -m etoro_trader.cli --help`."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from . import engine, paper, snapshot

ROOT = Path(__file__).resolve().parent.parent


def load(p):
    return json.loads(Path(p).read_text())


def dump(obj, p):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, indent=2) + "\n")


def read_jsonl(p):
    p = Path(p)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def append_log(entries, p):
    """Append-only decision log. Never rewrites earlier lines."""
    with open(p, "a") as f:
        for e in entries:
            f.write(json.dumps(e, sort_keys=True) + "\n")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def report_md(plan: dict) -> str:
    acct = {"real": "REAL account (proposal only)", "paper": "Demo paper ledger"}.get(plan["account"], plan["account"])
    L = [f"# Cycle {plan['date']}: {acct}", "",
         f"Value ${plan['total_value']:,.2f}. Cash {plan['cash_pct_before']:.1%} now, "
         f"{plan['cash_pct_after']:.1%} after this plan (target 5-10%).",
         f"Drawdown from high-water mark {plan['drawdown_from_hwm']:.1%} (status: {plan['status']}).", ""]
    L.append("## Orders")
    if not plan["orders"]:
        L.append("None this cycle.")
    for i, o in enumerate(plan["orders"], 1):
        if o["side"] == "sell":
            L.append(f"{i}. SELL {o['symbol']} {o['units']} units (~${o['amount_usd']:,.2f} at {o['est_price']}, "
                     f"fee ~${o.get('est_fee_usd', 0):.2f}), reason {o['reason']}: {o['detail']}")
        else:
            L.append(f"{i}. BUY {o['symbol']} ${o['amount_usd']:,.2f} (~{o['est_units']} units at {o['est_price']}, "
                     f"fee ~${o.get('est_fee_usd', 0):.2f}, round-trip cost {o.get('round_trip_cost_pct', 0):.1%}), "
                     f"x1 leverage, {o['reason']}: {o['detail']}")
            if o.get("thesis"):
                L.append(f"   Thesis: {o['thesis']}")
            if o.get("invalidation"):
                L.append(f"   Wrong if: {o['invalidation']}")
            L.append("   Before you press Open: check eToro's order screen says x1 and is NOT marked CFD. "
                     "eToro offers this as real shares, but only the filled position proves it.")
    if plan["orders"]:
        L.append(f"Estimated eToro fees for these orders: ${plan.get('est_fees_usd', 0):.2f}.")
    if plan["account"] == "real" and plan["orders"]:
        L += ["", "Nothing has been placed. Each order needs your explicit approval, and you place it in eToro yourself."]
    L += ["", "## Held positions"]
    for c in plan["holding_checks"]:
        if "stop" in c:
            s = c["stop"]
            L.append(f"- {c['symbol']}: weight {c['weight']:.1%}, gain {c['gain']:+.1%}, stop {s['stop_price']} "
                     f"({s['stop_pct']:.0%} below {s['reference']}){' TRIGGERED' if s['triggered'] else ''}")
        else:
            L.append(f"- {c['symbol']}: hard-rule problem {', '.join(c['hard_rule'])}")
    if plan.get("stop_levels"):
        L += ["", "## Stop-loss levels to set in eToro",
              "Set these on each position in eToro (Edit trade > Stop loss), so eToro sells for you "
              "even between the weekly checks. Raise a stop when the report shows a higher one; never lower it."]
        L += [f"- {s['symbol']}: stop at {s['stop_price']:.2f} ({s['stop_pct']:.0%} below {s['reference'].replace('_', ' ')})"
              for s in plan["stop_levels"]]
    L += ["", "## Not bought / blocked"]
    L += [f"- {r['symbol']} ({r['side']}): {r['reason']}" for r in plan["rejected"]] or ["None."]
    if plan["warnings"]:
        L += ["", "## Warnings"] + [f"- {w}" for w in plan["warnings"]]
    return "\n".join(L) + "\n"


def cmd_snapshot(a):
    raw = load(a.positions_raw) if a.positions_raw else None
    snap = snapshot.from_etoro_portfolio(a.account, load(a.portfolio), load(a.market), raw)
    engine.validate_inputs(snap, load(a.rules))  # reject malformed data at ingestion too
    dump(snap, a.out)
    print(f"wrote {a.out}")


def cmd_seed_paper(a):
    ledger_p = Path(a.ledger)
    if ledger_p.exists() and not a.force:
        sys.exit(f"{ledger_p} exists; pass --force to re-seed")
    dump(paper.seed_ledger(load(a.demo_snapshot)), ledger_p)
    print(f"seeded {ledger_p}")


def _plan(snap, a):
    rules = load(a.rules)
    proposals = read_jsonl(a.proposals)
    log = read_jsonl(a.log)
    today = date.fromisoformat(a.today) if a.today else date.today()
    if not a.force and any(e.get("stage") == "cycle" and e.get("account") == snap["account"]
                           and e.get("date") == today.isoformat() for e in log):
        sys.exit(f"A {snap['account']} cycle already ran on {today}. One cycle per day; pass --force to override.")
    plan = engine.plan_cycle(snap, proposals, rules, log, today)
    out = Path(a.outdir)
    dump(plan, out / f"plan_{plan['account']}.json")
    (out / f"report_{plan['account']}.md").write_text(report_md(plan))
    ts = now()
    entries = [{"ts": ts, "date": plan["date"], "account": plan["account"], "stage": "cycle",
                "total_value": plan["total_value"], "cash_pct": plan["cash_pct_before"],
                "status": plan["status"], "drawdown": plan["drawdown_from_hwm"],
                "positions": {p["symbol"]: p["units"] for p in snap["positions"]}}]
    for o in plan["orders"]:
        entries.append({"ts": ts, "date": plan["date"], "account": plan["account"],
                        "stage": "proposal" if plan["account"] == "real" else "order", **o})
    for r in plan["rejected"]:
        entries.append({"ts": ts, "date": plan["date"], "account": plan["account"], "stage": "rejected", **r})
    append_log(entries, a.log)
    return plan, rules


def cmd_plan(a):
    snap = load(a.snapshot)
    if snap["account"] == "demo":
        sys.exit("demo snapshots are only used to seed the paper ledger; run paper-cycle")
    plan, _ = _plan(snap, a)
    print(report_md(plan))


def cmd_paper_cycle(a):
    ledger = load(a.ledger)
    market = load(a.market)
    snap = snapshot.from_ledger(ledger, market)
    plan, rules = _plan(snap, a)
    fills = paper.apply_plan(ledger, plan, market["instruments"], rules)
    dump(ledger, a.ledger)
    ts = now()
    append_log([{"ts": ts, "date": plan["date"], "account": "paper", "stage": "fill", **f} for f in fills], a.log)
    print(report_md(plan))
    print(f"Paper fills: {len(fills)}. Ledger cash now ${ledger['cash']:,.2f}. "
          f"Fees paid since start: ${ledger.get('fees_paid', 0):,.2f}.")


def cmd_record_fill(a):
    """Record a trade placed by hand in the real account (after approval), so stops,
    re-entry locks and turnover limits know about it."""
    e = {"ts": now(), "date": a.date or date.today().isoformat(), "account": "real", "stage": "fill",
         "symbol": a.symbol, "side": a.side, "units": a.units, "price": a.price,
         "amount_usd": round(a.units * a.price, 2), "reason": a.reason, "tier": a.tier,
         "closed_position": a.closed, "approved_by": "owner"}
    append_log([e], a.log)
    print(json.dumps(e))


def cmd_record_cashflow(a):
    """Record a deposit (+) or withdrawal (-) on the real account, so the drawdown
    rule does not mistake moving money for a gain or a loss."""
    if a.amount == 0:
        sys.exit("amount must be non-zero: + for a deposit, - for a withdrawal")
    if a.account_value <= 0:
        sys.exit("--account-value must be the eToro total value right after the deposit/withdrawal")
    e = {"ts": now(), "date": a.date or date.today().isoformat(), "account": a.account,
         "stage": "cash_flow", "amount_usd": round(a.amount, 2), "account_value": round(a.account_value, 2),
         "note": a.note or ""}
    append_log([e], a.log)
    print(json.dumps(e))


def canonical_rules(d: dict) -> str:
    """risk_rules.json without the owner's name, as canonical JSON (for comparing copies)."""
    d = json.loads(json.dumps(d))
    d.get("profile", {}).pop("owner", None)
    return json.dumps(d, sort_keys=True, separators=(",", ":"))


def cmd_verify_rules(a):
    """Compare the local risk_rules.json with an approved reference copy (e.g. GitHub main).
    Exit 1 on any difference, so a run can stop before planning with altered rules."""
    import hashlib
    mine, ref = canonical_rules(load(a.rules)), canonical_rules(load(a.reference))
    h1, h2 = (hashlib.sha256(x.encode()).hexdigest() for x in (mine, ref))
    if h1 != h2:
        sys.exit(f"RULES MISMATCH: local {h1[:12]} != approved {h2[:12]}. Do not plan; tell the owner.")
    print(f"rules verified: sha256 {h1[:12]} matches the approved copy")


def main(argv=None):
    p = argparse.ArgumentParser(prog="etoro_trader")
    p.add_argument("--rules", default=str(ROOT / "risk_rules.json"))
    p.add_argument("--log", default=str(ROOT / "decision_log.jsonl"))
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot")
    s.add_argument("--account", required=True, choices=["real", "demo"])
    s.add_argument("--portfolio", required=True)
    s.add_argument("--market", default=str(ROOT / "data/market.json"))
    s.add_argument("--out", required=True)
    s.add_argument("--positions-raw", help="raw body of GET /api/v1/trading/info/portfolio "
                   "(gives settlementTypeID: CFD or real shares)")
    s.set_defaults(fn=cmd_snapshot)

    s = sub.add_parser("seed-paper")
    s.add_argument("--demo-snapshot", required=True)
    s.add_argument("--ledger", default=str(ROOT / "paper_ledger.json"))
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_seed_paper)

    for name, fn in (("plan", cmd_plan), ("paper-cycle", cmd_paper_cycle)):
        s = sub.add_parser(name)
        if name == "plan":
            s.add_argument("--snapshot", required=True)
        else:
            s.add_argument("--ledger", default=str(ROOT / "paper_ledger.json"))
            s.add_argument("--market", default=str(ROOT / "data/market.json"))
        s.add_argument("--proposals", default=str(ROOT / "pending_proposals.jsonl"))
        s.add_argument("--outdir", default=str(ROOT / "out"))
        s.add_argument("--today")
        s.add_argument("--force", action="store_true")
        s.set_defaults(fn=fn)

    s = sub.add_parser("record-fill")
    for k in ("symbol", "side", "reason"):
        s.add_argument(f"--{k}", required=True)
    s.add_argument("--units", type=float, required=True)
    s.add_argument("--price", type=float, required=True)
    s.add_argument("--tier", type=int)
    s.add_argument("--closed", action="store_true")
    s.add_argument("--date")
    s.set_defaults(fn=cmd_record_fill)

    s = sub.add_parser("record-cashflow")
    s.add_argument("--amount", type=float, required=True, help="+ deposit, - withdrawal (USD)")
    s.add_argument("--account-value", type=float, required=True,
                   help="eToro total value right after the flow (for the unitized NAV)")
    s.add_argument("--account", default="real", choices=["real", "paper"])
    s.add_argument("--date")
    s.add_argument("--note")
    s.set_defaults(fn=cmd_record_cashflow)

    s = sub.add_parser("verify-rules")
    s.add_argument("--reference", required=True, help="approved risk_rules.json, e.g. fetched from GitHub main")
    s.set_defaults(fn=cmd_verify_rules)

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
