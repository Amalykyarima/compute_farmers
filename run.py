"""Start everything for the demo: the second Ollama node, a warm model on both nodes, then Runway.

    .venv\\Scripts\\python.exe run.py
"""
import os
import subprocess
import sys
import time

import httpx
import uvicorn
from dotenv import load_dotenv

load_dotenv()
MODEL = os.environ.get("DEFAULT_MODEL") or "qwen2.5:0.5b"
NODE_A = os.environ.get("OLLAMA_NODE_A_URL") or "http://127.0.0.1:11434"
NODE_B = os.environ.get("OLLAMA_NODE_B_URL") or "http://127.0.0.1:11435"


def up(url: str) -> bool:
    try:
        return httpx.get(url + "/api/tags", timeout=3, trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False


def start_ollama(url: str) -> None:
    if up(url) or not url.startswith("http://127.0.0.1:"):
        return
    print(f"Starting Ollama on {url}")
    try:
        subprocess.Popen(["ollama", "serve"], env={**os.environ, "OLLAMA_HOST": url.removeprefix("http://")},
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except FileNotFoundError:
        print("  ollama is not installed")
        return
    for _ in range(30):
        if up(url):
            return
        time.sleep(1)


def warm(url: str) -> None:
    print(f"Loading {MODEL} on {url} (a cold start can take a minute)")
    start = time.perf_counter()
    try:
        r = httpx.post(url + "/api/chat", timeout=180, trust_env=False,
                       json={"model": MODEL, "stream": False, "keep_alive": "60m",
                             "messages": [{"role": "user", "content": "Say hi"}], "options": {"num_predict": 16}})
        r.raise_for_status()
        print(f"  ready in {time.perf_counter() - start:.1f}s")
    except httpx.HTTPError as e:
        print(f"  not ready: {type(e).__name__}. Runway will still start and report this node's real state.")


if __name__ == "__main__":
    for node in (NODE_A, NODE_B):
        start_ollama(node)
        warm(node)
    print("\nRunway: http://127.0.0.1:8000\n")
    sys.exit(uvicorn.run("app.main:app", host="127.0.0.1", port=8000, log_level="warning"))
