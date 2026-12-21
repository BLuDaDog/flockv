#!/usr/bin/env python3
"""Batch F3 tests: dynamic Available Substrates/Domains, zero-default scrubbing,
declarative system.domain.introspect CBAC/arbitrary depth, Q3 inspect_tool_catalog parity,
Prompt Simulator integration, live tool-loop dispatch, and init.sql schema persistence."""

import json
import os
import socket
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from substrate.workflow.drivers.dag_engine_driver import (
    CapabilityDeniedException,
    DagEngineDriver,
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
    assert start != -1
    hdr_end = src.find(") FROM stdin;\n", start)
    assert hdr_end != -1
    cols = [c.strip() for c in src[start + len(marker) : hdr_end].split(",")]
    body_start = hdr_end + len(") FROM stdin;\n")
    body_end = src.find("\n\\.\n", body_start)
    assert body_end != -1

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

    nodes: dict[str, dict] = {}
    for line in src[body_start:body_end].splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        row = dict(zip(cols, fields))
        for bool_col in ("enabled", "is_locked"):
            if bool_col in row:
                row[bool_col] = row[bool_col] == "t"
        for json_col in ("input_schema", "output_schema", "data"):
            if json_col in row and isinstance(row[json_col], str) and row[json_col] not in ("\\N", ""):
                row[json_col] = json.loads(unescape_copy(row[json_col]))
        nodes[row["class_path"]] = row
    return nodes


# ── Unit Tests: Q3 inspect_tool_catalog parity with caller caps & default_role ──


@pytest.mark.asyncio
async def test_inspect_tool_catalog_enforces_caller_caps_and_admin_default_role_on_agent_intersection(monkeypatch, tmp_path):
    """Q3 fix: member caller + agent persona must deny admin-only and caller-ungranted ai_invokable workflows."""
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    fake_ipc = tmp_path / "ipc"
    fake_ipc.mkdir()
    (fake_ipc / "database.sock").write_text("", encoding="utf-8")
    (fake_ipc / "workflow.sock").write_text("", encoding="utf-8")

    driver = DagEngineDriver(db_socket_path=str(fake_ipc / "database.sock"), ipc_dir=str(fake_ipc))

    member_caller = {
        "principal_id": "ident_member",
        "role_id": "member",
        "capabilities": [
            "dispatch:workflow:trigger:system.domain.introspect",
            "dispatch:workflow:trigger:legislation.dashboard.*",
            # Hold trigger cap matching http.gateway.launch, yet default_role='admin' still denies non-admins
            "dispatch:workflow:trigger:http.gateway.*",
        ],
        "require_approval_for": [],
    }
    agent_persona = {
        "principal_id": "ident_archimedes",
        "role_id": "agent",
        "capabilities": ["workflow.*", "dispatch:workflow:trigger:*"],
        "require_approval_for": [],
    }
    intersected = driver._intersect_principals(member_caller, agent_persona)

    class FakeUdsClient:
        def __init__(self, sock_path, timeout=5.0):
            self.sock_path = sock_path

        async def call(self, action, params=None):
            if action == "introspect":
                return {"actions": {"query": {"doc": "SQL query"}}}
            if action == "query":
                return {
                    "data": [
                        {
                            "workflow_id": "wf_sys_domain_intro",
                            "class_path": "system.domain.introspect",
                            "tier": "primitive",
                            "domain": "system",
                            "category": "domain",
                            "tag": "introspect",
                            "name": "Introspect Domain",
                            "description": "Introspect",
                            "input_schema": {"domain": {"type": "string"}},
                            "owner_principal_id": "system",
                            "default_role": "member",
                        },
                        {
                            "workflow_id": "wf_http_launch",
                            "class_path": "http.gateway.launch",
                            "tier": "primitive",
                            "domain": "http",
                            "category": "gateway",
                            "tag": "launch",
                            "name": "Launch Gateway",
                            "description": "Admin gateway launch",
                            "input_schema": {},
                            "owner_principal_id": "system",
                            "default_role": "admin",
                        },
                        {
                            "workflow_id": "wf_sys_ui_launch",
                            "class_path": "system.ui.launch",
                            "tier": "primitive",
                            "domain": "system",
                            "category": "ui",
                            "tag": "launch",
                            "name": "Launch UI",
                            "description": "Member lacks cap + admin default_role",
                            "input_schema": {},
                            "owner_principal_id": "system",
                            "default_role": "admin",
                        },
                        {
                            "workflow_id": "wf_hh_list",
                            "class_path": "household.calendar.list_events",
                            "tier": "primitive",
                            "domain": "household",
                            "category": "calendar",
                            "tag": "list_events",
                            "name": "List Events",
                            "description": "Member lacks household trigger cap",
                            "input_schema": {},
                            "owner_principal_id": "system",
                            "default_role": "member",
                        },
                    ]
                }
            return {}

        async def close(self):
            return None

    with (
        patch.object(driver, "_query_database", new=AsyncMock(return_value=[{"node_id": "ok"}])),
        patch.object(driver, "_load_principal_from_db", side_effect=[member_caller, agent_persona]),
        patch.object(driver, "_intersect_principals", return_value=intersected),
        patch.object(driver, "_load_substrate_manifest", return_value={"description": "Sub"}),
        patch.object(driver, "introspect", new=AsyncMock(return_value={"actions": {}})),
        patch("substrate.workflow.drivers.dag_engine_driver.UdsClient", side_effect=FakeUdsClient),
    ):
        res = await driver.inspect_tool_catalog("ident_member", "ident_archimedes", include_denied=True)

    by_cp = {t["class_path"]: t for t in res["tools"]}
    assert by_cp["system.domain.introspect"]["cbac_status"] == "allowed"
    assert by_cp["http.gateway.launch"]["cbac_status"] == "denied"
    assert by_cp["http.gateway.launch"]["reason"] == "admin_role_required"
    assert by_cp["system.ui.launch"]["cbac_status"] == "denied"
    assert by_cp["household.calendar.list_events"]["cbac_status"] == "denied"
    assert by_cp["household.calendar.list_events"]["reason"] == "missing_caller_trigger_capability"


# ── Live Workflow Tests: Validation, CBAC, Arbitrary Depth, Simulator & Tool-Loop ─


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_live_system_domain_introspect_validation_cbac_and_lean_entities():
    # 1. Fail-closed [1004] input validation
    for bad_ctx in ({}, {"domain": ""}, {"domain": "../system"}, {"domain": "nonexistent_dom"}):
        with pytest.raises(RuntimeError, match=r"1004"):
            _trigger_live_as_edge("system.domain.introspect", bad_ctx, "principal_operator")

    # 2. Guest principal lacks capability
    with pytest.raises(RuntimeError, match=r"1003|lacks capability"):
        _trigger_live_as_edge("system.domain.introspect", {"domain": "legislation"}, "ident_edge_3f9fada1")

    # 3. http domain: admin sees http.gateway.{launch,stop}, member sees 0 (no admin leak)
    admin_http = _trigger_live_as_edge("system.domain.introspect", {"domain": "http"}, "principal_operator")["output"]["result"]
    member_http = _trigger_live_as_edge("system.domain.introspect", {"domain": "http"}, "ident_edge_82fb8096")["output"]["result"]
    assert {w["class_path"] for w in admin_http["workflows"]} == {"http.gateway.launch", "http.gateway.stop"}
    assert member_http["workflows"] == []
    assert admin_http["domain"]["is_substrate"] is False
    assert admin_http["domain"]["substrate_introspect_tool"] == ""
    assert member_http["domain"]["is_substrate"] is False
    assert member_http["domain"]["substrate_introspect_tool"] == ""

    # 3b. Substrate-backed domains expose is_substrate=True + substrate_introspect_tool,
    # while non-substrate domains (including identity where agent/member lack substrate caps) expose False/""
    for sub_dom in ("hypervisor", "workflow"):
        for pid in ("principal_operator", "ident_edge_82fb8096"):
            sub_res = _trigger_live_as_edge("system.domain.introspect", {"domain": sub_dom}, pid)["output"]["result"]
            assert sub_res["domain"]["is_substrate"] is True
            assert sub_res["domain"]["substrate_introspect_tool"] == f"{sub_dom}.introspect"

    for nonsub_dom in ("legislation", "http", "household", "identity"):
        nonsub_res = _trigger_live_as_edge("system.domain.introspect", {"domain": nonsub_dom}, "ident_edge_82fb8096")["output"]["result"]
        assert nonsub_res["domain"]["is_substrate"] is False
        assert nonsub_res["domain"]["substrate_introspect_tool"] == ""

    # 4. household domain: 15 ai_invokable workflows (gateway_launch=false) + 2 schema-backed Data Graph entities + 2 settings
    admin_hh = _trigger_live_as_edge("system.domain.introspect", {"domain": "household"}, "principal_operator")["output"]["result"]
    member_hh = _trigger_live_as_edge("system.domain.introspect", {"domain": "household"}, "ident_edge_82fb8096")["output"]["result"]
    assert member_hh["summary"]["workflow_count"] == 15
    assert "household.apps.gateway_launch" not in {w["class_path"] for w in member_hh["workflows"]}
    assert member_hh["summary"]["entity_count"] == 2
    assert {e["class_path"] for e in member_hh["entities"]} == {"household.calendar.event", "household.credits.card"}
    assert admin_hh["summary"]["setting_count"] == 2
    assert {s["class_path"] for s in admin_hh["settings"]} == {
        "household.calendar_board",
        "household.credit_presets",
    }
    assert member_hh["settings"] == []

    # 5. legislation domain: admin vs member (entities schemas + settings metadata without values)
    admin_leg = _trigger_live_as_edge("system.domain.introspect", {"domain": "legislation"}, "principal_operator")["output"]["result"]
    member_leg = _trigger_live_as_edge("system.domain.introspect", {"domain": "legislation"}, "ident_edge_82fb8096")["output"]["result"]
    assert {w["class_path"] for w in member_leg["workflows"]} == {
        "legislation.dashboard.list",
        "legislation.dashboard.detail",
        "legislation.dashboard.search",
        "legislation.dashboard.indicators",
        "legislation.dashboard.macro_history",
        "legislation.dashboard.outlays",
        "legislation.dashboard.alerts",
        "legislation.research.read_full_text",
        "legislation.member.list",
        "legislation.member.scorecard",
        "legislation.bill.votes",
    }
    assert {e["class_path"] for e in member_leg["entities"]} == {
        "legislation.bill",
        "legislation.rule",
        "legislation.indicator",
        "legislation.assessment",
        "legislation.alert",
        "legislation.member",
    }
    for ent in member_leg["entities"]:
        assert len(ent["schema_fields"]) > 0
        assert len(ent["embed_fields"]) > 0
        assert ent["record_count"] == 0
    for ent in admin_leg["entities"]:
        if ent["class_path"] == "legislation.alert":
            assert ent["record_count"] >= 0
        else:
            assert ent["record_count"] > 0
    assert admin_leg["summary"]["setting_count"] == 48
    for setting_meta in admin_leg["settings"]:
        assert "value" not in setting_meta
        assert "value_type" in setting_meta
    assert member_leg["settings"] == []

    # 6. Simulated agent tool_loop call marks gameserver.instance.{launch,stop,exec} as requires_approval
    sim_tool_loop = _uds_call(
        DATABASE_SOCK,
        "query",
        {
            "query": _trigger_live_introspect_sql_query(),
            "params": [
                "gameserver",
                "ident_edge_82fb8096",
                "member",
                json.dumps(["workflow.gameserver.*", "dispatch:workflow:trigger:gameserver.*"]),
                json.dumps([]),
                "cognition",
                "cognition.core.tool_loop",
                "primitive",
            ],
        },
    )["data"][0]
    gs_by_cp = {w["class_path"]: w["cbac_status"] for w in sim_tool_loop["workflows"]}
    assert gs_by_cp["gameserver.engine.search"] == "allowed"
    assert gs_by_cp["gameserver.instance.status"] == "allowed"
    assert gs_by_cp["gameserver.instance.launch"] == "requires_approval"
    assert gs_by_cp["gameserver.instance.stop"] == "requires_approval"
    assert gs_by_cp["gameserver.instance.exec"] == "requires_approval"


def _trigger_live_introspect_sql_query() -> str:
    wf_row = _uds_call(
        DATABASE_SOCK,
        "query",
        {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'system.domain.introspect';", "params": []},
    )["data"][0]
    wf_data = wf_row["data"] if isinstance(wf_row["data"], dict) else json.loads(wf_row["data"])
    return next(s["params"]["query"] for s in wf_data["steps"] if s["id"] == "introspect_domain_catalog")


@pytest.mark.skipif(not os.path.exists(DATABASE_SOCK), reason="Live database.sock not present")
def test_live_system_domain_introspect_arbitrary_classpath_depth_without_mutating_permanent_nodes():
    """Tightener #3: verifies 2, 4, and 5+ segment class_path matching against real PostgreSQL regex engine."""
    sql = _trigger_live_introspect_sql_query()
    uid = uuid.uuid4().hex[:8]
    # Test the exact CTE glob->regex SQL on 2-, 3-, 4-, and 5-segment paths cleanly using Postgres query
    # by testing both temporary workflow nodes (cleaned in finally) with system.domain.introspect.
    cps = [
        f"household.flat_{uid}",
        f"household.deep.l3.l4_{uid}",
        f"household.deep.l3.l4.l5_{uid}",
    ]
    created_ids = []
    try:
        for idx, cp in enumerate(cps):
            nid = f"wf_tmp_depth_{uid}_{idx}"
            created_ids.append(nid)
            _uds_call(
                DATABASE_SOCK,
                "execute",
                {
                    "query": """
                        INSERT INTO public.catalog_nodes (
                            node_id, class_path, parent_class_path, domain, tier, kind,
                            title, description, enabled, is_locked, owner_principal_id,
                            allowed_surfaces, input_schema, output_schema, data
                        ) VALUES (
                            $1::text, $2::text, 'household', 'household', 'primitive', 'workflow',
                            $3::text, 'Temp depth test', true, false, 'system',
                            ARRAY['uds','edge']::text[], '{}'::jsonb, '{}'::jsonb,
                            jsonb_build_object('tag', $4::text, 'category', 'deep', 'ai_invokable', true, 'default_role', 'member')
                        );
                    """,
                    "params": [nid, cp, f"Depth {idx} {uid}", f"t_{idx}_{uid}"],
                },
            )

        out = _uds_call(
            DATABASE_SOCK,
            "query",
            {
                "query": sql,
                "params": [
                    "household",
                    "ident_tester",
                    "member",
                    json.dumps([f"workflow.household.flat_{uid}", "dispatch:workflow:trigger:household.deep.*"]),
                    json.dumps([]),
                    "cognition",
                    "cognition.core.tool_loop",
                    "primitive",
                ],
            },
        )["data"][0]
        found_cps = {w["class_path"] for w in out["workflows"]}
        for cp in cps:
            assert cp in found_cps, f"Expected arbitrary depth path {cp} in {found_cps}"
    finally:
        for nid in created_ids:
            _uds_call(
                DATABASE_SOCK,
                "execute",
                {"query": "DELETE FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [nid]},
            )


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_live_prompt_simulator_dynamic_substrates_and_domains_plus_q3_parity():
    admin_res = _trigger_live_as_edge(
        "cognition.prompt.simulate",
        {
            "room_id": "room_public_58eee9",
            "persona_id": "ident_archimedes",
            "sample_message": "Which 119th Congress bills cover healthcare?",
        },
        "principal_operator",
    )["output"]["result"]

    member_res = _trigger_live_as_edge(
        "cognition.prompt.simulate",
        {
            "room_id": "room_public_58eee9",
            "persona_id": "ident_archimedes",
            "sample_message": "Which 119th Congress bills cover healthcare?",
        },
        "ident_edge_82fb8096",
    )["output"]["result"]

    for sim_res in (admin_res, member_res):
        inv = next(s for s in sim_res["sections"] if s["key"] == "operational_invariants")
        text = inv["content"]
        # Unified deduplicated Available Domains directory (zero Available Substrates duplicate header)
        assert "Available Substrates:" not in text
        assert text.count("Available Domains:") == 1
        doms_section = text.split("Available Domains:", 1)[1]
        for sub_dom in ("database", "hypervisor", "inference", "workflow"):
            assert f"- {sub_dom} [substrate]:" in doms_section
            assert f"- {sub_dom}:" not in doms_section
        assert doms_section.count("- workflow [substrate]:") == 1
        assert "- identity [substrate]:" not in doms_section
        assert "- nostr [substrate]:" not in doms_section
        assert "Manages containers, host telemetry, and node lifecycle" not in text

        for nonsub_dom in ("cognition", "gameserver", "household", "http", "identity", "legislation", "room", "system"):
            assert f"- {nonsub_dom}:" in doms_section
        assert "- node:" not in doms_section
        assert '{"tool_call": {"name": "system.domain.introspect", "arguments": {"domain": "<domain>"}}}' in text
        assert '{"tool_call": {"name": "<domain>.introspect", "arguments": {}}}' in text
        assert sim_res["budget"]["total_prompt_est_tokens"] < 1700

    # Q3 Parity: admin sees admin workflows allowed; member sees them denied
    admin_tools = {t["class_path"]: t["cbac_status"] for t in admin_res["tool_catalog"]["tools"] if t["source"] == "ai_invokable_workflow"}
    member_tools = {t["class_path"]: t["cbac_status"] for t in member_res["tool_catalog"]["tools"] if t["source"] == "ai_invokable_workflow"}

    for cp in ("system.domain.introspect", "legislation.dashboard.list", "legislation.dashboard.detail", "legislation.dashboard.search"):
        assert admin_tools[cp] == "allowed"
        assert member_tools[cp] == "allowed"

    for admin_only_cp in ("http.gateway.launch", "http.gateway.stop", "system.ui.launch"):
        assert admin_tools[admin_only_cp] == "allowed"
        assert member_tools[admin_only_cp] == "denied"


@pytest.mark.asyncio
@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
async def test_live_tool_loop_dispatch_system_domain_introspect_and_legislation_dashboard_list(monkeypatch):
    """End-to-end verification of exact _execute_substrate_tool dispatch used by cognition.core.tool_loop."""
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    driver = DagEngineDriver(db_socket_path=DATABASE_SOCK, ipc_dir="/tmp/flock_ipc")

    caller = await driver._load_principal_from_db("ident_edge_82fb8096", origin_surface="edge", hop_surface="edge")
    persona = await driver._load_principal_from_db("ident_archimedes", origin_surface="edge", hop_surface="edge")
    effective = driver._intersect_principals(caller, persona)

    # Register synthetic parent run mirroring cognition.core.tool_loop
    fake_parent_run_id = f"run_f3_tool_verify_{uuid.uuid4().hex[:8]}"
    driver._active_runs[fake_parent_run_id] = {
        "run_id": fake_parent_run_id,
        "workflow_id": "wf_tool_loop",
        "class_path": "cognition.core.tool_loop",
        "workflow_domain": "cognition",
        "workflow_tier": "primitive",
        "principal": caller,
        "principal_info": effective,
        "context": {},
    }
    try:
        intro_res = await driver._execute_substrate_tool(
            "system.domain.introspect",
            {"domain": "legislation"},
            principal_info=effective,
            run_id=fake_parent_run_id,
            step_id="execute_tool",
        )
        assert intro_res["status"] == "ok"
        assert intro_res["workflow"] == "system.domain.introspect"
        intro_out = intro_res["result"]["output"]["result"]
        assert {w["class_path"] for w in intro_out["workflows"]} == {
            "legislation.dashboard.list",
            "legislation.dashboard.detail",
            "legislation.dashboard.search",
            "legislation.dashboard.indicators",
            "legislation.dashboard.macro_history",
            "legislation.dashboard.outlays",
            "legislation.dashboard.alerts",
            "legislation.research.read_full_text",
            "legislation.member.list",
            "legislation.member.scorecard",
            "legislation.bill.votes",
        }
        assert intro_out["settings"] == []

        list_res = await driver._execute_substrate_tool(
            "legislation.dashboard.list",
            {"limit": 3, "offset": 0},
            principal_info=effective,
            run_id=fake_parent_run_id,
            step_id="execute_tool",
        )
        assert list_res["status"] == "ok"
        assert list_res["workflow"] == "legislation.dashboard.list"
        bills = list_res["result"]["output"]["result"]["bills"]
        assert isinstance(bills, list) and len(bills) == 3

        # Verify member cannot execute admin-only workflow through tool_loop either
        with pytest.raises(CapabilityDeniedException):
            await driver._execute_substrate_tool(
                "http.gateway.launch",
                {},
                principal_info=effective,
                run_id=fake_parent_run_id,
                step_id="execute_tool",
            )
    finally:
        driver._active_runs.pop(fake_parent_run_id, None)


# ── Zero-Default & init.sql Schema Export Checks ─────────────────────────────


def test_init_sql_batch_f3_zero_default_domain_introspection_and_grants():
    nodes = _load_init_nodes()

    assert "system.domain" in nodes and nodes["system.domain"]["kind"] == "class"
    assert "system.domain.introspect" in nodes
    sdi = nodes["system.domain.introspect"]
    assert sdi["kind"] == "workflow"
    assert sdi["domain"] == "system"
    assert sdi["parent_class_path"] == "system.domain"
    assert sdi["is_locked"] is True
    assert sdi["data"]["ai_invokable"] is True
    assert sdi["input_schema"]["required"] == ["domain"]
    assert list(sdi["input_schema"]["properties"].keys()) == ["domain"]

    # Tightener #1 & #3: Zero | default( filters across all 3 workflows + no hardcoded substrates fallback
    for cp in ("cognition.core.turn", "cognition.prompt.format", "system.domain.introspect"):
        raw = json.dumps(nodes[cp]["data"])
        assert "| default(" not in raw and "|default(" not in raw, f"{cp} must have zero | default("

    fmt_raw = json.dumps(nodes["cognition.prompt.format"]["data"])
    assert "Manages containers, host telemetry, and node lifecycle" not in fmt_raw
    assert "Available Substrates:" not in fmt_raw
    assert "Available Domains:" in fmt_raw
    assert "system.domain.introspect" in fmt_raw

    sdi_raw = json.dumps(sdi["data"])
    assert "is_substrate" in sdi_raw
    assert "substrate_introspect_tool" in sdi_raw

    for leg_cp in ("legislation.dashboard.list", "legislation.dashboard.detail", "legislation.dashboard.search"):
        assert nodes[leg_cp]["data"]["ai_invokable"] is True

    for role_cp in ("identity.role.member", "identity.role.agent"):
        caps = set(nodes[role_cp]["data"]["capabilities"])
        assert "workflow.system.domain.introspect" in caps
        assert "dispatch:workflow:trigger:system.domain.introspect" in caps

    guest_caps = set(nodes["identity.role.guest"]["data"]["capabilities"])
    assert "workflow.system.domain.introspect" not in guest_caps
    assert "dispatch:workflow:trigger:system.domain.introspect" not in guest_caps
