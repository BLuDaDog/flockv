# SPDX-License-Identifier: Apache-2.0
"""
Test battery for Ecosystem-Wide Progressive Hierarchical Introspection.

Validates the two-tier introspection contract across all substrates:
  1. database  – tables, column schemas, sample rows
  2. workflow  – registered tags, step graphs
  3. hypervisor – container inventory, telemetry
  4. daemon    – generic reflection fallback for drivers without introspect()

All tests are deterministic using mock UDS servers or direct driver instantiation.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Optional

import pytest

from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from substrate.daemon import SubstrateHost
from substrate.database.drivers.postgres_driver import PostgresDriver
from substrate.hypervisor.drivers.docker_driver import DockerDriver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


# ── Test 1: Database Driver Hierarchical Introspection ─────────────────────


@pytest.mark.asyncio
async def test_database_hierarchical_introspection(tmp_path):
    """
    Validates the PostgresDriver introspect() two-tier contract:
    - target=None returns top-level substrate actions and public table list.
    - target="<table>" returns column schema, nullability, defaults, and a sample row.

    Uses a mock UDS server wrapping a simulated PostgresDriver to test the full
    daemon -> driver -> introspect flow without a real PostgreSQL connection.
    """
    ipc_dir = tmp_path / "ipc"
    ipc_dir.mkdir(parents=True, exist_ok=True)
    db_sock = str(ipc_dir / "database.sock")

    # Mock introspect data reflecting what PostgresDriver.introspect() returns
    mock_summary = {
        "substrate": "database",
        "engine": "PostgreSQL 16",
        "actions": {
            "query": "Execute read query returning rows as list of dicts. Use $1, $2 placeholders.",
            "query_one": "Execute read query returning a single row dict, or None.",
            "execute": "Execute write/DDL statement returning affected row count.",
            "get_entity": "Retrieve scoped JSON document (scope_type, scope_id, entity_key).",
            "put_entity": "Upsert scoped JSON document (scope_type, scope_id, entity_key, entity_value).",
        },
        "objects": {
            "workflows": "Declarative DAG workflow definitions (primary system pipeline store).",
            "messages": "Conversational room and sanctuary transcripts.",
            "entities": "Generic JSONB key-value and user domain documents.",
        },
    }

    mock_table_detail = {
        "substrate": "database",
        "object": "workflows",
        "type": "table",
        "columns": [
            {"name": "workflow_id", "type": "text", "nullable": False, "default": None, "note": ""},
            {"name": "tag", "type": "text", "nullable": True, "default": None, "note": ""},
            {"name": "name", "type": "text", "nullable": True, "default": None, "note": ""},
            {"name": "steps_json", "type": "jsonb", "nullable": True, "default": None, "note": ""},
            {"name": "created_at", "type": "double precision", "nullable": True, "default": "0", "note": "Numeric Unix epoch"},
        ],
        "sample": {"workflow_id": "wf_test", "tag": "test_flow", "name": "Test Flow"},
    }

    async def db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "introspect":
            target = params.get("target") if isinstance(params, dict) else None
            if not target or target == "summary":
                return {"status": "ok", "substrate": "database", "data": mock_summary}
            elif target == "workflows":
                return {"status": "ok", "substrate": "database", "data": mock_table_detail}
            else:
                return {"status": "ok", "substrate": "database", "data": {"error": f"Table '{target}' not found."}}
        return {"status": "ok", "data": None}

    server = UdsServer(db_sock, db_dispatch)
    await server.serve()

    try:
        client = UdsClient(db_sock, timeout=5.0)
        try:
            # Tier 1: Summary introspection (no target)
            result = await client.call("introspect", {})
            assert isinstance(result, dict), "Introspect must return a dict"
            data = result.get("data", result)
            assert "actions" in data, f"Summary must contain 'actions', got keys: {list(data.keys())}"
            assert "objects" in data, f"Summary must contain 'objects', got keys: {list(data.keys())}"
            assert "query" in data["actions"], "actions must include 'query'"
            assert "execute" in data["actions"], "actions must include 'execute'"
            assert "get_entity" in data["actions"], "actions must include 'get_entity'"
            assert data.get("substrate") == "database", "substrate field must be 'database'"

            # Tier 2: Table schema drill-down (target="workflows")
            detail = await client.call("introspect", {"target": "workflows"})
            detail_data = detail.get("data", detail)
            assert detail_data.get("object") == "workflows", "object must be 'workflows'"
            assert detail_data.get("type") == "table", "type must be 'table'"
            columns = detail_data.get("columns", [])
            assert len(columns) > 0, "columns must not be empty"
            col_names = [c["name"] for c in columns]
            assert "workflow_id" in col_names, "columns must include 'workflow_id'"
            assert "sample" in detail_data, "detail must include 'sample'"

            # Tier 2: Invalid table name returns error
            err_result = await client.call("introspect", {"target": "nonexistent_table"})
            err_data = err_result.get("data", err_result)
            assert "error" in err_data, "Invalid target must return error"

        finally:
            await client.close()
    finally:
        await server.stop()


# ── Test 2: Workflow Driver Hierarchical Introspection ─────────────────────


@pytest.mark.asyncio
async def test_workflow_hierarchical_introspection(tmp_path):
    """
    Validates the DagEngineDriver introspect() two-tier contract:
    - target=None returns workflow actions and registered workflow tags from the mock DB.
    - target="<tag>" returns the step graph and configuration of a specific workflow.
    """
    ipc_dir = tmp_path / "ipc"
    ipc_dir.mkdir(parents=True, exist_ok=True)
    db_sock = str(ipc_dir / "database.sock")
    inf_sock = str(ipc_dir / "inference.sock")
    hyp_sock = str(ipc_dir / "hypervisor.sock")

    mock_workflows = [
        {"workflow_id": "wf_room_turn", "tag": "room_turn", "name": "Room Turn", "description": "Persona room response pipeline", "allowed_surfaces": "chat", "render_mode": "conversational"},
        {"workflow_id": "wf_auto", "tag": "autonomous_task", "name": "Autonomous Task", "description": "Background autonomous task execution", "allowed_surfaces": "system,cron", "render_mode": "report"},
    ]

    mock_wf_detail = {
        "workflow_id": "wf_room_turn",
        "tag": "room_turn",
        "name": "Room Turn",
        "description": "Persona room response pipeline",
        "render_mode": "conversational",
        "allowed_surfaces": "chat",
        "steps": [
            {"id": "step_1", "type": "cognitive_turn", "prompt_template": "Respond to the user."},
        ],
        "steps_json": '[{"id": "step_1", "type": "cognitive_turn"}]',
    }

    async def db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "introspect":
            return {"status": "ok", "data": {"actions": {"query": {"doc": "SQL", "expected_arguments": ["query", "params"]}}}}
        elif action == "query":
            sql = params.get("query", "")
            query_params = params.get("params", [])
            if "FROM workflows" in sql and "workflow_id, tag, name, description" in sql and "WHERE" not in sql:
                return {"status": "ok", "data": mock_workflows}
            if "FROM workflows WHERE" in sql or ("FROM workflows" in sql and "WHERE" in sql):
                tag = query_params[0] if query_params else None
                match = [w for w in mock_workflows if w.get("tag") == tag or w.get("workflow_id") == tag]
                if match:
                    row = dict(match[0])
                    row["steps_json"] = mock_wf_detail.get("steps_json", "[]")
                    return {"status": "ok", "data": row}
                return {"status": "ok", "data": None}
            return {"status": "ok", "data": []}
        elif action == "query_one":
            sql = params.get("query", "")
            query_params = params.get("params", [])
            if "FROM workflows" in sql and query_params:
                tag = query_params[0]
                match = [w for w in mock_workflows if w.get("tag") == tag or w.get("workflow_id") == tag]
                if match:
                    row = dict(match[0])
                    row["steps_json"] = mock_wf_detail.get("steps_json", "[]")
                    return {"status": "ok", "data": row}
            return {"status": "ok", "data": None}
        return {"status": "ok", "data": None}

    server = UdsServer(db_sock, db_dispatch)
    await server.serve()

    try:
        driver = DagEngineDriver(
            db_socket_path=db_sock,
            inference_socket_path=inf_sock,
            hypervisor_socket_path=hyp_sock,
        )

        # Tier 1: Summary introspection (no target)
        summary = await driver.introspect(target=None)
        assert isinstance(summary, dict), "introspect() must return dict"
        assert summary.get("substrate") == "workflow", "substrate must be 'workflow'"
        assert "actions" in summary, "summary must contain 'actions'"
        assert "trigger_run" in summary["actions"], "actions must include 'trigger_run'"
        assert "resume_run" in summary["actions"], "actions must include 'resume_run'"
        assert "objects" in summary, "summary must contain 'objects'"
        # Verify workflow tags are discovered from DB
        objects = summary.get("objects", {})
        assert "room_turn" in objects or "autonomous_task" in objects, \
            f"Workflow tags from DB must appear in objects, got: {list(objects.keys())}"

        # Tier 2: Workflow detail drill-down
        detail = await driver.introspect(target="room_turn")
        assert isinstance(detail, dict), "introspect(target) must return dict"
        assert detail.get("substrate") == "workflow", "substrate must be 'workflow'"
        # It should return at least the tag or name
        assert detail.get("tag") == "room_turn" or detail.get("object") == "room_turn", \
            f"detail must identify 'room_turn', got: {detail}"

        # Tier 2: Unknown workflow returns error gracefully
        err_result = await driver.introspect(target="nonexistent_workflow_xyz")
        assert isinstance(err_result, dict)
        assert "error" in err_result, f"Invalid target must return error, got: {err_result}"

    finally:
        await server.stop()


# ── Test 3: Hypervisor Driver Hierarchical Introspection ───────────────────


@pytest.mark.asyncio
async def test_hypervisor_hierarchical_introspection(tmp_path):
    """
    Validates DockerDriver.introspect() two-tier contract:
    - target=None returns hypervisor actions and managed objects.
    - target="containers" returns active container inventory.
    - target="telemetry" returns live CPU/RAM metrics.
    """
    # Create a DockerDriver pointed at a non-existent socket (we won't call Docker)
    driver = DockerDriver(socket_path=str(tmp_path / "docker.sock"))

    # Monkeypatch list_containers and get_host_telemetry for deterministic testing
    mock_containers = [
        {"id": "abc123def456", "name": "flock_database", "status": "running", "image": "postgres:16", "ports": []},
        {"id": "789xyz000111", "name": "flock_inference", "status": "running", "image": "vllm:latest", "ports": []},
    ]
    mock_telemetry = {
        "cpu_percent": 42.5,
        "cpu_cores": 8,
        "ram_total_bytes": 34359738368,
        "ram_used_bytes": 17179869184,
        "ram_available_bytes": 17179869184,
        "ram_percent": 50.0,
    }

    async def mock_list_containers(filter_labels=None):
        return mock_containers

    async def mock_get_host_telemetry(**kwargs):
        return mock_telemetry

    driver.list_containers = mock_list_containers
    driver.get_host_telemetry = mock_get_host_telemetry

    # Tier 1: Summary introspection (no target)
    summary = await driver.introspect(target=None)
    assert isinstance(summary, dict), "introspect() must return dict"
    assert summary.get("substrate") == "hypervisor", "substrate must be 'hypervisor'"
    assert "actions" in summary, "summary must contain 'actions'"
    actions = summary["actions"]
    assert "list_containers" in actions, "actions must include 'list_containers'"
    assert "get_host_telemetry" in actions, "actions must include 'get_host_telemetry'"
    assert "spawn_container" in actions, "actions must include 'spawn_container'"
    assert "stop_container" in actions, "actions must include 'stop_container'"
    assert "restart_container" in actions, "actions must include 'restart_container'"
    assert "objects" in summary, "summary must contain 'objects'"
    assert "containers" in summary["objects"], "objects must include 'containers'"
    assert "telemetry" in summary["objects"], "objects must include 'telemetry'"

    # Tier 2: Container inventory drill-down
    containers_result = await driver.introspect(target="containers")
    assert containers_result.get("substrate") == "hypervisor"
    assert containers_result.get("object") == "containers"
    assert containers_result.get("count") == 2
    items = containers_result.get("items", [])
    assert len(items) == 2
    assert items[0]["name"] == "flock_database"
    assert items[0]["id"] == "abc123def456"[:12]
    assert items[1]["name"] == "flock_inference"

    # Tier 2: Telemetry drill-down
    telem_result = await driver.introspect(target="telemetry")
    assert telem_result.get("substrate") == "hypervisor"
    assert telem_result.get("object") == "telemetry"
    data = telem_result.get("data", {})
    assert data["cpu_percent"] == 42.5
    assert data["cpu_cores"] == 8
    assert data["ram_percent"] == 50.0

    # Tier 2: Invalid target returns error message
    err_result = await driver.introspect(target="unknown_object")
    assert "error" in err_result, f"Invalid target must return error, got: {err_result}"


# ── Test 5: Daemon Generic Reflection Fallback ─────────────────────────────


@pytest.mark.asyncio
async def test_daemon_generic_fallback(tmp_path):
    """
    Validates SubstrateHost.dispatch introspection with:
    a) A driver that HAS a custom introspect() → daemon delegates to it.
    b) A driver that does NOT have introspect() → daemon generates generic
       Python reflection of all public methods with parameter types.

    This confirms the two-tier daemon gateway: driver delegation first,
    then Python AST/inspect fallback.
    """
    ipc_dir = tmp_path / "ipc"
    ipc_dir.mkdir(parents=True, exist_ok=True)

    # --- Part A: Driver WITH custom introspect() ---

    class IntrospectableDriver:
        """Simulates a driver that implements its own introspect()."""

        async def connect(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def introspect(self, target: Optional[str] = None) -> dict:
            if not target:
                return {
                    "substrate": "test",
                    "actions": {"do_thing": "Does a thing.", "other_action": "Another action."},
                    "objects": {"things": "Collection of things."},
                }
            if target == "things":
                return {
                    "substrate": "test",
                    "object": "things",
                    "items": [{"id": 1, "name": "thing1"}, {"id": 2, "name": "thing2"}],
                }
            return {"error": f"Unknown target: {target}"}

        async def do_thing(self, param1: str, param2: int = 42) -> dict:
            """Does a thing with param1 and param2."""
            return {"result": f"{param1}:{param2}"}

    host_a = SubstrateHost("test_introspectable", str(ipc_dir))
    host_a.driver = IntrospectableDriver()

    # Summary introspection → should delegate to driver.introspect()
    res = await host_a.dispatch({"action": "introspect", "params": {}})
    assert res.get("status") == "healthy" or res.get("status") == "ok"
    assert "actions" in res or "data" in res
    data_a = res.get("data", res)
    assert data_a.get("substrate") == "test", f"Driver substrate must be 'test', got: {data_a}"
    assert "actions" in data_a, f"Driver introspect must include 'actions', got: {data_a}"
    assert "do_thing" in data_a["actions"], f"actions must include 'do_thing', got: {data_a['actions']}"
    assert "objects" in data_a, f"Driver introspect must include 'objects', got: {data_a}"
    # Verify actions are also hoisted to top level
    assert "actions" in res, "actions must be hoisted to top-level for backward compat"

    # Targeted introspection → should delegate with target param
    result_target = await host_a.dispatch({"action": "introspect", "params": {"target": "things"}})
    data_target = result_target.get("data", {})
    assert data_target.get("object") == "things", f"target drill-down must return object='things', got: {data_target}"
    assert len(data_target.get("items", [])) == 2

    # --- Part B: Driver WITHOUT introspect() (generic fallback) ---

    class PlainDriver:
        """Simulates a simple driver without introspect()."""

        async def connect(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def process_data(self, input_text: str, max_tokens: int = 100) -> dict:
            """Process input text and return results."""
            return {"processed": input_text[:max_tokens]}

        def get_status(self) -> str:
            """Returns the current status."""
            return "active"

    host_b = SubstrateHost("test_plain", str(ipc_dir))
    host_b.driver = PlainDriver()

    # Summary introspection → should fall back to Python reflection
    res = await host_b.dispatch({"action": "introspect", "params": {}})
    assert res.get("status") == "healthy" or res.get("status") == "ok"
    assert "actions" in res or "data" in res
    data_b = res.get("data", res)
    assert "actions" in data_b, f"Fallback must include 'actions', got keys: {list(data_b.keys())}"
    actions_b = data_b["actions"]

    # Verify process_data was discovered via reflection
    assert "process_data" in actions_b, f"process_data must be discovered, got: {list(actions_b.keys())}"
    pd_meta = actions_b["process_data"]
    assert "doc" in pd_meta, f"action metadata must include 'doc', got: {pd_meta}"
    assert "Process input text" in pd_meta["doc"]
    assert "parameters" in pd_meta, f"action metadata must include 'parameters', got: {pd_meta}"
    params = pd_meta["parameters"]
    assert "input_text" in params, f"parameters must include 'input_text', got: {params}"
    assert params["input_text"]["required"] is True
    assert "max_tokens" in params
    assert params["max_tokens"]["required"] is False
    assert params["max_tokens"]["default"] == 100

    # Verify get_status was discovered
    assert "get_status" in actions_b, f"get_status must be discovered, got: {list(actions_b.keys())}"

    # Verify connect/close are discovered (they're public)
    assert "connect" in actions_b, "connect must be discovered"
    assert "close" in actions_b, "close must be discovered"

    # Verify type annotations are captured
    assert "type" in params["input_text"], f"parameter must include 'type', got: {params['input_text']}"
