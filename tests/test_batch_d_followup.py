# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Batch D Follow-Up: HITL hypervisor lifecycle, 32 MiB UdsServer, and bounded workflow_runs persistence."""

from __future__ import annotations

import asyncio
import json
import os
import pytest

from sdk.ipc.client import UdsClient
from sdk.ipc.server import DEFAULT_MAX_MESSAGE_BYTES, UdsServer
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://flockvsbx_ekv:6379/0")
    monkeypatch.setenv("FLOCK_INSTANCE", os.environ.get("FLOCK_INSTANCE") or "flockvsbx")


class _MockApprovalDb:
    def __init__(self):
        self.executed: list[tuple[str, list]] = []

    async def query_one(self, query: str, params: list | None = None):
        return None

    async def query(self, query: str, params: list | None = None):
        return []

    async def execute(self, query: str, params: list | None = None):
        self.executed.append((query, list(params or [])))
        return "INSERT 0 1"

    async def get_entity(self, scope_type: str, scope_id: str, entity_key: str):
        return None

    async def put_entity(self, scope_type: str, scope_id: str, entity_key: str, entity_value):
        self.executed.append(("put_entity", [scope_type, scope_id, entity_key, entity_value]))
        return True


class _MockBus:
    def __init__(self):
        self.published: list[tuple[str, dict]] = []

    async def publish(self, channel: str, msg: str):
        self.published.append((channel, json.loads(msg)))
        return 1


@pytest.mark.asyncio
async def test_hitl_approval_gate_for_hypervisor_start_and_restart_container(tmp_path):
    """Caller admin + agent persona triggers HITL approval for hypervisor.start_container & restart_container instead of CBAC denial."""
    hv_sock = str(tmp_path / "hypervisor.sock")
    db_sock = str(tmp_path / "database.sock")
    called_actions: list[str] = []

    async def hv_dispatch(req: dict) -> dict:
        called_actions.append(req.get("action"))
        return {"status": "ok", "data": True}

    async def db_dispatch(req: dict) -> dict:
        act = req.get("action")
        if act in ("query", "query_one"):
            return {"status": "ok", "data": [] if act == "query" else None}
        return {"status": "ok", "data": "INSERT 0 1"}

    hv_srv = UdsServer(hv_sock, hv_dispatch)
    db_srv = UdsServer(db_sock, db_dispatch)
    await hv_srv.serve()
    await db_srv.serve()

    mock_db = _MockApprovalDb()
    mock_bus = _MockBus()
    driver = DagEngineDriver(db_socket_path=db_sock, db=mock_db, bus=mock_bus)
    driver._resolve_substrate_socket = lambda sub: hv_sock if sub == "hypervisor" else db_sock

    agent_caps = [
        "workflow.*",
        "dispatch:workflow:trigger:*",
        "substrate.hypervisor.introspect",
        "substrate.hypervisor.list_containers",
        "substrate.hypervisor.get_host_telemetry",
        "hypervisor:read:*",
        "substrate.hypervisor.list_monitors",
    ]
    agent_appr = [
        "hypervisor.spawn_container",
        "hypervisor.destroy_container",
        "hypervisor.stop_container",
        "hypervisor.start_container",
        "hypervisor.restart_container",
        "substrate.hypervisor.spawn_container",
        "substrate.hypervisor.destroy_container",
        "substrate.hypervisor.stop_container",
        "substrate.hypervisor.start_container",
        "substrate.hypervisor.restart_container",
    ]

    principal_info = {
        "principal_id": "ident_robin",
        "caller_principal_id": "ident_edge_96b0c91d",
        "role_id": "agent",
        "capabilities": agent_caps,
        "require_approval_for": agent_appr,
        "_caller_capabilities": ["*"],
        "_caller_require_approval_for": [],
        "_persona_capabilities": agent_caps,
        "_persona_require_approval_for": agent_appr,
        "origin_surface": "edge",
        "hop_surface": "uds",
    }

    try:
        # Agent capabilities without require_approval_for must NOT permit start_container or restart_container directly
        assert driver._check_caps_for_action(agent_caps, "hypervisor", "start_container", is_direct_tool_call=True, require_approval_for=[]) is False
        assert driver._check_caps_for_action(agent_caps, "hypervisor", "restart_container", is_direct_tool_call=True, require_approval_for=[]) is False

        for tool_name in ("hypervisor.start_container", "hypervisor.restart_container"):
            res = await driver._execute_substrate_tool(
                tool_name,
                {"name": "flockvsbx_test"},
                principal_info,
                run_id=f"run_{tool_name.replace('.', '_')}",
                step_id="execute_tool",
            )
            assert res.get("approval_required") is True, f"Expected HITL approval for {tool_name}, got: {res}"
            assert res.get("approval_id"), res
        assert called_actions == [], "Hypervisor action must NOT execute before approval"
    finally:
        await driver.close()
        await hv_srv.stop()
        await db_srv.stop()


@pytest.mark.asyncio
async def test_uds_server_default_limit_and_graceful_oversized_frame(tmp_path):
    """UdsServer/UdsClient default to 32 MiB and handle oversized frames gracefully with JSON-RPC 1002."""
    assert DEFAULT_MAX_MESSAGE_BYTES == 32 * 1024 * 1024
    c_default = UdsClient(str(tmp_path / "unused.sock"))
    s_default = UdsServer(str(tmp_path / "unused.sock"), lambda req: req)
    assert c_default.max_message_bytes == 32 * 1024 * 1024
    assert s_default.max_message_bytes == 32 * 1024 * 1024

    sock_path = str(tmp_path / "tiny.sock")

    async def ok_dispatch(req: dict) -> dict:
        return {"status": "ok"}

    srv = UdsServer(sock_path, ok_dispatch, max_message_bytes=512)
    await srv.serve()
    try:
        reader, writer = await asyncio.open_unix_connection(sock_path)
        oversized = json.dumps({"jsonrpc": "2.0", "id": "big", "action": "ping", "params": {"blob": "x" * 2048}}).encode("utf-8") + b"\n"
        writer.write(oversized)
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=2.0)
        resp = json.loads(line.decode("utf-8"))
        assert resp["error"]["code"] == 1002
        assert "max_message_bytes" in resp["error"]["message"]
        writer.close()
        await writer.wait_closed()
    finally:
        await srv.stop()


