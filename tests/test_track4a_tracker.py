#!/usr/bin/env python3
"""Track 4 / Batch 4A (#83) Built-In Bug Reporting & Feature Request Tracker integration tests."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid

import pytest

from sdk.exceptions import CapabilityDeniedException, FlockError
from sdk.ipc.client import UdsClient


def _unwrap_wf(res: dict) -> dict:
    data = res.get("data") if isinstance(res, dict) else {}
    if isinstance(data, dict) and data.get("declarative_output") is not None:
        return data["declarative_output"]
    out = data.get("output") if isinstance(data, dict) else {}
    if isinstance(out, dict):
        if out.get("declarative_output") is not None:
            return out["declarative_output"]
        if "result" in out and out["result"] is not None:
            return out["result"]
    return out if isinstance(out, dict) else {}


async def _load_role_caps(db: UdsClient) -> dict[str, list[str]]:
    roles: dict[str, list[str]] = {}
    for rn in ("guest", "member", "admin", "agent"):
        row = await db.call(
            "query_one",
            {
                "query": "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text;",
                "params": [f"identity.role.{rn}"],
            },
        )
        d = row["data"]["data"]
        if isinstance(d, str):
            d = json.loads(d)
        roles[rn] = list(d.get("capabilities") or [])
    return roles


async def _insert_temp_room(
    db: UdsClient,
    room_id: str,
    title: str,
    room_type: str,
    owner_principal_id: str,
) -> None:
    cp = f"room.{room_type}.{room_id}"
    ts = float(time.time())
    data_obj = {
        "name": title,
        "type": room_type,
        "invited": [],
        "metadata": {},
        "default_persona_id": "ident_robin",
    }
    await db.call(
        "execute",
        {
            "query": """
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled,
                is_locked, allowed_surfaces, input_schema, output_schema, data,
                created_at, updated_at
            ) VALUES (
                $1::text, $2::text, $3::text, 'room', 'room', 'user',
                $4::text, 'Temp Track 4A test room', $5::text, 1, true,
                false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, $6::jsonb,
                $7::double precision, $7::double precision
            )
            ON CONFLICT (class_path) DO UPDATE SET
                title = EXCLUDED.title,
                owner_principal_id = EXCLUDED.owner_principal_id,
                data = EXCLUDED.data,
                updated_at = EXCLUDED.updated_at;
            """,
            "params": [cp, f"room.{room_type}", room_id, title, owner_principal_id, json.dumps(data_obj), ts],
        },
    )


async def _cleanup_room(db: UdsClient, room_id: str) -> None:
    await db.call("execute", {"query": "DELETE FROM public.messages WHERE room_id = $1::text;", "params": [room_id]})
    await db.call(
        "execute",
        {"query": "DELETE FROM public.catalog_edges WHERE source_class_path = $1::text;", "params": [f"room.public.{room_id}"]},
    )
    await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [room_id]})


async def _run_wf(
    wf: UdsClient,
    workflow_id: str,
    principal: dict,
    context: dict,
    caller: str = "edge:test",
) -> dict:
    return await wf.call(
        "trigger_run",
        {
            "workflow_id": workflow_id,
            "caller": caller,
            "principal": principal,
            "context": context,
            "sync": True,
        },
    )


@pytest.mark.asyncio
async def test_track4a_catalog_roles_skill_and_bonus87() -> None:
    """Verify catalog contracts, locked T1 workflows, zero default/raw '?', role isolation, Wingman skill, and #87 rename."""
    db = UdsClient("/tmp/flock_ipc/database.sock")

    # 1. Sequences exist
    seq_rows = await db.call(
        "query",
        {
            "query": """
            SELECT sequence_name FROM information_schema.sequences
            WHERE sequence_schema = 'public' AND sequence_name IN ('tracker_inc_seq', 'tracker_feat_seq')
            ORDER BY sequence_name;
            """,
            "params": [],
        },
    )
    assert [r["sequence_name"] for r in seq_rows["data"]] == ["tracker_feat_seq", "tracker_inc_seq"]

    # 2. Catalog nodes & locked T1 primitive workflows
    expected_wfs = [
        "tracker.ticket.create",
        "tracker.ticket.list",
        "tracker.ticket.get",
        "tracker.ticket.search",
        "tracker.ticket.update",
        "tracker.command.bug",
        "tracker.command.feature",
    ]
    rows = await db.call(
        "query",
        {
            "query": """
            SELECT class_path, kind, domain, tier, is_locked, enabled, title, data
            FROM public.catalog_nodes
            WHERE class_path = ANY($1::text[])
            ORDER BY class_path;
            """,
            "params": [
                [
                    "tracker",
                    "tracker.ticket",
                    "tracker.command",
                    "ui.tracker.board",
                    "ui.tracker.list",
                    "ui.tracker.detail",
                    "docs.guide.tracker",
                    *expected_wfs,
                ]
            ],
        },
    )
    by_cp = {r["class_path"]: r for r in rows["data"]}
    assert set(expected_wfs).issubset(set(by_cp.keys()))
    assert "ui.tracker.board" not in by_cp
    for ucp, exp_title in (("ui.tracker.list", "Tracker Queue"), ("ui.tracker.detail", "Ticket Inspector")):
        assert by_cp[ucp]["kind"] == "ui_module"
        assert by_cp[ucp]["title"] == exp_title
        udata = by_cp[ucp]["data"] if isinstance(by_cp[ucp]["data"], dict) else json.loads(by_cp[ucp]["data"])
        assert udata.get("category") == "System & Operations"
    assert by_cp["docs.guide.tracker"]["kind"] == "entity"
    gdata = by_cp["docs.guide.tracker"]["data"]
    if isinstance(gdata, str):
        gdata = json.loads(gdata)
    assert gdata.get("ui_modules") == ["ui.tracker.list", "ui.tracker.detail"]

    for wcp in expected_wfs:
        row = by_cp[wcp]
        assert row["domain"] == "tracker"
        assert row["tier"] == "primitive"
        assert row["is_locked"] is True
        assert row["enabled"] is True
        raw_txt = json.dumps(row["data"])
        assert "| default(" not in raw_txt and "|default(" not in raw_txt
        data_obj = row["data"] if isinstance(row["data"], dict) else json.loads(row["data"])
        if wcp.startswith("tracker.command."):
            assert "command" in (data_obj.get("tags") or [])
        for step in data_obj.get("steps") or []:
            assert step.get("type") != "bus_publish"
            if isinstance(step.get("params"), dict) and "query" in step["params"]:
                assert "?" not in step["params"]["query"]

    # 3. Role isolation: member granted tracker workflows/UI, zero raw database/state.tracker
    roles = await _load_role_caps(db)
    assert "workflow.tracker.*" in roles["member"]
    assert "dispatch:workflow:trigger:tracker.*" in roles["member"]
    assert "ui.tracker.board" not in roles["member"]
    assert "ui.tracker.list" in roles["member"]
    assert "ui.tracker.detail" in roles["member"]
    for rname, rcaps in roles.items():
        if rname == "admin":
            continue
        assert "state.tracker.*" not in rcaps
        assert "database.query" not in rcaps
        assert "database.execute_returning" not in rcaps
        assert "workflow.tracker.*" not in roles["guest"]

    # 4. Wingman skill bullet present & positive-conditional
    sk = await db.call(
        "query_one",
        {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'cognition.skill.skill_flockv_wingman_guide';", "params": []},
    )
    sk_data = sk["data"]["data"] if isinstance(sk["data"]["data"], dict) else json.loads(sk["data"]["data"])
    assert "tracker.*" in (sk_data.get("tool_stems") or [])
    tracker_lines = [ln for ln in str(sk_data.get("instructions") or "").splitlines() if ln.startswith("- Issue & Feature Tracker:")]
    assert len(tracker_lines) == 1
    assert not re.search(r"\b(never|do not|don't|avoid)\b", tracker_lines[0], flags=re.IGNORECASE)

    # 5. Bonus #87 rename check
    topo_rows = await db.call(
        "query",
        {
            "query": "SELECT class_path, title, data FROM public.catalog_nodes WHERE class_path IN ('ui.system.topology_rings', 'system.topology.snapshot') ORDER BY class_path;",
            "params": [],
        },
    )
    topo_map = {r["class_path"]: r for r in topo_rows["data"]}
    assert topo_map["system.topology.snapshot"]["title"] == "3-Tier Substrate & Worker Topology Snapshot"
    assert topo_map["ui.system.topology_rings"]["title"] == "Substrate & Worker Topology"
    t_ui_data = topo_map["ui.system.topology_rings"]["data"]
    if isinstance(t_ui_data, str):
        t_ui_data = json.loads(t_ui_data)
    assert t_ui_data.get("title") == "Substrate & Worker Topology"


@pytest.mark.asyncio
async def test_track4a_lifecycle_redaction_rbac_search_and_slash_commands() -> None:
    """End-to-end test for ticket creation, scrubbing, Option 1A redaction/RBAC, search, /bug & /feature, and /help."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    roles = await _load_role_caps(db)

    admin_p = {"principal_id": "principal_admin", "role_id": "admin", "capabilities": roles["admin"]}
    member_a = {"principal_id": "principal_member", "role_id": "member", "capabilities": roles["member"]}
    member_b = {"principal_id": "principal_t4a_other", "role_id": "member", "capabilities": roles["member"]}
    guest_p = {"principal_id": "guest", "role_id": "guest", "capabilities": roles["guest"]}

    created_keys: list[str] = []
    temp_room = f"room_t4a_{uuid.uuid4().hex[:8]}"
    await _insert_temp_room(db, temp_room, "Track 4A Slash Room", "public", "principal_member")

    try:
        # 1. Guest denied [1003] on all tracker.* workflows
        for wf_id, ctx in [
            ("tracker.ticket.create", {"ticket_type": "bug", "severity": "medium", "component": "portal", "title": "x", "description": "y", "source_surface": "portal"}),
            ("tracker.ticket.list", {}),
            ("tracker.ticket.get", {"ticket_key": "INC-0001"}),
            ("tracker.ticket.search", {"query": "blank"}),
            ("tracker.ticket.update", {"ticket_key": "INC-0001", "comment": "hi"}),
        ]:
            with pytest.raises(CapabilityDeniedException):
                await _run_wf(wf, wf_id, guest_p, ctx)

        # 2. Strict zero-default [1004] rejection on tracker.ticket.create
        with pytest.raises(FlockError, match=r"\[1004\].*severity"):
            await _run_wf(
                wf,
                "tracker.ticket.create",
                member_a,
                {"ticket_type": "bug", "component": "portal", "title": "Missing severity", "description": "Details", "source_surface": "portal"},
            )
        with pytest.raises(FlockError, match=r"\[1004\].*ticket_type"):
            await _run_wf(
                wf,
                "tracker.ticket.create",
                member_a,
                {"ticket_type": "invalid", "severity": "low", "component": "portal", "title": "Bad type", "description": "Details", "source_surface": "portal"},
            )

        # 3. Create bug INC-#### with secret-containing text & context_snapshot; verify scrubbing + Option 1A redaction
        secret_ctx = {
            "workspace_tab": "Rooms",
            "user_role": "member",
            "recent_errors": [
                {
                    "source": "edge",
                    "endpoint": "room/public/post",
                    "status": 500,
                    "message": "Bearer secret_tok_9999 nsec1aaaaaaaaaaaaaaaaaaaaaaaaaaaa FLOCK_EDGE_SECRET=s3cr3t",
                }
            ],
        }
        res_inc = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.create",
                member_a,
                {
                    "ticket_type": "bug",
                    "severity": "high",
                    "component": "portal",
                    "title": "Portal freeze password=mysecretpw",
                    "description": "Hit postgres://user1:pass1@localhost/db while saving room\n-----BEGIN PRIVATE KEY-----\nMIIE_RAW_KEY\n-----END PRIVATE KEY-----",
                    "source_surface": "portal",
                    "source_room_id": temp_room,
                    "context_snapshot": secret_ctx,
                },
            )
        )
        inc_key = res_inc["ticket_key"]
        created_keys.append(inc_key)
        assert inc_key.startswith("INC-")
        t_inc = res_inc["ticket"]
        assert t_inc["status"] == "open"
        assert t_inc["ai_triage_status"] == "none"
        assert t_inc["rca_summary"] == ""
        assert t_inc["enhancement_plan"] == ""
        assert "mysecretpw" not in t_inc["title"]
        assert "user1:pass1" not in t_inc["description"]
        assert "MIIE_RAW_KEY" not in t_inc["description"]
        assert "secret_tok_9999" not in json.dumps(t_inc["context_snapshot"])
        assert "s3cr3t" not in json.dumps(t_inc["context_snapshot"])

        # Option 1A context_snapshot visibility: reporter sees context, other member sees redacted, admin sees full
        get_reporter = _unwrap_wf(await _run_wf(wf, "tracker.ticket.get", member_a, {"ticket_key": inc_key}))
        assert get_reporter["context_redacted"] is False
        assert "context_snapshot" in get_reporter["ticket"]

        get_other = _unwrap_wf(await _run_wf(wf, "tracker.ticket.get", member_b, {"ticket_key": inc_key}))
        assert get_other["context_redacted"] is True
        assert "context_snapshot" not in get_other["ticket"]

        get_admin = _unwrap_wf(await _run_wf(wf, "tracker.ticket.get", admin_p, {"ticket_key": inc_key}))
        assert get_admin["context_redacted"] is False
        assert "context_snapshot" in get_admin["ticket"]

        # List & Search also redact for member_b
        list_other = _unwrap_wf(await _run_wf(wf, "tracker.ticket.list", member_b, {"ticket_type": "bug", "limit": 20, "offset": 0}))
        matched_other = next(t for t in list_other["tickets"] if t["ticket_key"] == inc_key)
        assert matched_other["context_redacted"] is True
        assert "context_snapshot" not in matched_other

        search_other = _unwrap_wf(await _run_wf(wf, "tracker.ticket.search", member_b, {"query": inc_key, "limit": 10}))
        assert search_other["count"] >= 1
        assert search_other["tickets"][0]["ticket_key"] == inc_key
        assert "context_snapshot" not in search_other["tickets"][0]

        # 4. Option 1A Update RBAC
        # Reporter can append comment
        upd_cmt = _unwrap_wf(
            await _run_wf(wf, "tracker.ticket.update", member_a, {"ticket_key": inc_key, "comment": "Happens after tab reload."})
        )
        assert len(upd_cmt["ticket"]["comments"]) == 1
        assert upd_cmt["ticket"]["comments"][0]["body"] == "Happens after tab reload."

        # Another non-reporter member cannot comment or modify triage fields
        with pytest.raises(FlockError, match=r"\[1003\]"):
            await _run_wf(wf, "tracker.ticket.update", member_b, {"ticket_key": inc_key, "comment": "Unauthorized comment"})
        with pytest.raises(FlockError, match=r"\[1003\]"):
            await _run_wf(wf, "tracker.ticket.update", member_a, {"ticket_key": inc_key, "status": "resolved"})

        # Admin can triage & populate RCA/enhancement_plan/ai_triage_status
        upd_admin = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.update",
                admin_p,
                {
                    "ticket_key": inc_key,
                    "status": "triaging",
                    "ai_triage_status": "completed",
                    "triage_notes": "Confirmed edge timeout on large payload.",
                    "rca_summary": "Root cause isolated in portal state sync.",
                    "enhancement_plan": "Batch refresh requests with debounce.",
                },
            )
        )
        assert upd_admin["ticket"]["status"] == "triaging"
        assert upd_admin["ticket"]["ai_triage_status"] == "completed"
        assert upd_admin["ticket"]["rca_summary"] == "Root cause isolated in portal state sync."
        assert upd_admin["ticket"]["enhancement_plan"] == "Batch refresh requests with debounce."
        assert len(upd_admin["ticket"]["comments"]) == 1

        # Unknown ticket_key -> [1004]
        with pytest.raises(FlockError, match=r"\[1004\].*not found"):
            await _run_wf(wf, "tracker.ticket.get", member_a, {"ticket_key": "INC-999999"})

        # 5. Slash commands /bug and /feature via room.orchestration.turn (Option 2A)
        msg_empty = f"msg_t4a_empty_{uuid.uuid4().hex[:8]}"
        await db.call(
            "execute",
            {
                "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', '/bug', 'principal_member', '{\"command_status\":\"pending\"}'::jsonb, $3::double precision);",
                "params": [msg_empty, temp_room, time.time()],
            },
        )
        await _run_wf(
            wf,
            "room.orchestration.turn",
            member_a,
            {"room_id": temp_room, "message_id": msg_empty, "content": "/bug", "author_principal_id": "principal_member"},
            caller="uds:test",
        )
        row_empty = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [msg_empty]})
        meta_empty = row_empty["data"]["metadata"]
        if isinstance(meta_empty, str):
            meta_empty = json.loads(meta_empty)
        assert meta_empty.get("command_status") == "failed"
        assert "Usage: /bug" in str(meta_empty.get("command_error") or "")

        # Valid /bug [critical] [wingman] Title | Detailed description
        msg_bug = f"msg_t4a_bug_{uuid.uuid4().hex[:8]}"
        await db.call(
            "execute",
            {
                "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', $3::text, 'principal_member', '{\"command_status\":\"pending\"}'::jsonb, $4::double precision);",
                "params": [msg_bug, temp_room, "/bug [critical] [wingman] Stream stops early | Occurs when prompt exceeds 8k", time.time()],
            },
        )
        await _run_wf(
            wf,
            "room.orchestration.turn",
            member_a,
            {
                "room_id": temp_room,
                "message_id": msg_bug,
                "content": "/bug [critical] [wingman] Stream stops early | Occurs when prompt exceeds 8k",
                "author_principal_id": "principal_member",
                "workspace_context": {"workspace_tab": "Rooms & Chat", "open_modules": [{"class_path": "ui.room.wingman"}]},
            },
            caller="uds:test",
        )
        row_bug = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [msg_bug]})
        meta_bug = row_bug["data"]["metadata"]
        if isinstance(meta_bug, str):
            meta_bug = json.loads(meta_bug)
        assert meta_bug.get("command_status") == "completed"
        card_bug = meta_bug.get("command_result")
        assert isinstance(card_bug, dict) and card_bug.get("type") == "tracker_ticket_card"
        assert card_bug.get("severity") == "critical"
        assert card_bug.get("component") == "wingman"
        assert card_bug.get("title") == "Stream stops early"
        created_keys.append(card_bug["ticket_key"])

        # Valid /feature without bracket tags -> severity='medium', component inferred from workspace_context='workflows'
        msg_feat = f"msg_t4a_feat_{uuid.uuid4().hex[:8]}"
        await db.call(
            "execute",
            {
                "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', '/feature Add JSON export button', 'principal_member', '{\"command_status\":\"pending\"}'::jsonb, $3::double precision);",
                "params": [msg_feat, temp_room, time.time()],
            },
        )
        await _run_wf(
            wf,
            "room.orchestration.turn",
            member_a,
            {
                "room_id": temp_room,
                "message_id": msg_feat,
                "content": "/feature Add JSON export button",
                "author_principal_id": "principal_member",
                "workspace_context": {
                    "workspace_tab": "Workflow Studio",
                    "open_modules": [{"class_path": "ui.workflow.dag_canvas", "slot": "center"}, {"class_path": "ui.room.wingman", "slot": "right"}],
                    "active_room": {"room_id": temp_room, "type": "sanctuary"},
                    "source_panel": "chat",
                },
            },
            caller="uds:test",
        )
        row_feat = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [msg_feat]})
        meta_feat = row_feat["data"]["metadata"]
        if isinstance(meta_feat, str):
            meta_feat = json.loads(meta_feat)
        assert meta_feat.get("command_status") == "completed"
        card_feat = meta_feat.get("command_result")
        assert isinstance(card_feat, dict) and card_feat.get("type") == "tracker_ticket_card"
        assert card_feat["ticket_key"].startswith("FEAT-")
        assert card_feat.get("ticket_type") == "feature"
        assert card_feat.get("severity") == "medium"
        assert card_feat.get("component") == "workflows"
        created_keys.append(card_feat["ticket_key"])

        # 5b. Rooms & Chat with docked Wingman + Sanctuary room must infer 'rooms' (not 'wingman'), and truncate long summary on word boundary
        long_summary = (
            "typing / brings up the filtered command list inside the chat composer bar "
            "whenever multiple system workflows match and the user presses downpastthebottomedgeofthedialog"
        )
        msg_rooms_long = f"msg_t4a_rlong_{uuid.uuid4().hex[:8]}"
        await db.call(
            "execute",
            {
                "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', $3::text, 'principal_member', '{\"command_status\":\"pending\"}'::jsonb, $4::double precision);",
                "params": [msg_rooms_long, temp_room, f"/bug {long_summary}", time.time()],
            },
        )
        await _run_wf(
            wf,
            "room.orchestration.turn",
            member_a,
            {
                "room_id": temp_room,
                "message_id": msg_rooms_long,
                "content": f"/bug {long_summary}",
                "author_principal_id": "principal_member",
                "workspace_context": {
                    "workspace_tab": "💬 Rooms & Chat",
                    "open_modules": [
                        {"class_path": "ui.room.list", "slot": "left"},
                        {"class_path": "ui.room.chat", "slot": "center"},
                        {"class_path": "ui.room.wingman", "slot": "right"},
                    ],
                    "active_room": {"room_id": temp_room, "type": "sanctuary"},
                    "source_panel": "chat",
                },
            },
            caller="uds:test",
        )
        row_rl = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [msg_rooms_long]})
        meta_rl = row_rl["data"]["metadata"]
        if isinstance(meta_rl, str):
            meta_rl = json.loads(meta_rl)
        assert meta_rl.get("command_status") == "completed"
        card_rl = meta_rl.get("command_result")
        assert card_rl.get("component") == "rooms"
        assert card_rl["title"].endswith("...")
        assert len(card_rl["title"]) <= 140
        assert not card_rl["title"].endswith("the user...") or card_rl["description"] == long_summary
        assert "downpastthebottom" not in card_rl["title"]
        assert card_rl["description"] == long_summary
        created_keys.append(card_rl["ticket_key"])

        # 5c. Batch 4B Precedence: Wingman docked on active tab inherits workspace_tab/center component ('rooms'), while source_surface stays 'wingman'; standalone Wingman falls back to 'wingman'
        msg_wm = f"msg_t4a_wm_{uuid.uuid4().hex[:8]}"
        await db.call(
            "execute",
            {
                "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', '/bug Wingman on Rooms tab report', 'principal_member', '{\"command_status\":\"pending\"}'::jsonb, $3::double precision);",
                "params": [msg_wm, temp_room, time.time()],
            },
        )
        await _run_wf(
            wf,
            "room.orchestration.turn",
            member_a,
            {
                "room_id": temp_room,
                "message_id": msg_wm,
                "content": "/bug Wingman on Rooms tab report",
                "author_principal_id": "principal_member",
                "workspace_context": {
                    "workspace_tab": "💬 Rooms & Chat",
                    "open_modules": [{"class_path": "ui.room.chat", "slot": "center"}, {"class_path": "ui.room.wingman", "slot": "right"}],
                    "source_panel": "wingman",
                },
            },
            caller="uds:test",
        )
        row_wm = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [msg_wm]})
        meta_wm = row_wm["data"]["metadata"]
        if isinstance(meta_wm, str):
            meta_wm = json.loads(meta_wm)
        card_wm = meta_wm.get("command_result")
        assert card_wm.get("component") == "rooms"
        assert card_wm.get("source_surface") == "wingman"
        created_keys.append(card_wm["ticket_key"])

        msg_wm2 = f"msg_t4a_wm2_{uuid.uuid4().hex[:8]}"
        await db.call(
            "execute",
            {
                "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', '/bug Standalone wingman report', 'principal_member', '{\"command_status\":\"pending\"}'::jsonb, $3::double precision);",
                "params": [msg_wm2, temp_room, time.time()],
            },
        )
        await _run_wf(
            wf,
            "room.orchestration.turn",
            member_a,
            {
                "room_id": temp_room,
                "message_id": msg_wm2,
                "content": "/bug Standalone wingman report",
                "author_principal_id": "principal_member",
                "workspace_context": {
                    "workspace_tab": "Default",
                    "open_modules": [{"class_path": "ui.room.wingman", "slot": "center"}],
                    "source_panel": "wingman",
                },
            },
            caller="uds:test",
        )
        row_wm2 = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [msg_wm2]})
        meta_wm2 = row_wm2["data"]["metadata"]
        if isinstance(meta_wm2, str):
            meta_wm2 = json.loads(meta_wm2)
        card_wm2 = meta_wm2.get("command_result")
        assert card_wm2.get("component") == "wingman"
        assert card_wm2.get("source_surface") == "wingman"
        created_keys.append(card_wm2["ticket_key"])

        # 6. docs.help.guide includes /bug, /feature, and docs.guide.tracker
        help_res = _unwrap_wf(
            await _run_wf(
                wf,
                "docs.help.guide",
                member_a,
                {"query": "bug report tracker", "workspace_context": {"open_modules": [{"class_path": "ui.tracker.detail"}]}},
            )
        )
        cmd_tags = [c.get("tag") for c in (help_res.get("available_commands") or [])]
        assert "bug" in cmd_tags and "feature" in cmd_tags
        guide_ids = [g.get("guide_id") for g in (help_res.get("matched_guides") or [])]
        assert "tracker_board" in guide_ids
    finally:
        await db.call(
            "execute",
            {
                "query": "DELETE FROM public.data_records WHERE class_path = 'tracker.ticket' AND (external_key = ANY($1::text[]) OR COALESCE(data->>'source_room_id', '') = $2::text);",
                "params": [created_keys, temp_room],
            },
        )
        await _cleanup_room(db, temp_room)
        inc_max = await db.call(
            "query_one",
            {"query": "SELECT COALESCE(MAX((substring(external_key FROM '^INC-([0-9]+)$'))::int), 0) AS mx FROM public.data_records WHERE class_path = 'tracker.ticket';", "params": []},
        )
        feat_max = await db.call(
            "query_one",
            {"query": "SELECT COALESCE(MAX((substring(external_key FROM '^FEAT-([0-9]+)$'))::int), 0) AS mx FROM public.data_records WHERE class_path = 'tracker.ticket';", "params": []},
        )
        inc_n = int(inc_max["data"]["mx"])
        feat_n = int(feat_max["data"]["mx"])
        # Sequence rewind needs UPDATE on the sequence, which `flock_app` intentionally lacks (USAGE, SELECT only).
        # Run it through the schema-owner test connection instead of widening runtime grants.
        from tests.test_batch9a_pqc_tls_and_pack_seal import _owner_db_exec_async

        await _owner_db_exec_async(f"SELECT setval('public.tracker_inc_seq', {max(1, inc_n)}, {'true' if inc_n > 0 else 'false'});", None)
        await _owner_db_exec_async(f"SELECT setval('public.tracker_feat_seq', {max(1, feat_n)}, {'true' if feat_n > 0 else 'false'});", None)
