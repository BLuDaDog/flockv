# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Tracker #81: strict identity.user.* T1/T2 workflow tiering and intra-domain delegation."""

from __future__ import annotations

import os
import pytest

from sdk.exceptions import CapabilityDeniedException
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://flockvsbx_ekv:6379/0")
    monkeypatch.setenv("FLOCK_INSTANCE", os.environ.get("FLOCK_INSTANCE") or "flockvsbx")


class _MemWorkflowDb:
    def __init__(self, initial_defs: dict[str, dict] | None = None):
        self.entities = {("workflow", "definitions", k): v for k, v in (initial_defs or {}).items()}

    async def query_one(self, query: str, params: list | None = None):
        return None

    async def query(self, query: str, params: list | None = None):
        return []

    async def get_entity(self, scope_type: str, scope_id: str, entity_key: str):
        return self.entities.get((scope_type, scope_id, entity_key))

    async def put_entity(self, scope_type: str, scope_id: str, entity_key: str, entity_value):
        self.entities[(scope_type, scope_id, entity_key)] = entity_value
        return True


def test_is_user_namespace_strictly_identity_user():
    """Only identity.user / identity.user.* belong to Tier 2; user.* must never match."""
    assert DagEngineDriver._is_user_namespace("identity.user") is True
    assert DagEngineDriver._is_user_namespace("identity.user.ident_abc.my_cmd") is True
    assert DagEngineDriver._is_user_namespace("  IDENTITY.USER.principal_operator.flow  ") is True

    assert DagEngineDriver._is_user_namespace("user.custom.test") is False
    assert DagEngineDriver._is_user_namespace("user") is False
    assert DagEngineDriver._is_user_namespace("identity.primitive.save_identity") is False
    assert DagEngineDriver._is_user_namespace("room.public.history") is False
    assert DagEngineDriver._is_user_namespace("system.test") is False
    assert DagEngineDriver._is_user_namespace("") is False


def test_normalize_definition_forces_namespace_tier():
    """_normalize_definition derives tier strictly from explicit tier='primitive' and never inside identity.user.*."""
    n1 = DagEngineDriver._normalize_definition({
        "class_path": "identity.user.ident_1.flow",
        "tier": "primitive",
        "steps": [],
    })
    assert n1["tier"] == "composite"

    n2 = DagEngineDriver._normalize_definition({
        "class_path": "user.custom.test",
        "tier": "composite",
        "steps": [{"id": "c", "type": "workflow_call", "tag_or_id": "system.test"}],
    })
    assert n2["tier"] == "composite"

    n3 = DagEngineDriver._normalize_definition({
        "class_path": "room.public.history",
        "tier": "composite",
        "steps": [{"id": "c", "type": "workflow_call", "tag_or_id": "room.primitive.fetch_history"}],
    })
    assert n3["tier"] == "composite"

    n4 = DagEngineDriver._normalize_definition({
        "class_path": "room.primitive.fetch_history",
        "tier": "primitive",
        "steps": [],
    })
    assert n4["tier"] == "primitive"

    n5 = DagEngineDriver._normalize_definition({
        "class_path": "room.primitive.omitted_tier",
        "steps": [],
    })
    assert n5["tier"] == "composite"


@pytest.mark.asyncio
async def test_execute_node_blocks_t1_steps_in_identity_user_even_for_admin():
    """identity.user.* workflows block ALL T1 steps even when triggered by admin."""
    driver = DagEngineDriver(db_socket_path="/tmp/mock_db_81.sock", db=_MemWorkflowDb())
    admin_principal = {"principal_id": "principal_operator", "role_id": "admin", "capabilities": ["*"]}

    try:
        for step_type, extra in [
            ("service_dispatch", {"action": "database.query", "substrate": "database"}),
            ("ephemeral_state", {"op": "get", "key": "system:test"}),
            ("bus_publish", {"channel": "room:r1:events", "payload": {}}),
            ("file_op", {"op": "read", "path": "/data/test.txt"}),
            ("cognitive_turn", {"prompt": "hi"}),
        ]:
            step = {"id": f"st_{step_type}", "type": step_type, **extra}
            run_state = {
                "run_id": f"run_{step_type}",
                "class_path": "identity.user.principal_operator.probe_t1",
                "workflow_id": "wf_probe_t1",
                "workflow_domain": "identity",
                "workflow_tier": "composite",
                "principal": admin_principal,
                "status": "running",
                "steps": [step],
                "step_log": [],
                "context": {"run": {"context": {}}, "steps": {}},
            }
            with pytest.raises(CapabilityDeniedException, match="Tier 2"):
                await driver._execute_node(run_state["run_id"], run_state, step, step["id"])

        # Same step under user.custom.test (NOT identity.user.*) is T1 primitive and NOT rejected by Tier 2 gate.
        user_custom_step = {"id": "tr_ok", "type": "transform", "mapping": {"ok": "yes"}, "output_key": "out"}
        res = await driver._execute_node(
            "run_user_custom",
            {
                "run_id": "run_user_custom",
                "class_path": "user.custom.test",
                "workflow_id": "wf_user_custom",
                "workflow_domain": "user",
                "workflow_tier": "primitive",
                "principal": admin_principal,
                "status": "running",
                "steps": [user_custom_step],
                "step_log": [],
                "context": {"run": {"context": {}}, "steps": {}},
            },
            user_custom_step,
            "tr_ok",
        )
        assert res["status"] == "completed"
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_authorize_workflow_trigger_intra_domain_delegation_rules():
    """Domain T1 workflows delegate intra-domain primitives; identity.user.* T2 never gets implicit identity.* delegation."""
    driver = DagEngineDriver(db_socket_path="/tmp/mock_db_81b.sock", db=_MemWorkflowDb())
    member = {
        "principal_id": "ident_member_1",
        "role_id": "member",
        "capabilities": ["workflow.room.public.history", "workflow.identity.user.*"],
    }

    try:
        # 1. Domain T1 parent (room.public.history) -> intra-domain primitive (room.primitive.fetch_history) ALLOWED
        driver._authorize_workflow_trigger(
            member,
            {
                "class_path": "room.primitive.fetch_history",
                "domain": "room",
                "category": "primitive",
                "tag": "fetch_history",
                "tier": "primitive",
                "default_role": "member",
            },
            target_hint="room.primitive.fetch_history",
            parent_state={
                "class_path": "room.public.history",
                "workflow_domain": "room",
                "workflow_tier": "primitive",
            },
        )

        # 2. identity.user.* parent (composite) -> identity.primitive.save_identity BLOCKED without explicit cap
        with pytest.raises(CapabilityDeniedException, match="lacks capability"):
            driver._authorize_workflow_trigger(
                member,
                {
                    "class_path": "identity.primitive.save_identity",
                    "domain": "identity",
                    "category": "primitive",
                    "tag": "save_identity",
                    "tier": "primitive",
                    "default_role": "member",
                },
                target_hint="identity.primitive.save_identity",
                parent_state={
                    "class_path": "identity.user.ident_member_1.my_flow",
                    "workflow_domain": "identity",
                    "workflow_tier": "composite",
                },
            )
    finally:
        await driver.close()
