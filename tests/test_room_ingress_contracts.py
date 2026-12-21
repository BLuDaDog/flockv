# SPDX-License-Identifier: Apache-2.0
"""
Tests for Room Ingress Contracts, Edge Gateway Routing, and Context Flat Schema.
Verifies:
1. sdk.edge_gateway normalizes arbitrary-depth class_paths and enforces allowed_class_paths patterns.
2. DagEngineDriver._broadcast_ui_event publishes directly to portal:events:broadcast and
   room:{room_id}:stream without requiring portal.sock.
3. DagEngineDriver bus event dispatcher unpacks nested wrappers (e.g. reply, data) into the flat contract.
4. Echo / infinite loop protection filters assistant, flock, and system messages.
5. Exactly ONE workflow run is triggered per sent message/command.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sdk.edge_gateway import (
    _is_forbidden_static_path,
    is_class_path_allowed,
    normalize_edge_class_path,
)
from sdk.exceptions import CapabilityDeniedException
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from tests.audit_sql_prepare import find_cross_domain_catalog_writes


class MockBusDriver:
    """Mock message bus recording published topics and envelopes."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    async def publish(self, topic: str, message: str) -> int:
        self.published.append((topic, message))
        return 1


@pytest.mark.asyncio
async def test_edge_gateway_class_path_normalization_and_allowlist():
    """
    Verify sdk.edge_gateway normalizes arbitrary-depth paths and enforces allowed_class_paths:
    - Handles 2-, 3-, and N-segment slash or dot paths.
    - Matches exact, wildcard ('household.*', '*'), and denies unlisted class_paths.
    """
    assert normalize_edge_class_path("/household/credits/lookup/") == (
        "household.credits.lookup",
        "household",
        "credits",
        "lookup",
    )
    assert normalize_edge_class_path("room.post") == ("room.post", "room", "", "post")
    assert normalize_edge_class_path("a/b/c/d") == ("a.b.c.d", "a", "b.c", "d")

    assert is_class_path_allowed("household.credits.lookup", ["household.*", "identity.*"]) is True
    assert is_class_path_allowed("identity.login", ["household.*", "identity.*"]) is True
    assert is_class_path_allowed("system.topology.snapshot", ["household.*", "identity.*"]) is False
    assert is_class_path_allowed("system.topology.snapshot", ["*"]) is True
    assert is_class_path_allowed("", ["*"]) is False


@pytest.mark.asyncio
async def test_dag_engine_broadcast_ui_event_publishes_to_bus_without_portal_sock(monkeypatch):
    """
    Verify DagEngineDriver._broadcast_ui_event publishes directly to
    portal:events:broadcast and room:{room_id}:stream without touching portal.sock.
    """
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:16379/0")
    bus = MockBusDriver()
    driver = DagEngineDriver(bus_driver=bus)

    uds_calls = []

    async def mock_uds_call(self, action: str, params: dict | None = None):
        uds_calls.append((self.socket_path, action, params or {}))
        return {"status": "ok"}

    monkeypatch.setattr(UdsClient, "call", mock_uds_call)

    await driver._broadcast_ui_event(
        "ROOM_MESSAGE",
        {
            "room_id": "room_dev_alpha",
            "message": {
                "message_id": "msg_room_101",
                "content": "Hello FlockV",
            },
        },
    )

    assert len(uds_calls) == 0, "UI event broadcast must NOT call portal.sock over UDS"
    topics = [t for t, _ in bus.published]
    assert topics == ["room:room_dev_alpha:stream"]
    for _, raw in bus.published:
        env = json.loads(raw)
        assert env["type"] == "ROOM_MESSAGE"
        assert env["room_id"] == "room_dev_alpha"
        assert env["message"]["message_id"] == "msg_room_101"

    bus.published.clear()
    await driver._broadcast_ui_event(
        "workflow:approval:pending",
        {
            "approval_id": "appr_sec_1",
            "room_id": "room_dev_alpha",
            "invocation_params": {"secret_token": "topsecret"},
        },
    )
    assert [t for t, _ in bus.published] == ["portal:events:broadcast"]
    appr_env = json.loads(bus.published[0][1])
    assert appr_env["type"] == "workflow:approval:pending"
    assert "invocation_params" not in appr_env
    assert "topsecret" not in bus.published[0][1]


