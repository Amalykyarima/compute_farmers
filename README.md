# Compute Farmers: Runway

**Budget-aware compute controller with a verifiable, signed audit trail.**
Built at the Algosoup FDE Hackathon, London, 13 Dec 2026. Princeps Compute Track.

> It can respond to demand, but it cannot spend beyond the policy, and every decision it makes can be independently verified.

## The problem

Compute is becoming a financed asset. Clusters are bought on loans, insured against outages and rented by the hour. But the people who carry the risk (operators, lenders and insurers) cannot easily answer two questions:

1. **Did automated infrastructure stay within its spending and policy limits?**
2. **Can we trust the operational history the operator reports?**

Ordinary autoscaling optimises for availability, not for a hard spend ceiling. Operational logs are easy to edit after the fact.

## What Runway does

| Step | What happens |
|---|---|
| **Observe** | Watches load and utilisation for a service or cluster. |
| **Propose** | A deterministic policy proposes scale actions (no LLM decides to spend money). |
| **Guard** | Every scale-up is checked against the budget *before* it happens. |
| **Record** | Every decision, approved or denied, is written to a SHA-256 hash chain signed with Ed25519. |
| **Verify** | Anyone holding the public key can check that the history has not been altered. |

### Budget invariant

A scale action only proceeds if:

```
spent + reserved + requested_increment <= budget_cap
```

The check runs before the runtime side effect. We never scale first and reconcile afterwards.

### Scaling policy (demo values, configurable)

- Scale up when load is above 70% for 2 consecutive windows
- Scale down when load is below 25% for 3 consecutive windows
- Replicas: min 1, max 3, with a 20–30 s cooldown

## Why this matters for compute finance

The same signed ledger that proves a budget was respected can prove **what a cluster actually did**: uptime, utilisation and spend. That is the kind of evidence a lender or insurer needs to price risk from telemetry instead of trusting an operator's spreadsheet.

## Architecture

```
Dashboard
   |
Runway API / Orchestrator
   |-- Runtime adapter  ---> Daytona sandbox (preferred) / local demo mode
   |-- Metrics + deterministic scaling policy
   |-- BudgetGuard      ---> signed local SHA-256 / Ed25519 audit chain
   |-- Pricing adapter  ---> Linkup sourced research (cited assumptions)
   '-- Event adapter    ---> n8n webhook (optional)
```

## Partner tools

| Tool | Role |
|---|---|
| Daytona | Isolated sandbox runtime for the demo service |
| Linkup | Sourced pricing research shown with URL, unit, region and retrieval time |
| n8n | Optional webhook for `budget_warning` / `scale_blocked` events |
| Cognition / Devin, Tavily | Development-time coding agent and documentation research |

## Getting started

```bash
cp .env.example .env   # fill in keys locally, never commit .env
```

```dotenv
DAYTONA_API_KEY=
LINKUP_API_KEY=
N8N_WEBHOOK_URL=
RUNWAY_LEDGER_PATH=./data/runway-ledger.sqlite
RUNWAY_ED25519_PRIVATE_KEY_PATH=./.runway/keys/ed25519_private.pem
RUNWAY_ED25519_PUBLIC_KEY_PATH=./.runway/keys/ed25519_public.pem
```

The Ed25519 keypair is generated locally on first run. The private key never leaves the machine. The public key fingerprint is shown in the dashboard.

## Demo flow

1. **Deploy** the demo service (Daytona live or labelled local mode).
2. **Simulate a traffic spike.** Load rises and the policy proposes a scale-up.
3. The first scale-up is **authorised** because it is within budget.
4. The next scale-up is **blocked** because it would breach the cap. Capacity does not change and the reason is shown.
5. **Verify the audit chain.** It passes, showing the number of records and the key fingerprint.
6. **Tamper demo:** edit a *copy* of a record and verification fails at that record.

## Status

| Component | State |
|---|---|
| Runtime | _live (Daytona) / local demo: update before submitting_ |
| Metrics and traffic | Simulated |
| Budget guard | _update_ |
| Signed audit chain + verify | _update_ |
| Linkup pricing | _live / sample assumption: update_ |
| n8n webhook | _connected / not used: update_ |

## Honest limits

- The audit trail is a **local signed hash chain, not a public blockchain**. It makes edits detectable against a trusted public key. It does not protect against a fully compromised host and private key.
- Any cost rate is either cited (source, unit, region, date) or clearly labelled as a demo assumption.
- No wallet, tokens, gas or real money are involved.

## Roadmap

- Real runtimes and metrics (Kubernetes, AWS/Azure/GCP) behind the runtime adapter
- Cluster telemetry feeds and a risk score usable by lenders and insurers
- Periodic anchoring of chain heads to an external, independently controlled service
- Policy templates, approval chains and per-team budgets

## Team

Abdulmalik Yarima · Yasser
