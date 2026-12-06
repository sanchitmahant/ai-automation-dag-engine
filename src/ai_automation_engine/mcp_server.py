"""Model Context Protocol (FastMCP) server exposing fail-closed DAG workflow tools."""
from __future__ import annotations

import json

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP

from .contracts import ApprovalDecisionRequest, WorkflowRunRequest
from .dag_runner import WorkflowOrchestrator
from .guardrails import verify_dois_fail_closed

mcp = FastMCP("ai-automation-dag-engine")
_ORCH = WorkflowOrchestrator()


@mcp.tool()
def plan_automation_workflow(
    workflow_name: str,
    prompt: str,
    target_tool: str = "dispatch_webhook",
    idempotency_key: str = "mcp_default_idem_key",
) -> str:
    """Execute the guarded workflow DAG; irreversible tools park at AWAITING_HUMAN_APPROVAL."""
    req = WorkflowRunRequest(
        workflow_name=workflow_name,
        prompt=prompt,
        target_tool=target_tool,  # type: ignore[arg-type]
        idempotency_key=idempotency_key,
    )
    return _ORCH.execute_run(req).model_dump_json(indent=2)


@mcp.tool()
def inspect_run_state(run_id: str) -> str:
    """Fetch persisted SQLite WAL checkpoint state for a workflow run."""
    res = _ORCH.get_run(run_id)
    if not res:
        return json.dumps({"error": f"Unknown run_id: {run_id}"})
    return res.model_dump_json(indent=2)


@mcp.tool()
def approve_parked_action(run_id: str, reviewer_id: str, reason: str) -> str:
    """Approve an irreversible tool call parked in AWAITING_HUMAN_APPROVAL."""
    res = _ORCH.approve_run(run_id, ApprovalDecisionRequest(reviewer_id=reviewer_id, reason=reason))
    return res.model_dump_json(indent=2)


@mcp.tool()
def list_dead_letter_queue() -> str:
    """Return all recorded permanent workflow failures parked in SQLite DLQ."""
    return json.dumps([rec.model_dump() for rec in _ORCH.list_dlq()], indent=2)


@mcp.tool()
def verify_doi_reference(text: str, verify_live: bool = True) -> str:
    """Extract balanced DOIs and verify live metadata fail-closed against api.crossref.org."""
    return verify_dois_fail_closed(text, verify_live=verify_live).model_dump_json(indent=2)


if __name__ == "__main__":
    mcp.run()
