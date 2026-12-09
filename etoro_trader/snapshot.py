"""Build a normalized snapshot from eToro connector output or the paper ledger.

The eToro MCP connector can only be called by Claude, not by Python. So each
cycle Claude saves the raw connector output to files, and this module turns
them into one snapshot the engine reads:

  data/<account>/portfolio.json  raw get-my-portfolio-summary output
                                 (includePositions=true for open dates)
  data/market.json               {"as_of":..., "instruments": {SYM: {...}}}

market.json per instrument:
  instrument_id, type_id (instrumentTypeID), industry_id, bid, ask,
  allow_open, min_exposure, allowed_leverages_long,
  weekly: [[YYYY-MM-DD, close], ...] oldest first (>= 41 weeks),
  next_earnings_date (YYYY-MM-DD or null)
"""
from __future__ import annotations


def settlement_by_instrument(raw: dict | None) -> dict[int, list[int]]:
    """From the raw /api/v1/trading/info/portfolio body: instrumentID -> settlementTypeIDs
    of its open positions (0 CFD, 1 Real Asset, ...)."""
    out: dict[int, set] = {}
    for p in ((raw or {}).get("clientPortfolio") or {}).get("positions", []):
        if "settlementTypeID" in p:
            out.setdefault(p["instrumentID"], set()).add(p["settlementTypeID"])
    return {k: sorted(v) for k, v in out.items()}


def from_etoro_portfolio(account: str, portfolio: dict, market: dict, raw_positions: dict | None = None) -> dict:
    if account not in ("real", "demo"):
        raise ValueError("account must be real or demo")
    if portfolio.get("account") and portfolio["account"] != account:
        raise ValueError(f"portfolio file is for {portfolio['account']}, not {account}")
    t = portfolio["totals"]
    settle = settlement_by_instrument(raw_positions)
    positions = []
    for h in portfolio.get("holdings", []):
        sym = h["market"]["symbol"]
        opened = None
        for p in h.get("positions") or []:
            od = p.get("openDateTime") or p.get("openTime") or p.get("openDate")
            if od and (opened is None or od[:10] < opened):
                opened = od[:10]
        positions.append({
            "symbol": sym, "instrument_id": h["market"]["instrumentId"], "units": h["units"],
            "avg_open_rate": h["avgOpenRate"], "value": h["value"], "leverage": h.get("avgLeverage", 1),
            "direction": "short" if h.get("hasLongAndShort") or (h.get("units", 0) < 0) else "long",
            "opened": opened,
            "settlement_types": settle.get(h["market"]["instrumentId"]),  # None = not checked
        })
    pending = []
    for o in portfolio.get("pendingOrders", []) or []:
        pending.append({
            "symbol": o["market"]["symbol"], "side": o.get("transaction") or "buy",
            "type": o.get("type"), "amount": o.get("requestedAmount", 0),
            "trigger_rate": o.get("requestedTriggerRate"), "leverage": o.get("leverage", 1),
            "status": o.get("status"),
        })
    return {
        "account": account, "as_of": portfolio.get("timestamp") or market["as_of"],
        "total_value": t["totalValue"], "cash_available": t["availableCash"],
        "cash_frozen": t.get("frozenCash", 0.0),
        "positions": positions, "pending_orders": pending, "market": market["instruments"],
    }


def from_ledger(ledger: dict, market: dict) -> dict:
    inst = market["instruments"]
    positions, total = [], ledger["cash"]
    missing = [s for s in ledger["positions"] if s not in inst]
    if missing:
        raise ValueError(f"market.json lacks held symbols: {missing}")
    for sym, p in ledger["positions"].items():
        if p["units"] <= 0:
            continue
        v = p["units"] * inst[sym]["bid"]
        total += v
        positions.append({"symbol": sym, "instrument_id": p["instrument_id"], "units": p["units"],
                          "avg_open_rate": p["avg_open_rate"], "value": v, "leverage": 1,
                          "direction": "long", "opened": p.get("opened")})
    return {"account": "paper", "as_of": market["as_of"], "total_value": total,
            "cash_available": ledger["cash"], "cash_frozen": 0.0,
            "positions": positions, "pending_orders": [], "market": inst}
