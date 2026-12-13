"""A credit line that reads its own collateral.

The limit is computed only from signed ledger records: no valid proof, no credit.
Loan terms are illustrative assumptions. No real loan or money is involved.
"""
import threading

from . import db, ledger

NODE_VALUE_MICRO = 15_000_000_000   # £15,000 assumed collateral value per node
ADVANCE_PERCENT = 60                # lender advances 60% of proven collateral
MIN_LIVE_NODES = 2
MAX_COST_PER_1K_MICRO = 50_000      # £0.05 per 1k output tokens
_lock = threading.Lock()


def evaluate(recs: list[dict], chain_ok: bool) -> dict:
    """Pure function of the ledger since the last reset."""
    start = max((i for i, r in enumerate(recs) if r["event_type"] == "demo_reset"), default=0)
    fleet: dict[str, dict] = {}
    cost = tokens = 0
    for r in recs[start:]:
        kind, p = r["event_type"], r["payload"]
        if kind == "node_registered":
            fleet[r["subject"]] = {"name": p["name"], "live": False, "proof_seq": None}
        elif kind == "node_removed":
            fleet.pop(r["subject"], None)
        elif kind == "health_check" and r["subject"] in fleet:
            fleet[r["subject"]].update(live=p["status"] == "healthy", proof_seq=r["seq"])
        elif kind == "inference_completed" and p["output_tokens"]:
            cost += p["cost_micro"]
            tokens += p["output_tokens"]
    live = [n for n in fleet.values() if n["live"]]
    per_1k = cost * 1000 // tokens if tokens else None
    covenants = [
        {"name": "Evidence intact", "ok": chain_ok,
         "detail": "signed chain verifies" if chain_ok else "signed chain does not verify"},
        {"name": f"At least {MIN_LIVE_NODES} nodes proven live", "ok": len(live) >= MIN_LIVE_NODES,
         "detail": f"{len(live)} of {len(fleet)} passed their latest check"},
        {"name": "Cost per 1k tokens within £0.05", "ok": per_1k is not None and per_1k <= MAX_COST_PER_1K_MICRO,
         "detail": f"£{per_1k / 1e6:.5f} measured" if per_1k is not None else "no delivery proven yet"},
    ]
    base = len(live) * NODE_VALUE_MICRO * ADVANCE_PERCENT // 100 if chain_ok else 0
    open_ = all(c["ok"] for c in covenants)
    return {"open": open_, "available_micro": base if open_ else 0, "borrowing_base_micro": base,
            "full_base_micro": len(fleet) * NODE_VALUE_MICRO * ADVANCE_PERCENT // 100,
            "node_value_micro": NODE_VALUE_MICRO, "advance_percent": ADVANCE_PERCENT,
            "nodes": list(fleet.values()), "covenants": covenants}


def assess() -> dict:
    return evaluate(ledger.records(), ledger.verify()["ok"])


def update() -> dict:
    """Sign a record whenever the credit available changes."""
    with _lock:
        now = assess()
        last = db.one("SELECT event_type, payload FROM ledger WHERE event_type IN "
                      "('credit_line_changed','demo_reset') ORDER BY seq DESC LIMIT 1")
        before = 0
        if last and last["event_type"] == "credit_line_changed":
            before = ledger.json.loads(last["payload"])["to_micro"]
        if before != now["available_micro"]:
            failed = [f"{c['name']}: {c['detail']}" for c in now["covenants"] if not c["ok"]]
            with db.tx() as c:
                ledger.append(c, "credit_line_changed", "credit-line",
                              {"from_micro": before, "to_micro": now["available_micro"], "breached": failed})
        return now
