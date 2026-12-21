#!/usr/bin/env python3
"""Unit, live workflow, CBAC, zero-side-effect, and init.sql tests for Batch F2."""

import json
import math
import os
import socket
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from substrate.workflow.drivers.dag_engine_driver import (
    CapabilityDeniedException,
    DagEngineDriver,
    InvalidParamsError,
)

WORKFLOW_SOCK = "/tmp/flock_ipc/workflow.sock"
DATABASE_SOCK = "/tmp/flock_ipc/database.sock"
INIT_SQL_PATH = Path(__file__).resolve().parent.parent / "substrate" / "database" / "schema" / "init.sql"


def _uds_call(sock_path: str, action: str, params: dict) -> dict:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(30.0)
    sock.connect(sock_path)
    sock.sendall(json.dumps({"action": action, "params": params}).encode("utf-8") + b"\n")
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            break
        buf += chunk
    sock.close()
    raw = buf.decode("utf-8", errors="replace").splitlines()[0]
    parsed = json.loads(raw)
    if parsed.get("error"):
        raise RuntimeError(f"UDS error: {parsed['error']}")
    return parsed.get("result", parsed)


def _trigger_live_as_edge(tag_or_id: str, context: dict, principal_id: str) -> dict:
    res = _uds_call(
        WORKFLOW_SOCK,
        "trigger_run",
        {
            "tag_or_id": tag_or_id,
            "context": context,
            "caller": "edge",
            "principal_id": principal_id,
            "sync": True,
        },
    )
    return res.get("data", res)


def _load_init_nodes() -> dict[str, dict]:
    src = INIT_SQL_PATH.read_text(encoding="utf-8")
    marker = "COPY public.catalog_nodes ("
    start = src.find(marker)
    assert start != -1, "COPY public.catalog_nodes header missing in init.sql"
    hdr_end = src.find(") FROM stdin;\n", start)
    assert hdr_end != -1, "FROM stdin delimiter missing in init.sql"
    cols = [c.strip() for c in src[start + len(marker) : hdr_end].split(",")]
    body_start = hdr_end + len(") FROM stdin;\n")
    body_end = src.find("\n\\.\n", body_start)
    assert body_end != -1, "COPY terminator missing in init.sql"

    nodes: dict[str, dict] = {}
    for line in src[body_start:body_end].splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        row = dict(zip(cols, fields))
        for json_col in ("input_schema", "output_schema", "data"):
            if json_col in row and isinstance(row[json_col], str) and row[json_col] not in ("\\N", ""):
                try:
                    row[json_col] = json.loads(row[json_col])
                except ValueError:
                    pass
        nodes[row["class_path"]] = row
    return nodes


# ── Unit Tests: DagEngineDriver.inspect_tool_catalog ─────────────────────────


@pytest.mark.asyncio
async def test_inspect_tool_catalog_validation_and_unknown_principal_fail_closed(monkeypatch):
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    driver = DagEngineDriver(db_socket_path="/tmp/mock_db_f2.sock")

    with pytest.raises(InvalidParamsError, match=r"\[1004\]"):
        await driver.inspect_tool_catalog("", "ident_archimedes", include_denied=True)

    with pytest.raises(InvalidParamsError, match=r"\[1004\]"):
        await driver.inspect_tool_catalog("principal_operator", "", include_denied=True)

    with pytest.raises(InvalidParamsError, match=r"\[1004\].*boolean"):
        await driver.inspect_tool_catalog("principal_operator", "ident_archimedes", include_denied="yes")

    with pytest.raises(CapabilityDeniedException, match=r"\[1003\]"):
        await driver.inspect_tool_catalog(
            "principal_operator",
            "ident_archimedes",
            include_denied=True,
            _run_principal={"principal_id": "ident_member", "role_id": "member"},
        )

    # Unknown caller principal fails closed [1004] BEFORE _load_principal_from_db can fall back to system
    with patch.object(driver, "_query_database", new=AsyncMock(return_value=[])) as q_mock:
        with patch.object(driver, "_load_principal_from_db", new=AsyncMock()) as lp_mock:
            with pytest.raises(InvalidParamsError, match=r"\[1004\] Unknown or disabled caller"):
                await driver.inspect_tool_catalog("ident_ghost", "ident_archimedes", include_denied=True)
            lp_mock.assert_not_awaited()
            assert q_mock.await_count == 1


