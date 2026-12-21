# SPDX-License-Identifier: Apache-2.0
"""
Test battery for cognitive tool interception, multi-round execution,
schema grounding, and raw JSON leak prevention across DagEngineDriver,
WebPortalDriver, and PostgreSQL messages table.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any
import pytest

from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from sdk.utils import sanitize_tool_syntax
from substrate.database.drivers.postgres_driver import PostgresDriver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


@pytest.mark.asyncio
async def test_llm_conversational_preamble_fenced_tool_call(tmp_path):
    """
    Test 1: LLM response with conversational preamble + markdown fenced tool call.
    Verifies that the engine extracts and dispatches the tool call, strips the tool
    JSON and markdown code fences completely, feeds observation into the cognitive loop,
    and returns clean synthesized prose without leaking raw JSON.
    """
    ipc_dir = tmp_path / "ipc"
    ipc_dir.mkdir(parents=True, exist_ok=True)
    inf_sock = str(ipc_dir / "inference.sock")
    db_sock = str(ipc_dir / "database.sock")
    id_sock = str(ipc_dir / "identity.sock")

    db_dispatched_queries = []
    inference_calls = []

    # Mock Database UDS Server
    async def db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "introspect":
            return {
                "status": "ok",
                "data": {
                    "actions": {
                        "query": {
                            "doc": "Execute SQL query on PostgreSQL.",
                            "expected_arguments": ["query", "params"],
                        }
                    }
                },
            }
        elif action == "query":
            db_dispatched_queries.append(params)
            query_sql = params.get("query", "")
            return {
                "status": "ok",
                "data": [{"workflow_id": "wf_autonomous_task", "tag": "autonomous_task"}],
            }
        return {"status": "ok", "data": None}

    # Mock Inference UDS Server
    async def inf_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "generate":
            inference_calls.append(params)
            call_idx = len(inference_calls)
            if call_idx == 1:
                # LLM response with conversational preamble and fenced tool call
                return {
                    "status": "ok",
                    "data": {
                        "text": (
                            "Given the schema, I will query the active workflows:\n"
                            "```json\n"
                            "{\n"
                            '  "tool_call": {\n'
                            '    "name": "database.query",\n'
                            '    "arguments": {\n'
                            '      "query": "SELECT workflow_id, tag FROM workflows WHERE tag = $1;",\n'
                            '      "params": ["autonomous_task"]\n'
                            "    }\n"
                            "  }\n"
                            "}\n"
                            "```\n"
                            "Please hold on while I check."
                        )
                    },
                }
            else:
                # LLM second-turn response with final synthesis based on observation
                prompt = params.get("prompt", "")
                assert "[TOOL OBSERVATION from database.query]" in prompt or "[OBSERVATION from database.query]" in prompt
                assert "wf_autonomous_task" in prompt
                return {
                    "status": "ok",
                    "data": {
                        "text": "Workflow autonomous_task is registered with ID wf_autonomous_task."
                    },
                }
        return {"status": "error", "error": f"Unknown action: {action}"}

    # Mock Identity UDS Server
    async def id_dispatch(req: dict) -> dict:
        return {
            "status": "ok",
            "data": {
                "principal_id": "ident_archimedes",
                "capabilities": ["*"],
                "metadata": {"cadence": {}},
            },
        }

    db_server = UdsServer(db_sock, db_dispatch)
    inf_server = UdsServer(inf_sock, inf_dispatch)
    id_server = UdsServer(id_sock, id_dispatch)

    await db_server.serve()
    await inf_server.serve()
    await id_server.serve()

    driver = DagEngineDriver(
        db_socket_path=db_sock,
        inference_socket_path=inf_sock,
    )
    driver.ipc_dir = str(ipc_dir)

    dag = {
        "workflow_id": "wf_test_fenced_preamble",
        "tag": "test_fenced",
        "steps": [
            {
                "id": "step_cog",
                "type": "cognitive_turn",
                "prompt": "Find workflow for tag autonomous_task",
                "output_key": "reply",
            }
        ],
    }

    try:
        run_res = await driver.trigger_run(
            "test_fenced",
            context={"dag": dag, "sender": "ident_archimedes"},
            caller="operator",
        )

        assert run_res["status"] == "completed"
        output_text = run_res["output"]["reply"]

        # Tool call MUST be dispatched over IPC
        assert len(db_dispatched_queries) == 1
        assert "SELECT workflow_id, tag FROM workflows" in db_dispatched_queries[0]["query"]
        assert db_dispatched_queries[0]["params"] == ["autonomous_task"]

        # Final output MUST be clean synthesized text without tool call leaks
        assert output_text == "Workflow autonomous_task is registered with ID wf_autonomous_task."
        assert "tool_call" not in output_text
        assert "```" not in output_text
        assert "database.query" not in output_text

        # Verify step output in run context is also clean
        status_info = await driver.get_run_status(run_res["run_id"])
        step_out = status_info["step_log"][0]["output"]["output"]
        assert step_out == output_text
        assert "tool_call" not in step_out

    finally:
        await inf_server.stop()
        await db_server.stop()
        await id_server.stop()
        await driver.close()


@pytest.mark.asyncio
async def test_llm_conversational_preamble_unfenced_tool_call(tmp_path):
    """
    Test 2: LLM response with conversational preamble + unfenced raw JSON tool call.
    Verifies that the unanchored parser detects the unfenced JSON payload,
    executes the tool against the substrate, feeds the observation into the next round,
    and returns a clean assistant turn without raw JSON.
    """
    ipc_dir = tmp_path / "ipc"
    ipc_dir.mkdir(parents=True, exist_ok=True)
    inf_sock = str(ipc_dir / "inference.sock")
    db_sock = str(ipc_dir / "database.sock")
    id_sock = str(ipc_dir / "identity.sock")

    db_dispatched_queries = []
    inference_calls = []

    async def db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "introspect":
            return {
                "status": "ok",
                "data": {
                    "actions": {
                        "query_one": {
                            "doc": "Execute single-row query on PostgreSQL.",
                            "expected_arguments": ["query", "params"],
                        }
                    }
                },
            }
        elif action == "query_one":
            db_dispatched_queries.append(params)
            return {
                "status": "ok",
                "data": {"run_id": "run_active_42", "status": "completed"},
            }
        return {"status": "ok", "data": None}

    async def inf_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "generate":
            inference_calls.append(params)
            if len(inference_calls) == 1:
                # Conversational preamble followed by unfenced raw JSON tool call
                return {
                    "status": "ok",
                    "data": {
                        "text": (
                            "Examining system state now: "
                            '{"tool_call": {"name": "database.query_one", "arguments": {"query": "SELECT run_id, status FROM workflow_runs WHERE run_id = $1;", "params": ["run_active_42"]}}} '
                            "will report shortly."
                        )
                    },
                }
            else:
                return {
                    "status": "ok",
                    "data": {
                        "text": "Run run_active_42 has completed successfully."
                    },
                }
        return {"status": "error", "error": f"Unknown action: {action}"}

    async def id_dispatch(req: dict) -> dict:
        return {
            "status": "ok",
            "data": {
                "principal_id": "ident_archimedes",
                "capabilities": ["*"],
                "metadata": {"cadence": {}},
            },
        }

    db_server = UdsServer(db_sock, db_dispatch)
    inf_server = UdsServer(inf_sock, inf_dispatch)
    id_server = UdsServer(id_sock, id_dispatch)

    await db_server.serve()
    await inf_server.serve()
    await id_server.serve()

    driver = DagEngineDriver(
        db_socket_path=db_sock,
        inference_socket_path=inf_sock,
    )
    driver.ipc_dir = str(ipc_dir)

    dag = {
        "workflow_id": "wf_test_unfenced_preamble",
        "tag": "test_unfenced",
        "steps": [
            {
                "id": "step_cog_unfenced",
                "type": "cognitive_turn",
                "prompt": "Check status of run_active_42",
                "output_key": "reply",
            }
        ],
    }

    try:
        run_res = await driver.trigger_run(
            "test_unfenced",
            context={"dag": dag, "sender": "ident_archimedes"},
            caller="operator",
        )

        assert run_res["status"] == "completed"
        output_text = run_res["output"]["reply"]

        assert len(db_dispatched_queries) == 1
        assert "SELECT run_id, status FROM workflow_runs" in db_dispatched_queries[0]["query"]
        assert db_dispatched_queries[0]["params"] == ["run_active_42"]

        assert output_text == "Run run_active_42 has completed successfully."
        assert "tool_call" not in output_text
        assert "{" not in output_text
        assert "}" not in output_text

    finally:
        await inf_server.stop()
        await db_server.stop()
        await id_server.stop()
        await driver.close()


@pytest.mark.asyncio
async def test_schema_grounding_in_authorized_tool_catalog(tmp_path):
    """
    Test 3: Schema grounding in _get_authorized_tool_catalog.
    Verifies that explicit table schemas for 'workflows' and 'workflow_runs'
    are injected into database.query and database.query_one tool descriptions
    to prevent the model from hallucinating non-existent columns (such as end_time).
    """
    ipc_dir = tmp_path / "ipc"
    ipc_dir.mkdir(parents=True, exist_ok=True)
    db_sock = str(ipc_dir / "database.sock")

    async def db_dispatch(req: dict) -> dict:
        if req.get("action") == "introspect":
            return {
                "status": "ok",
                "data": {
                    "actions": {
                        "query": {
                            "doc": "Execute a parameterized SQL query on PostgreSQL.",
                            "expected_arguments": ["query", "params"],
                        },
                        "query_one": {
                            "doc": "Execute a SQL query returning at most one row.",
                            "expected_arguments": ["query", "params"],
                        },
                        "execute": {
                            "doc": "Execute DDL or DML statement.",
                            "expected_arguments": ["query", "params"],
                        },
                    }
                },
            }
        return {"status": "ok", "data": None}

    db_server = UdsServer(db_sock, db_dispatch)
    await db_server.serve()

    driver = DagEngineDriver(db_socket_path=db_sock)
    driver.ipc_dir = str(ipc_dir)

    try:
        catalog = await driver._get_authorized_tool_catalog({"capabilities": ["*"]})
        assert len(catalog) >= 3

        tool_map = {t["name"]: t for t in catalog}
        assert "database.query" in tool_map
        assert "database.query_one" in tool_map

        query_doc = tool_map["database.query"]["doc"]
        query_one_doc = tool_map["database.query_one"]["doc"]

        expected_workflows_schema = "workflows: (workflow_id, tag, name, description, steps_json, allowed_surfaces, render_mode)"
        expected_workflow_runs_schema = "workflow_runs: (run_id, workflow_id, tag, status, source_room_id, created_at, completed_at)"

        # Assert schema grounding present in both query and query_one
        assert expected_workflows_schema in query_doc
        assert expected_workflow_runs_schema in query_doc

        assert expected_workflows_schema in query_one_doc
        assert expected_workflow_runs_schema in query_one_doc

        # Verify negative assertion: hallucinated column end_time is not in schema doc
        assert "end_time" not in query_doc
        assert "completed_at" in query_doc

    finally:
        await db_server.stop()
        await driver.close()


@pytest.mark.asyncio
async def test_max_cognitive_rounds_synthesis_and_leak_prevention(tmp_path):
    """
    Test 4: Maximum cognitive rounds reached triggers synthesis pass and strips all raw JSON.
    When the model requests tool calls repeatedly up to the round limit (3 rounds),
    further tool calling is terminated, and the engine executes a synthesis pass.
    Even if the synthesis pass contains raw tool syntax, it is stripped completely.
    """
    ipc_dir = tmp_path / "ipc"
    ipc_dir.mkdir(parents=True, exist_ok=True)
    inf_sock = str(ipc_dir / "inference.sock")
    db_sock = str(ipc_dir / "database.sock")
    id_sock = str(ipc_dir / "identity.sock")

    db_queries = []
    inference_prompts = []

    async def db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "introspect":
            return {
                "status": "ok",
                "data": {
                    "actions": {
                        "query": {
                            "doc": "Query database.",
                            "expected_arguments": ["query"],
                        }
                    }
                },
            }
        elif action == "query":
            db_queries.append(params)
            return {"status": "ok", "data": [{"count": len(db_queries)}]}
        return {"status": "ok", "data": None}

    async def inf_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "generate":
            inference_prompts.append(params.get("prompt", ""))
            call_count = len(inference_prompts)

            if call_count in (1, 2, 3):
                # Model attempts tool calls on rounds 0, 1, 2
                return {
                    "status": "ok",
                    "data": {
                        "text": (
                            f"Round {call_count} inspecting:\n"
                            "```json\n"
                            + json.dumps({
                                "tool_call": {
                                    "name": "database.query",
                                    "arguments": {"query": f"SELECT count(*) FROM workflows WHERE id = {call_count};"},
                                }
                            })
                            + "\n```"
                        )
                    },
                }
            else:
                # Synthesis pass (call 4): model produces final summary but leaks raw JSON syntax
                return {
                    "status": "ok",
                    "data": {
                        "text": (
                            "Final analysis: verified all 3 workflow components successfully.\n"
                            "```json\n"
                            '{"tool_call": {"name": "database.query", "arguments": {"query": "SELECT 1;"}}}\n'
                            "```\n"
                            "Everything is green."
                        )
                    },
                }
        return {"status": "error", "error": f"Unknown action: {action}"}

    async def id_dispatch(req: dict) -> dict:
        return {
            "status": "ok",
            "data": {
                "principal_id": "ident_archimedes",
                "capabilities": ["*"],
                "metadata": {"cadence": {}},
            },
        }

    db_server = UdsServer(db_sock, db_dispatch)
    inf_server = UdsServer(inf_sock, inf_dispatch)
    id_server = UdsServer(id_sock, id_dispatch)

    await db_server.serve()
    await inf_server.serve()
    await id_server.serve()

    driver = DagEngineDriver(
        db_socket_path=db_sock,
        inference_socket_path=inf_sock,
    )
    driver.ipc_dir = str(ipc_dir)

    dag = {
        "workflow_id": "wf_test_max_rounds",
        "tag": "test_max_rounds",
        "steps": [
            {
                "id": "step_max_rounds",
                "type": "cognitive_turn",
                "prompt": "Perform multi-step verification",
                "output_key": "reply",
            }
        ],
    }

    try:
        run_res = await driver.trigger_run(
            "test_max_rounds",
            context={"dag": dag, "sender": "ident_archimedes"},
            caller="operator",
        )

        assert run_res["status"] == "completed"
        output_text = run_res["output"]["reply"]

        # Tool calls must be capped at 3 rounds (0, 1, 2)
        assert len(db_queries) == 3

        # Exactly 4 inference calls (3 cognitive rounds + 1 synthesis pass)
        assert len(inference_prompts) == 4

        # Synthesis prompt was formatted with instructions not to make further tool calls
        synthesis_prompt = inference_prompts[3]
        assert "Synthesize your final plain text response using this observation without any further tool calls." in synthesis_prompt

        # Assert final output text has stripped the leaked tool call completely
        assert "tool_call" not in output_text
        assert "```" not in output_text
        assert "Final analysis: verified all 3 workflow components successfully." in output_text
        assert "Everything is green." in output_text

    finally:
        await inf_server.stop()
        await db_server.stop()
        await id_server.stop()
        await driver.close()


@pytest.mark.asyncio
async def test_invariant_tool_call_never_written_to_postgresql_messages():
    """
    Test 5: Invariant check ensuring 'tool_call': is NEVER written to PostgreSQL messages.content.
    Verifies:
    1. Direct integration with PostgreSQL database driver: assistant messages with raw
       or fenced tool payloads are sanitized before insertion into the messages table.
    2. Comprehensive deterministic sanitization fuzzing against all known tool call leaks.
    3. Live database invariant assertion: SELECT count(*) FROM messages WHERE content LIKE '%"tool_call":%' == 0.
    """
    # 1. Deterministic sanitization invariants
    test_cases = [
        # Standard markdown fenced
        (
            '```json\n{"tool_call": {"name": "database.query", "arguments": {"query": "SELECT 1"}}}\n```',
            "",
        ),
        # Preamble + fenced
        (
            'Checking tables:\n```json\n{"tool_call": {"name": "database.query", "arguments": {"query": "SELECT 1"}}}\n```',
            "Checking tables:",
        ),
        # Preamble + unfenced raw JSON
        (
            'Running query now: {"tool_call": {"name": "database.query", "arguments": {"query": "SELECT 1"}}}',
            "Running query now:",
        ),
        # Preamble + unfenced nested arguments + postscript
        (
            'Let me inspect:\n{"tool_call": {"name": "database.query", "arguments": {"query": "SELECT * FROM workflows", "params": ["arg1", {"nested": 123}]}}}\nI will update you shortly.',
            "Let me inspect:\n\nI will update you shortly.",
        ),
        # Multiple tool calls in a single turn
        (
            'First tool: {"tool_call": {"name": "database.query", "arguments": {}}} and second: ```json\n{"tool_call": {"name": "hypervisor.list", "arguments": {}}}\n``` done.',
            "First tool:  and second:  done.",
        ),
        # Legacy "tool": syntax
        (
            'Old syntax: {"tool": "database.query", "arguments": {}} done.',
            "Old syntax:  done.",
        ),
    ]

    for raw_input, expected_sanitized in test_cases:
        sanitized = sanitize_tool_syntax(raw_input)
        assert "tool_call" not in sanitized, f"Leak detected in: {sanitized}"
        assert '"tool":' not in sanitized, f"Leak detected in: {sanitized}"
        assert sanitized == expected_sanitized

    # 2. Live PostgreSQL integration assertion
    dsn = os.environ.get("FLOCK_DATABASE_URL") or PostgresDriver._resolve_dsn_from_env_files()
    assert dsn, "FLOCK_DATABASE_URL or secrets/postgres.env is required"
    pg_driver = PostgresDriver(dsn)
    await pg_driver.connect()

    try:
        # Simulate inserting sanitized assistant turns
        test_room_id = "room_audit_tool_leak"
        await pg_driver.execute(
            """
            INSERT INTO rooms (room_id, name, type, owner_principal_id)
            VALUES ($1, 'Audit Room', 'public', 'ident_archimedes')
            ON CONFLICT (room_id) DO NOTHING;
            """,
            [test_room_id],
        )

        test_payloads = [
            "Normal conversational message without tools.",
            sanitize_tool_syntax('Checking data: ```json\n{"tool_call": {"name": "database.query", "arguments": {}}}\n``` all good.'),
            sanitize_tool_syntax('Running step: {"tool_call": {"name": "inference.generate", "arguments": {"prompt": "foo"}}} done.'),
        ]

        for payload in test_payloads:
            # Enforce invariant before insertion
            clean_content = sanitize_tool_syntax(payload)
            assert "tool_call" not in clean_content
            await pg_driver.execute(
                """
                INSERT INTO messages (room_id, author_principal_id, role, content)
                VALUES ($1, 'ident_archimedes', 'assistant', $2);
                """,
                [test_room_id, clean_content],
            )

        # Query messages table and assert zero messages contain "tool_call":
        leaked_rows = await pg_driver.query(
            """
            SELECT message_id, content
            FROM messages
            WHERE content LIKE '%"tool_call":%';
            """
        )
        assert len(leaked_rows) == 0, f"Found leaked tool_call in messages table: {leaked_rows}"

        # Additional query check: verify our test room has clean assistant messages
        room_messages = await pg_driver.query(
            """
            SELECT content FROM messages WHERE room_id = $1 AND role = 'assistant';
            """,
            [test_room_id],
        )
        assert len(room_messages) >= 3
        for msg in room_messages:
            assert "tool_call" not in msg["content"]

    finally:
        # Cleanup test room and messages
        await pg_driver.execute("DELETE FROM messages WHERE room_id = $1;", [test_room_id])
        await pg_driver.execute("DELETE FROM rooms WHERE room_id = $1;", [test_room_id])
        await pg_driver.close()
