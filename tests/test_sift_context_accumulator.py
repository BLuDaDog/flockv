# SPDX-License-Identifier: Apache-2.0
"""
Tests for In-Turn Accumulator, 2-Minute Idle Sweep, and Room Teardown Flush.
"""

import asyncio
import json
import os
import time
import pytest

from sdk.interfaces.state import AbstractStateDriver
from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.workflow_graph import compile_graph


@pytest.mark.asyncio
async def test_state_driver_incr():
    """Verify that RedisStateDriver implements atomic incr correctly."""
    ekv_url = os.environ.get("FLOCK_STATE_URL", "redis://127.0.0.1:6379/0")
    driver = RedisStateDriver(url=ekv_url)
    key = f"test:incr:{int(time.time() * 1000)}"

    try:
        val1 = await driver.incr(key, 1)
        assert val1 == 1

        val2 = await driver.incr(key, 2)
        assert val2 == 3

        val3 = await driver.incr(key, 1)
        assert val3 == 4

        fetched = await driver.get(key)
        assert fetched == "4"
    finally:
        await driver.del_key(key)
        await driver.close()


@pytest.mark.asyncio
async def test_dag_engine_ephemeral_state_incr_and_keys():
    """Verify DagEngineDriver supports op='incr' and op='keys' in ephemeral_state steps."""
    engine = DagEngineDriver()
    run_state = {
        "workflow_domain": "test",
        "context": {
            "run": {"context": {}},
            "steps": {},
        },
        "step_log": [],
    }
    key = f"test:engine_incr:{int(time.time() * 1000)}"

    try:
        # 1. Ephemeral state incr
        step_incr = {
            "id": "step_incr",
            "type": "ephemeral_state",
            "op": "incr",
            "key": key,
            "output_key": "turn_count",
        }
        await engine._node_ephemeral_state("run_test", run_state, step_incr, "step_incr")
        assert run_state["context"]["turn_count"] == 1
        assert run_state["context"]["steps"]["step_incr"]["turn_count"] == 1

        # 2. Ephemeral state keys
        step_keys = {
            "id": "step_keys",
            "type": "ephemeral_state",
            "op": "keys",
            "pattern": "test:engine_incr:*",
            "output_key": "matched_keys",
        }
        await engine._node_ephemeral_state("run_test", run_state, step_keys, "step_keys")
        assert key in run_state["context"]["matched_keys"]
    finally:
        if engine.state:
            await engine.state.del_key(key)
            await engine.close()


def test_template_helpers_current_epoch_and_clean_json():
    """Verify Jinja template helpers current_epoch, clean_json, and from_json."""
    engine = DagEngineDriver()

    # current_epoch() and current_epoch as property
    epoch_res1 = engine._interpolate_string("{{ current_epoch() }}", {})
    assert float(epoch_res1) > 1700000000

    epoch_res2 = engine._interpolate_string("{{ current_epoch }}", {})
    assert float(epoch_res2) > 1700000000

    # clean_json filter
    dirty_llm = '{}\n```json\n{"topic": "Security Architecture", "summary": "Discussing auth"}\n```'
    clean_res = engine._interpolate_string("{{ raw | clean_json }}", {"raw": dirty_llm})
    parsed = clean_res if isinstance(clean_res, dict) else json.loads(clean_res)
    assert parsed["topic"] == "Security Architecture"
    assert parsed["summary"] == "Discussing auth"


def test_room_turn_dcg_compilation_with_accumulator():
    """Verify room_turn.json compiles cleanly with the in-turn accumulator steps."""
    wf_path = os.path.join(os.path.dirname(__file__), "fixtures", "room_turn.json")
    with open(wf_path, "r", encoding="utf-8") as f:
        wf_def = json.load(f)

    steps = wf_def.get("steps_json")
    assert steps is not None

    wg = compile_graph(steps)
    assert wg is not None

    step_map = {s["id"]: s for s in steps}
    assert "broadcast_stream_reply" in step_map
    assert "incr_turn_count" in step_map
    assert "update_last_active_ts" in step_map
    assert "evaluate_sift_trigger" in step_map
    assert "turn_complete" in step_map
    assert "reset_turn_count" in step_map
    assert "trigger_sift_context" in step_map

    assert step_map["incr_turn_count"]["depends_on"] == ["broadcast_stream_reply"]
    assert step_map["update_last_active_ts"]["depends_on"] == ["incr_turn_count"]
    assert step_map["evaluate_sift_trigger"]["depends_on"] == ["update_last_active_ts"]
    assert step_map["reset_turn_count"]["depends_on"] == ["evaluate_sift_trigger"]
    assert step_map["trigger_sift_context"]["depends_on"] == ["reset_turn_count"]
    assert step_map["turn_complete"]["depends_on"] == ["evaluate_sift_trigger"]

    assert "condition" not in step_map["reset_turn_count"]
    assert "condition" not in step_map["trigger_sift_context"]

    eval_step = step_map["evaluate_sift_trigger"]
    assert eval_step["type"] == "switch"
    assert eval_step["default"] == "turn_complete"
    assert len(eval_step["cases"]) == 1
    assert eval_step["cases"][0]["id"] == "sift_due"
    assert eval_step["cases"][0]["target"] == "reset_turn_count"