@pytest.mark.asyncio
async def test_persist_run_transition_bounds_blobs_and_preserves_resumable_and_telemetry(tmp_path):
    """Completed runs bound huge base64/lists while preserving Telemetry Playback; waiting_approval runs preserve full context."""
    persisted_rows: dict[str, dict] = {}
    db_sock = str(tmp_path / "db_persist.sock")

    async def db_dispatch(req: dict) -> dict:
        act = req.get("action")
        params = req.get("params") or {}
        q = str(params.get("query") or "")
        qp = params.get("params") or []
        if act == "execute" and "INSERT INTO workflow_runs" in q:
            rid = qp[0]
            persisted_rows[rid] = {
                "run_id": rid,
                "workflow_id": qp[1],
                "tag": qp[2],
                "source_surface": qp[3],
                "status": qp[8],
                "context_json": json.loads(qp[9]),
                "error_message": qp[10],
                "current_step_index": qp[7],
                "current_step_id": qp[6],
                "created_at": qp[11],
                "completed_at": qp[13],
            }
            return {"status": "ok", "data": "INSERT 0 1"}
        if act == "query" and "FROM workflow_runs WHERE run_id" in q:
            row = persisted_rows.get(qp[0])
            return {"status": "ok", "data": [row] if row else []}
        return {"status": "ok", "data": []}

    db_srv = UdsServer(db_sock, db_dispatch)
    await db_srv.serve()

    driver = DagEngineDriver(db_socket_path=db_sock)
    huge_data_uri = "data:image/png;base64," + ("A" * (5 * 1024 * 1024))
    live_ctx = {
        "run": {"context": {"artifact_id": "art_huge"}, "principal": {"principal_id": "ident_a", "role_id": "member"}},
        "steps": {
            "fetch": {"status": "completed", "output": {"storage_uri": huge_data_uri, "items": list(range(50))}},
        },
        "art_row": {"storage_uri": huge_data_uri},
    }

    try:
        completed_state = {
            "run_id": "run_completed_big",
            "workflow_id": "wf_room_artifact_get",
            "tag": "get",
            "class_path": "room.artifact.get",
            "workflow_tier": "primitive",
            "workflow_domain": "room",
            "caller": "edge",
            "source_surface": "edge",
            "status": "completed",
            "principal": {"principal_id": "ident_a", "role_id": "member", "capabilities": ["workflow.room.*"]},
            "steps": [{"id": "fetch", "type": "service_dispatch"}],
            "step_log": [{"step_id": "fetch", "type": "service_dispatch", "status": "completed", "huge_debug": huge_data_uri}],
            "context": live_ctx,
        }
        await driver._persist_run_transition("run_completed_big", completed_state)

        # Live caller context must remain completely untouched
        assert live_ctx["steps"]["fetch"]["output"]["storage_uri"] == huge_data_uri
        assert len(live_ctx["steps"]["fetch"]["output"]["items"]) == 50

        persisted_comp = persisted_rows["run_completed_big"]["context_json"]
        encoded_size = len(json.dumps(persisted_comp).encode("utf-8"))
        assert encoded_size < 50_000, f"Expected <50KB persisted context_json, got {encoded_size} bytes"
        assert persisted_comp["run"]["principal"]["principal_id"] == "ident_a"
        assert persisted_comp["run"]["context"]["artifact_id"] == "art_huge"
        assert persisted_comp["steps"]["fetch"]["status"] == "completed"
        assert persisted_comp["steps"]["fetch"]["output"]["storage_uri"].startswith("[truncated data:image/png;base64,")
        assert len(persisted_comp["step_log"]) == 1 and "huge_debug" not in persisted_comp["step_log"][0]
        assert "art_row" not in persisted_comp["context"]

        # Waiting approval run must preserve full context while populating sanitized top-level steps for Telemetry Playback
        susp_ctx = {
            "run": {"context": {"name": "flockvsbx_test"}, "principal": {"principal_id": "ident_a", "role_id": "member"}},
            "steps": {"inspect": {"status": "completed", "output": {"blob": huge_data_uri}}},
        }
        await driver._persist_run_transition("run_wait_1", {
            "run_id": "run_wait_1",
            "workflow_id": "wf_test",
            "tag": "test",
            "class_path": "system.test",
            "status": "waiting_approval",
            "awaiting_step": "approve_it",
            "approval_id": "appr_1",
            "principal": {"principal_id": "ident_a", "role_id": "member", "capabilities": ["*"]},
            "step_log": [],
            "context": susp_ctx,
        })
        persisted_wait = persisted_rows["run_wait_1"]["context_json"]
        assert persisted_wait["context"]["steps"]["inspect"]["output"]["blob"] == huge_data_uri
        assert persisted_wait["steps"]["inspect"]["output"]["blob"].startswith("[truncated data:image/png;base64,")

        driver._active_runs.pop("run_completed_big", None)
        reloaded = await driver.get_run_state("run_completed_big")
        assert reloaded is not None
        assert reloaded["context"]["steps"]["fetch"]["status"] == "completed"
    finally:
        await driver.close()
        await db_srv.stop()
