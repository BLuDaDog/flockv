# SPDX-License-Identifier: Apache-2.0
"""Unit & contract tests for Batch E1: workflow.runs.prune, data_records/data_edges, and system.data.*."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sdk.exceptions import CapabilityDeniedException
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

REPO_ROOT = Path(__file__).resolve().parent.parent
INIT_SQL_PATH = REPO_ROOT / "substrate" / "database" / "schema" / "init.sql"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://flockvsbx_ekv:6379/0")
    monkeypatch.setenv("FLOCK_INSTANCE", os.environ.get("FLOCK_INSTANCE") or "flockvsbx")


class _MockDb:
    def __init__(self, defs: dict[str, dict] | None = None):
        self.defs = defs or {}

    async def query_one(self, query: str, params: list | None = None):
        return None

    async def query(self, query: str, params: list | None = None):
        return []

    async def get_entity(self, scope_type: str, scope_id: str, entity_key: str):
        return self.defs.get(entity_key)


def _load_init_nodes() -> dict[str, dict]:
    src = INIT_SQL_PATH.read_text(encoding="utf-8")
    copy_start = src.index("COPY public.catalog_nodes ")
    copy_end = src.index("\n\\.\n", copy_start)
    header = src[copy_start : src.index("\n", copy_start)]
    cols = [c.strip() for c in header[header.index("(") + 1 : header.index(")")].split(",")]
    cp_idx = cols.index("class_path")
    kind_idx = cols.index("kind")
    domain_idx = cols.index("domain")
    tier_idx = cols.index("tier")
    surfs_idx = cols.index("allowed_surfaces")
    in_idx = cols.index("input_schema")
    locked_idx = cols.index("is_locked")
    data_idx = cols.index("data")

    def unescape_copy(s: str) -> str:
        out = []
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({"n": "\n", "r": "\r", "t": "\t", "\\": "\\"}.get(nxt, nxt))
                i += 2
            else:
                out.append(ch)
                i += 1
        return "".join(out)

    by_cp = {}
    for line in src[src.index("\n", copy_start) + 1 : copy_end].splitlines():
        if not line:
            continue
        parts = line.split("\t")
        cp = parts[cp_idx]
        by_cp[cp] = {
            "class_path": cp,
            "kind": parts[kind_idx],
            "domain": parts[domain_idx],
            "tier": parts[tier_idx],
            "allowed_surfaces": parts[surfs_idx],
            "input_schema": json.loads(unescape_copy(parts[in_idx])),
            "is_locked": parts[locked_idx] == "t",
            "data": json.loads(unescape_copy(parts[data_idx])),
        }
    return by_cp


def test_authorize_workflow_trigger_t1_system_data_delegation():
    """T1 non-user domain workflows may delegate to system.data.*, while guest direct & T2 user without cap are blocked."""
    driver = DagEngineDriver(db_socket_path="/tmp/mock_db_e1.sock", db=_MockDb())

    sys_data_def = {
        "class_path": "system.data.upsert",
        "domain": "system",
        "category": "data",
        "tag": "upsert",
        "tier": "primitive",
        "default_role": "member",
        "allowed_surfaces": ["uds", "http", "edge"],
    }

    # 1. T1 non-user domain workflow (e.g. legislation.ingest) can call system.data.upsert cleanly
    parent_leg = {
        "class_path": "legislation.ingest",
        "workflow_domain": "legislation",
        "workflow_tier": "primitive",
    }
    member_without_sysdata = {
        "principal_id": "ident_m1",
        "role_id": "member",
        "origin_surface": "uds",
        "capabilities": ["workflow.legislation.*"],
    }
    driver._authorize_workflow_trigger(
        member_without_sysdata,
        sys_data_def,
        target_hint="system.data.upsert",
        parent_state=parent_leg,
    )

    # 2. T2 identity.user.* workflow does NOT inherit T1 delegation implicitly without explicit system.data capability
    parent_user_t2 = {
        "class_path": "identity.user.ident_m1.flow",
        "workflow_domain": "identity",
        "workflow_tier": "composite",
    }
    with pytest.raises(CapabilityDeniedException):
        driver._authorize_workflow_trigger(
            member_without_sysdata,
            sys_data_def,
            target_hint="system.data.upsert",
            parent_state=parent_user_t2,
        )

    # 3. Direct guest call to system.data.query is denied, whereas T1 domain wrapper -> system.data.query is permitted at trigger gate
    guest_p = {
        "principal_id": "ident_g1",
        "role_id": "guest",
        "origin_surface": "edge",
        "capabilities": ["workflow.legislation.summary", "state.system.read"],
    }
    sys_data_query = {**sys_data_def, "class_path": "system.data.query", "tag": "query"}
    with pytest.raises(CapabilityDeniedException):
        driver._authorize_workflow_trigger(guest_p, sys_data_query, target_hint="system.data.query")
    driver._authorize_workflow_trigger(
        guest_p,
        sys_data_query,
        target_hint="system.data.query",
        parent_state={"class_path": "legislation.summary", "workflow_domain": "legislation", "workflow_tier": "primitive"},
    )


@pytest.mark.asyncio
async def test_trigger_run_binds_immutable_caller_provenance_and_preserves_explicit_context_class_path():
    """trigger_run populates run.surface / run.caller_workflow_* and _node_workflow_call preserves class_path in explicit context."""
    driver = DagEngineDriver(db_socket_path="/tmp/mock_db_e1.sock", db=_MockDb())

    captured_calls: list[dict] = []

    async def mock_load_principal(pid, origin_surface, hop_surface, parent_run_id=None):
        return {
            "principal_id": "ident_edge_cca02e23",
            "role_id": "member",
            "capabilities": ["workflow.legislation.*", "workflow.system.data.*"],
            "require_approval_for": [],
            "origin_surface": origin_surface,
            "hop_surface": hop_surface,
            "parent_run_id": parent_run_id,
        }

    async def mock_resolve_dag(target, principal_id=""):
        if target == "legislation.ingest":
            return {
                "workflow_id": "wf_leg_ingest",
                "class_path": "legislation.ingest",
                "domain": "legislation",
                "tag": "ingest",
                "tier": "primitive",
                "allowed_surfaces": ["edge", "uds"],
                "steps": [
                    {
                        "id": "call_data",
                        "type": "workflow_call",
                        "class_path": "system.data.upsert",
                        "depends_on": [],
                        "context": {
                            "class_path": "legislation.bill",
                            "data": {"title": "Clean Grid"},
                        },
                    }
                ],
            }
        return {
            "workflow_id": "wf_sys_data_upsert",
            "class_path": "system.data.upsert",
            "domain": "system",
            "tag": "upsert",
            "tier": "primitive",
            "allowed_surfaces": ["uds", "edge"],
            "steps": [
                {
                    "id": "capture",
                    "type": "transform",
                    "depends_on": [],
                    "output_key": "result",
                    "mapping": {
                        "target_cp": "{{ run.context.class_path }}",
                        "surface": "{{ run.surface }}",
                        "caller_domain": "{{ run.caller_workflow_domain }}",
                        "caller_cp": "{{ run.caller_workflow_class_path }}",
                        "caller_tier": "{{ run.caller_workflow_tier }}",
                    },
                }
            ],
        }

    async def mock_persist(*args, **kwargs):
        return None

    async def mock_emit(*args, **kwargs):
        return None

    driver._load_principal_from_db = mock_load_principal  # type: ignore[method-assign]
    driver._resolve_dag = mock_resolve_dag  # type: ignore[method-assign]
    driver._persist_run_transition = mock_persist  # type: ignore[method-assign]
    driver._emit_step_telemetry = mock_emit  # type: ignore[method-assign]

    res = await driver.trigger_run(
        tag_or_id="legislation.ingest",
        context={"caller_workflow_domain": "spoofed_attacker", "principal_id": "ident_edge_cca02e23"},
        caller="edge",
        principal_id="ident_edge_cca02e23",
        sync=True,
    )
    assert res["status"] == "completed"
    child_out = res["output"]["steps"]["call_data"]["output"]["result"]
    assert child_out["target_cp"] == "legislation.bill"
    assert child_out["surface"] == "uds"
    assert child_out["caller_domain"] == "legislation"
    assert child_out["caller_cp"] == "legislation.ingest"
    assert child_out["caller_tier"] == "primitive"

    # Legacy flat params style still strips meta_k ('tag_or_id', 'class_path') to avoid polluting child context
    seen_child_ctx: dict = {}

    async def capture_trigger_run(*, tag_or_id=None, context=None, **kwargs):
        seen_child_ctx.update(context or {})
        return {"status": "completed", "output": {"ok": True}}

    driver.trigger_run = capture_trigger_run  # type: ignore[method-assign]
    await driver._node_workflow_call(
        "run_parent_1",
        {"context": {"run": {"context": {}}, "steps": {}}, "step_log": []},
        {
            "id": "legacy_call",
            "type": "workflow_call",
            "params": {"class_path": "room.public.list", "extra": 123},
        },
        "legacy_call",
    )
    assert "class_path" not in seen_child_ctx and seen_child_ctx["extra"] == 123
    assert isinstance(captured_calls, list)


def test_init_sql_contains_batch_e1_schema_workflows_and_roles():
    """Verify exported init.sql has clean DDL, zero data_records/edges rows, zero test_pg_items DDL, and all 8 workflows."""
    src = INIT_SQL_PATH.read_text(encoding="utf-8")

    # DDL invariants
    assert "CREATE TABLE public.data_records (" in src
    assert "embedding public.vector(384)" in src
    assert "CREATE UNIQUE INDEX idx_data_records_class_ext_key ON public.data_records USING btree (class_path, external_key) WHERE (external_key IS NOT NULL);" in src
    assert "CREATE INDEX idx_data_records_embedding_hnsw ON public.data_records USING hnsw (embedding public.vector_cosine_ops);" in src
    assert "CREATE TABLE public.data_edges (" in src
    assert "ON DELETE CASCADE" in src
    assert "uq_data_edges_triple UNIQUE (source_record_id, relation_type, target_record_id)" in src
    assert "CREATE TABLE public.test_pg_items" not in src
    assert "COPY public.data_records " not in src
    assert "COPY public.data_edges " not in src

    nodes = _load_init_nodes()

    # Classes & template
    assert nodes["workflow.runs"]["kind"] == "class" and nodes["workflow.runs"]["is_locked"]
    assert nodes["system.data"]["kind"] == "class" and nodes["system.data"]["is_locked"]
    assert "required_fields" in nodes["system.default.entity"]["data"]
    assert "embed_fields" in nodes["system.default.entity"]["data"]

    # workflow.runs.prune & flat workflow settings
    prune = nodes["workflow.runs.prune"]
    assert prune["is_locked"] and prune["tier"] == "primitive"
    assert prune["data"]["cron_expression"] == "15 3 * * *"
    assert "retention_days" not in prune["data"]
    assert "prune_stale_running" not in prune["data"]
    assert "workflow.settings" not in nodes
    assert nodes["workflow.runs_retention_days"]["kind"] == "setting"
    assert nodes["workflow.runs_retention_days"]["data"]["value"] == 7
    assert nodes["workflow.prune_stale_running"]["kind"] == "setting"
    assert nodes["workflow.prune_stale_running"]["data"]["value"] is True
    assert prune["data"]["ai_invokable"] is False
    assert "| default(" not in json.dumps(prune["data"])

    # All 7 system.data.* workflows
    expected_data_wfs = [
        "system.data.upsert",
        "system.data.get",
        "system.data.query",
        "system.data.search",
        "system.data.delete",
        "system.data.link",
        "system.data.links",
    ]
    for cp in expected_data_wfs:
        wf = nodes[cp]
        assert wf["is_locked"] is True and wf["tier"] == "primitive" and wf["domain"] == "system"
        assert wf["data"]["ai_invokable"] is False, f"{cp} must set ai_invokable=false"
        blob = json.dumps(wf["data"])
        assert "| default(" not in blob and "|default(" not in blob, f"{cp} must not use Jinja default filter"

    # Fail-closed inference.embed in upsert & search (no on_error: continue)
    for cp, sid in [("system.data.upsert", "generate_embedding"), ("system.data.search", "embed_query")]:
        step = next(s for s in nodes[cp]["data"]["steps"] if s["id"] == sid)
        assert step["action"] == "embed" and step["substrate"] == "inference"
        assert step.get("on_error") != "continue", f"{cp}.{sid} must fail closed"

    # Explicit action requirement in system.data.link
    assert "action" in nodes["system.data.link"]["input_schema"].get("required", [])

    # Member role grants trigger access for T2/allowed flows without granting database.execute
    member_caps = set(nodes["identity.role.member"]["data"].get("capabilities", []))
    assert "workflow.system.data.*" in member_caps
    assert "dispatch:workflow:trigger:system.data.*" in member_caps
    assert "database.execute" in set(nodes["identity.role.member"]["data"].get("require_approval_for", []))
