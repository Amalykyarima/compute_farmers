"""SQLite storage. All money is integer micro-pounds (1 = £0.000001)."""
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HOME = Path(os.environ.get("RUNWAY_HOME", Path(__file__).resolve().parent.parent))
DB_PATH = HOME / "data" / "runway.db"
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, endpoint TEXT NOT NULL, hardware TEXT NOT NULL,
  hourly_rate_micro INTEGER NOT NULL, rate_source TEXT NOT NULL, max_concurrency INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'unknown', api TEXT, rtt_us INTEGER, models TEXT NOT NULL DEFAULT '[]',
  checked_at TEXT, last_error TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests(
  id TEXT PRIMARY KEY, node_id TEXT NOT NULL, node_name TEXT NOT NULL, model TEXT NOT NULL,
  status TEXT NOT NULL, prompt_tokens INTEGER, output_tokens INTEGER, wall_ms INTEGER,
  cost_micro INTEGER, response TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS budget(
  id INTEGER PRIMARY KEY CHECK(id = 1), cap INTEGER NOT NULL, spent INTEGER NOT NULL, reserved INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reservations(
  key TEXT PRIMARY KEY, amount INTEGER NOT NULL, status TEXT NOT NULL, settled INTEGER);
CREATE TABLE IF NOT EXISTS ledger(
  seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, event_type TEXT NOT NULL, subject TEXT NOT NULL,
  prev_hash TEXT NOT NULL, payload TEXT NOT NULL, record_hash TEXT NOT NULL,
  signature TEXT NOT NULL, key_fingerprint TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init(default_cap: int) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.executescript(SCHEMA)
            conn.execute("INSERT OR IGNORE INTO budget VALUES(1, ?, 0, 0)", (default_cap,))
        finally:
            conn.close()


@contextmanager
def tx():
    """One serialised write transaction. State changes and their ledger record commit together."""
    with _lock:
        conn = _connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def rows(sql: str, args=()) -> list[dict]:
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def one(sql: str, args=()) -> dict | None:
    found = rows(sql, args)
    return found[0] if found else None
