"""Phase B planner: re-verify, enforce rules, produce an order plan.

plan_cycle() never places anything. It returns a plan dict; what happens to the
plan depends on the account:
  real  -> proposal tickets only (each one approved and placed by hand)
  paper -> paper.apply_plan() simulates fills in the local paper ledger
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import rules as R

RISK_REASONS = {"stop_loss", "hard_rule_exit", "drawdown_defence"}


# ------------------------------------------------------------ log-derived state

def _d(s):
    return date.fromisoformat(s[:10]) if s else None


def derive_state(log: list[dict], account: str, today: date) -> dict:
    # Unitized NAV, as funds do: the first cycle issues units at 1.0. A deposit or
    # withdrawal buys or redeems units at the NAV per unit of that moment, so moving
    # money never changes NAV per unit, and drawdown is measured on NAV per unit.
    units = None
    nav = peak = None
    fills, fills_since_cycle, last_positions = [], [], None
    for e in log:
        if e.get("account") != account:
            continue
        stage = e.get("stage")
        if stage == "cycle" and R.is_num(e.get("total_value"), 0) and e["total_value"] > 0:
            if units is None:
                units = e["total_value"]
            nav = e["total_value"] / units
            peak = nav if peak is None else max(peak, nav)
            if isinstance(e.get("positions"), dict):
                last_positions, fills_since_cycle = e["positions"], []
        elif stage == "cash_flow" and units is not None and R.is_num(e.get("amount_usd")):
            after = e.get("account_value")
            if R.is_num(after, 0) and after - e["amount_usd"] > 0:
                nav = (after - e["amount_usd"]) / units  # NAV per unit just before the flow
                peak = max(peak, nav)
            units += e["amount_usd"] / nav
            if units <= 0:
                units = nav = peak = None  # everything withdrawn: start afresh
        elif stage == "fill":
            fills.append(e)
            fills_since_cycle.append(e)
    last_sell, tp_fired, turnover = {}, {}, 0.0
    for f in fills:  # log is chronological
        sym = f["symbol"]
        fd = _d(f["date"])
        if f["side"] == "sell":
            last_sell[sym] = fd
            if f.get("closed_position"):
                tp_fired[sym] = set()
            elif f.get("reason") == "take_profit":
                tp_fired.setdefault(sym, set()).add(f.get("tier"))
        if f.get("reason") not in RISK_REASONS and fd and (today - fd).days <= 30:
            turnover += f.get("amount_usd", 0)
    return {"units": units, "peak_nav": peak, "last_sell": last_sell, "tp_fired": tp_fired,
            "turnover_30d": turnover, "last_positions": last_positions, "fills_since_cycle": fills_since_cycle}


def validate_inputs(snap: dict, rules: dict) -> None:
    """Reject malformed financial inputs before any planning (fail closed)."""
    bad = []
    if snap.get("account") not in ("real", "demo", "paper"):
        bad.append("account")
    if not R.is_num(snap.get("total_value"), 0) or snap["total_value"] <= 0:
        bad.append("total_value")
    if not R.is_num(snap.get("cash_available"), 0):
        bad.append("cash_available")
    if R.parse_ts(snap.get("as_of")) is None:
        bad.append("as_of")
    for p in snap.get("positions", []):
        sym = p.get("symbol", "?")
        for k in ("units", "avg_open_rate", "value"):
            if not R.is_num(p.get(k), 0):
                bad.append(f"{sym}.{k}")
        if p.get("opened") is not None and R.parse_date(p["opened"]) is None:
            bad.append(f"{sym}.opened")
    for po in snap.get("pending_orders", []):
        if not R.is_num(po.get("amount", 0), 0):
            bad.append(f"pending {po.get('symbol')}.amount")
    for k, v in rules.get("costs", {}).items():
        if k != "note" and not R.is_num(v, 0):
            bad.append(f"costs.{k}")
    if bad:
        raise ValueError("invalid input, refusing to plan: " + ", ".join(bad))


# ------------------------------------------------------------ planning

def plan_cycle(snap: dict, proposals: list[dict], rules: dict, log: list[dict], today: date) -> dict:
    validate_inputs(snap, rules)
    account = snap["account"]
    mkt = snap["market"]
    alloc = rules["allocation"]
    state = derive_state(log, account, today)
    now = R.parse_ts(snap["as_of"])
    pending = snap.get("pending_orders", [])
    pending_sell = {po["symbol"] for po in pending if po.get("side") == "sell"}

    total = snap["total_value"]
    cash = snap["cash_available"]
    positions = {p["symbol"]: dict(p) for p in snap["positions"]}
    props = {p["symbol"]: p for p in proposals}

    orders, rejected, warnings, checks = [], [], [], []
    costs = rules.get("costs", {})
    value = {s: p["value"] for s, p in positions.items()}

    def add_sell(sym, units, reason, detail, extra=None):
        pos = positions[sym]
        if sym in pending_sell:
            rejected.append({"symbol": sym, "side": "sell",
                             "reason": f"{reason} skipped: a sell/close order is already pending in eToro"})
            return
        units = min(R.floor_units(units), pos["units"])
        if units <= 0:
            return
        bid = mkt[sym]["bid"]
        fee = R.commission(mkt[sym], rules, "sell")
        proceeds = round(units * bid, 2)
        if reason not in RISK_REASONS and proceeds > 0 and fee / proceeds > costs.get("max_sell_fee_pct", 1.0):
            rejected.append({"symbol": sym, "side": "sell",
                             "reason": f"{reason} skipped: fee ${fee:.2f} is {fee / proceeds:.1%} of ${proceeds:.2f}"})
            return
        o = {"side": "sell", "symbol": sym, "instrument_id": pos["instrument_id"], "units": units,
             "est_price": bid, "amount_usd": proceeds, "est_fee_usd": fee, "leverage": 1,
             "order_kind": "market", "reason": reason, "detail": detail,
             "closes_position": abs(units - pos["units"]) < 1e-6}
        if extra:
            o.update(extra)
        try:
            R.validate_order(o, mkt[sym], cash, pos["units"], rules)
        except R.HardRuleViolation as e:
            rejected.append({"symbol": sym, "side": "sell", "reason": f"hard_rule: {e}"})
            return
        pos["units"] -= units
        value[sym] = pos["units"] * bid
        orders.append(o)
        return o

    # ---- 1. portfolio drawdown status
    if state["units"]:
        nav = total / state["units"]
        peak = max(state["peak_nav"], nav)
        dd = 1 - nav / peak
        hwm = peak * state["units"]  # peak NAV in today's units, for the report
    else:
        dd, hwm = 0.0, total
    pdd = rules["portfolio_drawdown"]
    status = "ok"
    if dd >= pdd["defensive_pct"]:
        status = "defensive"
    elif dd >= pdd["halt_new_buys_pct"]:
        status = "halt_new_buys"

    # ---- 2. pending orders: check them against the hard rules too
    for po in snap.get("pending_orders", []):
        inst = mkt.get(po["symbol"], {})
        why = R.instrument_eligibility(po["symbol"], inst, rules) if po.get("side") == "buy" else []
        if (po.get("leverage") or 1) != 1:
            why.append("leverage")
        unknown = [w for w in why if "fail closed" in w]
        why = [w for w in why if "fail closed" not in w]
        if unknown:
            warnings.append(f"Pending order on {po['symbol']} could not be fully checked ({', '.join(unknown)}).")
        if why:
            warnings.append(f"Pending order on {po['symbol']} breaks hard rules ({', '.join(why)}): cancel it.")
        else:
            warnings.append(f"Pending {po.get('type')} {po.get('side')} {po['symbol']} ${po.get('amount', 0):.2f}"
                            f" at {po.get('trigger_rate')} is outside this plan; its cash is frozen.")

    # ---- 2b. reconcile: units eToro shows vs last cycle + fills logged since
    if state["last_positions"] is not None:
        expect = dict(state["last_positions"])
        for f in state["fills_since_cycle"]:
            sgn = 1 if f["side"] == "buy" else -1
            expect[f["symbol"]] = expect.get(f["symbol"], 0) + sgn * (f.get("units") or 0)
        for sym in sorted(set(expect) | set(positions)):
            have, want = positions.get(sym, {}).get("units", 0), max(expect.get(sym, 0), 0)
            if abs(have - want) > max(1e-4, 0.001 * max(have, want)):
                warnings.append(f"Reconcile {sym}: eToro shows {have:g} units, log expects {want:g}. "
                                "Record the missing fill (record-fill) before acting on this plan.")

    # ---- 3. per-holding risk checks (sells first)
    data_gaps = []
    for sym, pos in sorted(positions.items()):
        inst = mkt.get(sym)
        if inst is None or not R.valid_quote(inst.get("bid"), inst.get("ask")) \
                or not pos.get("avg_open_rate") or pos["avg_open_rate"] <= 0:
            data_gaps.append(sym)
            warnings.append(f"Missing or invalid data for held {sym}: its stop-loss could not be checked, "
                            "so no new buys this cycle (fail closed). Fetch it and rerun.")
            continue
        price = inst["bid"]
        viol = R.holding_violations(pos, inst, rules)
        if viol:
            add_sell(sym, pos["units"], "hard_rule_exit", ", ".join(viol))
            checks.append({"symbol": sym, "hard_rule": viol})
            continue
        weekly = inst.get("weekly", [])
        closes = [c for _, c in weekly]
        opened = _d(pos.get("opened"))
        since = [c for d, c in weekly if opened is None or _d(d) >= opened]
        sl = R.stop_loss_check(pos["avg_open_rate"], price, since, closes, rules["stop_loss"])
        gain = price / pos["avg_open_rate"] - 1
        chk = {"symbol": sym, "weight": round(value[sym] / total, 4), "gain": round(gain, 4), "stop": sl}
        checks.append(chk)
        if sl["triggered"]:
            add_sell(sym, pos["units"], "stop_loss",
                     f"price {price} <= stop {sl['stop_price']} ({sl['stop_pct']:.0%} below {sl['reference']})")
            continue
        p = props.get(sym)
        if p and p.get("direction") == "exit_existing":
            held_days = (today - opened).days if opened else 10**6
            nfd = _d(p.get("new_fact_date"))
            if held_days < rules["early_exit_guard"]["min_holding_days"] and not (opened and nfd and nfd > opened):
                rejected.append({"symbol": sym, "side": "sell", "reason": "early_exit_guard"})
            else:
                add_sell(sym, pos["units"], "thesis_exit", p.get("thesis", ""))
                continue
        fired = state["tp_fired"].get(sym, set())
        units0 = pos["units"]
        for t in R.take_profit_check(pos["avg_open_rate"], price, rules["take_profit"]["tiers"], fired):
            units_tp = units0 * t["sell_fraction"]
            detail = f"gain {gain:.0%} >= tier {t['gain_pct']:.0%}"
            if rules["take_profit"].get("cap_by_turnover"):
                left = alloc["max_discretionary_turnover_30d_pct"] * total - state["turnover_30d"] \
                    - sum(o["amount_usd"] for o in orders if o["reason"] not in RISK_REASONS)
                if units_tp * price > left:
                    if left < R.min_order(inst, rules):
                        rejected.append({"symbol": sym, "side": "sell", "reason":
                                         f"take_profit skipped: 30-day turnover budget used (${max(left, 0):.2f} left)"})
                        continue
                    units_tp = left / price
                    detail += f", reduced to the ${left:.2f} turnover budget left"
            add_sell(sym, units_tp, "take_profit", detail, {"tier": t["tier"]})
        trig, trim_to = R.trim_levels(inst, rules)
        w = value[sym] / total
        if w > trig:
            excess = value[sym] - trim_to * total
            add_sell(sym, excess / price, "concentration_trim", f"weight {w:.1%} > {trig:.1%}")

    def cash_after():
        return cash + sum(o["amount_usd"] for o in orders if o["side"] == "sell") \
            - sum(o["amount_usd"] for o in orders if o["side"] == "buy") \
            - sum(o.get("est_fee_usd", 0) for o in orders)

    def buy_cash():
        # Buys are funded only from cash already in the account. Sale proceeds are not
        # counted until the sale has filled (the next cycle sees them as cash).
        return cash - sum(o["amount_usd"] + o.get("est_fee_usd", 0) for o in orders if o["side"] == "buy")

    def conviction_of(sym):
        # A held stock with no fresh thesis is treated as medium for sizing, and flagged.
        return (props.get(sym) or {}).get("conviction", "medium")

    if account == "real":
        unchecked = sorted(s for s, p in positions.items() if p.get("settlement_types") is None)
        if unchecked:
            warnings.append(f"Not verified as real shares (no settlementTypeID): {', '.join(unchecked)}. "
                            "Save the raw portfolio and pass --positions-raw to snapshot.")
    for sym in positions:
        if sym not in props and not R.holding_violations(positions[sym], mkt.get(sym), rules):
            warnings.append(f"No thesis this cycle for held {sym}: write one in Phase A.")

    # ---- 4. cash floor / drawdown defence
    tgt_cash = alloc["cash_floor_pct"]
    reason = "restore_cash_floor"
    if status == "defensive":
        tgt_cash, reason = pdd["defensive_target_cash_pct"], "drawdown_defence"
    if cash_after() / total < tgt_cash - (0 if status == "defensive" else alloc["cash_floor_tolerance_pct"]):
        order_ = sorted((s for s in positions if positions[s]["units"] > 0 and s in mkt and s not in data_gaps),
                        key=lambda s: (-R.CONVICTION_RANK.get(conviction_of(s), 2), -value[s]))
        for sym in order_:
            # recomputed from net proceeds actually generated (after fees and unit rounding)
            need = tgt_cash * total - cash_after()
            if need <= 1:
                break
            target = R.target_pct(mkt[sym], conviction_of(sym), rules) * total
            room = value[sym] - (target if reason == "restore_cash_floor" else 0)
            fee = R.commission(mkt[sym], rules, "sell")
            take = min(room, need + fee)  # gross up so the net proceeds cover the need
            if take >= R.min_order(mkt[sym], rules):
                add_sell(sym, take / mkt[sym]["bid"], reason, f"cash {cash_after() / total:.1%} < {tgt_cash:.0%}")
        short = tgt_cash * total - cash_after()
        if short > 1:
            warnings.append(f"Cash target NOT reached: cash would be {cash_after() / total:.1%} vs {tgt_cash:.0%} "
                            f"(short ${short:,.2f}). Positions at or under their target size are not sold "
                            "for the cash floor.")

    # ---- 5. buys
    buy_log = []
    if status != "ok":
        warnings.append(f"Portfolio drawdown {dd:.1%} from high-water mark: no new buys ({status}).")
    elif data_gaps:
        pass  # already warned above: no buys while a holding's risk cannot be checked
    else:
        disc_budget = alloc["max_discretionary_turnover_30d_pct"] * total - state["turnover_30d"] \
            - sum(o["amount_usd"] for o in orders if o["reason"] not in RISK_REASONS)
        deploy_budget = alloc["max_deploy_per_cycle_pct"] * total
        new_count = 0
        held_count = sum(1 for s in positions if positions[s]["units"] > 0)
        # pending buys in names not held yet will become positions: count them
        held_count += len({po["symbol"] for po in pending if po.get("side") == "buy"
                           and (po["symbol"] not in positions or positions[po["symbol"]]["units"] <= 0)})
        industry_val = {}
        for s, p in positions.items():
            ind = mkt.get(s, {}).get("industry_id")
            industry_val[ind] = industry_val.get(ind, 0) + value[s]
        for po in snap.get("pending_orders", []):  # pending buys count toward industry limits too
            if po.get("side") == "buy":
                ind = mkt.get(po["symbol"], {}).get("industry_id")
                industry_val[ind] = industry_val.get(ind, 0) + po.get("amount", 0)
        cands = sorted((p for p in proposals if p.get("direction") == "long"
                        and p.get("conviction") in ("high", "medium")), key=R.rank_key)
        for p in cands:
            sym = p["symbol"]
            inst = mkt.get(sym)
            if inst is None:
                rejected.append({"symbol": sym, "side": "buy", "reason": "no_market_data"})
                continue
            why = R.entry_gate(sym, inst, p, today, state["last_sell"].get(sym), rules, now)
            if sym in pending_sell:
                why.append("sell_order_pending")
            if any(o["symbol"] == sym and o["side"] == "sell" for o in orders):
                why.append("sold_this_cycle")
            if why:
                rejected.append({"symbol": sym, "side": "buy", "reason": "; ".join(why)})
                continue
            is_new = (sym not in positions or positions[sym]["units"] <= 0) and not any(
                po["symbol"] == sym for po in snap.get("pending_orders", []))
            target = R.target_pct(inst, p["conviction"], rules) * total
            cap = R.position_cap(inst, rules) * total
            # Pending buy orders count as if filled, so a trigger order cannot push a stock over its cap.
            pending_buy = sum(po.get("amount", 0) for po in snap.get("pending_orders", [])
                              if po["symbol"] == sym and po.get("side") == "buy")
            cur = value.get(sym, 0.0) + pending_buy
            ind = inst.get("industry_id")
            limits = {
                "to_target": min(target, cap) - cur,
                # leave room for this buy's fee so cash stays at or above the floor
                "cash_floor": min(cash_after(), buy_cash()) - alloc["cash_floor_pct"] * total
                - R.commission(inst, rules, "buy"),
                "deploy_budget": deploy_budget,
                "turnover_budget": disc_budget,
                "industry_cap": alloc["max_industry_pct"] * total - industry_val.get(ind, 0),
            }
            amt = min(limits.values())
            binding = min(limits, key=limits.get)
            min_amt = max(R.min_order(inst, rules), inst.get("min_exposure") or 0)
            if not is_new:
                min_amt = max(min_amt, alloc["min_top_up_pct_of_target"] * target)
            # Small accounts: a new high-conviction position may round UP to the smallest size whose
            # fees fit the cost limit, but never past the position cap or any cash/turnover/industry budget.
            ru = alloc.get("round_up_to_economic_size") or {}
            if ru.get("enabled") and is_new and p["conviction"] in ru.get("convictions", []):
                up = max(min_amt, R.economic_min(inst, rules))
                room = min(min(v for k, v in limits.items() if k != "to_target"), cap - cur)
                if amt < up <= room:
                    amt, binding = up, f"rounded up from ${min(target, cap) - cur:.2f} to the smallest economic size"
            if is_new and held_count >= alloc["max_positions"]:
                rejected.append({"symbol": sym, "side": "buy", "reason": "max_positions"})
                continue
            if is_new and new_count >= alloc["max_new_positions_per_cycle"]:
                rejected.append({"symbol": sym, "side": "buy", "reason": "max_new_positions_per_cycle"})
                continue
            if amt < min_amt:
                rejected.append({"symbol": sym, "side": "buy",
                                 "reason": f"size {max(amt, 0):.2f} < min {min_amt:.2f} (bound by {binding})"})
                continue
            amt = round(amt, 2)
            rt = R.round_trip_cost_pct(inst, amt, rules)
            if rt > costs.get("max_round_trip_cost_pct", 1.0):
                rejected.append({"symbol": sym, "side": "buy",
                                 "reason": f"round-trip cost {rt:.1%} of ${amt:.2f} > {costs['max_round_trip_cost_pct']:.0%}"})
                continue
            fee = R.commission(inst, rules, "buy")
            o = {"side": "buy", "symbol": sym, "instrument_id": inst["instrument_id"], "amount_usd": amt,
                 "est_fee_usd": fee, "round_trip_cost_pct": round(rt, 4),
                 "est_price": inst["ask"], "est_units": R.floor_units(amt / inst["ask"]), "leverage": 1,
                 "order_kind": "market", "reason": "new_position" if is_new else "top_up",
                 "detail": f"{p['conviction']} conviction, target {target / total:.0%}, bound by {binding}",
                 "thesis": p.get("thesis", ""), "invalidation": p.get("invalidation", "")}
            try:
                R.validate_order(o, inst, min(cash_after(), buy_cash()), 0, rules)
            except R.HardRuleViolation as e:
                rejected.append({"symbol": sym, "side": "buy", "reason": f"hard_rule: {e}"})
                continue
            orders.append(o)
            deploy_budget -= amt
            disc_budget -= amt
            value[sym] = cur + amt
            industry_val[ind] = industry_val.get(ind, 0) + amt
            if is_new:
                new_count += 1
                held_count += 1

    end_cash = cash_after()
    return {
        "account": account,
        "mode": "proposal_only" if account == "real" else "paper",
        "as_of": snap["as_of"],
        "date": today.isoformat(),
        "total_value": round(total, 2),
        "cash_before": round(cash, 2),
        "cash_after": round(end_cash, 2),
        "est_fees_usd": round(sum(o.get("est_fee_usd", 0) for o in orders), 2),
        "cash_pct_before": round(cash / total, 4),
        "cash_pct_after": round(end_cash / total, 4),
        "high_water_mark": round(hwm, 2),
        "drawdown_from_hwm": round(dd, 4),
        "status": status,
        "turnover_30d_before": round(state["turnover_30d"], 2),
        "orders": orders,
        "rejected": rejected,
        "warnings": warnings,
        "holding_checks": checks,
        "data_gaps": data_gaps,
        # Stop prices to set on each eToro position by hand, so the broker sells
        # even between the weekly runs. Positions sold in this plan are left out.
        "stop_levels": [{"symbol": c["symbol"], "stop_price": c["stop"]["stop_price"],
                         "stop_pct": c["stop"]["stop_pct"], "reference": c["stop"]["reference"]}
                        for c in checks if "stop" in c and not c["stop"]["triggered"]
                        and not any(o["symbol"] == c["symbol"] and o["side"] == "sell"
                                    and o.get("closes_position") for o in orders)],
    }
