"""Optional partner integrations. With no key they report unavailable, and they can never break the core."""
import html
import json
import os
import threading

import httpx

from . import db

QUESTION = ("What is the current on-demand hourly rental price of one NVIDIA H100 GPU from a major cloud GPU provider? "
            "Answer in one sentence with the price, currency and provider.")


def status() -> dict:
    return {"linkup": bool(os.environ.get("LINKUP_API_KEY")), "n8n": bool(os.environ.get("N8N_WEBHOOK_URL"))}


def cached_rate() -> dict | None:
    hit = db.one("SELECT value FROM cache WHERE key='linkup_gpu_rate'")
    if not hit:
        return None
    rate = json.loads(hit["value"])
    for s in rate["sources"]:
        s["name"] = html.unescape(s["name"] or s["url"])
    return rate


def gpu_rate() -> dict:
    """One sourced market price, cached so repeat demos cost no credits."""
    hit = cached_rate()
    if hit:
        return hit
    key = os.environ.get("LINKUP_API_KEY")
    if not key:
        return {"available": False, "error": "LINKUP_API_KEY is not set"}
    try:
        r = httpx.post("https://api.linkup.so/v1/search", timeout=30, headers={"Authorization": f"Bearer {key}"},
                       json={"q": QUESTION, "depth": "standard", "outputType": "sourcedAnswer"})
        r.raise_for_status()
        body = r.json()
        sources = [{"name": s.get("name"), "url": s["url"]} for s in body.get("sources", [])
                   if str(s.get("url", "")).startswith("https://")][:3]
        if not body.get("answer") or not sources:
            return {"available": False, "error": "Linkup returned no sourced answer"}
        result = {"available": True, "answer": body["answer"], "sources": sources, "retrieved_at": db.now()}
    except httpx.HTTPStatusError as e:
        return {"available": False, "error": f"Linkup returned HTTP {e.response.status_code}"}
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return {"available": False, "error": f"Linkup request failed: {type(e).__name__}"}
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO cache VALUES('linkup_gpu_rate', ?)", (json.dumps(result),))
    return result


def notify_denied(request_id: str, arithmetic: dict) -> None:
    url = os.environ.get("N8N_WEBHOOK_URL")
    if not url:
        return

    def send():
        try:
            httpx.post(url, json={"event": "budget_denied", "request_id": request_id, **arithmetic}, timeout=3)
        except Exception as e:
            print(f"n8n webhook failed: {type(e).__name__}")

    threading.Thread(target=send, daemon=True).start()
