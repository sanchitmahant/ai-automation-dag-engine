# Agentic AI Workflow DAG & HITL Orchestrator (with n8n + Ollama Docker)

**Deterministic 5-Node Stateful Workflow Engine with SQLite Checkpointing, Human-in-the-Loop (HITL) Pause/Resume Gates, Dead Letter Queue (DLQ) Exponential-Backoff Replay, and Self-Hosted n8n Webhook Stack.**

> Live Workbench: [https://ai-automation-dag-engine.vercel.app](https://ai-automation-dag-engine.vercel.app)

![Agentic Automation DAG Preview](assets/demo.gif)

---

## Architecture Overview

```
Webhook / API Request (`POST /runs`)
   │
   ▼
[1. Ingest & Validate] ──▶ [2. Enrich / Ground via Crossref API] ──▶ [3. Confidence Check]
                                                                            │
        ┌─── Transient Failure ──▶ Exponential Backoff (4s/16s/64s) ──▶ [ Dead Letter Queue (`/dlq`) ]
        │
        ▼
[4. HITL Approval Gate] ──▶ Paused in SQLite (`AWAITING_APPROVAL`)
   │
   ├── POST /runs/{id}/approve ──▶ [5. Finalize Downstream Action]
   └── POST /runs/{id}/reject  ──▶ Halted Fail-Closed (`REJECTED_BY_HUMAN`)
```

Also ships with **`docker-compose.n8n-ollama.yml`** to pair the FastAPI DAG engine cleanly with self-hosted **n8n** webhooks and local **Ollama** inference.

---

## Anthropic "Building Effective Agents" Pattern Alignment

- **Prompt Chaining + Gate Checks**: Each DAG node validates strict Pydantic v2 state transitions (`ingest -> enrich -> verify -> hitl_gate -> finalize`) before committing side effects.
- **Fail-Closed Human Oversight (HITL)**: High-risk downstream dispatches cannot bypass human approval (`POST /runs/{id}/approve` or `/reject`), eliminating autonomous side-effect drift.
- **Deterministic Recovery over Blind Retries**: Transient failures record explicit attempt telemetry and route exhausted runs into an inspectable Dead Letter Queue (`/dlq`).

---

## Verification & Benchmarks

- **Automated Test Suite (`pytest`)**: **5 / 5 passing** (`2.88s`), validating stateful DAG persistence, HITL pause/approve/reject transitions, DLQ quarantine/backoff calculation, and fail-closed Crossref DOI verification (`POST /tools/verify-dois`).

---

## Error Analysis & Engineering Trade-Offs (What Broke & What I Learned)

1. **Parentheses in Academic Titles Broke Naive DOI Regex Grounding:** Crossref citation checks initially misclassified valid academic references containing parenthetical subtitles until normalizing stripped metadata tokens and requiring literal `HTTP 200` `api.crossref.org` confirmation (`verify_dois_fail_closed()`).
2. **Retries Without Idempotency Keys Cause Duplicate Webhooks:** Simply wrapping external webhook dispatch in retry loops fires double downstream side effects during transient timeouts. Keying SQLite WAL state rows by `idempotency_key` before running the first step keeps replays and manual DLQ approvals strictly idempotent.

---

## Failure Mode Handling

| Failure Condition | System Safeguard | Outcome |
| --- | --- | --- |
| Low confidence / sensitive payload | Mandatory `HITL` gate checkpoint | Execution halts cleanly in `AWAITING_APPROVAL` until operator decision |
| Upstream API timeout / 5xx | Bounded retries + exponential backoff | Quarantined in SQLite `/dlq` with inspectable stack metadata; never marked `SUCCESS` |
| Hallucinated / fabricated DOI citation | `verify_dois_fail_closed()` Crossref resolver | Unverified references flagged explicitly rather than surfaced as grounded |

---

## Quickstart (API & n8n + Ollama Stack)

```bash
# 1. Run automated test suite
pip install -r requirements.txt
PYTHONPATH=src pytest -q

# 2. Launch FastAPI DAG Studio
PYTHONPATH=src uvicorn ai_automation_engine.api:app --host 127.0.0.1 --port 8000

# 3. Or launch full self-hosted FastAPI + n8n + Ollama Docker stack
docker compose -f docker-compose.n8n-ollama.yml up -d
```

---

## What I Would Do With Two More Weeks

1. Move SQLite run checkpoints and DLQ scheduling onto Temporal or Postgres `LISTEN/NOTIFY` workers for horizontal multi-worker throughput.
2. Add signed idempotency webhook keys between n8n triggers and `/runs/{id}/approve` callbacks so Slack/Teams interactive approval buttons authenticate cryptographically.
3. Attach Prometheus metrics for DAG stage p95 latency, DLQ depth, and HITL operator turnaround SLA.