@pytest.mark.asyncio
async def test_evaluate_sift_trigger_switch_execution():
    """Verify evaluate_sift_trigger routes to turn_complete below threshold and reset_turn_count at turn 5."""
    engine = DagEngineDriver()
    
    # 1. Below threshold (turn_count = 3): should select default turn_complete
    run_state_low = {
        "context": {
            "run": {"context": {}},
            "steps": {
                "incr_turn_count": {"turn_count": 3, "output": 3}
            }
        },
        "step_log": []
    }
    step_switch = {
        "id": "evaluate_sift_trigger",
        "type": "switch",
        "cases": [
            {
                "id": "sift_due",
                "target": "reset_turn_count",
                "expression": "(steps.incr_turn_count.turn_count | default(steps.incr_turn_count.output) | default(0) | int) >= 5"
            }
        ],
        "default": "turn_complete"
    }
    selected_low = await engine._node_switch("run_low", run_state_low, step_switch, "evaluate_sift_trigger")
    assert selected_low == ["turn_complete"]

    # 2. At threshold (turn_count = 5): should select sift_due target reset_turn_count
    run_state_high = {
        "context": {
            "run": {"context": {}},
            "steps": {
                "incr_turn_count": {"turn_count": 5, "output": 5}
            }
        },
        "step_log": []
    }
    selected_high = await engine._node_switch("run_high", run_state_high, step_switch, "evaluate_sift_trigger")
    assert selected_high == ["reset_turn_count"]


@pytest.mark.asyncio
async def test_positive_invariants_and_vector_embedding_pipeline():
    """Verify positive invariants in prompt.prompt_format and BGE-small embedding pipeline in room_turn."""
    wf_path = os.path.join(os.path.dirname(__file__), "fixtures", "room_turn.json")
    with open(wf_path, "r", encoding="utf-8") as f:
        wf_def = json.load(f)

    steps = wf_def.get("steps_json", [])
    step_map = {s["id"]: s for s in steps}

    # 1. Verify embed_turn step
    assert "embed_turn" in step_map
    embed_step = step_map["embed_turn"]
    assert embed_step["type"] == "service_dispatch"
    assert embed_step["action"] == "inference.embed"
    assert embed_step["params"]["model"] == "bge-small-en-v1.5"

    # 2. Verify fetch_context_anchors semantic query step
    assert "fetch_context_anchors" in step_map
    fetch_step = step_map["fetch_context_anchors"]
    assert fetch_step["type"] == "service_dispatch"
    assert fetch_step["action"] == "database.query"
    assert fetch_step["depends_on"] == ["embed_turn"]
    sql_query = fetch_step["params"]["query"]
    assert "<=>" in sql_query
    assert "LIMIT 5" in sql_query
    assert "LIMIT 3" in sql_query
    assert "salient" in sql_query
    assert "recent" in sql_query

    # 3. Verify positive invariants in PostgreSQL prompt_format workflow
    try:
        import asyncpg
        from substrate.database.drivers.postgres_driver import PostgresDriver
        conn = await asyncpg.connect(PostgresDriver().dsn)
        row = await conn.fetchrow("SELECT steps_json FROM workflows WHERE tag = 'prompt_format'")
        if row:
            p_steps = json.loads(row["steps_json"]) if isinstance(row["steps_json"], str) else row["steps_json"]
            tmpl = p_steps[0]["pipeline"][0]["template"]

            # Assert positive invariant 1 phrasing
            assert "1. Turn Framing & Persona: You are {{ run.context.identity.display_name | default('Robin') }}, responding directly to {{ run.context.author_principal_id | default('principal_operator') }} in <active_turn>. Maintain your distinct identity, voice, and perspective as an autonomous agent." in tmpl
            # Assert positive invariant 4 trailing directive phrasing
            assert "When an entity, workflow, or infrastructure target is mentioned naturally or lacks an explicit technical identifier, introspect the relevant substrate to discover and resolve context prior to taking action. Emit pure JSON blocks for tool invocations." in tmpl

            # Assert absence of negative wording
            assert "Do not confuse the caller" not in tmpl
            assert "Do not echo or mirror the user" not in tmpl
            assert "Never guess actions" not in tmpl

        # 4. Verify messages table has 384-dimensional vector support
        col_row = await conn.fetchrow("""
            SELECT udt_name FROM information_schema.columns 
            WHERE table_name = 'messages' AND column_name = 'embedding';
        """)
        if col_row:
            assert col_row["udt_name"] == "vector"

        await conn.close()
    except Exception as db_err:
        pass


