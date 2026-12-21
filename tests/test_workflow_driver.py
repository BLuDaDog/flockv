# SPDX-License-Identifier: Apache-2.0
"""
Unit and integration test suite for Workflow Substrate and DagEngineDriver.

Verifies:
- AbstractWorkflowDriver contract compliance
- DAG execution with transform and mock cognitive_turn
- approval_gate suspension (awaiting_approval) and subsequent resume_run
- Error propagation on malformed DAG schemas
- Dynamic DAG definition resolution and entity persistence over database.sock
- Branching condition evaluation and jump mechanics
- Workflow cancellation and status inspection
- Substrate daemon dynamic bootstrapping and IPC dispatch
"""

from __future__ import annotations

import asyncio
import logging
import os
import pytest

from sdk.exceptions import CapabilityDeniedException, DriverError, InvalidParamsError, TaskExecutionError
from sdk.interfaces.workflow import AbstractWorkflowDriver
from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from substrate.daemon import SubstrateHost
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


@pytest.fixture(autouse=True)
def _default_workflow_test_env(monkeypatch):
    """Ensure local unit tests have FLOCK_STATE_URL and FLOCK_INSTANCE configured."""
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://flockvsbx_ekv:6379/0")
    monkeypatch.setenv("FLOCK_INSTANCE", os.environ.get("FLOCK_INSTANCE") or "flockvsbx")


class _InMemoryWorkflowDb:
    """Minimal async mock DB implementing query_one/query/get_entity/put_entity for DAG unit tests."""

    def __init__(self, initial_defs: dict[str, dict] | None = None):
        self.entities: dict[tuple[str, str, str], dict] = {}
        for k, v in (initial_defs or {}).items():
            self.entities[("workflow", "definitions", k)] = v
        self.puts: list[dict] = []

    async def query_one(self, query: str, params: list | None = None):
        return None

    async def query(self, query: str, params: list | None = None):
        return []

    async def get_entity(self, scope_type: str, scope_id: str, entity_key: str):
        return self.entities.get((scope_type, scope_id, entity_key))

    async def put_entity(self, scope_type: str, scope_id: str, entity_key: str, entity_value):
        self.entities[(scope_type, scope_id, entity_key)] = entity_value
        self.puts.append({
            "scope_type": scope_type,
            "scope_id": scope_id,
            "entity_key": entity_key,
            "entity_value": entity_value,
        })
        return True


@pytest.mark.asyncio
async def test_workflow_driver_initialization():
    """Verify DagEngineDriver implements AbstractWorkflowDriver and respects socket paths."""
    driver = DagEngineDriver(
        db_socket_path="/tmp/flock_ipc/custom_db.sock",
        inference_socket_path="/tmp/flock_ipc/custom_inf.sock",
        hypervisor_socket_path="/tmp/flock_ipc/custom_hyp.sock",
    )
    assert isinstance(driver, AbstractWorkflowDriver)
    assert driver.db_socket_path == "/tmp/flock_ipc/custom_db.sock"
    assert driver.inference_socket_path == "/tmp/flock_ipc/custom_inf.sock"
    assert driver.hypervisor_socket_path == "/tmp/flock_ipc/custom_hyp.sock"
    await driver.close()


@pytest.mark.asyncio
async def test_dag_execution_with_transform_and_mock_cognitive_turn(tmp_path):
    """
    Verify complete DAG execution with sequential transform steps and mock cognitive_turn
    dispatched over UDS to inference.sock.
    """
    inf_sock = str(tmp_path / "inference.sock")
    db_sock = str(tmp_path / "database.sock")

    # Mock inference UDS server
    async def inference_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "generate":
            prompt = params.get("prompt", "")
            return {
                "status": "ok",
                "data": {
                    "text": f"Synthesized analysis for: {prompt}",
                    "model": params.get("model_profile", "test-model"),
                },
            }
        return {"status": "error", "error": f"Unknown action: {action}"}

    inf_server = UdsServer(inf_sock, inference_dispatch)
    await inf_server.serve()

    dag = {
        "workflow_id": "wf_code_analyzer",
        "tag": "analyze",
        "tier": "primitive",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "step_extract",
                "type": "transform",
                "params": {
                    "template": "Input source snippet: {{ run.context.code }}",
                    "output_key": "extracted_snippet",
                },
            },
            {
                "id": "step_llm_reasoning",
                "type": "cognitive_turn",
                "prompt_template": "Analyze: ${step.step_extract.output.extracted_snippet}",
                "output_key": "llm_reply",
                "model_profile": "qwen_coder",
            },
            {
                "id": "step_envelope_format",
                "type": "transform",
                "mapping": {
                    "status": "processed",
                    "analysis": "${steps.step_llm_reasoning.output}",
                    "origin": "{{ run.context.origin }}",
                },
                "output_key": "result_envelope",
            },
        ],
    }

    driver = DagEngineDriver(
        inference_socket_path=inf_sock,
        db_socket_path=db_sock,
        db=_InMemoryWorkflowDb({"wf_code_analyzer": dag}),
    )

    try:
        run_res = await driver.trigger_run(
            "wf_code_analyzer",
            context={
                "code": "def calculate(): return 42",
                "origin": "unit_test",
            },
            caller="uds",
        )

        assert run_res["status"] == "completed"
        run_id = run_res["run_id"]
        output = run_res["output"]

        assert output["extracted_snippet"] == "Input source snippet: def calculate(): return 42"
        assert output["llm_reply"] == "Synthesized analysis for: Analyze: Input source snippet: def calculate(): return 42"
        assert output["result_envelope"] == {
            "status": "processed",
            "analysis": "Synthesized analysis for: Analyze: Input source snippet: def calculate(): return 42",
            "origin": "unit_test",
        }

        # Inspect run status & step log
        status_info = await driver.get_run_status(run_id)
        assert status_info["run_id"] == run_id
        assert status_info["status"] == "completed"
        assert status_info["workflow_id"] == "wf_code_analyzer"
        assert len(status_info["step_log"]) == 3
        assert [s["type"] for s in status_info["step_log"]] == [
            "transform",
            "cognitive_turn",
            "transform",
        ]
        assert all(s["status"] == "completed" for s in status_info["step_log"])

    finally:
        await inf_server.stop()
        await driver.close()