@pytest.mark.asyncio
async def test_dag_engine_dispatches_single_flat_run_from_bus_event(monkeypatch):
    """
    Verify DagEngineDriver._dispatch_event_to_workflows:
    - Unpacks bus message into strictly flat context.
    - Dispatches exactly ONE run with caller = 'bus:room:<room_id>:events'.
    """
    driver = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    triggered_runs = []

    async def mock_trigger_run(tag_or_id, context=None, caller="system", background=False):
        triggered_runs.append({
            "tag_or_id": tag_or_id,
            "context": context,
            "caller": caller,
            "background": background,
        })
        return {"run_id": "run_test_123", "status": "running"}

    monkeypatch.setattr(driver, "trigger_run", mock_trigger_run)
    monkeypatch.setattr("os.path.exists", lambda path: True)

    async def mock_uds_call(self, action: str, params: dict | None = None):
        if action == "query":
            return {
                "status": "ok",
                "data": [{"domain": "room", "tag": "room_turn"}]
            }
        return {"status": "ok", "data": []}

    async def mock_uds_close(self):
        pass

    monkeypatch.setattr(UdsClient, "call", mock_uds_call)
    monkeypatch.setattr(UdsClient, "close", mock_uds_close)

    driver._bus_triggers = [
        {"target": "room.room_turn", "pattern": "room:*:events", "workflow_id": "wf_room_orchestration"}
    ]

    # Ingest flat event from room:room_test:events
    flat_event = {
        "room_id": "room_test",
        "author_principal_id": "principal_operator",
        "content": "/gameserver.lifecycle.start",
        "created_at": 1791234567.89,
    }
    await driver._dispatch_event_to_workflows("room:room_test:events", flat_event)

    assert len(triggered_runs) == 1, "Exactly one workflow run must be triggered"
    run = triggered_runs[0]
    assert run["tag_or_id"] == "room.room_turn"
    assert run["caller"] == "bus:room:room_test:events"
    assert run["context"] == {
        "room_id": "room_test",
        "author_principal_id": "principal_operator",
        "content": "/gameserver.lifecycle.start",
        "created_at": 1791234567.89,
    }


@pytest.mark.asyncio
async def test_dag_engine_preserves_raw_payload_structure(monkeypatch):
    """
    Verify DagEngineDriver passes raw event payload directly to context
    without arbitrary schema stripping or mutation.
    """
    driver = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    triggered_runs = []

    async def mock_trigger_run(tag_or_id, context=None, caller="system", background=False):
        triggered_runs.append({
            "tag_or_id": tag_or_id,
            "context": context,
            "caller": caller,
        })
        return {"run_id": "run_test_raw", "status": "running"}

    monkeypatch.setattr(driver, "trigger_run", mock_trigger_run)
    monkeypatch.setattr("os.path.exists", lambda path: True)

    driver._bus_triggers = [
        {"target": "room.room_turn", "pattern": "room:*:events", "workflow_id": "wf_room_orchestration"}
    ]

    # Ingest event with arbitrary payload
    raw_event = {
        "content": "/gameserver.lifecycle.start",
        "room_id": "room_nested_1",
        "persona_id": "ident_robin",
        "created_at": 1799999999.0,
        "custom_meta": {"key": "value"},
    }
    await driver._dispatch_event_to_workflows("room:room_nested_1:events", raw_event)

    assert len(triggered_runs) == 1
    run = triggered_runs[0]
    assert run["context"]["content"] == "/gameserver.lifecycle.start"
    assert run["context"]["room_id"] == "room_nested_1"
    assert run["context"]["custom_meta"] == {"key": "value"}



@pytest.mark.asyncio
async def test_dag_engine_echo_loop_protection(monkeypatch):
    """Verify that assistant/flock/system role or sender messages are ignored."""
    driver = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    triggered_runs = []

    async def mock_trigger_run(tag_or_id, context=None, caller="system", background=False):
        triggered_runs.append(tag_or_id)
        return {"status": "ok"}

    monkeypatch.setattr(driver, "trigger_run", mock_trigger_run)
    monkeypatch.setattr("os.path.exists", lambda path: True)

    # 1. Sender is assistant
    await driver._dispatch_event_to_workflows("room:r1:events", {
        "room_id": "r1", "sender": "assistant", "content": "I am answering."
    })
    assert len(triggered_runs) == 0

    # 2. Role is system
    await driver._dispatch_event_to_workflows("room:r1:events", {
        "room_id": "r1", "role": "system", "content": "Notice"
    })
    assert len(triggered_runs) == 0

    # 3. Sender is flock
    await driver._dispatch_event_to_workflows("room:r1:events", {
        "room_id": "r1", "sender": "flock", "content": "Broadcast"
    })
    assert len(triggered_runs) == 0


def test_edge_gateway_well_known_and_forbidden_static_paths():
    """Verify .well-known paths are permitted while secrets/hidden paths stay blocked."""
    assert _is_forbidden_static_path(".well-known/acme-challenge/tok_123") is False
    assert _is_forbidden_static_path("foo/.well-known/security.txt") is False
    assert _is_forbidden_static_path(".env") is True
    assert _is_forbidden_static_path(".git/config") is True
    assert _is_forbidden_static_path("certs/.hidden.txt") is True
    assert _is_forbidden_static_path("tls/key.pem") is True
    assert _is_forbidden_static_path("tls/server.key") is True
    assert _is_forbidden_static_path("tls/cert.crt") is True
    assert _is_forbidden_static_path("app.py") is True


