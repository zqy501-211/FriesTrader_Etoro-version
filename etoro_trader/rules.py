"""Deterministic risk math. Pure functions, stdlib only.

Every number that decides a trade comes from here, never from prose.
Same inputs always give the same outputs.
"""
from __future__ import annotations

import math
import statistics
from datetime import date

STOCK_TYPE_ID = 5  # eToro instrumentTypeID for Stocks
ETF_TYPE_ID = 6    # eToro instrumentTypeID for ETFs (plain, unleveraged only)

# Hard rules that code enforces regardless of what risk_rules.json says.
HARD_MAX_LEVERAGE = 1
HARD_ALLOWED_DIRECTIONS = ("long",)
HARD_ALLOWED_TYPE_IDS = (STOCK_TYPE_ID, ETF_TYPE_ID)


# Leveraged, inverse, volatility and crypto ETFs are derivatives-like and stay forbidden,
# whatever risk_rules.json says.
HARD_BLOCKED_ETF_SYMBOLS = {
    "TQQQ", "SQQQ", "QLD", "QID", "SSO", "SDS", "SPXL", "SPXS", "SPXU", "UPRO", "SH", "PSQ",
    "SOXL", "SOXS", "TNA", "TZA", "UDOW", "SDOW", "DDM", "DXD", "LABU", "LABD", "FAS", "FAZ",
    "TECL", "TECS", "NUGT", "DUST", "JNUG", "JDST", "UVXY", "SVXY", "VXX", "VIXY", "UVIX",
    "SVIX", "TMF", "TMV", "TBT", "UCO", "SCO", "BOIL", "KOLD", "NVDL", "TSLL", "TSLQ", "CONL",
    "MSTU", "MSTX", "BITX", "IBIT", "FBTC", "GBTC", "BITO", "ETHA", "ETHE", "ARKB", "BITB",
}
HARD_BLOCKED_ETF_NAME_WORDS = (
    "2x", "3x", "-1x", "-2x", "-3x", "ultra", "leveraged", "inverse", "short", "bear",
    "daily", "volatility", "vix", "bitcoin", "ether", "crypto", "option income", "covered call",
)


REAL_ASSET_SETTLEMENT = 1  # eToro settlementTypeID: 0 CFD, 1 Real Asset, 2 SWAP, 3 crypto margin, 4 future


def etf_block_reason(symbol: str, name: str | None, require_ucits: bool = True,
                     allowed: list[str] | None = None) -> str | None:
    if symbol.upper() in HARD_BLOCKED_ETF_SYMBOLS:
        return "leveraged_inverse_or_crypto_etf"
    n = (name or "").lower()
    for w in HARD_BLOCKED_ETF_NAME_WORDS:
        if w in n:
            return f"etf_name_suggests_{w.strip('-').replace(' ', '_')}"
    if not name:
        return "etf_name_unknown (needed to rule out leveraged/inverse ETFs)"
    if allowed is not None and symbol.upper() not in {a.upper() for a in allowed}:
        return "etf_not_on_owner_approved_list (broad physical index UCITS ETFs only)"
    if require_ucits and "ucits" not in n:
        # EU retail accounts can only get US-listed ETFs (SPY, QQQ, ...) as CFDs.
        return "non_ucits_etf (an EU account gets it as a CFD, not real shares)"
    return None


class HardRuleViolation(Exception):
    pass


# ---------------------------------------------------------------- eligibility

def instrument_eligibility(symbol: str, inst: dict, rules: dict) -> list[str]:
    """Reasons an instrument may NOT be bought. Empty list = eligible."""
    hr = rules["hard_rules"]
    reasons = []
    type_id = inst.get("type_id")
    allowed = set(hr["allowed_instrument_type_ids"]) & set(HARD_ALLOWED_TYPE_IDS)
    if type_id not in allowed:
        reasons.append(f"instrument_type_{type_id}_not_allowed (stocks and plain ETFs only)")
    elif type_id == ETF_TYPE_ID:
        why = etf_block_reason(symbol, inst.get("name"), hr.get("require_ucits_etfs", True),
                               hr.get("allowed_etfs"))
        if why:
            reasons.append(why)
    if symbol in hr.get("blocked_symbols", []):
        reasons.append("blocked_symbol")
    if hr.get("block_extended_hours_variants"):
        for suf in hr.get("extended_hours_suffixes", []):
            if symbol.upper().endswith(suf.upper()):
                reasons.append("extended_hours_variant")
    if inst.get("allow_open") is False:
        reasons.append("etoro_disallows_open")
    if hr.get("require_real_settlement", True):
        st = inst.get("long_x1_settlement")
        if st is None:
            reasons.append("settlement_unknown (eligibility not fetched; fail closed)")
        elif str(st).lower() != "real":
            reasons.append(f"long_x1_offered_as_{str(st).lower()}_not_real_shares")
    levs = inst.get("allowed_leverages_long")
    if levs is None:
        reasons.append("leverage_info_missing (fail closed)")
    elif 1 not in levs:
        reasons.append("leverage_1_not_available")
    return reasons


