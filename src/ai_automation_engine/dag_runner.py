"""SQLite WAL stateful workflow DAG runner with HITL approval gates, idempotency & DLQ replay."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .contracts import (
    ApprovalDecisionRequest,
    DlqRecord,
    IRREVERSIBLE_TOOLS,
    RunStateResponse,
    ToolProposal,
    WorkflowRunRequest,
    WorkflowStep,
)
from .guardrails import scan_and_redact, verify_dois_fail_closed


def resolve_default_workflow_db() -> Path:
    env_db = os.getenv("WORKFLOW_DB_PATH", "").strip()
    if env_db:
        return Path(env_db)
    pkg_data = Path(__file__).resolve().parents[2] / "data"
    if pkg_data.exists() and os.access(str(pkg_data), os.W_OK):
        return pkg_data / "workflow_runs.db"
    return Path(tempfile.gettempdir()) / "ai_automation_workflow_runs.db"


DEFAULT_WORKFLOW_DB = resolve_default_workflow_db()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkflowOrchestrator:
    """Deterministic DAG workflow orchestrator backed by SQLite WAL checkpoints."""

    def __init__(self, db_path: Path | str = DEFAULT_WORKFLOW_DB) -> None:
        self.db_path = Path(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    request_json TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dead_letter_queue (
                    dlq_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    failed_step TEXT NOT NULL,
                    attempts INTEGER NOT NULL,
                    error_message TEXT NOT NULL,
                    replayed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _save_run(self, req: WorkflowRunRequest, state: RunStateResponse) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (run_id, idempotency_key, request_json, state_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (state.run_id, req.idempotency_key, req.model_dump_json(), state.model_dump_json(), state.updated_at),
            )
            conn.commit()

    def get_run(self, run_id: str) -> Optional[RunStateResponse]:
        with self._connect() as conn:
            row = conn.execute("SELECT state_json FROM workflow_runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row:
                return None
            return RunStateResponse.model_validate_json(row["state_json"])

    def list_runs(self, limit: int = 20) -> List[RunStateResponse]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT state_json FROM workflow_runs ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        return [RunStateResponse.model_validate_json(r["state_json"]) for r in rows]

    def list_dlq(self, limit: int = 20) -> List[DlqRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM dead_letter_queue ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        return [
            DlqRecord(
                dlq_id=r["dlq_id"],
                run_id=r["run_id"],
                workflow_name=r["workflow_name"],
                failed_step=r["failed_step"],
                attempts=int(r["attempts"]),
                error_message=r["error_message"],
                replayed=bool(r["replayed"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def execute_run(
        self,
        req: WorkflowRunRequest,
        doi_fetcher: Optional[Callable[[str], Tuple[int, Optional[str], Optional[int]]]] = None,
    ) -> RunStateResponse:
        # 1. Fail-closed idempotency check
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT state_json FROM workflow_runs WHERE idempotency_key = ?",
                (req.idempotency_key,),
            ).fetchone()
            if existing:
                cached = RunStateResponse.model_validate_json(existing["state_json"])
                cached.idempotent_replay = True
                return cached

        run_id = f"run_{uuid.uuid4().hex[:12]}"
        steps: List[WorkflowStep] = []

        # 2. Prompt-injection firewall & Luhn PII redaction node
        sanitized, pii_types, inj_flags = scan_and_redact(req.prompt)
        if inj_flags:
            steps.append(
                WorkflowStep(
                    step_id="step_1",
                    node_name="InjectionAndPiiFirewall",
                    status="BLOCKED",
                    detail=f"Blocked fail-closed on injection patterns: {', '.join(inj_flags)}",
                )
            )
            state = RunStateResponse(
                run_id=run_id,
                workflow_name=req.workflow_name,
                idempotency_key=req.idempotency_key,
                status="BLOCKED_GUARDRAIL",
                sanitized_prompt=sanitized,
                pii_redacted=pii_types,
                injection_flags=inj_flags,
                steps=steps,
                updated_at=_utc_now(),
            )
            self._save_run(req, state)
            return state

        steps.append(
            WorkflowStep(
                step_id="step_1",
                node_name="InjectionAndPiiFirewall",
                status="EXECUTED",
                detail=f"Passed firewall; pii_redacted={pii_types or ['none']}",
            )
        )

        # 3. Optional live Crossref DOI gate
        doi_report = None
        if req.verify_dois or req.target_tool == "verify_doi":
            doi_report = verify_dois_fail_closed(sanitized, verify_live=True, fetcher=doi_fetcher)
            steps.append(
                WorkflowStep(
                    step_id="step_2",
                    node_name="CrossrefCitationVerifier",
                    status="EXECUTED" if doi_report.all_verified else "BLOCKED",
                    detail=f"Extracted {len(doi_report.detected_dois)} DOI(s); all_verified={doi_report.all_verified}",
                )
            )

        # 4. Bounded retry / DLQ execution simulation for reliability proof
        max_attempts = 1 + req.max_retries
        transient_recovered = False
        failed_permanently = False
        attempt_used = 1

        if req.simulate_failure_mode == "transient_once":
            if max_attempts >= 2:
                steps.append(
                    WorkflowStep(
                        step_id="step_3a",
                        node_name="ExternalAdapterInvoke",
                        status="RETRYING",
                        attempt=1,
                        detail="HTTP 503 transient timeout -> retrying with backoff (0.1s)",
                    )
                )
                attempt_used = 2
                transient_recovered = True
            else:
                failed_permanently = True
        elif req.simulate_failure_mode == "permanent":
            for att in range(1, max_attempts):
                steps.append(
                    WorkflowStep(
                        step_id=f"step_3_try{att}",
                        node_name="ExternalAdapterInvoke",
                        status="RETRYING",
                        attempt=att,
                        detail=f"Downstream timeout on attempt {att}/{max_attempts}",
                    )
                )
            attempt_used = max_attempts
            failed_permanently = True

        reversible = req.target_tool not in IRREVERSIBLE_TOOLS
        args_payload = dict(req.tool_args)
        args_payload.setdefault("summary_preview", sanitized[:160])

        if failed_permanently:
            dlq_id = f"dlq_{uuid.uuid4().hex[:10]}"
            now = _utc_now()
            steps.append(
                WorkflowStep(
                    step_id="step_3_dlq",
                    node_name="ExternalAdapterInvoke",
                    status="FAILED_DLQ",
                    attempt=attempt_used,
                    detail=f"Exhausted {attempt_used} attempts; quarantined to {dlq_id}",
                )
            )
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO dead_letter_queue
                    (dlq_id, run_id, workflow_name, failed_step, attempts, error_message, replayed, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        dlq_id,
                        run_id,
                        req.workflow_name,
                        f"tool:{req.target_tool}",
                        attempt_used,
                        f"Upstream endpoint failed permanently across {attempt_used} attempts.",
                        now,
                    ),
                )
                conn.commit()
            state = RunStateResponse(
                run_id=run_id,
                workflow_name=req.workflow_name,
                idempotency_key=req.idempotency_key,
                status="DEAD_LETTERED",
                sanitized_prompt=sanitized,
                pii_redacted=pii_types,
                steps=steps,
                tool_proposal=ToolProposal(
                    tool_name=req.target_tool,
                    reversible=reversible,
                    arguments=args_payload,
                    status="DEAD_LETTERED",
                ),
                doi_report=doi_report,
                dlq_id=dlq_id,
                updated_at=now,
            )
            self._save_run(req, state)
            return state

        # 5. Human-in-the-Loop Policy Gate on irreversible tool calls
        if not reversible:
            steps.append(
                WorkflowStep(
                    step_id="step_3",
                    node_name="HitlPolicyGate",
                    status="PARKED_HITL",
                    attempt=attempt_used,
                    detail=(
                        f"Tool '{req.target_tool}' is irreversible -> parked awaiting explicit human approval."
                        + (" (Recovered from transient fault prior to gate.)" if transient_recovered else "")
                    ),
                )
            )
            state = RunStateResponse(
                run_id=run_id,
                workflow_name=req.workflow_name,
                idempotency_key=req.idempotency_key,
                status="AWAITING_HUMAN_APPROVAL",
                sanitized_prompt=sanitized,
                pii_redacted=pii_types,
                steps=steps,
                tool_proposal=ToolProposal(
                    tool_name=req.target_tool,
                    reversible=False,
                    arguments=args_payload,
                    status="AWAITING_HUMAN_APPROVAL",
                ),
                doi_report=doi_report,
                updated_at=_utc_now(),
            )
            self._save_run(req, state)
            return state

        # Safe / reversible read-only tool completes immediately
        steps.append(
            WorkflowStep(
                step_id="step_3",
                node_name="ReversibleToolRunner",
                status="EXECUTED",
                attempt=attempt_used,
                detail=f"Executed safe reversible tool '{req.target_tool}' cleanly.",
            )
        )
        state = RunStateResponse(
            run_id=run_id,
            workflow_name=req.workflow_name,
            idempotency_key=req.idempotency_key,
            status="COMPLETED",
            sanitized_prompt=sanitized,
            pii_redacted=pii_types,
            steps=steps,
            tool_proposal=ToolProposal(
                tool_name=req.target_tool,
                reversible=True,
                arguments=args_payload,
                status="EXECUTED",
            ),
            doi_report=doi_report,
            updated_at=_utc_now(),
        )
        self._save_run(req, state)
        return state

    def approve_run(self, run_id: str, decision: ApprovalDecisionRequest) -> RunStateResponse:
        state = self.get_run(run_id)
        if not state:
            raise KeyError(f"Unknown run_id: {run_id}")
        if state.status != "AWAITING_HUMAN_APPROVAL" or not state.tool_proposal:
            raise ValueError(f"Run {run_id} is not awaiting approval (status={state.status})")

        state.steps.append(
            WorkflowStep(
                step_id=f"step_{len(state.steps) + 1}",
                node_name="HumanApprovalCommit",
                status="EXECUTED",
                detail=f"Approved by {decision.reviewer_id}: {decision.reason}",
            )
        )
        state.tool_proposal.status = "APPROVED_EXECUTED"
        state.status = "APPROVED_AND_COMPLETED"
        state.reviewer_note = f"Approved by {decision.reviewer_id} ({decision.reason})"
        state.updated_at = _utc_now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE workflow_runs SET state_json = ?, updated_at = ? WHERE run_id = ?",
                (state.model_dump_json(), state.updated_at, run_id),
            )
            conn.commit()
        return state

    def reject_run(self, run_id: str, decision: ApprovalDecisionRequest) -> RunStateResponse:
        state = self.get_run(run_id)
        if not state:
            raise KeyError(f"Unknown run_id: {run_id}")
        if state.status != "AWAITING_HUMAN_APPROVAL" or not state.tool_proposal:
            raise ValueError(f"Run {run_id} is not awaiting approval (status={state.status})")

        state.steps.append(
            WorkflowStep(
                step_id=f"step_{len(state.steps) + 1}",
                node_name="HumanApprovalReject",
                status="REJECTED",
                detail=f"Rejected by {decision.reviewer_id}: {decision.reason}",
            )
        )
        state.tool_proposal.status = "REJECTED"
        state.status = "REJECTED_BY_HUMAN"
        state.reviewer_note = f"Rejected by {decision.reviewer_id} ({decision.reason})"
        state.updated_at = _utc_now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE workflow_runs SET state_json = ?, updated_at = ? WHERE run_id = ?",
                (state.model_dump_json(), state.updated_at, run_id),
            )
            conn.commit()
        return state

    def replay_dlq(self, dlq_id: str) -> RunStateResponse:
        with self._connect() as conn:
            dlq_row = conn.execute("SELECT * FROM dead_letter_queue WHERE dlq_id = ?", (dlq_id,)).fetchone()
            if not dlq_row:
                raise KeyError(f"Unknown dlq_id: {dlq_id}")
            run_row = conn.execute(
                "SELECT request_json FROM workflow_runs WHERE run_id = ?",
                (dlq_row["run_id"],),
            ).fetchone()
            if not run_row:
                raise KeyError(f"Source run missing for {dlq_id}")
            orig_req = WorkflowRunRequest.model_validate_json(run_row["request_json"])
            conn.execute("UPDATE dead_letter_queue SET replayed = 1 WHERE dlq_id = ?", (dlq_id,))
            conn.commit()

        replay_req = orig_req.model_copy(
            update={
                "idempotency_key": f"{orig_req.idempotency_key}_replay_{dlq_id}",
                "simulate_failure_mode": "none",
            }
        )
        return self.execute_run(replay_req)
