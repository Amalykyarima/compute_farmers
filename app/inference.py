"""Inference path: route -> reserve worst case -> run -> settle on measured cost."""
import json
import time

import httpx

from . import db, guard, ledger, nodes, partners, router

OVERHEAD_MS = 8_000   # allowance for model load and prompt processing
SAFETY = 1.5          # generation may run this much slower than the measured median
STOP_EARLY_MS = 250   # cut the call off just before the reservation is used up


class NoNode(Exception):
    def __init__(self, decision):
        super().__init__(decision["explanation"])
        self.decision = decision


class NodeFailed(Exception):
    def __init__(self, message, charged_micro):
        super().__init__(message)
        self.charged_micro = charged_micro


def worst_case_ms(max_tokens: int, tps: float) -> int:
    return int(max_tokens / tps * 1000 * SAFETY) + OVERHEAD_MS


def _call(node: dict, model: str, prompt: str, max_tokens: int, limit_ms: int) -> dict:
    """The time limit is what the reservation pays for, so a slow node cannot overrun the cap."""
    messages = [{"role": "user", "content": prompt}]
    timeout = httpx.Timeout((limit_ms - STOP_EARLY_MS) / 1000, connect=3)
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        if node["api"] == "openai":
            r = client.post(node["endpoint"] + "/v1/chat/completions",
                            json={"model": model, "messages": messages, "max_tokens": max_tokens})
            r.raise_for_status()
            body = r.json()
            usage = body.get("usage") or {}
            return {"text": body["choices"][0]["message"]["content"], "prompt_tokens": usage.get("prompt_tokens"),
                    "output_tokens": usage.get("completion_tokens")}
        r = client.post(node["endpoint"] + "/api/chat",
                        json={"model": model, "messages": messages, "stream": False, "keep_alive": "60m",
                              "options": {"num_predict": max_tokens}})
        r.raise_for_status()
        body = r.json()
        return {"text": body["message"]["content"], "prompt_tokens": body.get("prompt_eval_count"),
                "output_tokens": body.get("eval_count")}


def _record_failure(key, node, model, error, wall_ms, consumed) -> int:
    """Charge wall-clock time if the node may have done work; otherwise return the whole reservation."""
    charged = nodes.cost_micro(wall_ms, node["hourly_rate_micro"]) if consumed else 0
    with db.tx() as c:
        if consumed:
            guard.settle(c, key, charged)
        else:
            guard.release(c, key, error[:300])
        c.execute("INSERT INTO requests VALUES(?,?,?,?,'failed',NULL,NULL,?,?,NULL,?)",
                  (key, node["id"], node["name"], model, wall_ms, charged, db.now()))
        ledger.append(c, "inference_failed", key, {"node": node["name"], "model": model, "error": error[:300],
                                                   "wall_ms": wall_ms, "charged_micro": charged})
    return charged