def test_dag_engine_database_domain_ownership_guardrail():
    """Verify database.put_entity/delete_entity enforce domain ownership for non-system workflows."""
    with pytest.raises(CapabilityDeniedException, match=r"\[2000\] Database Domain Ownership Violation"):
        DagEngineDriver._enforce_database_domain_ownership(
            "put_entity",
            "room",
            {"scope_type": "cognition", "scope": "cognition:skill_foo"},
        )

    with pytest.raises(CapabilityDeniedException, match=r"\[2000\] Database Domain Ownership Violation"):
        DagEngineDriver._enforce_database_domain_ownership(
            "delete_entity",
            "room",
            {"scope": "cognition:skill_foo"},
        )

    with pytest.raises(CapabilityDeniedException, match=r"\[2000\] Database Domain Ownership Violation"):
        DagEngineDriver._enforce_database_domain_ownership("put_entity", "room", {})

    # Same-domain writes, system-domain writes, and query/execute actions are permitted
    DagEngineDriver._enforce_database_domain_ownership(
        "put_entity", "room", {"scope": "room:sanctuary"}
    )
    DagEngineDriver._enforce_database_domain_ownership(
        "put_entity", "cognition", {"domain": "cognition", "scope": "global:skills"}
    )
    DagEngineDriver._enforce_database_domain_ownership(
        "put_entity", "system", {"scope_type": "cognition", "scope": "cognition:skill_foo"}
    )
    DagEngineDriver._enforce_database_domain_ownership(
        "query", "room", {"query": "SELECT 1"}
    )


def test_static_sql_cross_domain_catalog_write_detector():
    """Verify find_cross_domain_catalog_writes flags non-system hardcoded domain mismatches."""
    bad_insert_select = """
    INSERT INTO catalog_nodes (class_path, domain, kind)
    SELECT 'cognition.skill.x', 'cognition', 'skill' FROM inp;
    """
    assert find_cross_domain_catalog_writes(bad_insert_select, "room") == [
        "INSERT SELECT domain literal 'cognition' != 'room'"
    ]
    assert find_cross_domain_catalog_writes(bad_insert_select, "cognition") == []
    assert find_cross_domain_catalog_writes(bad_insert_select, "system") == []

    bad_update = "UPDATE catalog_nodes SET domain = 'cognition', title = 'X' WHERE node_id = 'n1';"
    assert find_cross_domain_catalog_writes(bad_update, "room") == [
        "UPDATE SET domain literal 'cognition' != 'room'"
    ]