def holding_violations(pos: dict, inst: dict | None, rules: dict) -> list[str]:
    """Hard-rule problems with something already held."""
    out = []
    type_id = (inst or {}).get("type_id", pos.get("type_id"))
    if type_id is not None and type_id not in HARD_ALLOWED_TYPE_IDS:
        out.append(f"holds_forbidden_type_{type_id}")
    elif type_id == ETF_TYPE_ID:
        why = etf_block_reason(pos["symbol"], (inst or {}).get("name"),
                               rules["hard_rules"].get("require_ucits_etfs", True),
                               rules["hard_rules"].get("allowed_etfs"))
        if why:
            out.append(why)
    bad = sorted({t for t in pos.get("settlement_types") or [] if t != REAL_ASSET_SETTLEMENT})
    if bad:
        out.append("held_as_cfd_not_real_shares" if bad == [0] else f"not_real_asset_settlement_{bad}")
    if (pos.get("leverage") or 1) > HARD_MAX_LEVERAGE:
        out.append(f"leverage_{pos.get('leverage')}")
    if pos.get("direction", "long") not in HARD_ALLOWED_DIRECTIONS:
        out.append("short_position")
    return out


def validate_order(order: dict, inst: dict, cash_available: float, held_units: float, rules: dict) -> None:
    """Final gate on every order. Raises HardRuleViolation on any breach."""
    side = order.get("side")
    if side not in ("buy", "sell"):
        raise HardRuleViolation(f"unknown side {side!r}")
    if order.get("leverage", 1) != 1:
        raise HardRuleViolation("leverage must be 1")
    if order.get("order_kind", "market") not in ("market", "limit"):
        raise HardRuleViolation(f"order kind {order.get('order_kind')} not allowed")
    for k in ("amount_usd", "units", "est_fee_usd", "est_price"):
        if k in order and not is_num(order[k], min_value=0):
            raise HardRuleViolation(f"{k} is not a finite non-negative number: {order[k]!r}")
    if side == "buy":
        reasons = instrument_eligibility(order["symbol"], inst, rules)
        if reasons:
            raise HardRuleViolation("; ".join(reasons))
        amt = order.get("amount_usd", 0)
        if amt <= 0:
            raise HardRuleViolation("buy amount must be positive")
        need = amt + order.get("est_fee_usd", 0)
        if need > cash_available + 1e-6:
            raise HardRuleViolation(f"not fully funded: {need:.2f} (incl. fee) > cash {cash_available:.2f}")
    else:
        units = order.get("units", 0)
        if units <= 0:
            raise HardRuleViolation("sell units must be positive")
        if units > held_units + 1e-9:
            raise HardRuleViolation("sell exceeds held units (would be a short)")


# ---------------------------------------------------------------- price stats

def sma(closes: list[float], n: int) -> float | None:
    if len(closes) < n:
        return None
    return sum(closes[-n:]) / n


def weekly_returns(closes: list[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1] > 0]


def stop_pct(closes: list[float], cfg: dict) -> tuple[float, str]:
    if cfg["mode"] == "fixed":
        return cfg["fallback_stop_pct"], "fixed"
    rets = weekly_returns(closes[-(cfg["volatility_lookback_weeks"] + 1):])
    if len(rets) < 10:
        return cfg["fallback_stop_pct"], "fallback_insufficient_history"
    sd = statistics.stdev(rets)
    raw = cfg["weekly_stdev_multiplier"] * sd
    return min(max(raw, cfg["min_stop_pct"]), cfg["max_stop_pct"]), f"vol_scaled(weekly_sd={sd:.4f})"


