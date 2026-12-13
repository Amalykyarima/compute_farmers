# Compute Farmers: Runway

**Run your own models. Know your cost per token. Never exceed your budget.**

Built at the Algosoup FDE Hackathon, London, 13 Dec 2026, for the **Princeps Compute Track, request 4: sovereign compute for the enterprise**.

Runway routes inference across an enterprise's own compute nodes, measures what every request really cost per token, refuses any request that would breach the spend cap *before* compute is consumed, and signs every decision into a verifiable audit chain.

## The problem

Enterprises are starting to run their own models on their own hardware. Then finance asks three questions:

1. **Where did that workload run?**
2. **What did each token actually cost?**
3. **What stops an automated system from blowing the budget?**

Today the answer is an orchestrator, a spreadsheet of GPU rates and an invoice that don't agree.

## What Runway does

| Layer | What it does |
|---|---|
| **Nexus** | Node registry, real health checks, model discovery, deterministic router, cost per token |
| **Guard** | Budget invariant checked **before** any inference: reserve, settle on measured cost, release, deny |
| **Ledger** | SHA-256 hash chain with Ed25519 signatures, a verify endpoint and a public-key fingerprint |

### Cost model

All money is stored as integer micro-pounds (1 µGBP = £0.000001).

```
measured_cost      = wall_clock_seconds × hourly_rate / 3600
cost_per_1k_tokens = measured_cost / output_tokens × 1000
worst_case         = (max_tokens / node_tok_per_sec × 1.5 + 8 s) × hourly_rate / 3600
```

The call is cut off when the reserved time runs out, so a slow node can't overrun the cap.

### Budget invariant

```
admit  ⇔  spent + reserved + estimate ≤ budget_cap
```

The demo cap is £0.05. A runaway request (32,000 tokens) is refused, and the node is never called.

### Deterministic router (no LLM decides where money goes)

Nodes are eligible only if they're healthy, serve the requested model and have spare capacity. Excluded nodes are shown with a reason.

```
score = 0.45·latency + 0.35·cost_per_1k + 0.20·load   (normalised, lower wins)
```

The weights are demo policy constants, not a claim of an optimal scheduler.

### Signed audit chain

Every health check, routing decision, reservation, settlement and refusal is a record with `seq`, `ts`, `event_type`, `prev_hash`, `payload`, `record_hash` and an Ed25519 `signature`. **Verify** re-checks the whole chain. **Tamper with a copy** shows verification failing at the exact record that was changed.

## Run it (Windows, PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install fastapi uvicorn cryptography httpx python-dotenv pytest
ollama pull qwen2.5:0.5b

# second node, in its own window
$env:OLLAMA_HOST = "127.0.0.1:11435"; ollama serve

.\.venv\Scripts\python.exe run.py     # then open http://127.0.0.1:8000
```

Copy `.env.example` to `.env` for optional partner keys. Nothing on the critical path needs a key.

## Live, assumed and not built

| Live (measured) | Assumption | Not built (roadmap) |
|---|---|---|
| Local inference with Ollama (`qwen2.5:0.5b`) | Node hourly rates | Fine-tuning |
| Health checks, latency, model discovery | | Onchain anchoring of chain heads |
| Token counts, tokens/sec, cost per 1k tokens | | GPU-hour hedging, lending covenants |
| Budget guard and pre-flight refusal | | Real GPU telemetry (NVML/DCGM) |
| Ed25519-signed hash chain, verify, tamper demo | | Multi-tenant budgets |

**Both live nodes run on one laptop** (two Ollama processes on ports 11434 and 11435). The third node is deliberately offline to show exclusion. Nodes are registered by URL, so the design works across machines, but today it's only been tested on one.

## Honest limits

- The audit trail is a **local signed hash chain, not a blockchain**. No wallet, token or consensus.
- Whoever controls the host and the private key could rewrite history. The next step is publishing the latest chain head somewhere outside their control.
- GPU utilisation and VRAM are shown as **Unavailable**, not estimated.

## Why it matters

A price index tells a lender what the *average* GPU-hour costs. It can't tell them what *this* cluster delivered. Runway's signed record of requests, tokens, GPU-seconds and spend is a first step towards compute a lender or insurer can trust (Princeps request 2).

## Tech

Python 3.13 · FastAPI · SQLite · `cryptography` (Ed25519) · httpx · Ollama · vanilla HTML/CSS/JS

## Team

Abdulmalik Yarima · Yasser
