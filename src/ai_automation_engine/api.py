"""FastAPI REST & standalone Web Studio server for Agentic Workflow DAG Engine."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from .contracts import (
    ApprovalDecisionRequest,
    DlqRecord,
    DoiVerificationReport,
    DoiVerifyRequest,
    RunStateResponse,
    WorkflowRunRequest,
)
from .dag_runner import WorkflowOrchestrator
from .guardrails import verify_dois_fail_closed

app = FastAPI(title="AI Automation DAG & HITL Engine", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

WEB_DIR = Path(__file__).resolve().parents[2] / "web"
orchestrator = WorkflowOrchestrator()


@app.get("/")
def web_index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/apps.css")
def web_css() -> FileResponse:
    return FileResponse(WEB_DIR / "apps.css", media_type="text/css")


@app.get("/apps-common.js")
def web_common_js() -> FileResponse:
    return FileResponse(WEB_DIR / "apps-common.js", media_type="application/javascript")


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "recent_runs": len(orchestrator.list_runs(limit=100)),
        "dlq_count": len(orchestrator.list_dlq(limit=100)),
    }


@app.post("/runs", response_model=RunStateResponse)
def create_run(req: WorkflowRunRequest) -> RunStateResponse:
    return orchestrator.execute_run(req)


@app.get("/runs", response_model=List[RunStateResponse])
def get_runs() -> List[RunStateResponse]:
    return orchestrator.list_runs()


@app.get("/runs/{run_id}", response_model=RunStateResponse)
def get_run(run_id: str) -> RunStateResponse:
    res = orchestrator.get_run(run_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return res


@app.post("/runs/{run_id}/approve", response_model=RunStateResponse)
def approve_run(run_id: str, decision: ApprovalDecisionRequest) -> RunStateResponse:
    try:
        return orchestrator.approve_run(run_id, decision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/runs/{run_id}/reject", response_model=RunStateResponse)
def reject_run(run_id: str, decision: ApprovalDecisionRequest) -> RunStateResponse:
    try:
        return orchestrator.reject_run(run_id, decision)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/dlq", response_model=List[DlqRecord])
def list_dlq() -> List[DlqRecord]:
    return orchestrator.list_dlq()


@app.post("/dlq/{dlq_id}/replay", response_model=RunStateResponse)
def replay_dlq(dlq_id: str) -> RunStateResponse:
    try:
        return orchestrator.replay_dlq(dlq_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/verify/doi", response_model=DoiVerificationReport)
def verify_doi(req: DoiVerifyRequest) -> DoiVerificationReport:
    return verify_dois_fail_closed(req.text, verify_live=req.verify_live)
