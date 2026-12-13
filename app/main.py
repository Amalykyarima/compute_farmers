"""Runway control plane: API and dashboard in one process."""
import os
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from . import credit, db, guard, inference, ledger, nodes, outage, partners, router

load_dotenv(db.HOME / ".env")
DEFAULT_CAP = int(os.environ.get("BUDGET_CAP_MICRO_GBP") or 50_000)
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


def seed() -> None:
    nodes.register("node-a", os.environ.get("OLLAMA_NODE_A_URL") or "http://127.0.0.1:11434",
                   "Local Ollama process on this laptop", 2_000_000, 2)
    nodes.register("node-b", os.environ.get("OLLAMA_NODE_B_URL") or "http://127.0.0.1:11435",
                   "Second Ollama process, same laptop", 1_500_000, 2)
    nodes.register("node-offline", "http://127.0.0.1:11999", "Deliberately offline", 1_000_000, 2)
    nodes.check_many([n["id"] for n in nodes.all_nodes()])


@asynccontextmanager
async def lifespan(_app):
    db.init(DEFAULT_CAP)
    guard.recover()
    with db.tx() as c:
        ledger.append(c, "boot", "control-plane", {"version": "0.1.0"})
    if not nodes.all_nodes():
        seed()
    credit.update()
    yield


app = FastAPI(title="Runway", lifespan=lifespan)


class NodeIn(BaseModel):
    name: Name
    endpoint: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^https?://[^\s/]+", max_length=300)]
    hardware: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    hourly_rate_micro: int = Field(gt=0, le=1_000_000_000)
    max_concurrency: int = Field(2, ge=1, le=64)


class CapIn(BaseModel):
    cap_micro: int = Field(ge=0, le=1_000_000_000_000)


class DeployIn(BaseModel):
    model: Name


class InferenceIn(BaseModel):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]
    model: Name
    max_tokens: int = Field(128, ge=1, le=100_000)
    node_id: str | None = None
    idempotency_key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")] | None = None


def need_node(node_id: str) -> dict:
    n = nodes.get(node_id)
    if not n:
        raise HTTPException(404, "node not found")
    return n


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/status")
def status():
    head = db.one("SELECT COUNT(*) AS records, MAX(seq) AS seq FROM ledger")
    last = db.one("SELECT record_hash FROM ledger ORDER BY seq DESC LIMIT 1")
    return {"budget": guard.state(), "nodes": nodes.all_nodes(), "timeline": ledger.records(limit=40),
            "analytics": inference.analytics(), "credit": credit.assess(), "partners": partners.status(), "default_model": os.environ.get("DEFAULT_MODEL") or "qwen2.5:0.5b", "market_rate": partners.cached_rate(),
            "ledger": {"records": head["records"], "head": last["record_hash"], "key_fingerprint": ledger.fingerprint()}}


@app.post("/api/nodes", status_code=201)
def add_node(body: NodeIn):
    node = nodes.health_check(nodes.register(**body.model_dump()))
    credit.update()
    return node


@app.delete("/api/nodes/{node_id}", status_code=204)
def delete_node(node_id: str):
    if nodes.in_flight(node_id):
        raise HTTPException(409, "node has requests in flight")
    if not nodes.remove(node_id):
        raise HTTPException(404, "node not found")
    credit.update()


@app.post("/api/nodes/{node_id}/health-check")
def check_node(node_id: str):
    need_node(node_id)
    node = nodes.health_check(node_id)
    credit.update()
    return node


@app.post("/api/nodes/{node_id}/deploy")
def deploy(node_id: str, body: DeployIn):
    try:
        return nodes.deploy_model(need_node(node_id), body.model)
    except ValueError as e:
        raise HTTPException(409, str(e))
    except httpx.HTTPError as e:
        raise HTTPException(502, f"deploy failed: {nodes.describe(e)}")


@app.put("/api/budget")
def budget(body: CapIn):
    try:
        return guard.set_cap(body.cap_micro)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/routing/preview")
def preview(model: str):
    nodes.refresh_stale()
    return router.route(nodes.all_nodes(model), model)


@app.post("/api/inference")
def infer(body: InferenceIn):
    key = body.idempotency_key or "req-" + uuid.uuid4().hex[:12]
    try:
        return inference.run(key, body.prompt, body.model, body.max_tokens, body.node_id)
    except inference.NoNode as e:
        return JSONResponse({"error": "no_eligible_node", "message": str(e), "routing": e.decision}, 409)
    except guard.DuplicateKey:
        return JSONResponse({"error": "duplicate", "message": "this idempotency key was already used"}, 409)
    except guard.Refused as e:
        return JSONResponse({"error": "budget_denied", "message": str(e), "arithmetic": e.arithmetic}, 402)
    except inference.NodeFailed as e:
        return JSONResponse({"error": "node_failed", "message": str(e), "charged_micro": e.charged_micro}, 502)
    finally:
        credit.update()


@app.post("/api/ledger/verify")
def verify():
    return ledger.verify()


@app.post("/api/ledger/tamper-demo")
def tamper():
    return ledger.tamper_demo()


@app.get("/api/ledger/export")
def export():
    return {"public_key_pem": ledger.public_key_pem(), "records": ledger.records()}


@app.get("/api/statement")
def statement():
    return inference.statement()


@app.post("/api/market-rate")
def market_rate():
    return partners.gpu_rate()


@app.post("/api/demo/outage/{action}")
def demo_outage(action: Literal["stop", "start"]):
    """Really stops or restarts node-b's Ollama process, then health-checks it like any other node."""
    node = next((n for n in nodes.all_nodes() if n["endpoint"] == outage.node_url()), None)
    if not node:
        raise HTTPException(409, "node-b is not registered")
    if nodes.in_flight(node["id"]):
        raise HTTPException(409, "node-b has requests in flight")
    try:
        outage.stop() if action == "stop" else outage.start(os.environ.get("DEFAULT_MODEL") or "qwen2.5:0.5b")
    except ValueError as e:
        raise HTTPException(409, str(e))
    nodes.health_check(node["id"])
    return credit.update()


@app.post("/api/reset")
def reset():
    """Resets nodes, requests and budget. The ledger is append-only, so it records the reset and carries on."""
    with nodes.flight_lock:
        if nodes.total_in_flight():
            raise HTTPException(409, "requests are in flight")
        with db.tx() as c:
            for table in ("nodes", "requests", "reservations"):
                c.execute(f"DELETE FROM {table}")
            c.execute("UPDATE budget SET cap=?, spent=0, reserved=0", (DEFAULT_CAP,))
            ledger.append(c, "demo_reset", "control-plane", {"cap_micro": DEFAULT_CAP})
    seed()
    return {"ok": True}


app.mount("/", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "..", "web"), html=True))
