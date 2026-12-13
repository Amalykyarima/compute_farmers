"""Demo control: really stop and restart the second local Ollama process. Never touches anything else."""
import os
import subprocess
import threading
import time
from urllib.parse import urlsplit

import httpx

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def node_url() -> str:
    return (os.environ.get("OLLAMA_NODE_B_URL") or "http://127.0.0.1:11435").rstrip("/")


def _local_port() -> int:
    u = urlsplit(node_url())
    if os.name != "nt" or u.hostname != "127.0.0.1" or not u.port or u.port == 11434:
        raise ValueError("the outage demo only controls a second Ollama process on this Windows machine")
    return u.port


def _run(*args) -> str:
    return subprocess.run(args, capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW).stdout


def stop() -> None:
    address = f"127.0.0.1:{_local_port()}"
    for line in _run("netstat", "-ano", "-p", "TCP").splitlines():
        f = line.split()
        if len(f) == 5 and f[1] == address and f[3] == "LISTENING":
            if not _run("tasklist", "/FI", f"PID eq {f[4]}", "/FO", "CSV", "/NH").lower().startswith('"ollama'):
                raise ValueError(f"the process on {address} is not Ollama, so it was left alone")
            _run("taskkill", "/PID", f[4], "/T", "/F")
            return


def start(model: str) -> None:
    host, url = f"127.0.0.1:{_local_port()}", node_url()

    def up():
        try:
            return httpx.get(url + "/api/tags", timeout=2, trust_env=False).status_code == 200
        except httpx.HTTPError:
            return False

    if not up():
        subprocess.Popen(["ollama", "serve"], env={**os.environ, "OLLAMA_HOST": host}, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        for _ in range(40):
            if up():
                break
            time.sleep(0.5)

    def warm():
        try:
            httpx.post(url + "/api/chat", timeout=180, trust_env=False, json={
                "model": model, "stream": False, "keep_alive": "60m",
                "messages": [{"role": "user", "content": "Say hi"}], "options": {"num_predict": 8}})
        except httpx.HTTPError as e:
            print(f"warm-up failed: {type(e).__name__}")

    threading.Thread(target=warm, daemon=True).start()