@pytest.mark.asyncio
async def test_approval_gate_suspension_and_resume():
    """
    Verify that an approval_gate step suspends execution in 'awaiting_approval' status,
    and subsequent resume_run injects the approval payload and completes the remaining DAG.
    """
    dag = {
        "workflow_id": "wf_deploy_gate",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "step_prepare",
                "type": "transform",
                "template": "Release candidate for {{ run.context.service }}: {{ run.context.version }}",
                "output_key": "release_desc",
            },
            {
                "id": "step_admin_gate",
                "type": "approval_gate",
                "action": "deploy.production",
                "params": {"required_role": "admin"},
            },
            {
                "id": "step_post_approval",
                "type": "transform",
                "template": "Authorized by {{ run.context.approval_resolution.approver_id }} (Note: {{ run.context.approval_resolution.resolution_notes }}). {{ run.context.release_desc }}",
                "output_key": "deployment_log",
            },
        ],
    }

    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_offline_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
        db=_InMemoryWorkflowDb({"wf_deploy_gate": dag}),
    )

    try:
        # 1. Trigger run and observe suspension
        trigger_res = await driver.trigger_run(
            "wf_deploy_gate",
            context={
                "service": "auth_service",
                "version": "v2.4.0",
            },
            caller="uds",
        )

        assert trigger_res["status"] == "awaiting_approval"
        run_id = trigger_res["run_id"]

        # Check status inspection reflects suspension checkpoint
        status_at_gate = await driver.get_run_status(run_id)
        assert status_at_gate["status"] == "awaiting_approval"
        assert status_at_gate["current_step_index"] == 1
        assert len(status_at_gate["step_log"]) == 2
        assert status_at_gate["step_log"][0]["status"] == "completed"
        assert status_at_gate["step_log"][1]["status"] == "awaiting_approval"

        # 2. Resume run with approval payload (explicit sync=True for synchronous test verification)
        approval_payload = {
            "decision": "approved",
            "resolution_notes": "OPS-9842",
        }
        resume_res = await driver.resume_run(
            run_id,
            payload=approval_payload,
            sync=True,
            _approver_principal={
                "principal_id": "lead_architect",
                "role_id": "admin",
                "capabilities": ["*"],
            },
        )

        assert resume_res["status"] == "completed"
        final_output = resume_res["output"]
        assert (
            final_output["deployment_log"]
            == "Authorized by lead_architect (Note: OPS-9842). Release candidate for auth_service: v2.4.0"
        )

        # 3. Verify step log now reflects approved gate and completed post-gate step
        final_status = await driver.get_run_status(run_id)
        assert final_status["status"] == "completed"
        assert len(final_status["step_log"]) == 4
        assert [s["status"] for s in final_status["step_log"]] == [
            "completed",
            "awaiting_approval",
            "approved",
            "completed",
        ]
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_malformed_dag_schemas_error_propagation():
    """Verify that invalid or malformed DAG schemas fail loud with InvalidParamsError."""
    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_offline_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
    )

    try:
        # 1. Missing steps or dag_steps
        with pytest.raises(InvalidParamsError, match="missing 'steps' or 'dag_steps'"):
            driver._validate_dag_schema({"workflow_id": "bad_wf"}, "bad_wf")

        # 2. Steps is not a list
        with pytest.raises(InvalidParamsError, match="'steps' must be a list"):
            driver._validate_dag_schema({"steps": 12345}, "bad_wf")

        # 3. Empty steps list
        with pytest.raises(InvalidParamsError, match="step list is empty"):
            driver._validate_dag_schema({"steps": []}, "bad_wf")

        # 4. Step is not a dictionary
        with pytest.raises(InvalidParamsError, match="must be a dictionary"):
            driver._validate_dag_schema({"steps": ["not_a_dict"]}, "bad_wf")

        # 5. Step missing id
        with pytest.raises(InvalidParamsError, match="missing valid 'id' or 'step_id'"):
            driver._validate_dag_schema({"steps": [{"type": "transform"}]}, "bad_wf")

        # 6. Step missing type
        with pytest.raises(InvalidParamsError, match="missing required 'type'"):
            driver._validate_dag_schema({"steps": [{"id": "step1"}]}, "bad_wf")

        # 7. Unsupported step type
        with pytest.raises(InvalidParamsError, match="unsupported step type 'unknown_magic_step'"):
            driver._validate_dag_schema({"steps": [{"id": "step1", "type": "unknown_magic_step"}]}, "bad_wf")

        # 8. Duplicate step ID
        with pytest.raises(InvalidParamsError, match="duplicate step id 'dup_step'"):
            driver._validate_dag_schema(
                {
                    "steps": [
                        {"id": "dup_step", "type": "transform", "template": "A"},
                        {"id": "dup_step", "type": "transform", "template": "B"},
                    ]
                },
                "bad_wf",
            )

        # 9. Non-existent workflow in registry
        with pytest.raises(InvalidParamsError, match="Workflow DAG 'ghost_pipeline' not found"):
            await driver.trigger_run("ghost_pipeline", context={}, caller="uds")
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_dag_resolution_from_database_socket(tmp_path):
    """
    Verify that when DAG is not in caller context, DagEngineDriver queries database.sock
    via get_entity and persists run transitions via put_entity.
    """
    db_sock = str(tmp_path / "database.sock")

    entities_store: dict[tuple[str, str, str], dict] = {}
    exec_calls: list[dict] = []

    # Seed stored workflow in database mock
    stored_dag = {
        "workflow_id": "wf_persisted_in_db",
        "tag": "db_pipeline",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "step1",
                "type": "transform",
                "template": "Hello {{ run.context.target }} from DB!",
                "output_key": "greeting",
            }
        ],
    }
    entities_store[("workflow", "definitions", "db_pipeline")] = stored_dag

    async def db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "get_entity":
            key = (params.get("scope_type"), params.get("scope_id"), params.get("entity_key"))
            return {"status": "ok", "data": entities_store.get(key)}
        elif action == "execute":
            exec_calls.append(params)
            return {"status": "ok", "data": "OK"}
        elif action in ("query_one", "query"):
            return {"status": "ok", "data": None if action == "query_one" else []}
        return {"status": "error", "error": f"Unknown action: {action}"}

    db_server = UdsServer(db_sock, db_dispatch)
    await db_server.serve()

    driver = DagEngineDriver(
        db_socket_path=db_sock,
        inference_socket_path=str(tmp_path / "inf.sock"),
    )

    try:
        # Trigger run by tag with zero DAG in context
        res = await driver.trigger_run("db_pipeline", context={"target": "World"})
        assert res["status"] == "completed"
        assert res["output"]["greeting"] == "Hello World from DB!"

        # Verify execute was called to persist workflow_runs transitions
        run_execs = [c for c in exec_calls if "INSERT INTO workflow_runs" in str(c.get("query", ""))]
        assert len(run_execs) >= 2  # run initialization + completion
        last_params = run_execs[-1]["params"]
        assert last_params[8] == "completed"

    finally:
        await db_server.stop()
        await driver.close()