def run(key: str, prompt: str, model: str, max_tokens: int, pinned: str | None) -> dict:
    previous = db.one("SELECT response FROM requests WHERE id=? AND status='completed'", (key,))
    if previous:
        return {**json.loads(previous["response"]), "replayed": True}

    nodes.refresh_stale()
    with nodes.flight_lock:  # pick a node and take its slot in one step
        fleet = nodes.all_nodes(model)
        decision = router.route(fleet, model, pinned)
        node = next((n for n in fleet if n["id"] == decision["winner"]), None)
        if node:
            nodes.change_flight(node["id"], +1)
    try:
        with db.tx() as c:
            ledger.append(c, "routing_decision", key, {
                "model": model, "winner": node["name"] if node else None, "explanation": decision["explanation"],
                "scores_e4": {x["name"]: round(x["score"] * 10_000) for x in decision["candidates"]},
                "excluded": {x["name"]: x["reason"] for x in decision["excluded"]}})
        if not node:
            raise NoNode(decision)

        limit_ms = worst_case_ms(max_tokens, node["tps"])
        requested = nodes.cost_micro(limit_ms, node["hourly_rate_micro"])
        try:
            guard.reserve(key, requested, {"node": node["name"], "model": model, "max_tokens": max_tokens})
        except guard.Refused as e:
            partners.notify_denied(key, e.arithmetic)
            raise

        start = time.perf_counter()
        try:
            out = _call(node, model, prompt, max_tokens, limit_ms)
        except Exception as e:
            wall_ms = int((time.perf_counter() - start) * 1000)
            never_started = isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
            error = nodes.describe(e)
            if isinstance(e, httpx.ReadTimeout):
                error = f"stopped after {wall_ms} ms: the reserved compute time was used up"
            charged = _record_failure(key, node, model, error, wall_ms, not never_started)
            if never_started:
                nodes.health_check(node["id"])
            raise NodeFailed(f"{node['name']}: {error}", charged) from e

        wall_ms = max(1, int((time.perf_counter() - start) * 1000))
        cost = nodes.cost_micro(wall_ms, node["hourly_rate_micro"])
        tokens = out["output_tokens"]
        result = {"request_id": key, "node": node["name"], "model": model, "text": out["text"],
                  "prompt_tokens": out["prompt_tokens"], "output_tokens": tokens, "wall_ms": wall_ms,
                  "tokens_per_sec": round(tokens * 1000 / wall_ms, 1) if tokens else None,
                  "reserved_micro": requested, "cost_micro": cost,
                  "cost_per_1k_micro": round(cost * 1000 / tokens) if tokens else None,
                  "rate_source": node["rate_source"], "routing": decision}
        with db.tx() as c:
            guard.settle(c, key, cost)
            c.execute("INSERT INTO requests VALUES(?,?,?,?,'completed',?,?,?,?,?,?)",
                      (key, node["id"], node["name"], model, out["prompt_tokens"], tokens, wall_ms, cost,
                       json.dumps(result), db.now()))
            ledger.append(c, "inference_completed", key, {
                "node": node["name"], "model": model, "prompt_tokens": out["prompt_tokens"], "output_tokens": tokens,
                "wall_ms": wall_ms, "cost_micro": cost, "cost_per_1k_output_micro": result["cost_per_1k_micro"]})
        return {**result, "replayed": False}
    finally:
        if node:
            with nodes.flight_lock:
                nodes.change_flight(node["id"], -1)


def analytics() -> dict:
    def grouped(column):
        return db.rows(f"SELECT {column} AS name, COUNT(*) AS requests, SUM(output_tokens) AS output_tokens, "
                       f"SUM(cost_micro) AS cost_micro, SUM(wall_ms) AS wall_ms, "
                       f"SUM(cost_micro)*1000/SUM(output_tokens) AS cost_per_1k_micro "
                       f"FROM requests WHERE status='completed' AND output_tokens>0 GROUP BY {column} ORDER BY 6")
    return {"by_node": grouped("node_name"), "by_model": grouped("model")}


def statement() -> dict:
    """Signed summary of what the fleet delivered since the last reset. No prompts or completions."""
    recs = ledger.records()
    start = max((r["seq"] for r in recs if r["event_type"] == "demo_reset"), default=0)
    checks: dict[str, dict] = {}
    for r in recs[start:]:
        if r["event_type"] == "health_check":
            c = checks.setdefault(r["payload"]["name"], {"checks": 0, "passed": 0})
            c["checks"] += 1
            c["passed"] += r["payload"]["status"] == "healthy"
    totals = db.one("SELECT COUNT(*) AS requests, COALESCE(SUM(status='completed'),0) AS completed, "
                    "COALESCE(SUM(output_tokens),0) AS output_tokens, COALESCE(SUM(wall_ms),0) AS compute_ms, "
                    "COALESCE(SUM(cost_micro),0) AS cost_micro FROM requests")
    b = guard.state()
    return ledger.sign_document({
        "type": "runway_delivery_statement", "currency": "GBP", "unit": "micro", "issued_at": db.now(),
        "period": {"from_seq": start, "from_ts": recs[start]["ts"], "to_seq": recs[-1]["seq"], "to_ts": recs[-1]["ts"]},
        "delivered": totals, "by_node": analytics()["by_node"], "health_checks": checks,
        "budget": {"cap_micro": b["cap"], "spent_micro": b["spent"]},
        "denials": sum(r["event_type"] == "budget_denied" for r in recs[start:]),
        "rates": "operator-entered demo rates (assumption)", "chain_head": recs[-1]["record_hash"]})