def stop_loss_check(avg_cost: float, price: float, closes_since_entry: list[float],
                    closes: list[float], cfg: dict) -> dict:
    pct, basis = stop_pct(closes, cfg)
    peak = max(closes_since_entry + [price]) if closes_since_entry else price
    trailing = peak >= avg_cost * (1 + cfg["trail_activation_gain_pct"])
    ref = peak if trailing else avg_cost
    stop_price = ref * (1 - pct)
    return {
        "stop_pct": round(pct, 4), "stop_basis": basis,
        "reference": "trailing_high" if trailing else "average_cost",
        "reference_price": round(ref, 4), "stop_price": round(stop_price, 4),
        "drawdown_from_reference": round((ref - price) / ref, 4),
        "triggered": price <= stop_price,
    }


def take_profit_check(avg_cost: float, price: float, tiers: list[dict], fired: set[int]) -> list[dict]:
    """Tiers to fire now (each fires once per holding period)."""
    gain = price / avg_cost - 1
    out = []
    for i, t in enumerate(tiers):
        if i not in fired and gain >= t["gain_pct"]:
            out.append({"tier": i, "gain_pct": t["gain_pct"], "sell_fraction": t["sell_fraction"]})
    return out


def is_num(x, min_value=None) -> bool:
    """True for a real, finite number (not bool, not NaN/inf), optionally >= min_value."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    if not math.isfinite(x):
        return False
    return min_value is None or x >= min_value


def parse_ts(s):
    """ISO timestamp (Z or offset) -> aware datetime, else None."""
    from datetime import datetime, timezone
    if not isinstance(s, str):
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


REQUIRED_FUNDAMENTALS = ("revenue_growth", "fcf_margin", "net_debt_to_ebitda", "roic", "valuation")


def research_gaps(proposal: dict, inst: dict) -> list[str]:
    """A long thesis must carry checkable research (Phase A spec). Missing parts block the buy."""
    out = []
    if not str(proposal.get("invalidation") or "").strip():
        out.append("invalidation")
    src = proposal.get("sources")
    if not isinstance(src, list) or not src:
        out.append("sources")
    sc = proposal.get("scenarios")
    if not isinstance(sc, dict) or not all(is_num((sc.get(k) or {}).get("price"), 0) for k in ("bull", "base", "bear")):
        out.append("bull_base_bear_prices")
    if inst.get("type_id") != ETF_TYPE_ID:  # an index ETF has no single-company fundamentals
        f = proposal.get("fundamentals")
        if not isinstance(f, dict) or any(f.get(k) in (None, "") for k in REQUIRED_FUNDAMENTALS):
            out.append("fundamentals")
    return out


def parse_date(s) -> date | None:
    """YYYY-MM-DD (or an ISO timestamp) -> date. Anything else -> None."""
    if not isinstance(s, str):
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def valid_quote(bid, ask) -> bool:
    """A quote is usable only if both sides are finite positive numbers and ask >= bid."""
    try:
        b, a = float(bid), float(ask)
    except (TypeError, ValueError):
        return False
    return math.isfinite(b) and math.isfinite(a) and b > 0 and a > 0 and a >= b


def entry_gate(sym: str, inst: dict, proposal: dict, today: date, last_sell_date: date | None,
               rules: dict, now=None) -> list[str]:
    """Reasons to skip a buy this cycle. Empty = pass. `now` = snapshot time (aware datetime)."""
    g = rules["entry_gate"]
    reasons = list(instrument_eligibility(sym, inst, rules))
    max_age = g.get("max_quote_age_minutes")
    if max_age is not None:
        qt = parse_ts(inst.get("quote_as_of"))
        if qt is None or now is None:
            reasons.append("quote_time_missing (fail closed)")
        elif (now - qt).total_seconds() > max_age * 60:
            reasons.append(f"quote_stale_{int((now - qt).total_seconds() // 60)}min")
    gaps = research_gaps(proposal, inst)
    if gaps:
        reasons.append("thesis_incomplete: missing " + ", ".join(gaps))
    bid, ask = inst.get("bid"), inst.get("ask")
    if not valid_quote(bid, ask):
        return reasons + ["no_valid_live_quote"]
    mid = (bid + ask) / 2
    spread = (ask - bid) / mid
    if spread > g["max_spread_pct"]:
        reasons.append(f"spread_{spread:.2%}_over_{g['max_spread_pct']:.0%}")
    tp = proposal.get("thesis_price")
    if tp:
        gap = ask / tp - 1
        if gap > g["max_price_gap_vs_thesis_pct"]:
            reasons.append(f"price_gap_{gap:.1%}_above_thesis")
    pd = parse_date(proposal.get("date"))
    if pd is None:
        reasons.append("thesis_date_missing (fail closed)")
    elif (today - pd).days > g["max_thesis_age_days"]:
        reasons.append("thesis_stale")
    elif pd > today:
        reasons.append("thesis_date_in_future")
    closes = [c for _, c in inst.get("weekly") or []]
    if g["trend_filter_enabled"]:
        ma = sma(closes, g["trend_ma_weeks"])
        if ma is None:
            reasons.append("insufficient_history_for_trend")
        elif ask < ma:
            reasons.append(f"below_{g['trend_ma_weeks']}w_ma")
    ma_s = sma(closes, g["extension_ma_weeks"])
    if ma_s and ask / ma_s - 1 > g["max_extension_pct"]:
        reasons.append(f"extended_{ask / ma_s - 1:.1%}_above_{g['extension_ma_weeks']}w_ma")
    ned = inst.get("next_earnings_date") or proposal.get("next_earnings_date")
    if ned:
        days = (date.fromisoformat(ned) - today).days
        if 0 <= days <= g["earnings_blackout_days"]:
            reasons.append(f"earnings_in_{days}d")
    if last_sell_date and (today - last_sell_date).days < g["reentry_lock_days"]:
        reasons.append("reentry_lock")
    return reasons


CONVICTION_RANK = {"high": 0, "medium": 1, "low": 2}


def target_pct(inst: dict, conviction: str, rules: dict) -> float:
    """Target weight for a buy. A broad UCITS ETF can be a larger core holding than a single stock."""
    alloc = rules["allocation"]
    if inst.get("type_id") == ETF_TYPE_ID and "target_etf_position_pct" in alloc:
        return alloc["target_etf_position_pct"].get(conviction, 0)
    return alloc["target_position_pct"].get(conviction, 0)


def position_cap(inst: dict, rules: dict) -> float:
    """Max weight for one holding. Broad ETFs may have their own (higher) cap."""
    a = rules["allocation"]
    if inst.get("type_id") == ETF_TYPE_ID:
        return a.get("max_etf_position_pct", a["max_position_pct"])
    return a["max_position_pct"]


def trim_levels(inst: dict, rules: dict) -> tuple[float, float]:
    ct = rules["concentration_trim"]
    if inst.get("type_id") == ETF_TYPE_ID and "etf_trigger_pct" in ct:
        return ct["etf_trigger_pct"], ct["etf_trim_to_pct"]
    return ct["trigger_pct"], ct["trim_to_pct"]


def commission(inst: dict, rules: dict, side: str) -> float:
    """eToro commission for one order. Stocks pay on open and on close; ETFs pay none."""
    c = rules.get("costs", {})
    if inst.get("type_id") == ETF_TYPE_ID:
        return c.get("etf_commission_usd", 0.0)
    return c.get("stock_commission_open_usd" if side == "buy" else "stock_commission_close_usd", 0.0)


def round_trip_cost_pct(inst: dict, amount: float, rules: dict) -> float:
    """Open + close commission + bid/ask spread, as a share of the trade."""
    if amount <= 0:
        return float("inf")
    bid, ask = inst.get("bid") or 0, inst.get("ask") or 0
    spread = (ask - bid) / ((ask + bid) / 2) if bid and ask else 0.0
    return (commission(inst, rules, "buy") + commission(inst, rules, "sell")) / amount + spread


def economic_min(inst: dict, rules: dict) -> float:
    """Smallest buy whose open+close commission plus spread fits under max_round_trip_cost_pct."""
    lim = rules.get("costs", {}).get("max_round_trip_cost_pct", 1.0)
    bid, ask = inst.get("bid") or 0, inst.get("ask") or 0
    spread = (ask - bid) / ((ask + bid) / 2) if bid and ask else 0.0
    fees = commission(inst, rules, "buy") + commission(inst, rules, "sell")
    if fees == 0:
        return 0.0
    if lim <= spread:
        return float("inf")
    return math.ceil(fees / (lim - spread) * 100 + 1) / 100  # round up to the cent, plus a cent of margin


def min_order(inst: dict, rules: dict) -> float:
    a = rules["allocation"]
    if inst.get("type_id") == ETF_TYPE_ID:
        return a.get("min_etf_order_usd", a["min_order_usd"])
    return a["min_order_usd"]


def rank_key(p: dict):
    return (CONVICTION_RANK.get(p.get("conviction"), 9), len(p.get("risk_flags", [])),
            -(p.get("pct_below_52wk_high") or 0.0), p["symbol"])


def floor_units(x: float, places: int = 6) -> float:
    f = 10 ** places
    return math.floor(x * f) / f