@pytest.mark.asyncio
async def test_branching_condition_evaluation():
    """Verify conditional branching step navigates to target branch and skips alternate."""
    dag = {
        "workflow_id": "wf_branching",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "step_check",
                "type": "condition",
                "expression": "${run.context.score} >= 70",
                "on_true": "step_passed",
                "on_false": "step_failed",
            },
            {
                "id": "step_passed",
                "type": "transform",
                "template": "Score {{ run.context.score }} passed inspection",
                "output_key": "verdict",
            },
            {
                "id": "step_jump_to_end",
                "type": "condition",
                "expression": "True",
                "on_true": "end",
            },
            {
                "id": "step_failed",
                "type": "transform",
                "template": "Score {{ run.context.score }} failed inspection",
                "output_key": "verdict",
            },
        ],
    }

    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_offline_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
        db=_InMemoryWorkflowDb({"wf_branching": dag}),
    )

    try:
        # Case 1: score = 85 (True branch -> step_passed)
        res_true = await driver.trigger_run("wf_branching", context={"score": 85}, caller="uds")
        assert res_true["status"] == "completed"
        assert res_true["output"]["verdict"] == "Score 85 passed inspection"

        # Case 2: score = 50 (False branch -> step_failed)
        res_false = await driver.trigger_run("wf_branching", context={"score": 50}, caller="uds")
        assert res_false["status"] == "completed"
        assert res_false["output"]["verdict"] == "Score 50 failed inspection"
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_room_turn_policy_branching_sanctuary_and_mentions():
    """Verify room_turn switch policy: mentions in any room, default in sanctuary, terminal in public."""
    import json
    from substrate.workflow.drivers.workflow_graph import compile_graph

    wf_path = os.path.join(os.path.dirname(__file__), "fixtures", "room_turn.json")
    with open(wf_path) as f:
        wf_def = json.load(f)

    # 1. Compile graph and verify it's a valid DCG
    steps = wf_def.get("steps_json") or wf_def.get("steps")
    wg = compile_graph(steps)
    assert wg is not None

    # 2. Verify graph structure and step dependencies
    step_map = {s["id"]: s for s in steps}
    assert "fetch_room_meta" in step_map
    assert "extract_mentions" in step_map
    assert "check_room_policy" in step_map
    assert "resolve_mentioned_identity" in step_map
    assert "resolve_sanctuary_identity" in step_map
    assert "workflow_terminal" in step_map
    assert "room_not_found" in step_map

    assert step_map["extract_mentions"]["depends_on"] == ["fetch_room_meta"]
    assert step_map["check_room_policy"]["depends_on"] == ["extract_mentions"]

    check_step = step_map["check_room_policy"]
    cases = {c["id"]: c["target"] for c in check_step["cases"]}
    assert cases["missing_room"] == "room_not_found"
    assert cases["has_mention"] == "resolve_mentioned_identity"
    assert cases["sanctuary_policy"] == "resolve_sanctuary_identity"
    assert check_step["default"] == "workflow_terminal"

    # Verify dispatch_persona_turn depends on both identity resolution branches
    assert set(step_map["dispatch_persona_turn"]["depends_on"]) == {"resolve_sanctuary_identity", "resolve_mentioned_identity"}


