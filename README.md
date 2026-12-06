# AI Automation DAG & Human-in-the-Loop (HITL) Engine

<p align="center"><a href="https://ai-automation-dag-engine.vercel.app/"><img src="https://img.shields.io/badge/RUN_LIVE_DEMO-ai--automation--dag--engine.vercel.app-6366f1?style=for-the-badge" alt="Live Demo"/></a></p>

> Secondary Unified Workbench Studio: [sanchitkaushal.com/apps/ai-automation-studio/](https://sanchitkaushal.com/apps/ai-automation-studio/)

<p align="center"><img src="./assets/demo.gif" alt="ai-automation-dag-engine interactive walkthrough" width="100%"/></p>


Production-style **Agentic AI workflow orchestration service** built with **FastAPI**, **Pydantic v2**, **SQLite WAL**, and **FastMCP**. Automations parse untrusted inputs behind a prompt-injection & Luhn PII firewall, enforce idempotency locks, isolate permanent errors in a replayable Dead-Letter Queue (DLQ), verify DOIs live against Crossref, and park irreversible actions until an explicit human approval or rejection arrives.

## System Architecture

```mermaid
flowchart LR
    A[Inbound Workflow Trigger] --> B[Pydantic v2 Contract + Idempotency Check]
    B --> C[Prompt Injection & Luhn PII Firewall]
    C -->|Flagged| X[BLOCKED_GUARDRAIL]
    C -->|Clean| D{Optional Crossref DOI Gate}
    D --> E[Retry / Exponential Backoff Runner]
    E -->|Max Retries Exhausted| DLQ[(SQLite WAL Dead-Letter Queue)]
    E -->|Safe Tool| OK[COMPLETED]
    E -->|Irreversible Tool| HITL[AWAITING_HUMAN_APPROVAL]
    HITL -->|Approve| EXEC[APPROVED_AND_COMPLETED]
    HITL -->|Reject| REJ[REJECTED_BY_HUMAN]
```

## How This System Handles Failures

| Failure Mode | Guard Mechanism | Observed Outcome |
| :--- | :--- | :--- |
| Prompt injection / leaked API key | Regex + Luhn firewall (`guardrails.py`) | Blocks fail-closed (`BLOCKED_GUARDRAIL`) and redacts `[REDACTED_KEY]` / `[REDACTED_EMAIL]` |
| Duplicate webhook or retry burst | Unique `idempotency_key` in SQLite WAL | Returns cached checkpoint state (`idempotent_replay=true`) with zero duplicate side effects |
| Unsafe autonomous external write | `IRREVERSIBLE_TOOLS` policy gate | Parks run at `AWAITING_HUMAN_APPROVAL` showing full JSON tool args until human `POST /approve` |
| Downstream API outage | Bounded retries + SQLite `dead_letter_queue` | Quarantines failure trace in `/dlq` for safe one-click replay (`POST /dlq/{id}/replay`) |
| Fabricated / broken citation DOIs | Balanced DOI extractor + live Crossref check | Unverified DOIs never pass (`DOI_NOT_FOUND_404` or `CROSSREF_OFFLINE_UNVERIFIED`) |

## Quickstart & Interactive Web Studio

```bash
pip install -e ".[dev]"
pytest -v
uvicorn ai_automation_engine.api:app --host 127.0.0.1 --port 8090

# Or spin up self-hosted n8n + local Ollama sidecar:
docker compose -f docker-compose.n8n-ollama.yml up -d
```

Open `http://127.0.0.1:8090` for the blueprint State-Graph & HITL Web Studio (plus Tab 4 for exportable n8n HITL webhook JSON), or run the FastMCP stdio tool server:

```bash
python -m ai_automation_engine.mcp_server
```
