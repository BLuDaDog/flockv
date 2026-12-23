# SPDX-License-Identifier: Apache-2.0
"""Batch 17C — Room system notice on rejected HITL approvals."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


def _make_driver_stub() -> tuple[DagEngineDriver, list[tuple[str, list[Any], str]], list[tuple[str, str]], list[str]]:
    drv = object.__new__(DagEngineDriver)
    drv.db_socket_path = "/nonexistent/batch17c_db.sock"
    drv.bus_socket_path = "/nonexistent/batch17c_bus.sock"
    drv._active_runs = {}
    drv._run_locks = {}
    db_calls: list[tuple[str, list[Any], str]] = []
    bus_calls: list[tuple[str, str]] = []
    llm_calls: list[str] = []

    async def _fake_exec_db(query: str, params: list[Any] | None = None, action: str = "query", **_kw: Any) -> Any:
        db_calls.append((query, list(params or []), action))
        return [{"message_id": "msg_rej_001", "created_at": 1700000000.0}]

    async def _fake_publish(channel: str, message: str) -> None:
        bus_calls.append((channel, message))

    class _FakeBus:
        async def publish(self, channel: str, message: str) -> None:
            await _fake_publish(channel, message)

    drv.bus = _FakeBus()
    drv._execute_database_query = _fake_exec_db  # type: ignore[method-assign]
    drv._persist_run_transition = _noop_async  # type: ignore[method-assign]
    drv._broadcast_ui_event = _noop_async  # type: ignore[method-assign]
    drv._reverify_resumed_run_seal = _noop_async  # type: ignore[method-assign]
    drv._load_workflow_definition = _none_async  # type: ignore[method-assign]
    drv._finalize_active_run = lambda *_a, **_k: None  # type: ignore[method-assign]
    drv._execute_steps = _fail_if_called_async("execute_steps")  # type: ignore[method-assign]

    async def _fail_llm(prompt: str, *_a: Any, **_k: Any) -> Any:
        llm_calls.append(prompt)
        raise AssertionError("LLM loop must NOT be re-entered on rejected approval")

    drv._dispatch_inference_generate = _fail_llm  # type: ignore[method-assign]
    return drv, db_calls, bus_calls, llm_calls


async def _noop_async(*_a: Any, **_k: Any) -> None:
    return None


async def _none_async(*_a: Any, **_k: Any) -> None:
    return None


def _fail_if_called_async(name: str):
    async def _fn(*_a: Any, **_k: Any) -> None:
        raise AssertionError(f"{name} must NOT be called on rejected approval")
    return _fn


def test_b17c_rejected_room_hitl_emits_system_notice_and_fails_closed() -> None:
    drv, db_calls, bus_calls, llm_calls = _make_driver_stub()
    admin_principal = {"principal_id": "principal_operator", "role": "admin", "capabilities": ["*"]}
    member_principal = {"principal_id": "u_alice", "role": "member", "capabilities": ["room.chat"]}

    # Parent run carries room_id while leaf child run holds suspended_tool
    drv._active_runs["run_parent_1"] = {
        "run_id": "run_parent_1",
        "class_path": "room.orchestration.turn",
        "status": "waiting_approval",
        "waiting_on_child_run_id": "run_leaf_1",
        "principal": dict(member_principal),
        "steps": [{"id": "call_tool", "type": "workflow_call"}],
        "step_log": [],
        "suspended_step_id": "call_tool",
        "awaiting_step": "call_tool",
        "context": {
            "room_id": "room_ops_42",
            "steps": {},
            "run": {"context": {"room_id": "room_ops_42"}},
        },
    }
    drv._active_runs["run_leaf_1"] = {
        "run_id": "run_leaf_1",
        "parent_run_id": "run_parent_1",
        "class_path": "ops.restart",
        "status": "awaiting_approval",
        "approval_id": "appr_17c",
        "principal": dict(member_principal),
        "steps": [{"id": "gate", "type": "service_dispatch"}],
        "step_log": [],
        "awaiting_step": "gate",
        "suspended_step_id": "gate",
        "context": {
            "steps": {},
            "suspended_tool": {"name": "docker.restart", "args": {"container": "api"}},
            "run": {"context": {}},
        },
    }

    res = asyncio.run(
        drv.resume_run(
            "run_leaf_1",
            {
                "approval_id": "appr_17c",
                "decision": "rejected",
                "resolution_notes": "Wait for maintenance window",
                "sync": True,
            },
            _approver_principal=admin_principal,
        )
    )
    assert res is not None
    assert llm_calls == []
    assert drv._active_runs["run_leaf_1"]["status"] == "failed"
    assert drv._active_runs["run_parent_1"]["status"] == "failed"

    expected_msg = (
        "Action rejected by administrator (docker.restart, ticket appr_17c). "
        "Reason: Wait for maintenance window"
    )
    assert len(db_calls) == 1
    sql, params, action = db_calls[0]
    assert "INSERT INTO public.messages" in sql
    assert "'system', 'system'" in sql
    assert action == "execute_returning"
    assert params[0] == "room_ops_42"
    assert params[1] == expected_msg
    meta = json.loads(params[2])
    assert meta["source"] == "approval_rejection"
    assert meta["approval_id"] == "appr_17c"
    assert meta["decision"] == "rejected"

    assert len(bus_calls) == 1
    ch, raw_payload = bus_calls[0]
    assert ch == "room:room_ops_42:stream"
    ev = json.loads(raw_payload)
    assert ev["type"] == "ROOM_MESSAGE"
    assert ev["room_id"] == "room_ops_42"
    assert ev["role"] == "system"
    assert ev["content"] == expected_msg
    assert ev["message"]["role"] == "system"
    assert ev["message"]["content"] == expected_msg


def test_b17c_rejected_without_room_and_notify_failure_never_blocks() -> None:
    # 1. No room_id -> zero room messages persisted or broadcast
    drv, db_calls, bus_calls, llm_calls = _make_driver_stub()
    admin_principal = {"principal_id": "principal_operator", "role": "admin", "capabilities": ["*"]}
    member_principal = {"principal_id": "u_bob", "role": "member", "capabilities": ["ops.run"]}
    drv._active_runs["run_noroom"] = {
        "run_id": "run_noroom",
        "class_path": "ops.cleanup",
        "status": "awaiting_approval",
        "approval_id": "appr_nr",
        "principal": dict(member_principal),
        "steps": [{"id": "gate", "type": "approval_gate"}],
        "step_log": [],
        "awaiting_step": "gate",
        "suspended_step_id": "gate",
        "context": {"steps": {}, "run": {"context": {}}},
    }
    asyncio.run(
        drv.resume_run(
            "run_noroom",
            {"approval_id": "appr_nr", "decision": "rejected", "sync": True},
            _approver_principal=admin_principal,
        )
    )
    assert drv._active_runs["run_noroom"]["status"] == "failed"
    assert db_calls == []
    assert bus_calls == []
    assert llm_calls == []

    # 2. DB error while posting notice must NOT block rejection
    drv2, _db2, _bus2, _llm2 = _make_driver_stub()

    async def _boom_db(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("db down during notice")

    drv2._execute_database_query = _boom_db  # type: ignore[method-assign]
    drv2._active_runs["run_boom"] = {
        "run_id": "run_boom",
        "class_path": "ops.restart",
        "status": "awaiting_approval",
        "approval_id": "appr_boom",
        "principal": dict(member_principal),
        "steps": [{"id": "gate", "type": "approval_gate"}],
        "step_log": [],
        "awaiting_step": "gate",
        "suspended_step_id": "gate",
        "context": {"room_id": "room_err", "steps": {}, "run": {"context": {"room_id": "room_err"}}},
    }
    asyncio.run(
        drv2.resume_run(
            "run_boom",
            {"approval_id": "appr_boom", "decision": "rejected", "sync": True},
            _approver_principal=admin_principal,
        )
    )
    assert drv2._active_runs["run_boom"]["status"] == "failed"