@pytest.mark.asyncio
async def test_cancel_run():
    """Verify cancel_run updates run status to cancelled and halts further execution."""
    dag = {
        "workflow_id": "wf_cancellable",
        "allowed_surfaces": ["uds"],
        "steps": [
            {"id": "step1", "type": "transform", "template": "Init", "output_key": "val"},
            {"id": "step_gate", "type": "approval_gate", "action": "deploy.verify"},
            {"id": "step2", "type": "transform", "template": "Done", "output_key": "val"},
        ],
    }

    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_offline_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
        db=_InMemoryWorkflowDb({"wf_cancellable": dag}),
    )

    try:
        res = await driver.trigger_run("wf_cancellable", context={}, caller="uds")
        assert res["status"] == "awaiting_approval"
        run_id = res["run_id"]

        cancelled = await driver.cancel_run(run_id)
        assert cancelled is True

        status = await driver.get_run_status(run_id)
        assert status["status"] == "cancelled"

        # Resuming a cancelled run should raise DriverError
        with pytest.raises(DriverError, match="expected 'awaiting_approval'"):
            await driver.resume_run(
                run_id,
                payload={"ok": True},
                _approver_principal={"principal_id": "principal_operator", "role_id": "admin", "capabilities": ["*"]},
            )
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_workflow_daemon_bootstrap_and_ipc(tmp_path):
    """Verify workflow substrate boots cleanly via SubstrateHost and handles IPC RPC calls."""
    ipc_dir = str(tmp_path / "ipc")
    os.makedirs(ipc_dir, exist_ok=True)
    wf_sock = os.path.join(ipc_dir, "workflow.sock")
    db_sock = os.path.join(ipc_dir, "database.sock")

    test_dag = {
        "workflow_id": "wf_ipc_test",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "s1",
                "type": "transform",
                "template": "Hello {{ run.context.name }} over IPC!",
                "output_key": "greeting",
            }
        ],
    }

    async def mock_db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "get_entity" and params.get("entity_key") == "wf_ipc_test":
            return {"status": "ok", "data": test_dag}
        if action == "query":
            return {"status": "ok", "data": []}
        if action in ("query_one", "get_entity"):
            return {"status": "ok", "data": None}
        if action == "put_entity":
            return {"status": "ok", "data": True}
        return {"status": "ok", "data": None}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    await db_server.serve()

    host = SubstrateHost("workflow", ipc_dir=ipc_dir)
    daemon_task = asyncio.create_task(host.run())

    # Wait for UDS server socket to bind
    for _ in range(50):
        if os.path.exists(wf_sock):
            break
        await asyncio.sleep(0.05)
    assert os.path.exists(wf_sock)

    client = UdsClient(wf_sock, timeout=5.0)
    try:
        # 1. Health introspect
        res = await client.call("health")
        assert res.get("status") == "healthy"
        assert res.get("substrate") == "workflow"

        # 2. Trigger run via IPC
        res2 = await client.call("trigger_run", {
            "tag_or_id": "wf_ipc_test",
            "context": {"name": "FlockNode"},
            "caller": "uds",
        })
        assert res2.get("status") == "ok"
        data = res2.get("data", {})
        assert data.get("status") == "completed"
        run_id = data.get("run_id")
        assert data.get("output", {}).get("greeting") == "Hello FlockNode over IPC!"

        # 3. Query run status via IPC
        res3 = await client.call("get_run_status", {"run_id": run_id})
        assert res3.get("status") == "ok"
        status_data = res3.get("data", {})
        assert status_data.get("status") == "completed"
        assert len(status_data.get("step_log", [])) == 1

    finally:
        await client.close()
        host._stop_event.set()
        await daemon_task
        await db_server.stop()


