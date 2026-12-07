"""LangGraph-pattern StateGraph runtime with SQLite checkpointing and HITL interrupts.

Implements the canonical production Agentic AI graph primitives (`StateGraph`,
`START`, `END`, `add_node`, `add_edge`, `add_conditional_edges`,
`SqliteCheckpointer`, and `interrupt_before`) without heavyweight transitive bloat,
so multi-step enterprise workflows pause deterministically before money-moving
or destructive mutations and resume cleanly from SQLite state.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

START = "__start__"
END = "__end__"

NodeFn = Callable[[Dict[str, Any]], Dict[str, Any]]
RouterFn = Callable[[Dict[str, Any]], str]


class SqliteCheckpointer:
    """Durable SQLite WAL state checkpointer keyed by `thread_id`."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        if db_path is None:
            base = Path("/tmp") if Path("/tmp").exists() else Path.cwd()
            db_path = base / "langgraph_checkpoints.db"
        self.db_path = str(db_path)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS graph_checkpoints (
                    thread_id TEXT PRIMARY KEY,
                    next_node TEXT NOT NULL,
                    status TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    history_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )

    def save(
        self,
        thread_id: str,
        next_node: str,
        status: str,
        state: Dict[str, Any],
        history: List[Dict[str, Any]],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO graph_checkpoints
                (thread_id, next_node, status, state_json, history_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id,
                    next_node,
                    status,
                    json.dumps(state),
                    json.dumps(history),
                    time.time(),
                ),
            )

    def load(self, thread_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT next_node, status, state_json, history_json, updated_at "
                "FROM graph_checkpoints WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
        if not row:
            return None
        return {
            "thread_id": thread_id,
            "next_node": row[0],
            "status": row[1],
            "state": json.loads(row[2]),
            "history": json.loads(row[3]),
            "updated_at": row[4],
        }


@dataclass
class CompiledStateGraph:
    nodes: Dict[str, NodeFn]
    edges: Dict[str, str]
    conditional_edges: Dict[str, tuple[RouterFn, Dict[str, str]]]
    checkpointer: SqliteCheckpointer
    interrupt_before: set[str] = field(default_factory=set)
    max_steps: int = 20

    def _resolve_next(self, current: str, state: Dict[str, Any]) -> str:
        if current in self.conditional_edges:
            router_fn, mapping = self.conditional_edges[current]
            route_key = router_fn(state)
            if route_key not in mapping:
                raise ValueError(f"Unmapped route '{route_key}' from node '{current}'")
            return mapping[route_key]
        if current in self.edges:
            return self.edges[current]
        return END

    def invoke(
        self,
        initial_state: Dict[str, Any],
        thread_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        tid = thread_id or f"lg_{uuid.uuid4().hex[:10]}"
        state = dict(initial_state)
        history: List[Dict[str, Any]] = []
        cur = self._resolve_next(START, state)
        return self._run_from(tid, cur, state, history, skip_interrupt_once=False)

    def resume(
        self,
        thread_id: str,
        state_patch: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        snap = self.checkpointer.load(thread_id)
        if not snap:
            raise KeyError(f"Checkpoint thread '{thread_id}' not found")
        if snap["status"] != "INTERRUPTED_HITL":
            raise ValueError(f"Thread '{thread_id}' is in status '{snap['status']}', not awaiting resume")
        state = dict(snap["state"])
        if state_patch:
            state.update(state_patch)
        return self._run_from(
            thread_id,
            snap["next_node"],
            state,
            list(snap["history"]),
            skip_interrupt_once=True,
        )

    def _run_from(
        self,
        thread_id: str,
        start_node: str,
        state: Dict[str, Any],
        history: List[Dict[str, Any]],
        skip_interrupt_once: bool,
    ) -> Dict[str, Any]:
        cur = start_node
        steps = 0
        bypass = skip_interrupt_once

        while cur != END:
            if steps >= self.max_steps:
                self.checkpointer.save(thread_id, cur, "ABORTED_MAX_STEPS", state, history)
                return {
                    "thread_id": thread_id,
                    "status": "ABORTED_MAX_STEPS",
                    "next_node": cur,
                    "state": state,
                    "history": history,
                }

            if cur in self.interrupt_before and not bypass:
                self.checkpointer.save(thread_id, cur, "INTERRUPTED_HITL", state, history)
                return {
                    "thread_id": thread_id,
                    "status": "INTERRUPTED_HITL",
                    "next_node": cur,
                    "state": state,
                    "history": history,
                }
            bypass = False

            if cur not in self.nodes:
                raise KeyError(f"Undefined StateGraph node '{cur}'")

            patch = self.nodes[cur](dict(state)) or {}
            state.update(patch)
            history.append({"step": len(history) + 1, "node": cur})
            cur = self._resolve_next(cur, state)
            steps += 1

        self.checkpointer.save(thread_id, END, "COMPLETED", state, history)
        return {
            "thread_id": thread_id,
            "status": "COMPLETED",
            "next_node": END,
            "state": state,
            "history": history,
        }


class StateGraph:
    """Declarative builder for stateful cyclic agent graphs."""

    def __init__(self) -> None:
        self._nodes: Dict[str, NodeFn] = {}
        self._edges: Dict[str, str] = {}
        self._conditional_edges: Dict[str, tuple[RouterFn, Dict[str, str]]] = {}

    def add_node(self, name: str, fn: NodeFn) -> "StateGraph":
        if name in (START, END):
            raise ValueError("Cannot override START or END sentinel nodes")
        self._nodes[name] = fn
        return self

    def add_edge(self, source: str, target: str) -> "StateGraph":
        self._edges[source] = target
        return self

    def add_conditional_edges(
        self,
        source: str,
        router_fn: RouterFn,
        path_map: Dict[str, str],
    ) -> "StateGraph":
        self._conditional_edges[source] = (router_fn, dict(path_map))
        return self

    def compile(
        self,
        checkpointer: Optional[SqliteCheckpointer] = None,
        interrupt_before: Optional[Iterable[str]] = None,
        max_steps: int = 20,
    ) -> CompiledStateGraph:
        return CompiledStateGraph(
            nodes=dict(self._nodes),
            edges=dict(self._edges),
            conditional_edges=dict(self._conditional_edges),
            checkpointer=checkpointer or SqliteCheckpointer(),
            interrupt_before=set(interrupt_before or ()),
            max_steps=max_steps,
        )


def build_refund_approval_graph(checkpointer: Optional[SqliteCheckpointer] = None) -> CompiledStateGraph:
    """Reference enterprise refund graph: auto-approves <= 50 GBP, pauses > 50 GBP for HITL."""

    def triage_node(state: Dict[str, Any]) -> Dict[str, Any]:
        amt = float(state.get("amount_gbp", 0.0))
        risk = "HIGH_VALUE_HITL" if amt > 50.0 else "LOW_VALUE_AUTO"
        return {"risk_tier": risk, "triaged": True}

    def route_by_amount(state: Dict[str, Any]) -> str:
        return "needs_manager" if state.get("risk_tier") == "HIGH_VALUE_HITL" else "auto_execute"

    def human_approval_node(state: Dict[str, Any]) -> Dict[str, Any]:
        approved = bool(state.get("manager_approved", False))
        return {"approval_recorded": True, "approved": approved}

    def route_after_approval(state: Dict[str, Any]) -> str:
        return "execute" if state.get("approved") else "decline"

    def execute_payout_node(state: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "payout_status": "REFUND_DISPATCHED",
            "receipt_id": f"rcpt_{state.get('invoice_id', 'INV')}",
        }

    def decline_node(state: Dict[str, Any]) -> Dict[str, Any]:
        return {"payout_status": "DECLINED_BY_MANAGER", "receipt_id": None}

    builder = StateGraph()
    builder.add_node("triage", triage_node)
    builder.add_node("human_approval", human_approval_node)
    builder.add_node("execute_payout", execute_payout_node)
    builder.add_node("decline_payout", decline_node)

    builder.add_edge(START, "triage")
    builder.add_conditional_edges(
        "triage",
        route_by_amount,
        {"needs_manager": "human_approval", "auto_execute": "execute_payout"},
    )
    builder.add_conditional_edges(
        "human_approval",
        route_after_approval,
        {"execute": "execute_payout", "decline": "decline_payout"},
    )
    builder.add_edge("execute_payout", END)
    builder.add_edge("decline_payout", END)

    return builder.compile(
        checkpointer=checkpointer or SqliteCheckpointer(),
        interrupt_before=["human_approval"],
    )
