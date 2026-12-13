"""Core invariants, run against a throwaway database and a stub node that counts the calls it receives."""
import json
import os
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ["RUNWAY_HOME"] = tempfile.mkdtemp(prefix="runway-test-")
os.environ["BUDGET_CAP_MICRO_GBP"] = "50000"
os.environ["LINKUP_API_KEY"] = os.environ["N8N_WEBHOOK_URL"] = ""


class Stub(BaseHTTPRequestHandler):
    chats = 0
    delay = 0.02

    def _send(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send({"models": [{"name": "m1"}, {"name": "nomic-embed-text"}]})

    def do_POST(self):
        Stub.chats += 1
        self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(Stub.delay)
        self._send({"message": {"content": "hi"}, "prompt_eval_count": 3, "eval_count": 10})

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_port}"
os.environ["OLLAMA_NODE_A_URL"] = os.environ["OLLAMA_NODE_B_URL"] = URL

from fastapi.testclient import TestClient  # noqa: E402

from app import credit, db, guard, inference, ledger, main, router  # noqa: E402


@pytest.fixture()
def client():
    with TestClient(main.app) as c:
        assert c.post("/api/reset").status_code == 200
        Stub.chats, Stub.delay = 0, 0.02
        yield c


def ask(client, **kw):
    return client.post("/api/inference", json={"prompt": "hi", "model": "m1", "max_tokens": 16, **kw})


def test_guard_boundary(client):
    guard.set_cap(1000)
    guard.reserve("exact-cap", 1000, {})  # exactly at the cap is admitted
    with pytest.raises(guard.Refused):
        guard.reserve("one-over", 1, {})
    assert guard.state() == {"cap": 1000, "spent": 0, "reserved": 1000, "remaining": 0}
    with pytest.raises(guard.DuplicateKey):
        guard.reserve("exact-cap", 1, {})


def test_concurrent_reservations_never_pass_the_cap(client):
    guard.set_cap(1000)

    def attempt(i):
        try:
            guard.reserve(f"key-{i}", 300, {})
        except guard.Refused:
            pass

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert guard.state()["reserved"] == 900
    assert ledger.verify()["ok"]


def test_request_settles_on_measured_cost(client):
    r = ask(client).json()
    assert r["output_tokens"] == 10 and r["cost_per_1k_micro"] == r["cost_micro"] * 100
    b = guard.state()
    assert b["spent"] == r["cost_micro"] and b["reserved"] == 0
    assert "node-offline" in {x["name"] for x in r["routing"]["excluded"]}


def test_denied_request_never_reaches_the_node(client):
    guard.set_cap(1)
    r = ask(client)
    assert r.status_code == 402
    assert r.json()["arithmetic"]["remaining_micro"] == 1
    assert Stub.chats == 0 and guard.state()["spent"] == 0


def test_retry_with_same_key_is_not_charged_twice(client):
    first = ask(client, idempotency_key="same-key-1").json()
    second = ask(client, idempotency_key="same-key-1").json()
    assert second["replayed"] and second["cost_micro"] == first["cost_micro"]
    assert Stub.chats == 1 and guard.state()["spent"] == first["cost_micro"]


def test_slow_node_is_cut_off_inside_its_reservation(client, monkeypatch):
    monkeypatch.setattr(inference, "worst_case_ms", lambda *_: 600)
    Stub.delay = 2
    guard.set_cap(400)
    assert ask(client).status_code == 502
    b = guard.state()
    assert 0 < b["spent"] <= b["cap"] and b["reserved"] == 0


def test_no_eligible_node(client):
    r = ask(client, model="missing")
    assert r.status_code == 409 and len(r.json()["routing"]["excluded"]) == 3


def test_router_prefers_cheaper_node():
    base = {"status": "healthy", "last_error": None, "models": ["m"], "in_flight": 0, "max_concurrency": 2, "rtt_us": 2000}
    d = router.route([{**base, "id": "1", "name": "dear", "cost_per_1k_micro": 20000},
                      {**base, "id": "2", "name": "cheap", "cost_per_1k_micro": 5000}], "m")
    assert d["winner"] == "2"


def test_tampering_is_detected_and_real_chain_untouched(client):
    ask(client)
    t = client.post("/api/ledger/tamper-demo").json()
    assert not t["result"]["ok"] and f"record {t['result']['first_failure']['seq']}:" in t["change"]
    assert t["real_chain"]["ok"]
    recs = ledger.records()
    del recs[2]
    assert ledger.verify_records(recs, ledger._private_key().public_key())["first_failure"]["seq"] == 3


def test_signed_records_reject_floats():
    with pytest.raises(TypeError):
        ledger.canonical({"cost": 0.1})


def test_private_key_is_not_exposed(client):
    for path in ("/api/status", "/api/ledger/export", "/api/statement"):
        assert "PRIVATE KEY" not in client.get(path).text
    assert db.one("SELECT COUNT(*) AS n FROM ledger WHERE payload LIKE '%PRIVATE%'")["n"] == 0


def test_credit_line_follows_signed_proof(client, monkeypatch):
    assert client.get("/api/status").json()["credit"]["available_micro"] == 0  # nothing delivered yet
    ask(client)
    line = client.get("/api/status").json()["credit"]
    assert line["open"] and line["available_micro"] == 18_000_000_000
    node_b = next(n for n in client.get("/api/status").json()["nodes"] if n["name"] == "node-b")
    with db.tx() as c:
        c.execute("UPDATE nodes SET endpoint='http://127.0.0.1:11999' WHERE id=?", (node_b["id"],))
    client.post(f"/api/nodes/{node_b['id']}/health-check")
    line = client.get("/api/status").json()["credit"]
    assert not line["open"] and line["available_micro"] == 0 and line["borrowing_base_micro"] == 9_000_000_000
    last = [r for r in ledger.records() if r["event_type"] == "credit_line_changed"][-1]["payload"]
    assert last["from_micro"] == 18_000_000_000 and last["to_micro"] == 0 and last["breached"]
    assert ledger.verify()["ok"]


def test_no_credit_without_valid_evidence(client):
    ask(client)
    assert credit.evaluate(ledger.records(), chain_ok=False)["available_micro"] == 0
