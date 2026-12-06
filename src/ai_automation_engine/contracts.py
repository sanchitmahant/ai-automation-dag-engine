"""Pydantic v2 runtime contracts for AI workflow orchestration, HITL gates & DLQ replay."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator


IRREVERSIBLE_TOOLS = frozenset({"dispatch_webhook", "issue_refund", "send_external_email", "publish_record"})


class WorkflowRunRequest(BaseModel):
    """Typed trigger payload validated fail-closed before allocating workflow execution."""

    workflow_name: str = Field(..., min_length=2, max_length=120)
    prompt: str = Field(..., min_length=4, max_length=6000)
    target_tool: Literal[
        "summarize_only",
        "verify_doi",
        "dispatch_webhook",
        "issue_refund",
        "send_external_email",
        "publish_record",
    ] = "dispatch_webhook"
    tool_args: Dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = Field(..., min_length=8, max_length=128)
    max_retries: int = Field(default=2, ge=0, le=5)
    simulate_failure_mode: Literal["none", "transient_once", "permanent"] = "none"
    verify_dois: bool = False

    @field_validator("workflow_name", "prompt", "idempotency_key")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be whitespace-only")
        return cleaned


class WorkflowStep(BaseModel):
    step_id: str
    node_name: str
    status: Literal["EXECUTED", "SKIPPED", "RETRYING", "PARKED_HITL", "FAILED_DLQ", "BLOCKED", "REJECTED"]
    attempt: int = 1
    detail: str


class ToolProposal(BaseModel):
    tool_name: str
    reversible: bool
    arguments: Dict[str, Any]
    status: Literal["EXECUTED", "AWAITING_HUMAN_APPROVAL", "APPROVED_EXECUTED", "REJECTED", "DEAD_LETTERED"]


class ApprovalDecisionRequest(BaseModel):
    reviewer_id: str = Field(..., min_length=2, max_length=120)
    reason: str = Field(..., min_length=3, max_length=500)

    @field_validator("reviewer_id", "reason")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("Reviewer ID and reason must not be blank")
        return s


class DlqRecord(BaseModel):
    dlq_id: str
    run_id: str
    workflow_name: str
    failed_step: str
    attempts: int
    error_message: str
    replayed: bool = False
    created_at: str


class DoiVerifyRequest(BaseModel):
    text: str = Field(..., min_length=3, max_length=12000)
    verify_live: bool = True


class DoiVerificationItem(BaseModel):
    doi: str
    verified: bool
    status: str
    title: Optional[str] = None
    year: Optional[int] = None


class DoiVerificationReport(BaseModel):
    detected_dois: List[str]
    all_verified: bool
    items: List[DoiVerificationItem]


class RunStateResponse(BaseModel):
    run_id: str
    workflow_name: str
    idempotency_key: str
    idempotent_replay: bool = False
    status: Literal[
        "COMPLETED",
        "AWAITING_HUMAN_APPROVAL",
        "APPROVED_AND_COMPLETED",
        "REJECTED_BY_HUMAN",
        "BLOCKED_GUARDRAIL",
        "DEAD_LETTERED",
    ]
    sanitized_prompt: str
    pii_redacted: List[str] = Field(default_factory=list)
    injection_flags: List[str] = Field(default_factory=list)
    steps: List[WorkflowStep]
    tool_proposal: Optional[ToolProposal] = None
    doi_report: Optional[DoiVerificationReport] = None
    dlq_id: Optional[str] = None
    reviewer_note: Optional[str] = None
    updated_at: str
