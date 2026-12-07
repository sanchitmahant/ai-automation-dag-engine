from pathlib import Path

from fastapi.testclient import TestClient

from ai_automation_engine.api import app
from ai_automation_engine.langgraph_state import SqliteCheckpointer, build_refund_approval_graph


def test_low_value_refund_auto_completes_without_hitl_interrupt(tmp_path: Path) -> None:
    cp = SqliteCheckpointer(tmp_path / "lg.db")
    graph = build_refund_approval_graph(cp)
    res = graph.invoke({"invoice_id": "INV-101", "amount_gbp": 25.0}, thread_id="th_low")
    assert res["status"] == "COMPLETED"
    assert res["state"]["payout_status"] == "REFUND_DISPATCHED"
    assert [h["node"] for h in res["history"]] == ["triage", "execute_payout"]


def test_high_value_refund_pauses_at_interrupt_before_and_resumes_from_sqlite(tmp_path: Path) -> None:
    cp = SqliteCheckpointer(tmp_path / "lg_hitl.db")
    graph = build_refund_approval_graph(cp)

    paused = graph.invoke({"invoice_id": "INV-904", "amount_gbp": 125.0}, thread_id="th_high")
    assert paused["status"] == "INTERRUPTED_HITL"
    assert paused["next_node"] == "human_approval"
    assert "payout_status" not in paused["state"]

    # Re-instantiate graph against same SQLite DB to prove durable state persistence
    graph_reloaded = build_refund_approval_graph(SqliteCheckpointer(tmp_path / "lg_hitl.db"))
    resumed = graph_reloaded.resume("th_high", state_patch={"manager_approved": True, "reviewer": "ops_lead"})
    assert resumed["status"] == "COMPLETED"
    assert resumed["state"]["payout_status"] == "REFUND_DISPATCHED"
    assert resumed["state"]["receipt_id"] == "rcpt_INV-904"


def test_fastapi_langgraph_invoke_and_resume_endpoints() -> None:
    client = TestClient(app)
    r1 = client.post("/v1/langgraph/invoke", json={"invoice_id": "INV-777", "amount_gbp": 240.0})
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "INTERRUPTED_HITL"
    tid = body1["thread_id"]

    r2 = client.post("/v1/langgraph/resume", json={"thread_id": tid, "manager_approved": False})
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["status"] == "COMPLETED"
    assert body2["state"]["payout_status"] == "DECLINED_BY_MANAGER"
