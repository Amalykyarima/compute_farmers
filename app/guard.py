"""Hard budget invariant: spent + reserved + worst_case <= cap, checked before any compute is used."""
from . import db, ledger


class Refused(Exception):
    def __init__(self, arithmetic: dict):
        super().__init__(arithmetic["reason"])
        self.arithmetic = arithmetic


class DuplicateKey(Exception):
    pass


def state() -> dict:
    b = db.one("SELECT cap, spent, reserved FROM budget")
    return {**b, "remaining": b["cap"] - b["spent"] - b["reserved"]}


def reserve(key: str, amount: int, context: dict) -> dict:
    if amount <= 0:
        raise ValueError("reservation must be positive")
    with db.tx() as c:
        if c.execute("SELECT 1 FROM reservations WHERE key=?", (key,)).fetchone():
            raise DuplicateKey(key)
        b = c.execute("SELECT * FROM budget").fetchone()
        remaining = b["cap"] - b["spent"] - b["reserved"]
        info = {"cap_micro": b["cap"], "spent_micro": b["spent"], "reserved_micro": b["reserved"],
                "requested_micro": amount, "remaining_micro": remaining, **context}
        admitted = b["spent"] + b["reserved"] + amount <= b["cap"]
        if admitted:
            c.execute("INSERT INTO reservations VALUES(?,?,'open',NULL)", (key, amount))
            c.execute("UPDATE budget SET reserved = reserved + ?", (amount,))
            ledger.append(c, "budget_reserved", key, info)
        else:
            info["reason"] = "spent + reserved + requested would exceed the cap"
            ledger.append(c, "budget_denied", key, info)
    if not admitted:  # raised after commit, so the denial itself stays on the ledger
        raise Refused(info)
    return info


def _close(c, key: str, status: str, settled: int) -> int:
    r = c.execute("SELECT * FROM reservations WHERE key=? AND status='open'", (key,)).fetchone()
    if not r:
        raise ValueError(f"no open reservation for {key}")
    c.execute("UPDATE reservations SET status=?, settled=? WHERE key=?", (status, settled, key))
    c.execute("UPDATE budget SET reserved = reserved - ?, spent = spent + ?", (r["amount"], settled))
    return r["amount"]


def settle(c, key: str, measured: int) -> None:
    reserved = _close(c, key, "settled", measured)
    ledger.append(c, "budget_settled", key,
                  {"reserved_micro": reserved, "measured_micro": measured, "returned_micro": reserved - measured})


def release(c, key: str, reason: str) -> None:
    amount = _close(c, key, "released", 0)
    ledger.append(c, "budget_released", key, {"released_micro": amount, "reason": reason})


def set_cap(cap: int) -> dict:
    with db.tx() as c:
        b = c.execute("SELECT * FROM budget").fetchone()
        if cap < b["spent"] + b["reserved"]:
            raise ValueError("cap cannot be set below what is already spent and reserved")
        c.execute("UPDATE budget SET cap=?", (cap,))
        ledger.append(c, "budget_cap_changed", "budget", {"from_micro": b["cap"], "to_micro": cap})
    return state()


def recover() -> None:
    """Release reservations left open by a crash or restart."""
    with db.tx() as c:
        for r in c.execute("SELECT key FROM reservations WHERE status='open'").fetchall():
            release(c, r["key"], "control plane restarted while request was in flight")
