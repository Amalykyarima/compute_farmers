"""Append-only SHA-256 hash chain with Ed25519 signatures. A local signed log, not a blockchain.

Verify an exported chain without the app's database or private key:
    python -m app.ledger export.json <trusted key fingerprint>
"""
import hashlib
import json
import os
import sys
import threading

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from . import db

GENESIS = "0" * 64
KEY_PATH = db.HOME / ".runway" / "keys" / "ed25519.pem"
_key: Ed25519PrivateKey | None = None
_key_lock = threading.Lock()


def _reject_floats(value):
    if isinstance(value, float):
        raise TypeError("floats are not allowed in signed records; use integers")
    if isinstance(value, dict):
        for v in value.values():
            _reject_floats(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _reject_floats(v)


def canonical(obj) -> bytes:
    _reject_floats(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _private_key() -> Ed25519PrivateKey:
    global _key
    with _key_lock:
        if _key is None:
            if not KEY_PATH.exists():
                KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
                pem = Ed25519PrivateKey.generate().private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                with open(KEY_PATH, "xb") as f:  # "x": never overwrite an existing key
                    f.write(pem)
                os.chmod(KEY_PATH, 0o600)
            _key = serialization.load_pem_private_key(KEY_PATH.read_bytes(), password=None)
        return _key


def key_fingerprint(public_key: Ed25519PublicKey) -> str:
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()


def fingerprint() -> str:
    return key_fingerprint(_private_key().public_key())


def public_key_pem() -> str:
    return _private_key().public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()


def sign_document(body: dict) -> dict:
    digest = hashlib.sha256(canonical(body)).hexdigest()
    return {"body": body, "hash": digest, "signature": _private_key().sign(bytes.fromhex(digest)).hex(),
            "key_fingerprint": fingerprint()}


def _record_hash(rec: dict) -> str:
    body = {k: rec[k] for k in ("seq", "ts", "event_type", "subject", "prev_hash", "payload", "key_fingerprint")}
    return hashlib.sha256(canonical(body)).hexdigest()


def append(conn, event_type: str, subject: str, payload: dict) -> dict:
    """Must run inside db.tx(), so the record commits atomically with the change it describes."""
    last = conn.execute("SELECT seq, record_hash FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
    rec = {"seq": last["seq"] + 1 if last else 0, "ts": db.now(), "event_type": event_type, "subject": subject,
           "prev_hash": last["record_hash"] if last else GENESIS, "payload": payload,
           "key_fingerprint": fingerprint()}
    rec["record_hash"] = _record_hash(rec)
    rec["signature"] = _private_key().sign(bytes.fromhex(rec["record_hash"])).hex()
    conn.execute("INSERT INTO ledger VALUES(?,?,?,?,?,?,?,?,?)",
                 (rec["seq"], rec["ts"], event_type, subject, rec["prev_hash"], canonical(payload).decode(),
                  rec["record_hash"], rec["signature"], rec["key_fingerprint"]))
    return rec


def records(limit: int | None = None) -> list[dict]:
    """All records oldest first, or the newest `limit` records newest first."""
    if limit:
        found = db.rows("SELECT * FROM ledger ORDER BY seq DESC LIMIT ?", (limit,))
    else:
        found = db.rows("SELECT * FROM ledger ORDER BY seq")
    for r in found:
        r["payload"] = json.loads(r["payload"])
    return found


def verify_records(recs: list[dict], public_key: Ed25519PublicKey) -> dict:
    trusted = key_fingerprint(public_key)
    prev = GENESIS

    def fail(position, rec, reason):
        return {"ok": False, "records_checked": position, "key_fingerprint": trusted,
                "first_failure": {"seq": rec.get("seq", position), "reason": reason}}

    for i, rec in enumerate(recs):
        try:
            if rec["seq"] != i:
                return fail(i, rec, f"sequence break: expected {i}")
            if rec["prev_hash"] != prev:
                return fail(i, rec, "prev_hash does not match the previous record")
            if _record_hash(rec) != rec["record_hash"]:
                return fail(i, rec, "contents do not match record_hash")
            public_key.verify(bytes.fromhex(rec["signature"]), bytes.fromhex(rec["record_hash"]))
        except InvalidSignature:
            return fail(i, rec, "signature is not valid for the trusted key")
        except (KeyError, TypeError, ValueError) as e:
            return fail(i, rec, f"malformed record: {e}")
        prev = rec["record_hash"]
    return {"ok": True, "records_checked": len(recs), "key_fingerprint": trusted, "head": prev, "first_failure": None}


def verify() -> dict:
    return verify_records(records(), _private_key().public_key())


def tamper_demo() -> dict:
    """Edit one settled cost in an in-memory COPY and verify it. The stored chain is never written."""
    copy = records()
    target = next((r for r in reversed(copy) if r["event_type"] == "budget_settled"), copy[len(copy) // 2])
    if "measured_micro" in target["payload"]:
        before = target["payload"]["measured_micro"]
        target["payload"]["measured_micro"] = before // 2
        change = f"record {target['seq']}: settled cost changed from {before} to {before // 2} micro-GBP"
    else:
        target["subject"] += "x"
        change = f"record {target['seq']}: subject edited"
    return {"change": change, "result": verify_records(copy, _private_key().public_key()),
            "real_chain": verify()}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    with open(sys.argv[1], encoding="utf-8") as f:
        export = json.load(f)
    pub = serialization.load_pem_public_key(export["public_key_pem"].encode())
    if key_fingerprint(pub) != sys.argv[2]:
        sys.exit("FAIL: the export's public key does not match the fingerprint you trust")
    outcome = verify_records(export["records"], pub)
    print(json.dumps(outcome, indent=2))
    sys.exit(0 if outcome["ok"] else 1)
