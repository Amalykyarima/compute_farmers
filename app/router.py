"""Deterministic routing: filter, score, explain. Pure functions, no side effects, no LLM."""

WEIGHTS = {"latency": 0.45, "cost": 0.35, "load": 0.20}
LATENCY_REF_MS = 250      # a health-check round trip this slow scores 1.0
COST_REF_MICRO = 10_000   # £0.01 per 1k output tokens scores 1.0


def route(nodes: list[dict], model: str, pinned: str | None = None) -> dict:
    """Each node needs: id, name, status, last_error, models, in_flight, max_concurrency, rtt_us, cost_per_1k_micro."""
    candidates, excluded = [], []
    for n in nodes:
        if pinned and n["id"] != pinned:
            continue
        if n["status"] != "healthy":
            reason = f"{n['status']}: {n['last_error']}" if n.get("last_error") else n["status"]
        elif model not in n["models"]:
            reason = f"does not serve {model}"
        elif n["in_flight"] >= n["max_concurrency"]:
            reason = f"at capacity ({n['in_flight']}/{n['max_concurrency']} in flight)"
        else:
            parts = {
                "latency": WEIGHTS["latency"] * min(n["rtt_us"] / 1000 / LATENCY_REF_MS, 1),
                "cost": WEIGHTS["cost"] * min(n["cost_per_1k_micro"] / COST_REF_MICRO, 1),
                "load": WEIGHTS["load"] * n["in_flight"] / n["max_concurrency"],
            }
            candidates.append({"id": n["id"], "name": n["name"], "parts": {k: round(v, 4) for k, v in parts.items()},
                               "score": round(sum(parts.values()), 4)})
            continue
        excluded.append({"id": n["id"], "name": n["name"], "reason": reason})

    candidates.sort(key=lambda c: (c["score"], c["name"], c["id"]))
    winner = candidates[0] if candidates else None
    if not winner:
        explanation = f"No eligible node for {model}."
    elif pinned:
        explanation = f"{winner['name']} was pinned by the operator."
    elif len(candidates) == 1:
        explanation = f"{winner['name']} is the only eligible node."
    else:
        margin = candidates[1]["score"] - winner["score"]
        explanation = f"{winner['name']} wins with the lowest score, {margin:.4f} ahead of {candidates[1]['name']}."
    return {"model": model, "winner": winner["id"] if winner else None, "candidates": candidates,
            "excluded": excluded, "explanation": explanation, "weights": WEIGHTS, "pinned": bool(pinned)}