@pytest.mark.asyncio
async def test_resume_run_idempotent_on_already_completed_approval(monkeypatch):
    """Verify resolving a stale HITL ticket for an already-completed run returns already_resolved=True."""
    executed_queries: list[tuple[str, list[Any]]] = []
    broadcasts: list[tuple[str, dict[str, Any]]] = []

    class _FakeUdsClient:
        def __init__(self, sock_path: str, timeout: float = 5.0):
            self.sock_path = sock_path

        async def call(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
            q_str = params.get("query", "")
            q_params = params.get("params", [])
            if action == "query" and "FROM workflow_approvals" in q_str:
                return {
                    "status": "ok",
                    "data": [{
                        "approval_id": "appr_stale_1",
                        "run_id": "run_done_1",
                        "status": "pending",
                        "action": "hypervisor.stop_container",
                    }],
                }
            executed_queries.append((q_str, q_params))
            return {"status": "ok", "data": []}

        async def close(self) -> None:
            return None

    driver = DagEngineDriver(db_socket_path="/tmp/fake_db.sock")
    driver._active_runs["run_done_1"] = {
        "run_id": "run_done_1",
        "status": "completed",
        "context": {"room_id": "room_pub"},
    }

    async def _fake_broadcast(event_name: str, data: dict[str, Any]) -> None:
        broadcasts.append((event_name, data))

    monkeypatch.setattr("substrate.workflow.drivers.dag_engine_driver.UdsClient", _FakeUdsClient)
    monkeypatch.setattr("os.path.exists", lambda p: p == "/tmp/fake_db.sock")
    monkeypatch.setattr(driver, "_broadcast_ui_event", _fake_broadcast)

    res = await driver.resume_run(
        "run_done_1",
        payload={
            "approval_id": "appr_stale_1",
            "decision": "approved",
            "approver_id": "principal_operator",
        },
        _approver_principal={"principal_id": "principal_operator", "role_id": "admin", "capabilities": ["*"]},
    )
    assert res["status"] == "completed"
    assert res["already_resolved"] is True
    assert res["approval_id"] == "appr_stale_1"
    assert any(params[0] == "expired" for _, params in executed_queries), "Stale unclicked ticket on completed run must reconcile to 'expired'"
    assert len(broadcasts) == 1 and broadcasts[0][0] == "workflow:approval:resolved"
    assert broadcasts[0][1]["already_resolved"] is True


@pytest.mark.asyncio
async def test_edge_gateway_returns_413_instead_of_masking_as_schnorr(monkeypatch):
    """Verify edge_gateway.handle_edge_api propagates HTTP 413 cleanly without swallowing into empty body."""
    from aiohttp import web
    from sdk import edge_gateway

    class _FakeReq:
        remote = "127.0.0.1"
        match_info = {"class_path": "room/artifact/save"}
        headers = {"X-Flock-Npub": "npub1test"}
        can_read_body = True

        async def json(self):
            raise web.HTTPRequestEntityTooLarge(max_size=32 * 1024 * 1024, actual_size=40 * 1024 * 1024)

    monkeypatch.setattr(edge_gateway, "_parse_allowed_class_paths", lambda: ["*"])
    resp = await edge_gateway.handle_edge_api(_FakeReq())
    assert resp.status == 413
    body = json.loads(resp.text)
    assert body["status"] == "error"
    assert "too large" in body["error"].lower()


@pytest.mark.asyncio
async def test_bus_dispatch_allows_persona_room_stream_bridge_but_preserves_m4(monkeypatch):
    """
    Verify _dispatch_event_to_workflows:
    - Still blocks persona/agent principals on room:*:events (M4 preserved).
    - Allows persona/agent ROOM_MESSAGE events on room:*:stream and passes principal_id='system'
      ONLY for system-owned, non-ai_invokable 'bus' bridge workflows (not user workflows).
    """
    driver = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    triggered_calls: list[dict[str, Any]] = []

    async def mock_trigger_run(tag_or_id, context=None, caller="system", background=False, **kwargs):
        triggered_calls.append({
            "tag_or_id": tag_or_id,
            "context": context,
            "caller": caller,
            "background": background,
            "kwargs": kwargs,
        })
        return {"run_id": "run_bridge_1", "status": "running"}

    async def mock_load_principal(pid, **kwargs):
        if pid == "ident_robin":
            return {
                "principal_id": "ident_robin",
                "type": "persona",
                "role_id": "agent",
                "capabilities": ["workflow.*"],
            }
        raise AssertionError(f"Unexpected principal lookup: {pid}")

    async def mock_resolve_dag(target, principal_id=""):
        if target == "gameserver.chat.egress":
            return {
                "owner_principal_id": "principal_operator",
                "ai_invokable": False,
                "allowed_surfaces": ["bus", "uds"],
            }
        return {
            "owner_principal_id": "ident_user_1",
            "ai_invokable": False,
            "allowed_surfaces": ["bus"],
        }

    monkeypatch.setattr(driver, "trigger_run", mock_trigger_run)
    monkeypatch.setattr(driver, "_load_principal_from_db", mock_load_principal)
    monkeypatch.setattr(driver, "_resolve_dag", mock_resolve_dag)

    driver._bus_triggers = [
        {"target": "room.orchestration.turn", "pattern": "room:*:events", "workflow_id": "wf_room_orchestration"},
        {"target": "gameserver.chat.egress", "pattern": "room:*:stream", "workflow_id": "wf_gameserver_chat_egress"},
        {"target": "identity.user.ident_user_1.hook", "pattern": "room:*:stream", "workflow_id": "wf_user_hook"},
    ]

    robin_payload = {
        "type": "ROOM_MESSAGE",
        "room_id": "room_public_58eee9",
        "data": {
            "role": "assistant",
            "sender": "Robin",
            "content": "Pong!\n\nReady.",
            "author_principal_id": "ident_robin",
        },
    }

    # 1. room:*:events MUST still drop persona messages (M4)
    await driver._dispatch_event_to_workflows("room:room_public_58eee9:events", robin_payload)
    assert triggered_calls == []

    # 2. room:*:stream dispatches system bridge as 'system' and user hook without principal escalation
    await driver._dispatch_event_to_workflows("room:room_public_58eee9:stream", robin_payload)
    assert len(triggered_calls) == 2
    by_target = {c["tag_or_id"]: c for c in triggered_calls}
    assert by_target["gameserver.chat.egress"]["kwargs"].get("principal_id") == "system"
    assert "principal_id" not in by_target["identity.user.ident_user_1.hook"]["kwargs"]

