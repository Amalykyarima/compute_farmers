# Compute Farmers: Runway

**No proof, no credit.** A credit line for AI compute, backed by signed proof that the machines are working.

Built at the Algosoup FDE Hackathon, London, 13 Dec 2026, for the **Princeps Compute Track, request 2: data lenders and insurers can trust**.

## The problem

Startups want to run their own AI, but GPUs are expensive. A lender needs to know whether the machines it funds are actually working. A price index shows what the *average* GPU-hour costs. It can't show what *this* cluster delivered.

## What Runway does

Runway runs AI models across a team's own machines, measures what they deliver and cost, and signs every record. The amount the cluster can borrow is calculated only from those records. Shut a machine down and borrowing freezes.

| Layer | What it does |
|---|---|
| **Nexus** | Node registry, real health checks, model discovery, deterministic router, cost per token |
| **Guard** | Budget invariant checked **before** any inference: reserve, settle on measured cost, release, deny |
| **Ledger** | SHA-256 hash chain with Ed25519 signatures, a verify endpoint and a public-key fingerprint |
| **Credit line** | Borrowing limit and loan conditions recalculated from the signed records |

### Credit line

```
borrowing_base = live_nodes × £15,000 assumed value × 60%
```

New borrowing is frozen unless all three conditions hold:

1. The signed chain verifies.
2. At least two nodes passed their latest health check.
3. Measured cost per 1k output tokens is proven and within £0.05.

Every change to the credit available is signed, with the reason.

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
admit  ⇔  spent + reserved + worst_case ≤ budget_cap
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

To check an exported chain without the app's database or private key:

```powershell
.\.venv\Scripts\python.exe -m app.ledger runway-ledger.json <trusted key fingerprint>    # Windows
./.venv/bin/python -m app.ledger runway-ledger.json <trusted key fingerprint>            # macOS, Linux
```

## Run it

Needs Python 3.13 and [Ollama](https://ollama.com).

**Windows (PowerShell)**

```powershell
ollama pull qwen2.5:0.5b
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py     # then open http://127.0.0.1:8000
```

**macOS, Linux**

```bash
ollama pull qwen2.5:0.5b
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python run.py             # then open http://127.0.0.1:8000
```

`run.py` starts the second Ollama node on port 11435 and loads the model on both nodes.

The app, both nodes and the signed chain run anywhere Python and Ollama do. Only the **Take node-b offline** / **Bring node-b back** buttons are Windows-only: they stop and restart a real process using `netstat` and `taskkill`, and refuse to run elsewhere rather than pretend. Everything else in the demo, including the credit freeze, works the same on macOS and Linux.

No API keys are needed. Copy `.env.example` to `.env` to add the optional ones: Linkup shows a sourced GPU market price, and n8n receives an alert when a request is refused.

**Try it:** click **Reset demo** (£0), then **Run** (£18,000), then **Take node-b offline** (£0 again).

Run the tests with `.\.venv\Scripts\python.exe -m pytest -q` (`./.venv/bin/python -m pytest -q` on macOS and Linux). The 13 tests cover budget limits, concurrent requests, retries, slow nodes, tampering and credit rules.

## Live, assumed and not built

| Live (measured) | Assumption | Not built (roadmap) |
|---|---|---|
| Local inference with Ollama (`qwen2.5:0.5b`) | Node hourly rates | Fine-tuning |
| Health checks, latency, model discovery | Node collateral values | Revenue, cash flows and repayments |
| Token counts, tokens/sec, cost per 1k tokens | Loan terms and conditions | Continuous monitoring |
| Budget guard and pre-flight refusal | | Real GPU telemetry (NVML/DCGM) |
| Node outage and credit freeze in the demo | | Onchain anchoring, GPU-hour hedging |
| Ed25519-signed hash chain, verify, tamper demo | | Login and multi-tenant budgets |

No real loan or money is involved.

**Both live nodes run on one laptop** (two Ollama processes on ports 11434 and 11435). The third node is deliberately offline to show exclusion. Nodes are registered by URL, so the design works across machines, but today it's only been tested on one.

## Honest limits

- The audit trail is a **local signed hash chain, not a blockchain**. No wallet, token or consensus.
- Whoever controls the host and the private key could rewrite history. The next step is publishing the latest chain head somewhere outside their control.
- Signing shows whether a record was changed later. It doesn't prove the original reading was honest, and today the signing key sits on the borrower's machine.
- A failed node is noticed at its next health check.
- There is no login. The app listens on localhost only.
- GPU utilisation and VRAM are shown as **Unavailable**, not estimated.

## Tech

Python 3.13 · FastAPI · SQLite · `cryptography` (Ed25519) · httpx · Ollama · vanilla HTML/CSS/JS · Linkup · n8n

The interface uses [Source Serif 4](https://github.com/adobe-fonts/source-serif) under the [SIL Open Font License](licenses/SourceSerif4-OFL.txt).

## Team

Abdulmalik Yarima · Yasser · Mirzo-Ulugbek Fazilov