@pytest.mark.asyncio
async def test_subworkflow_boundary_output_filtering_and_clean_projection(tmp_path):
    """
    Verify that executing a sub-workflow projects only the clean terminal output payload
    and does not pollute parent step outputs with internal child steps, graph, or prompts.
    """
    wf_sock = str(tmp_path / "workflow.sock")
    db_sock = str(tmp_path / "database.sock")

    child_dag = {
        "workflow_id": "wf_child_agent",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "step_internal_reasoning",
                "type": "transform",
                "template": "A massive 500KB internal prompt with debug info",
                "output_key": "massive_internal_prompt"
            },
            {
                "id": "step_finalize_reply",
                "type": "transform",
                "mapping": {
                    "reply": "Clean synthesized answer.",
                    "tool_calls": []
                },
                "depends_on": ["step_internal_reasoning"],
                "output_key": "reply"
            }
        ]
    }

    parent_dag = {
        "workflow_id": "wf_parent_caller",
        "tier": "primitive",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "call_child",
                "type": "service_dispatch",
                "action": "workflow.trigger_run",
                "substrate": "workflow",
                "params": {
                    "sync": True,
                    "tag_or_id": "wf_child_agent",
                    "context": {
                        "query": "test query"
                    }
                },
                "output_key": "child_result"
            }
        ]
    }

    driver = DagEngineDriver(
        db_socket_path=db_sock,
        workflow_socket_path=wf_sock,
        db=_InMemoryWorkflowDb({"wf_parent_caller": parent_dag, "wf_child_agent": child_dag}),
    )

    try:
        # Run parent workflow directly with mock DB registry
        res = await driver.trigger_run(
            tag_or_id="wf_parent_caller",
            context={"query": "test query"},
            caller="uds",
        )

        assert res.get("status") == "completed"
        output = res.get("output", {})
        child_step_out = output.get("steps", {}).get("call_child", {}).get("output")

        # 1. Terminal payload must be cleanly projected
        assert child_step_out == {
            "reply": "Clean synthesized answer.",
            "tool_calls": []
        }

        # 2. Child internal step logs, graph, and intermediate keys must NOT leak into parent step output
        assert "steps" not in child_step_out
        assert "graph" not in child_step_out
        assert "run" not in child_step_out
        assert "context" not in child_step_out
        assert "massive_internal_prompt" not in child_step_out

    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_fail_step_execution():
    """Verify that a 'fail' primitive step terminates workflow execution and raises TaskExecutionError with interpolation."""
    from sdk.exceptions import TaskExecutionError

    fail_dag = {
        "workflow_id": "wf_test_fail",
        "tag": "test_fail",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "step_error",
                "type": "fail",
                "error": "Room not found: {{ run.context.room_id }}"
            }
        ]
    }
    driver = DagEngineDriver(db=_InMemoryWorkflowDb({"wf_test_fail": fail_dag}))

    try:
        with pytest.raises(TaskExecutionError) as excinfo:
            await driver.trigger_run(
                tag_or_id="wf_test_fail",
                context={"room_id": "room_xyz_999"},
                caller="uds",
            )
        assert "Room not found: room_xyz_999" in str(excinfo.value)
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_workflow_introspect_includes_event_channel_and_cron():
    """Verify that introspect and definition normalization handle event_channel and cron_expression."""
    driver = DagEngineDriver()
    sample_dag = {
        "workflow_id": "wf_sample_ingress",
        "tag": "sample_ingress",
        "name": "Sample Ingress Workflow",
        "event_channel": "custom.*:events",
        "cron_expression": "*/10 * * * *",
        "steps": [
            {
                "id": "step_1",
                "type": "transform",
                "template": "ok"
            }
        ]
    }

    try:
        dag_res = driver._normalize_definition(sample_dag)
        assert dag_res.get("event_channel") == "custom.*:events"
        assert dag_res.get("cron_expression") == "*/10 * * * *"
    finally:
        await driver.close()


def test_interpolate_string_syntax_error_logging(caplog):
    """Verify that TemplateSyntaxError in _interpolate_string logs an explicit logger.error."""
    driver = DagEngineDriver()
    broken_expr = "{{ steps.foo | default(System operational.) }}"
    with caplog.at_level(logging.ERROR):
        res = driver._interpolate_string(broken_expr, {})
        assert any(
            "Jinja template error" in record.message and broken_expr in record.message
            for record in caplog.records
        )
        assert res == broken_expr

    fixed_expr = "{{ steps.foo | default('System operational.') }}"
    with caplog.at_level(logging.ERROR):
        caplog.clear()
        res_fixed = driver._interpolate_string(fixed_expr, {})
        assert res_fixed == "System operational."
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)