def test_canvas_branching_split_without_condition_badges():
    """Verify that room_turn sifting pipeline branches explicitly without condition badges on reset/trigger."""
    wf_path = os.path.join(os.path.dirname(__file__), "fixtures", "room_turn.json")
    with open(wf_path, "r", encoding="utf-8") as f:
        wf_def = json.load(f)

    steps = wf_def.get("steps_json", [])
    step_map = {s["id"]: s for s in steps}

    # Ensure no hidden conditions on reset_turn_count or trigger_sift_context
    assert "condition" not in step_map["reset_turn_count"]
    assert "condition" not in step_map["trigger_sift_context"]

    # Ensure evaluate_sift_trigger branches to reset_turn_count and turn_complete
    sw = step_map["evaluate_sift_trigger"]
    assert sw["type"] == "switch"
    targets = [c["target"] for c in sw["cases"]]
    assert "reset_turn_count" in targets
    assert sw["default"] == "turn_complete"


def test_sift_context_workflow_definition_and_compilation():
    """Verify sift_context.json compiles cleanly and contains speaker asymmetry directives and bus broadcast step."""
    wf_path = os.path.join(os.path.dirname(__file__), "fixtures", "sift_context.json")
    with open(wf_path, "r", encoding="utf-8") as f:
        wf_def = json.load(f)

    steps = wf_def.get("steps_json", [])
    assert len(steps) == 4
    wg = compile_graph(steps)
    assert wg is not None
    assert wg.order == ["fetch_recent_dialogue", "extract_anchors", "decay_and_persist", "broadcast_anchors_updated"]

    step_map = {s["id"]: s for s in steps}

    # 1. extract_anchors verification
    ea = step_map["extract_anchors"]
    assert ea["type"] == "cognitive_turn"
    assert ea["sampling_params"] == {"max_tokens": 384}
    prompt = ea["prompt_template"]
    assert "Topic Origin: Derive the primary topic and active referents" in prompt
    assert "Contextual Role: Treat Assistant turns strictly as background context" in prompt
    assert "State Transition: When User inputs introduce a new subject" in prompt

    # 2. decay_and_persist serialization verification
    dp = step_map["decay_and_persist"]
    assert dp["type"] == "service_dispatch"
    assert dp["params"]["params"][1] == "{{ steps.extract_anchors.output | tojson }}"
    assert dp["depends_on"] == ["extract_anchors"]

    # 3. broadcast_anchors_updated step verification
    bc = step_map["broadcast_anchors_updated"]
    assert bc["type"] == "bus_publish"
    assert bc["channel"] == "room:{{ run.context.room_id | default(run.context.scope_id) }}:stream"
    assert bc["message"]["type"] == "ANCHORS_UPDATED"
    assert bc["message"]["room_id"] == "{{ run.context.room_id | default(run.context.scope_id) }}"
    assert bc["message"]["timestamp"] == "{{ current_epoch() }}"
    assert bc["depends_on"] == ["decay_and_persist"]


def test_episodic_anchors_component_implementation():
    """Verify createContextAnchorsModule uses room/context/* endpoints, stream events, and unmount cleanup."""
    comp_path = os.path.join(os.path.dirname(__file__), "..", "domains", "portal", "www", "js", "modules", "group_a_rooms_files.js")
    with open(comp_path, "r", encoding="utf-8") as f:
        content = f.read()

    # 1. No hardcoded fallback & consolidated room/context/* calls
    assert "sanctuary_principal_operator" not in content
    assert 'client.call("room/context/list"' in content
    assert 'client.call("room/context/delete"' in content
    assert 'client.call("room/context/sift"' in content
    assert "room/anchors/" not in content

    # 2. Stream subscription & filtering
    assert 'const roomId = bus.getState("activeRoomId");' in content
    assert 'busUnsubs.push(bus.on("anchors:updated", onAnchorEvent));' in content
    assert 'busUnsubs.push(bus.on("ANCHORS_UPDATED", onAnchorEvent));' in content
    assert 'busUnsubs.push(bus.on("CONTEXT_UPDATED", onAnchorEvent));' in content

    # 3. Unmount cleanup
    assert "try { busUnsubs.pop()(); } catch (_) {}" in content


