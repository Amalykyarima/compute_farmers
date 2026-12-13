"""Node registry, real health checks, model discovery and measured throughput."""
import json
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx

from . import db, ledger

STALE_SECONDS = 60
DEFAULT_TPS = 5.0  # conservative prior until a real request has been measured
_in_flight: dict[str, int] = {}
flight_lock = threading.Lock()


def in_flight(node_id: str) -> int:
    return _in_flight.get(node_id, 0)


def change_flight(node_id: str, delta: int) -> None:
    _in_flight[node_id] = _in_flight.get(node_id, 0) + delta


def total_in_flight() -> int:
    return sum(_in_flight.values())


def cost_micro(wall_ms: int, hourly_rate_micro: int) -> int:
    """Wall-clock time x hourly rate, rounded up to a whole micro-pound."""
    return max(1, -(-wall_ms * hourly_rate_micro // 3_600_000))


def throughput(node_id: str, model: str | None) -> tuple[float, str]:
    """Median tokens/sec over wall-clock time, and where the figure came from."""
    base = ("SELECT output_tokens*1000.0/wall_ms AS tps FROM requests WHERE status='completed' "
            "AND output_tokens>0 AND wall_ms>0 AND model=?")
    if model:
        own = db.rows(base + " AND node_id=? ORDER BY created_at DESC LIMIT 20", (model, node_id))
        if own:
            return statistics.median(r["tps"] for r in own), "measured on this node"
        fleet = db.rows(base + " ORDER BY created_at DESC LIMIT 20", (model,))
        if fleet:
            return statistics.median(r["tps"] for r in fleet), "measured on another node"
    return DEFAULT_TPS, "conservative default, not yet measured"


def _view(n: dict, model: str | None = None) -> dict:
    n["models"] = json.loads(n["models"])
    n["in_flight"] = in_flight(n["id"])
    n["gpu_utilisation"] = None  # not readable through the inference API, so reported as unavailable
    tps, source = throughput(n["id"], model)
    n["tps"], n["tps_source"] = tps, source
    n["cost_per_1k_micro"] = round(1000 / tps * n["hourly_rate_micro"] / 3600)
    return n


def all_nodes(model: str | None = None) -> list[dict]:
    return [_view(n, model) for n in db.rows("SELECT * FROM nodes ORDER BY created_at, name")]


def get(node_id: str, model: str | None = None) -> dict | None:
    n = db.one("SELECT * FROM nodes WHERE id=?", (node_id,))
    return _view(n, model) if n else None


def register(name, endpoint, hardware, hourly_rate_micro, max_concurrency,
             rate_source="demo rate (assumption)") -> str:
    node_id = "node-" + uuid.uuid4().hex[:8]
    with db.tx() as c:
        c.execute("INSERT INTO nodes(id,name,endpoint,hardware,hourly_rate_micro,rate_source,max_concurrency,created_at)"
                  " VALUES(?,?,?,?,?,?,?,?)",
                  (node_id, name, endpoint.rstrip("/"), hardware, hourly_rate_micro, rate_source, max_concurrency, db.now()))
        ledger.append(c, "node_registered", node_id,
                      {"name": name, "endpoint": endpoint, "hourly_rate_micro": hourly_rate_micro,
                       "rate_source": rate_source, "max_concurrency": max_concurrency})
    return node_id


def remove(node_id: str) -> bool:
    with db.tx() as c:
        n = c.execute("SELECT name FROM nodes WHERE id=?", (node_id,)).fetchone()
        if not n:
            return False
        c.execute("DELETE FROM nodes WHERE id=?", (node_id,))
        ledger.append(c, "node_removed", node_id, {"name": n["name"]})
    return True


def _probe(endpoint: str) -> dict:
    timeout = httpx.Timeout(3, connect=1)
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        start = time.perf_counter()
        r = client.get(endpoint + "/api/tags")
        api = "ollama"
        if r.status_code == 404:
            start = time.perf_counter()
            r = client.get(endpoint + "/v1/models")
            api = "openai"
        rtt_us = int((time.perf_counter() - start) * 1_000_000)
        r.raise_for_status()
        body = r.json()
    if api == "ollama":
        models = [m["name"] for m in body.get("models", [])
                  if ("completion" in m["capabilities"] if m.get("capabilities") else "embed" not in m["name"])]
    else:
        models = [m["id"] for m in body.get("data", []) if "embed" not in m["id"]]
    return {"api": api, "rtt_us": rtt_us, "models": sorted(models)}


def describe(e: Exception) -> str:
    if isinstance(e, httpx.ConnectTimeout):
        return "connection timed out"
    if isinstance(e, httpx.ConnectError):
        return "connection refused or host not found"
    if isinstance(e, httpx.TimeoutException):
        return "timed out"
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}: {e.response.text[:200]}"
    return f"{type(e).__name__}: {e}"


def health_check(node_id: str) -> dict | None:
    n = db.one("SELECT * FROM nodes WHERE id=?", (node_id,))
    if not n:
        return None
    try:
        found, status, error = _probe(n["endpoint"]), "healthy", None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError) as e:
        found, status, error = {"api": n["api"], "rtt_us": None, "models": []}, "unreachable", describe(e)
    with db.tx() as c:
        changed = c.execute("UPDATE nodes SET status=?, api=?, rtt_us=?, models=?, checked_at=?, last_error=? WHERE id=?",
                            (status, found["api"], found["rtt_us"], json.dumps(found["models"]), db.now(), error, node_id))
        if not changed.rowcount:
            return None  # removed while the check was running
        ledger.append(c, "health_check", node_id,
                      {"name": n["name"], "status": status, "rtt_us": found["rtt_us"], "error": error})
        if found["models"] and found["models"] != json.loads(n["models"]):
            ledger.append(c, "model_discovered", node_id, {"name": n["name"], "models": found["models"]})
    return get(node_id)


def check_many(node_ids: list[str]) -> None:
    if node_ids:
        with ThreadPoolExecutor(max_workers=min(8, len(node_ids))) as pool:
            list(pool.map(health_check, node_ids))


def refresh_stale() -> None:
    """Never route on an old health result."""
    cutoff = datetime.now(timezone.utc).timestamp() - STALE_SECONDS
    check_many([n["id"] for n in db.rows("SELECT id, checked_at FROM nodes")
                if not n["checked_at"] or datetime.fromisoformat(n["checked_at"]).timestamp() < cutoff])


def deploy_model(node: dict, model: str) -> dict:
    """Ask the node to pull a model, then rediscover what it serves."""
    if node["api"] != "ollama":
        raise ValueError("model deployment needs a healthy Ollama node")
    start = time.perf_counter()
    with httpx.Client(timeout=httpx.Timeout(600, connect=3), trust_env=False) as client:
        r = client.post(node["endpoint"] + "/api/pull", json={"model": model, "stream": False})
        r.raise_for_status()
    with db.tx() as c:
        ledger.append(c, "model_deployed", node["id"],
                      {"name": node["name"], "model": model, "wall_ms": int((time.perf_counter() - start) * 1000)})
    return health_check(node["id"])