@pytest.mark.asyncio
async def test_inspect_tool_catalog_classification_skill_stems_and_filtering(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    fake_ipc = tmp_path / "ipc"
    fake_ipc.mkdir()
    (fake_ipc / "database.sock").write_text("", encoding="utf-8")
    (fake_ipc / "hypervisor.sock").write_text("", encoding="utf-8")
    (fake_ipc / "workflow.sock").write_text("", encoding="utf-8")

    driver = DagEngineDriver(db_socket_path=str(fake_ipc / "database.sock"), ipc_dir=str(fake_ipc))

    async def fake_query_db(query, params=None):
        return [{"node_id": params[0]}] if params else []

    caller_p = {
        "principal_id": "ident_member",
        "role_id": "member",
        "capabilities": [
            "substrate.database.query",
            "substrate.hypervisor.spawn_container",
            "dispatch:workflow:trigger:legislation.dashboard.*",
        ],
        "require_approval_for": ["hypervisor.spawn_container"],
    }
    persona_p = {
        "principal_id": "ident_archimedes",
        "role_id": "agent",
        "capabilities": [
            "substrate.database.*",
            "substrate.hypervisor.*",
            "dispatch:workflow:trigger:legislation.*",
        ],
        "require_approval_for": [],
    }
    effective_p = {
        "principal_id": "ident_member",
        "role_id": "agent",
        "capabilities": [
            "substrate.database.query",
            "substrate.hypervisor.spawn_container",
            "dispatch:workflow:trigger:legislation.dashboard.*",
        ],
        "require_approval_for": ["hypervisor.spawn_container"],
        "_caller_capabilities": caller_p["capabilities"],
        "_caller_require_approval_for": caller_p["require_approval_for"],
        "_persona_capabilities": persona_p["capabilities"],
        "_persona_require_approval_for": persona_p["require_approval_for"],
    }

    class FakeUdsClient:
        def __init__(self, sock_path, timeout=5.0):
            self.sock_path = sock_path

        async def call(self, action, params=None):
            if self.sock_path.endswith("database.sock") and action == "introspect":
                return {"actions": {"query": {"doc": "Run read query"}, "execute": {"doc": "Write SQL"}}}
            if self.sock_path.endswith("hypervisor.sock") and action == "introspect":
                return {"actions": {"spawn_container": {"doc": "Spawn VM/container"}}}
            if self.sock_path.endswith("database.sock") and action == "query":
                return {
                    "data": [
                        {
                            "workflow_id": "wf_leg_dash",
                            "class_path": "legislation.dashboard.list",
                            "tier": "primitive",
                            "domain": "legislation",
                            "category": "dashboard",
                            "tag": "list",
                            "name": "List Legislation",
                            "description": "List bills",
                            "input_schema": {"limit": {"type": "integer"}},
                            "owner_principal_id": "system",
                        },
                        {
                            "workflow_id": "wf_sys_save",
                            "class_path": "system.class.save",
                            "tier": "primitive",
                            "domain": "system",
                            "category": "class",
                            "tag": "save",
                            "name": "Save Class",
                            "description": "Save node",
                            "input_schema": {},
                            "owner_principal_id": "system",
                        },
                    ]
                }
            return {}

        async def close(self):
            return None

    with (
        patch.object(driver, "_query_database", side_effect=fake_query_db),
        patch.object(
            driver,
            "_load_principal_from_db",
            side_effect=lambda pid, **kw: caller_p if pid == "ident_member" else persona_p,
        ),
        patch.object(driver, "_intersect_principals", return_value=effective_p),
        patch.object(driver, "_load_substrate_manifest", return_value={"description": "Sub"}),
        patch.object(driver, "introspect", new=AsyncMock(return_value={"actions": {}})),
        patch("substrate.workflow.drivers.dag_engine_driver.UdsClient", side_effect=FakeUdsClient),
    ):
        res_all = await driver.inspect_tool_catalog(
            "ident_member",
            "ident_archimedes",
            active_skill_stems=["substrate.database.*", "workflow.legislation.*"],
            include_denied=True,
        )
        by_name = {t["name"]: t for t in res_all["tools"]}
        assert by_name["database.query"]["cbac_status"] == "allowed"
        assert by_name["database.query"]["matched_skill_stems"] == ["substrate.database.*"]
        assert by_name["database.execute"]["cbac_status"] == "denied"
        assert by_name["hypervisor.spawn_container"]["cbac_status"] == "requires_approval"
        assert by_name["legislation.list"]["cbac_status"] == "allowed"
        assert by_name["legislation.list"]["matched_skill_stems"] == ["workflow.legislation.*"]
        assert by_name["save"]["cbac_status"] == "denied"

        for t in res_all["tools"]:
            assert t["est_tokens"] == (math.ceil(t["schema_chars"] / 4) if t["schema_chars"] > 0 else 0)

        allowed_names = {t["name"] for t in res_all["tools"] if t["cbac_status"] == "allowed"}
        assert allowed_names == {"database.query", "legislation.list", "workflow.introspect"}
        assert res_all["summary"]["allowed_count"] == 3
        assert res_all["summary"]["requires_approval_count"] == 1
        assert res_all["summary"]["denied_count"] >= 3

        res_auth_only = await driver.inspect_tool_catalog(
            "ident_member",
            "ident_archimedes",
            active_skill_stems=["substrate.database.*"],
            include_denied=False,
        )
        assert all(t["cbac_status"] != "denied" for t in res_auth_only["tools"])


# ── Live Workflow Tests: system.data.stats & cognition.prompt.simulate ───────


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_live_system_data_stats_validation_legacy_filter_and_member_scope():
    # Missing & non-boolean include_empty_legacy fail closed [1004]
    with pytest.raises(RuntimeError, match=r"1004"):
        _trigger_live_as_edge("system.data.stats", {}, "principal_operator")
    with pytest.raises(RuntimeError, match=r"1004"):
        _trigger_live_as_edge("system.data.stats", {"include_empty_legacy": "true"}, "principal_operator")

    # Admin include_empty_legacy=False hides empty legacy calendar contracts
    run_false = _trigger_live_as_edge("system.data.stats", {"include_empty_legacy": False}, "principal_operator")
    assert run_false["status"] == "completed"
    res_false = run_false["output"]["result"]
    assert res_false["scope"] == "admin"
    assert res_false["include_empty_legacy"] is False
    assert res_false["totals"]["hidden_legacy_count"] > 0
    assert res_false["totals"]["edge_count"] > 0
    cps_false = {c["class_path"]: c for c in res_false["contracts"]}
    assert "legislation.bill" in cps_false and cps_false["legislation.bill"]["record_count"] > 0
    assert "legislation.assessment" in cps_false and cps_false["legislation.assessment"]["record_count"] > 0

    # Admin include_empty_legacy=True includes all legacy contracts
    run_true = _trigger_live_as_edge("system.data.stats", {"include_empty_legacy": True}, "principal_operator")
    assert run_true["status"] == "completed"
    res_true = run_true["output"]["result"]
    assert res_true["totals"]["hidden_legacy_count"] == 0
    assert res_true["totals"]["contract_count"] > res_false["totals"]["contract_count"]

    # Non-admin member cannot see admin/domain records
    run_member = _trigger_live_as_edge("system.data.stats", {"include_empty_legacy": False}, "ident_edge_82fb8096")
    assert run_member["status"] == "completed"
    res_member = run_member["output"]["result"]
    assert res_member["scope"] == "user"
    for c in res_member["contracts"]:
        assert c["class_path"].startswith("identity.user.ident_edge_82fb8096.")


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_live_cognition_prompt_simulate_admin_impersonation_and_breakdown():
    # Missing required fields fail closed [1004]
    with pytest.raises(RuntimeError, match=r"1004.*room_id"):
        _trigger_live_as_edge("cognition.prompt.simulate", {"persona_id": "ident_archimedes"}, "principal_operator")
    with pytest.raises(RuntimeError, match=r"1004.*persona_id"):
        _trigger_live_as_edge("cognition.prompt.simulate", {"room_id": "room_public_58eee9"}, "principal_operator")

    # Admin self simulation vs guest impersonation confirms CBAC narrowing
    admin_run = _trigger_live_as_edge(
        "cognition.prompt.simulate",
        {"room_id": "room_public_58eee9", "persona_id": "ident_archimedes", "sample_message": "Admin check"},
        "principal_operator",
    )
    assert admin_run["status"] == "completed"
    admin_res = admin_run["output"]["result"]
    assert admin_res["caller"]["impersonated"] is False

    guest_imp_run = _trigger_live_as_edge(
        "cognition.prompt.simulate",
        {
            "room_id": "room_public_58eee9",
            "persona_id": "ident_archimedes",
            "sample_message": "Guest impersonation check",
            "as_principal_id": "ident_edge_3f9fada1",
        },
        "principal_operator",
    )
    assert guest_imp_run["status"] == "completed"
    guest_res = guest_imp_run["output"]["result"]
    assert guest_res["caller"]["impersonated"] is True
    assert guest_res["caller"]["effective_principal_id"] == "ident_edge_3f9fada1"
    assert '<active_turn author="ident_edge_3f9fada1">' in guest_res["raw_prompt"]
    assert guest_res["tool_catalog"]["summary"]["allowed_count"] < admin_res["tool_catalog"]["summary"]["allowed_count"]

    # Member impersonation checks framing, 8 sections, messages, and chars/4 estimator
    mem_imp_run = _trigger_live_as_edge(
        "cognition.prompt.simulate",
        {
            "room_id": "room_public_58eee9",
            "persona_id": "ident_archimedes",
            "sample_message": "What legislation bills cover healthcare?",
            "as_principal_id": "ident_edge_82fb8096",
        },
        "principal_operator",
    )
    res = mem_imp_run["output"]["result"]
    assert res["caller"]["effective_principal_id"] == "ident_edge_82fb8096"
    assert '<active_turn author="ident_edge_82fb8096">' in res["raw_prompt"]
    assert [m["role"] for m in res["messages"]] == ["system", "user", "assistant"]
    expected_keys = [
        "persona_and_cadence",
        "system_directives",
        "active_skills",
        "operational_invariants",
        "episodic_anchors",
        "room_artifacts",
        "room_transcript",
        "active_turn",
    ]
    assert [s["key"] for s in res["sections"]] == expected_keys
    for s in res["sections"]:
        assert s["est_tokens"] == (math.ceil(s["chars"] / 4) if s["chars"] > 0 else 0)
    budget = res["budget"]
    assert budget["estimator"] == "chars/4"
    assert budget["total_prompt_est_tokens"] == math.ceil(budget["total_prompt_chars"] / 4)
    assert budget["max_model_len"] == 8192


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_live_cognition_prompt_simulate_tightener1_non_admin_member_and_tightener2_zero_side_effects():
    """Tightener #1 (real non-admin member CBAC/room isolation) + Tightener #2 (zero DB/EKV/LLM side effects)."""
    import redis
    from substrate.ekv.drivers.ekv_auth import resolve_ekv_connection_kwargs

    ekv_url, ekv_kw = resolve_ekv_connection_kwargs(os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    ekv = redis.from_url(ekv_url, **ekv_kw, decode_responses=True)

    before_msgs = _uds_call(
        DATABASE_SOCK,
        "query",
        {"query": "SELECT count(*)::int AS cnt FROM public.messages WHERE room_id = $1::text;", "params": ["room_public_58eee9"]},
    )["data"][0]["cnt"]
    before_turn_count = ekv.get("room:room_public_58eee9:turn_count")
    before_last_ts = ekv.get("room:room_public_58eee9:last_active_ts")

    # 1. Real non-admin member succeeds on public room (with explicit unique sample marker)
    marker = "SIMULATE_MARKER_NO_SIDE_EFFECTS_F2"
    pub_run = _trigger_live_as_edge(
        "cognition.prompt.simulate",
        {"room_id": "room_public_58eee9", "persona_id": "ident_archimedes", "sample_message": marker},
        "ident_edge_82fb8096",
    )
    assert pub_run["status"] == "completed"
    pub_res = pub_run["output"]["result"]
    assert pub_res["caller"]["actual_principal_id"] == "ident_edge_82fb8096"
    assert pub_res["caller"]["impersonated"] is False
    assert marker in pub_res["raw_prompt"]

    # 2. Real non-admin member succeeds on own sanctuary
    sanc_run = _trigger_live_as_edge(
        "cognition.prompt.simulate",
        {"room_id": "sanctuary_b8b46794", "persona_id": "ident_archimedes", "sample_message": "Sanctuary check"},
        "ident_edge_82fb8096",
    )
    assert sanc_run["status"] == "completed"
    assert sanc_run["output"]["result"]["room"]["room_id"] == "sanctuary_b8b46794"

    # 3. Non-admin member denied [1003] on unauthorized private room & admin impersonation
    with pytest.raises(RuntimeError, match=r"1003"):
        _trigger_live_as_edge(
            "cognition.prompt.simulate",
            {"room_id": "room_test2_ad27fb", "persona_id": "ident_archimedes"},
            "ident_edge_82fb8096",
        )
    with pytest.raises(RuntimeError, match=r"1003.*as_principal_id"):
        _trigger_live_as_edge(
            "cognition.prompt.simulate",
            {
                "room_id": "room_public_58eee9",
                "persona_id": "ident_archimedes",
                "as_principal_id": "principal_operator",
            },
            "ident_edge_82fb8096",
        )

    # 4. Tightener #2 assertions: ZERO message inserts, ZERO EKV mutations, ZERO LLM step executions
    after_msgs = _uds_call(
        DATABASE_SOCK,
        "query",
        {"query": "SELECT count(*)::int AS cnt FROM public.messages WHERE room_id = $1::text;", "params": ["room_public_58eee9"]},
    )["data"][0]["cnt"]
    after_marker_msgs = _uds_call(
        DATABASE_SOCK,
        "query",
        {"query": "SELECT count(*)::int AS cnt FROM public.messages WHERE content LIKE $1::text;", "params": [f"%{marker}%"]},
    )["data"][0]["cnt"]
    assert after_msgs == before_msgs
    assert after_marker_msgs == 0
    assert ekv.get("room:room_public_58eee9:turn_count") == before_turn_count
    assert ekv.get("room:room_public_58eee9:last_active_ts") == before_last_ts

    # Verify child dry-run of cognition.core.turn terminated at return_dry_run and never ran execute_tool_loop
    latest_dry_child = _uds_call(
        DATABASE_SOCK,
        "query",
        {
            "query": (
                "SELECT run_id, status, current_step_id "
                "FROM public.workflow_runs "
                "WHERE workflow_id = 'wf_cognitive_core' "
                "  AND context_json->'run'->'context'->>'content' = $1::text "
                "ORDER BY created_at DESC LIMIT 1;"
            ),
            "params": [marker],
        },
    )["data"]
    assert len(latest_dry_child) == 1
    assert latest_dry_child[0]["status"] == "completed"
    assert latest_dry_child[0]["current_step_id"] == "return_dry_run"
    child_status = _uds_call(WORKFLOW_SOCK, "get_run_status", {"run_id": latest_dry_child[0]["run_id"]}).get("data", {})
    status_by_step = {s.get("step_id"): s.get("status") for s in child_status.get("step_log", [])}
    assert status_by_step.get("check_dry_run") == "completed"
    assert status_by_step.get("return_dry_run") == "completed"
    assert status_by_step.get("execute_tool_loop") == "skipped"
    assert status_by_step.get("bundle_core_result") == "skipped"


# ── init.sql Schema Export Verification ──────────────────────────────────────


def test_init_sql_batch_f2_nodes_and_member_capabilities():
    nodes = _load_init_nodes()

    for cp, expected in (
        ("system.data.stats", ("workflow", "system", "system.data")),
        ("cognition.prompt.simulate", ("workflow", "cognition", "cognition.prompt")),
        ("ui.data.explorer", ("ui_module", "system", "system.data")),
        ("ui.cognition.prompt_simulator", ("ui_module", "cognition", "cognition.prompt")),
    ):
        assert cp in nodes, f"{cp} missing from init.sql"
        assert nodes[cp]["kind"] == expected[0]
        assert nodes[cp]["domain"] == expected[1]
        assert nodes[cp]["parent_class_path"] == expected[2]

    core_steps = {s["id"]: s for s in nodes["cognition.core.turn"]["data"]["steps"]}
    assert "check_dry_run" in core_steps
    assert "return_dry_run" in core_steps
    assert "author_principal_id" in core_steps["format_prompt"]["params"]["context"]

    member_caps = set(nodes["identity.role.member"]["data"]["capabilities"])
    for req_cap in (
        "ui.data.explorer",
        "ui.cognition.prompt_simulator",
        "workflow.cognition.prompt.simulate",
        "dispatch:workflow:trigger:cognition.prompt.simulate",
        "workflow.system.data.stats",
    ):
        assert req_cap in member_caps