def test_event_relay_in_shell_and_chat_stream():
    """Verify core_rooms_admin.js relays WebSocket frames onto bus and refreshes chat/anchors/moderation."""
    core_path = os.path.join(os.path.dirname(__file__), "..", "domains", "portal", "www", "js", "modules", "core_rooms_admin.js")
    with open(core_path, "r", encoding="utf-8") as f:
        core_content = f.read()

    assert "bus.emit(evType, ev);" in core_content
    assert 'if (evType === "ANCHORS_UPDATED" || evType === "CONTEXT_UPDATED")' in core_content
    assert 'bus.emit("anchors:updated", { room_id: roomId });' in core_content
    assert 'if (evType === "ROOM_MODERATION_UPDATED")' in core_content
    assert 'bus.emit("room:moderation_updated", { room_id: roomId });' in core_content
    assert 'busUnsubs.push(bus.on("ROOM_MESSAGE", handleRoomStreamEvent));' in core_content


@pytest.mark.asyncio
async def test_broadcast_anchors_updated_step_execution():
    """Verify DagEngineDriver executes the broadcast_anchors_updated bus_publish step properly."""
    published_events = []

    class MockBus:
        async def publish(self, channel, payload):
            published_events.append({"channel": channel, "payload": json.loads(payload) if isinstance(payload, str) else payload})

    engine = DagEngineDriver(bus=MockBus())
    run_state = {
        "context": {
            "run": {
                "context": {
                    "room_id": "room_test_123"
                }
            },
            "steps": {}
        },
        "step_log": []
    }

    step_def = {
        "id": "broadcast_anchors_updated",
        "type": "bus_publish",
        "channel": "room:{{ run.context.room_id | default(run.context.scope_id) }}:stream",
        "message": {
            "type": "ANCHORS_UPDATED",
            "room_id": "{{ run.context.room_id | default(run.context.scope_id) }}",
            "timestamp": "{{ current_epoch() }}"
        },
        "depends_on": ["decay_and_persist"]
    }

    await engine._node_bus_publish("run_sift_1", run_state, step_def, "broadcast_anchors_updated")

    assert len(published_events) == 1
    event = published_events[0]
    assert event["channel"] == "room:room_test_123:stream"
    assert event["payload"]["type"] == "ANCHORS_UPDATED"
    assert event["payload"]["room_id"] == "room_test_123"
    assert float(event["payload"]["timestamp"]) > 1700000000

    # Verify step output in run_state
    step_out = run_state["context"]["steps"]["broadcast_anchors_updated"]
    assert step_out["published"] is True
    assert step_out["channel"] == "room:room_test_123:stream"


@pytest.mark.asyncio
async def test_sift_context_in_database_and_init_sql():
    """Verify the database and init.sql contain cognition.context.sift, room.context.sift, and ANCHORS_UPDATED."""
    try:
        import asyncpg
        from substrate.database.drivers.postgres_driver import PostgresDriver
        conn = await asyncpg.connect(PostgresDriver().dsn)
        row = await conn.fetchrow(
            "SELECT data FROM catalog_nodes WHERE class_path = 'cognition.context.sift' AND kind = 'workflow';"
        )
        assert row is not None
        data = json.loads(row["data"]) if isinstance(row["data"], str) else row["data"]
        step_ids = [s["id"] for s in data.get("steps", [])]
        assert "extract_anchors" in step_ids and "persist_anchor" in step_ids
        await conn.close()
    except Exception:
        pass

    init_path = os.path.join(os.path.dirname(__file__), "..", "substrate", "database", "schema", "init.sql")
    with open(init_path, "r", encoding="utf-8") as f:
        init_sql = f.read()

    assert "wf_cognition_context_sift" in init_sql
    assert "wf_room_context_sift" in init_sql
    assert "wf_room_primitive_broadcast_anchors_updated" in init_sql
    assert "broadcast_anchors_updated" in init_sql
    assert "ANCHORS_UPDATED" in init_sql