@pytest.mark.asyncio
async def test_workflow_call_inherits_parent_room_id():
    """Verify _node_workflow_call inherits parent room_id when child params omit or blank it out."""
    child_dag = {
        "workflow_id": "wf_child_room_echo",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "echo",
                "type": "transform",
                "mapping": {
                    "room_id": "{{ run.context.room_id | default('') }}",
                    "content": "{{ run.context.content | default('') }}",
                },
                "output_key": "result",
            }
        ],
    }
    parent_dag = {
        "workflow_id": "wf_parent_room_calls",
        "allowed_surfaces": ["uds"],
        "steps": [
            {
                "id": "call_omit",
                "type": "workflow_call",
                "tag_or_id": "wf_child_room_echo",
                "params": {"content": "omit"},
                "output_key": "out_omit",
            },
            {
                "id": "call_empty",
                "type": "workflow_call",
                "tag_or_id": "wf_child_room_echo",
                "params": {"room_id": "", "content": "empty"},
                "output_key": "out_empty",
            },
            {
                "id": "call_none",
                "type": "workflow_call",
                "tag_or_id": "wf_child_room_echo",
                "params": {"room_id": None, "content": "none"},
                "output_key": "out_none",
            },
            {
                "id": "call_explicit",
                "type": "workflow_call",
                "tag_or_id": "wf_child_room_echo",
                "params": {"room_id": "room_explicit", "content": "explicit"},
                "output_key": "out_explicit",
            },
        ],
    }

    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_offline_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
        db=_InMemoryWorkflowDb({"wf_child_room_echo": child_dag, "wf_parent_room_calls": parent_dag}),
    )
    try:
        res = await driver.trigger_run(
            "wf_parent_room_calls",
            context={"room_id": "room_inherited_alpha"},
            caller="uds",
        )
        assert res["status"] == "completed"
        steps = res.get("steps") or (res.get("output") or {}).get("steps") or {}
        assert steps["call_omit"]["result"]["room_id"] == "room_inherited_alpha"
        assert steps["call_empty"]["result"]["room_id"] == "room_inherited_alpha"
        assert steps["call_none"]["result"]["room_id"] == "room_inherited_alpha"
        assert steps["call_explicit"]["result"]["room_id"] == "room_explicit"
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_capability_denied_fail_closed_and_strict_recoverable_scope(monkeypatch):
    """
    Verify CapabilityDeniedException:
      1) Standard workflow_call / sub_workflow_call / non-turn steps ALWAYS fail closed even with on_error='continue'.
      2) Only execute_tool / is_tool_call and room.orchestration.turn dispatch_slash_command recover with status='failed'.
      3) General steps with on_error='continue' hitting TaskExecutionError normalize status='failed' + output.status='failed'.
    """
    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_offline_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
        db=_InMemoryWorkflowDb({}),
    )

    async def fake_wf_call(run_id, run_state, step, nid):
        raise CapabilityDeniedException("Access denied to room room_secret")

    async def fake_service_dispatch(run_id, run_state, step, nid):
        if nid == "boom_task":
            raise TaskExecutionError("Simulated step failure")
        raise CapabilityDeniedException("Access denied inside slash/tool dispatch")

    monkeypatch.setattr(driver, "_node_workflow_call", fake_wf_call)
    monkeypatch.setattr(driver, "_node_service_dispatch", fake_service_dispatch)

    def make_run_state(class_path: str, workflow_id: str, step: dict, tier: str = "primitive"):
        return {
            "run_id": "run_test_cap",
            "class_path": class_path,
            "workflow_id": workflow_id,
            "workflow_domain": class_path.split(".")[0],
            "workflow_tier": tier,
            "principal": {"principal_id": "ident_test", "capabilities": ["*"]},
            "status": "running",
            "steps": [step],
            "step_log": [],
            "context": {"run": {"context": {}}, "steps": {}},
        }

    try:
        # 1a. General workflow_call with on_error='continue' MUST fail closed
        wf_call_step = {"id": "call_child", "type": "workflow_call", "tag_or_id": "room.primitive.append_message", "on_error": "continue"}
        with pytest.raises(CapabilityDeniedException, match="Access denied"):
            await driver._execute_node("run_test_1", make_run_state("macro.user.test", "wf_user", wf_call_step, "composite"), wf_call_step, "call_child")

        # 1b. Arbitrary user step named dispatch_slash_command outside room.orchestration.turn MUST fail closed
        spoof_step = {"id": "dispatch_slash_command", "type": "service_dispatch", "action": "workflow.trigger_run", "on_error": "continue"}
        with pytest.raises(CapabilityDeniedException, match="Access denied"):
            await driver._execute_node("run_test_2", make_run_state("macro.user.spoof", "wf_spoof", spoof_step, "composite"), spoof_step, "dispatch_slash_command")

        # 2a. room.orchestration.turn dispatch_slash_command recovers cleanly on CapabilityDeniedException
        slash_step = {"id": "dispatch_slash_command", "type": "service_dispatch", "action": "workflow.trigger_run", "on_error": "continue"}
        rs_slash = make_run_state("room.orchestration.turn", "wf_room_orchestration", slash_step)
        exec_res = await driver._execute_node("run_test_3", rs_slash, slash_step, "dispatch_slash_command")
        assert exec_res["status"] == "completed"
        rec_slash = rs_slash["context"]["steps"]["dispatch_slash_command"]
        assert rec_slash["status"] == "failed"
        assert "Access denied" in rec_slash["error"]
        assert rec_slash["output"]["status"] == "failed"
        assert "Access denied" in rec_slash["output"]["error"]

        # 2b. execute_tool recovers cleanly on CapabilityDeniedException
        tool_step = {"id": "execute_tool", "type": "service_dispatch", "action": "room.public.list", "on_error": "continue"}
        rs_tool = make_run_state("cognition.core.tool_loop", "wf_tool_loop", tool_step)
        await driver._execute_node("run_test_4", rs_tool, tool_step, "execute_tool")
        rec_tool = rs_tool["context"]["steps"]["execute_tool"]
        assert rec_tool["status"] == "failed"
        assert rec_tool["output"]["status"] == "failed"

        # 3. General TaskExecutionError with on_error='continue' records status='failed' & output.status='failed'
        task_step = {"id": "boom_task", "type": "service_dispatch", "action": "database.query", "on_error": "continue"}
        rs_task = make_run_state("system.test.flow", "wf_task_err", task_step)
        await driver._execute_node("run_test_5", rs_task, task_step, "boom_task")
        rec_task = rs_task["context"]["steps"]["boom_task"]
        assert rec_task["status"] == "failed"
        assert rec_task["output"]["status"] == "failed"
        assert "Simulated step failure" in rec_task["output"]["error"]
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_execute_substrate_tool_preserves_approved_status_with_executed_at(monkeypatch):
    """Verify approved ticket stays status='approved' after tool execution while executed_at blocks replay."""
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_appr_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
        hypervisor_socket_path="/tmp/mock_hv.sock",
    )

    import hashlib as _hashlib
    import json as _json

    expected_param_hash = _hashlib.sha256(
        f"run_appr_exec:hypervisor.start_container:{_json.dumps({'container_id_or_name': 'tmp_c'}, sort_keys=True, separators=(',', ':'))}".encode("utf-8")
    ).hexdigest()
    ticket_state = {"approval_id": "appr_keep_approved_1", "status": "approved", "executed_at": None, "param_hash": expected_param_hash}
    executed_sql: list[tuple[str, list]] = []

    class _FakeUds:
        def __init__(self, sock_path: str, timeout: float = 30.0):
            self.sock_path = sock_path

        async def call(self, action: str, params: dict | None = None):
            params = params or {}
            if self.sock_path == "/tmp/mock_hv.sock":
                return {"status": "ok", "data": "cid_ok"}
            q = params.get("query", "")
            p = params.get("params", [])
            executed_sql.append((q, p))
            if action == "query" and "FROM workflow_approvals" in q:
                if ticket_state["status"] == "approved" and ticket_state["executed_at"] is None:
                    return {"status": "ok", "data": [dict(ticket_state)]}
                return {"status": "ok", "data": []}
            if action == "execute" and "SET executed_at =" in q:
                ticket_state["executed_at"] = p[1]
                return {"status": "ok", "data": True}
            return {"status": "ok", "data": []}

        async def close(self):
            return None

    monkeypatch.setattr("substrate.workflow.drivers.dag_engine_driver.UdsClient", _FakeUds)
    monkeypatch.setattr("os.path.exists", lambda p: p in ("/tmp/mock_appr_db.sock", "/tmp/mock_hv.sock"))

    driver._active_runs["run_appr_exec"] = {
        "run_id": "run_appr_exec",
        "status": "running",
        "context": {"run": {"context": {"room_id": "sanctuary_1"}}},
    }
    principal = {
        "principal_id": "ident_test",
        "role_id": "admin",
        "capabilities": ["*"],
        "require_approval_for": ["hypervisor.*"],
    }

    try:
        out1 = await driver._execute_substrate_tool(
            "hypervisor.start_container",
            {"container_id_or_name": "tmp_c"},
            principal,
            run_id="run_appr_exec",
            step_id="execute_tool",
        )
        assert out1 == "cid_ok"
        assert ticket_state["status"] == "approved"
        assert ticket_state["executed_at"] is not None
        assert not any("consumed" in q.lower() for q, _ in executed_sql)

        # Replay in same run without a new ticket must prompt for new approval instead of reusing ticket
        out2 = await driver._execute_substrate_tool(
            "hypervisor.start_container",
            {"container_id_or_name": "tmp_c"},
            principal,
            run_id="run_appr_exec",
            step_id="execute_tool",
        )
        assert isinstance(out2, dict) and out2.get("approval_required") is True
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_personal_workflow_owner_isolation_and_alias_scoping(monkeypatch):
    """
    Verify personal workflows (identity.user.<owner>.* or non-system owner_principal_id):
      1) Owner can invoke their own personal workflow (including nested subfolder paths), even with member role.
      2) Another user (including another admin!) is rejected with CapabilityDeniedException('[1003] ...')
         even when is_template=True.
      3) _load_workflow_definition passes caller principal_id and scopes slash alias queries to owner or system.
      4) System workflows owned by principal_operator/principal_system are NOT treated as personal.
    """
    from substrate.workflow.drivers.dag_engine_driver import _extract_personal_workflow_owner

    assert _extract_personal_workflow_owner(
        {"class_path": "gameserver.instance.launch", "owner_principal_id": "principal_operator"}
    ) == ""
    assert _extract_personal_workflow_owner(
        {"class_path": "identity.user.ident_user_a.games.7dtd", "owner_principal_id": "system"}
    ) == "ident_user_a"

    personal_dag = {
        "workflow_id": "wf_personal_owner_a",
        "class_path": "identity.user.ident_user_a.custom_cmd",
        "domain": "identity",
        "category": "user",
        "tag": "custom_cmd",
        "tier": "composite",
        "owner_principal_id": "ident_user_a",
        "is_template": True,
        "aliases": ["7up"],
        "allowed_surfaces": ["uds", "http", "edge"],
        "steps": [
            {"id": "step_ok", "type": "transform", "template": "hello owner", "output_key": "reply"},
        ],
    }

    recorded_sql: list[tuple[str, list]] = []

    class _PersonalDb(_InMemoryWorkflowDb):
        async def query_one(self, query: str, params: list | None = None):
            recorded_sql.append((query, list(params or [])))
            return None

    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_personal_db.sock",
        inference_socket_path="/tmp/mock_offline_inf.sock",
        db=_PersonalDb({"identity.user.ident_user_a.custom_cmd": personal_dag}),
    )

    owner_principal = {
        "principal_id": "ident_user_a",
        "role_id": "member",
        "capabilities": ["workflow.identity.user.*"],
    }
    foreign_member = {
        "principal_id": "ident_user_b",
        "role_id": "member",
        "capabilities": ["workflow.identity.user.*", "workflow.*"],
    }
    foreign_admin = {
        "principal_id": "ident_admin_other",
        "role_id": "admin",
        "capabilities": ["*"],
    }

    try:
        # 1. Owner succeeds
        res_owner = await driver.trigger_run(
            "identity.user.ident_user_a.custom_cmd",
            context={},
            caller="edge",
            _principal=owner_principal,
            sync=True,
        )
        assert res_owner["status"] == "completed"
        assert any("owner_principal_id = $2::text" in q and "ident_user_a" in p for q, p in recorded_sql)

        # 2. Foreign member & foreign admin both fail with [1003] even though is_template=True
        with pytest.raises(CapabilityDeniedException, match="Personal workflow belongs to another user"):
            driver._authorize_workflow_trigger(foreign_member, personal_dag, "identity.user.ident_user_a.custom_cmd")

        with pytest.raises(CapabilityDeniedException, match="Personal workflow belongs to another user"):
            driver._authorize_workflow_trigger(foreign_admin, personal_dag, "identity.user.ident_user_a.custom_cmd")

        # 3. Verify SQL query isolation when resolving short alias as foreign user
        recorded_sql.clear()
        with pytest.raises(ValueError, match="not found"):
            await driver._load_workflow_definition("7up", principal_id="ident_user_b")
        assert recorded_sql, "Expected _load_workflow_definition to query with principal_id"
        q0, p0 = recorded_sql[0]
        assert "data->'aliases'" in q0
        assert "identity.user.%" in q0
        assert "owner_principal_id = $2::text" in q0
        assert p0 == ["7up", "ident_user_b"]
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_resume_run_nonblocking_approval_returns_immediately(monkeypatch):
    """
    Verify #64: resume_run with an approval decision (and sync=False/omitted) updates workflow_approvals,
    emits workflow:approval:resolved, returns immediately in <100ms, and runs continuation in background.
    """
    import time as _time

    db_updates: list[tuple[str, list]] = []
    broadcasts: list[tuple[str, dict]] = []
    exec_started = asyncio.Event()
    exec_unblock = asyncio.Event()

    class _FakeUds:
        def __init__(self, sock_path: str, timeout: float = 5.0):
            self.sock_path = sock_path

        async def call(self, action: str, params: dict | None = None):
            params = params or {}
            q = params.get("query", "")
            p = list(params.get("params") or [])
            if action == "query" and "FROM workflow_approvals" in q:
                return {
                    "status": "ok",
                    "data": [{
                        "approval_id": "appr_nb_1",
                        "run_id": "run_nb_1",
                        "status": "pending",
                        "action": "hypervisor.start_container",
                    }],
                }
            if action == "execute" and "UPDATE workflow_approvals" in q:
                db_updates.append((q, p))
                return {"status": "ok", "data": True}
            return {"status": "ok", "data": []}

        async def close(self):
            return None

    dag = {
        "workflow_id": "wf_nb_appr",
        "allowed_surfaces": ["uds"],
        "steps": [
            {"id": "step_gate", "type": "approval_gate", "action": "hypervisor.start_container"},
            {"id": "step_after", "type": "transform", "template": "done", "output_key": "val"},
        ],
    }

    driver = DagEngineDriver(
        db_socket_path="/tmp/mock_nb_db.sock",
        db=_InMemoryWorkflowDb({"wf_nb_appr": dag}),
    )

    async def _fake_broadcast(event_name: str, data: dict):
        broadcasts.append((event_name, data))

    orig_exec_steps = driver._execute_steps

    async def _slow_execute_steps(run_id: str):
        exec_started.set()
        await exec_unblock.wait()
        return await orig_exec_steps(run_id)

    monkeypatch.setattr("substrate.workflow.drivers.dag_engine_driver.UdsClient", _FakeUds)
    monkeypatch.setattr("os.path.exists", lambda p: p == "/tmp/mock_nb_db.sock")
    monkeypatch.setattr(driver, "_broadcast_ui_event", _fake_broadcast)

    try:
        trig = await driver.trigger_run("wf_nb_appr", context={"room_id": "room_1"}, caller="uds")
        rid = trig["run_id"]
        assert trig["status"] == "awaiting_approval"

        monkeypatch.setattr(driver, "_execute_steps", _slow_execute_steps)

        t0 = _time.monotonic()
        res = await driver.resume_run(
            rid,
            payload={
                "approval_id": "appr_nb_1",
                "decision": "approved",
                "approver_id": "ident_admin",
            },
            _approver_principal={"principal_id": "ident_admin", "role_id": "admin", "capabilities": ["*"]},
        )
        elapsed_ms = (_time.monotonic() - t0) * 1000.0
        assert elapsed_ms < 200.0, f"Expected non-blocking resume_run to return promptly, took {elapsed_ms:.1f}ms"
        assert res["status"] == "ok"
        assert res["approval_id"] == "appr_nb_1"
        assert res["approval_status"] == "approved"
        assert any(p and p[0] == "approved" and p[3] == "appr_nb_1" for _, p in db_updates)
        assert any(ev == "workflow:approval:resolved" and d.get("status") == "approved" for ev, d in broadcasts)

        await asyncio.wait_for(exec_started.wait(), timeout=1.0)
        exec_unblock.set()
        await asyncio.sleep(0.05)
        st = await driver.get_run_status(rid)
        assert st["status"] == "completed"
    finally:
        exec_unblock.set()
        await driver.close()





