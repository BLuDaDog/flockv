#!/usr/bin/env python3
"""Track 2 (#91 Pinned Messages, #92 Room Favorites + Search, #86 Wingman Screen-Aware Help) tests."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from pathlib import Path

import pytest

from cli.release_deploy import EXCLUDED_INIT_TABLES
from sdk.exceptions import CapabilityDeniedException, FlockError, InvalidParamsError
from sdk.ipc.client import UdsClient

REPO_ROOT = Path(__file__).resolve().parent.parent
DDL_PATH = REPO_ROOT / "substrate" / "database" / "schema" / "schema_ddl.sql"
INIT_SQL_PATH = REPO_ROOT / "substrate" / "database" / "schema" / "init.sql"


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
    for rn in ("guest", "member", "admin"):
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
    metadata: dict | None = None,
    invited: list[str] | None = None,
    created_at: float | None = None,
) -> None:
    cp = f"room.{room_type}.{room_id}"
    parent_cp = f"room.{room_type}"
    ts = float(created_at if created_at is not None else time.time())
    data_obj = {
        "name": title,
        "type": room_type,
        "invited": invited or [],
        "metadata": metadata or {},
        "default_persona_id": "principal_operator",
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
                $4::text, 'Temp Track 2 test room', $5::text, 1, true,
                false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, $6::jsonb,
                $7::double precision, $7::double precision
            )
            ON CONFLICT (class_path) DO UPDATE SET
                title = EXCLUDED.title,
                owner_principal_id = EXCLUDED.owner_principal_id,
                data = EXCLUDED.data,
                updated_at = EXCLUDED.updated_at;
            """,
            "params": [cp, parent_cp, room_id, title, owner_principal_id, json.dumps(data_obj), ts],
        },
    )


def test_91_pin_unpin_authz_cross_room_and_beyond_80_history():
    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)

        tag = uuid.uuid4().hex[:8]
        room_a = f"room_t2_a_{tag}"
        room_b = f"room_t2_b_{tag}"
        owner_id = f"ident_t2_owner_{tag}"
        mod_id = f"ident_t2_mod_{tag}"
        other_member_id = f"ident_t2_mem_{tag}"
        guest_id = f"ident_t2_guest_{tag}"

        guest_p = {"principal_id": guest_id, "role_id": "guest", "display_name": "Guest", "capabilities": roles["guest"]}
        member_p = {"principal_id": other_member_id, "role_id": "member", "display_name": "Member", "capabilities": roles["member"]}
        owner_p = {"principal_id": owner_id, "role_id": "member", "display_name": "Owner", "capabilities": roles["member"]}
        mod_p = {"principal_id": mod_id, "role_id": "member", "display_name": "Moderator", "capabilities": roles["member"]}
        admin_p = {"principal_id": "principal_operator", "role_id": "admin", "display_name": "Admin", "capabilities": roles["admin"]}

        created_msgs: list[str] = []
        await _insert_temp_room(db, room_a, f"T2 Room A {tag}", "public", owner_id, metadata={"room_roles": {mod_id: "moderator"}})
        await _insert_temp_room(db, room_b, f"T2 Room B {tag}", "public", owner_id)

        try:
            base_ts = time.time() - 500.0
            for idx in range(85):
                mid = f"msg_t2_{tag}_{idx:03d}"
                created_msgs.append(mid)
                await db.call(
                    "execute",
                    {
                        "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', $3::text, $4::text, '{}'::jsonb, $5::double precision);",
                        "params": [mid, room_a, f"Message #{idx}", owner_id, base_ts + idx],
                    },
                )
            msg_oldest = created_msgs[0]
            msg_other_room = f"msg_t2_{tag}_other"
            created_msgs.append(msg_other_room)
            await db.call(
                "execute",
                {
                    "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', 'Room B message', $3::text, '{}'::jsonb, $4::double precision);",
                    "params": [msg_other_room, room_b, owner_id, base_ts + 1],
                },
            )

            # Empty pin contract + can_pin checks
            h_guest = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.public.history", "caller": "edge:test", "principal": guest_p, "context": {"room_id": room_a}}))
            assert h_guest["pinned_messages"] == []
            assert isinstance(h_guest["pinned_messages"], list)
            assert h_guest["can_pin"] is False

            h_member = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.public.history", "caller": "edge:test", "principal": member_p, "context": {"room_id": room_a}}))
            assert h_member["can_pin"] is False

            for priv_p in (owner_p, mod_p, admin_p):
                h_priv = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.public.history", "caller": "edge:test", "principal": priv_p, "context": {"room_id": room_a}}))
                assert h_priv["can_pin"] is True

            # Unauthorized pin / unpin rejected
            for bad_p in (guest_p, member_p):
                with pytest.raises((CapabilityDeniedException, FlockError)) as exc_p:
                    await wf.call("trigger_run", {"workflow_id": "room.message.pin", "caller": "edge:test", "principal": bad_p, "context": {"room_id": room_a, "message_id": msg_oldest}})
                assert any(code in str(exc_p.value) for code in ("[1003]", "[2000]"))
                with pytest.raises((CapabilityDeniedException, FlockError)) as exc_u:
                    await wf.call("trigger_run", {"workflow_id": "room.message.unpin", "caller": "edge:test", "principal": bad_p, "context": {"room_id": room_a, "message_id": msg_oldest}})
                assert any(code in str(exc_u.value) for code in ("[1003]", "[2000]"))

            # Cross-room IDOR rejected [1004]
            with pytest.raises((InvalidParamsError, FlockError)) as exc_idor:
                await wf.call("trigger_run", {"workflow_id": "room.message.pin", "caller": "edge:test", "principal": admin_p, "context": {"room_id": room_a, "message_id": msg_other_room}})
            assert "1004" in str(exc_idor.value) or "does not belong" in str(exc_idor.value)

            # Owner, moderator, and admin can pin & unpin; oldest msg survives >80-message window in pinned_messages
            res_own = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.message.pin", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_a, "message_id": msg_oldest}}))
            assert res_own["ok"] is True and res_own["pinned"] is True

            res_mod_un = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.message.unpin", "caller": "edge:test", "principal": mod_p, "context": {"room_id": room_a, "message_id": msg_oldest}}))
            assert res_mod_un["ok"] is True and res_mod_un["pinned"] is False

            res_adm_pin = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.message.pin", "caller": "edge:test", "principal": admin_p, "context": {"room_id": room_a, "message_id": msg_oldest}}))
            assert res_adm_pin["ok"] is True and res_adm_pin["pinned"] is True

            h_after = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.public.history", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_a}}))
            window_ids = {m["message_id"] for m in h_after["messages"]}
            assert len(h_after["messages"]) <= 80
            assert msg_oldest not in window_ids
            pinned_ids = [m["message_id"] for m in h_after["pinned_messages"]]
            assert msg_oldest in pinned_ids
            assert h_after["pinned_messages"][0]["pinned_by"] == "principal_operator"
            assert h_after["pinned_messages"][0]["pinned_at"] is not None

            # Verify ROOM_PINS_UPDATED bus_publish step exists in pin/unpin workflows
            for cp in ("room.message.pin", "room.message.unpin"):
                wf_row = await db.call("query_one", {"query": "SELECT data->'steps' AS steps FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [cp]})
                bus_steps = [s for s in wf_row["data"]["steps"] if s.get("type") == "bus_publish"]
                assert bus_steps and bus_steps[0]["channel"] == "room:{{ run.context.room_id }}:stream"
                assert bus_steps[0]["message"]["type"] == "ROOM_PINS_UPDATED"
        finally:
            await db.call("execute", {"query": "DELETE FROM public.messages WHERE room_id = ANY($1::text[]);", "params": [[room_a, room_b]]})
            await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE node_id = ANY($1::text[]);", "params": [[room_a, room_b]]})

    asyncio.run(_run())


def test_92_room_favorites_toggle_authz_sorting_and_init_exclusion():
    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)

        tag = uuid.uuid4().hex[:8]
        fav_user = f"ident_t2_fav_{tag}"
        owner_id = f"ident_t2_privowner_{tag}"
        room_1 = f"room_t2_pub1_{tag}"
        room_2 = f"room_t2_pub2_{tag}"
        room_priv = f"room_t2_priv_{tag}"

        guest_p = {"principal_id": f"ident_t2_g_{tag}", "role_id": "guest", "display_name": "Guest", "capabilities": roles["guest"]}
        member_p = {"principal_id": fav_user, "role_id": "member", "display_name": "Member", "capabilities": roles["member"]}

        base_ts = time.time() - 50.0
        await _insert_temp_room(db, room_2, f"AAA Unstarred Newer {tag}", "public", owner_id, created_at=base_ts + 20.0)
        await _insert_temp_room(db, room_1, f"ZZZ Starred Older {tag}", "public", owner_id, created_at=base_ts)
        await _insert_temp_room(db, room_priv, f"Secret Room {tag}", "private", owner_id, invited=[owner_id], created_at=base_ts + 30.0)

        try:
            # Guest cannot favorite
            with pytest.raises((CapabilityDeniedException, FlockError)) as exc_fg:
                await wf.call("trigger_run", {"workflow_id": "room.favorite.toggle", "caller": "edge:test", "principal": guest_p, "context": {"room_id": room_1, "starred": True}})
            assert any(code in str(exc_fg.value) for code in ("[1003]", "[2000]"))

            # Non-invited member cannot favorite private room
            with pytest.raises((CapabilityDeniedException, FlockError)) as exc_fp:
                await wf.call("trigger_run", {"workflow_id": "room.favorite.toggle", "caller": "edge:test", "principal": member_p, "context": {"room_id": room_priv, "starred": True}})
            assert "[1003]" in str(exc_fp.value)

            # Missing explicit starred parameter fails closed
            with pytest.raises((InvalidParamsError, Exception)):
                await wf.call("trigger_run", {"workflow_id": "room.favorite.toggle", "caller": "edge:test", "principal": member_p, "context": {"room_id": room_1}})

            # Idempotent star on room_1 (older) floats above unstarred room_2 (newer)
            for _ in range(2):
                res_on = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.favorite.toggle", "caller": "edge:test", "principal": member_p, "context": {"room_id": room_1, "starred": True}}))
                assert res_on["ok"] is True and res_on["is_starred"] is True

            lst_on = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.public.list", "caller": "edge:test", "principal": member_p, "context": {}}))
            pub_rooms = [r for r in lst_on["rooms"] if r["type"] == "public"]
            idx_1 = next(i for i, r in enumerate(pub_rooms) if r["room_id"] == room_1)
            idx_2 = next(i for i, r in enumerate(pub_rooms) if r["room_id"] == room_2)
            assert pub_rooms[idx_1]["is_starred"] is True
            assert pub_rooms[idx_2]["is_starred"] is False
            assert idx_1 < idx_2

            # Idempotent unstar returns is_starred == False
            for _ in range(2):
                res_off = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.favorite.toggle", "caller": "edge:test", "principal": member_p, "context": {"room_id": room_1, "starred": False}}))
                assert res_off["ok"] is True and res_off["is_starred"] is False

            lst_off = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.public.list", "caller": "edge:test", "principal": member_p, "context": {}}))
            r1_after = next(r for r in lst_off["rooms"] if r["room_id"] == room_1)
            assert r1_after["is_starred"] is False
        finally:
            await db.call("execute", {"query": "DELETE FROM public.room_favorites WHERE principal_id = $1::text;", "params": [fav_user]})
            await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE node_id = ANY($1::text[]);", "params": [[room_1, room_2, room_priv]]})

        assert "public.room_favorites" in EXCLUDED_INIT_TABLES
        init_text = INIT_SQL_PATH.read_text(encoding="utf-8")
        assert not re.search(r"^(?:COPY|INSERT\s+INTO)\s+public\.room_favorites\b", init_text, re.MULTILINE)

    asyncio.run(_run())


def test_86_wingman_help_command_context_injection_and_hygiene():
    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)

        tag = uuid.uuid4().hex[:8]
        guest_p = {"principal_id": f"ident_t2_hg_{tag}", "role_id": "guest", "display_name": "Help Guest", "capabilities": roles["guest"]}
        member_p = {"principal_id": f"ident_t2_hm_{tag}", "role_id": "member", "display_name": "Help Member", "capabilities": roles["member"]}
        admin_p = {"principal_id": "principal_operator", "role_id": "admin", "display_name": "Admin", "capabilities": roles["admin"]}

        # 1. Workflow Studio match (member)
        res_ws = _unwrap_wf(await wf.call("trigger_run", {
            "workflow_id": "docs.help.guide",
            "caller": "edge:test",
            "principal": member_p,
            "context": {
                "query": "",
                "workspace_context": {
                    "workspace_tab": "Workflow Studio",
                    "open_modules": [{"class_path": "ui.workflow.dag_canvas"}],
                    "active_workflow": {"class_path": "room.public.history", "selected_step_id": "format_history"},
                },
            },
        }))
        assert res_ws["kind"] == "wingman_help_card"
        assert res_ws["role"] == "member"
        assert res_ws["matched_guides"][0]["guide_id"] == "workflow_studio"
        assert 1 <= len(res_ws["matched_guides"]) <= 2
        assert 1 <= len(res_ws["quick_options"]) <= 3

        # 2. Keyword matching ("pin" and "pair")
        assert "available_commands" in res_ws and isinstance(res_ws["available_commands"], list)
        assert any(c.get("tag") == "help" and c.get("class_path") == "docs.help.guide" for c in res_ws["available_commands"])
        assert all(c.get("class_path") != "system.hypervisor.status" for c in res_ws["available_commands"])

        res_pin = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "docs.help.guide", "caller": "edge:test", "principal": member_p, "context": {"query": "pin"}}))
        assert any(g["guide_id"] == "rooms_and_chat" for g in res_pin["matched_guides"])

        res_pair = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "docs.help.guide", "caller": "edge:test", "principal": guest_p, "context": {"query": "pair"}}))
        assert res_pair["role"] == "guest"
        assert any(g["guide_id"] == "pairing_and_identity" for g in res_pair["matched_guides"])

        # 3. Guest role filtering excludes member/admin guides even on Workflow Studio context
        res_guest_ws = _unwrap_wf(await wf.call("trigger_run", {
            "workflow_id": "docs.help.guide",
            "caller": "edge:test",
            "principal": guest_p,
            "context": {
                "query": "",
                "workspace_context": {
                    "workspace_tab": "Workflow Studio",
                    "open_modules": [{"class_path": "ui.workflow.dag_canvas"}],
                },
            },
        }))
        assert res_guest_ws["role"] == "guest"
        guest_guide_ids = {g["guide_id"] for g in res_guest_ws["matched_guides"]}
        assert guest_guide_ids.isdisjoint({"workflow_studio", "cognition_and_skills", "system_and_ops"})

        # 4. /help slash command via room.orchestration.turn + cognition.core.turn dry runs
        room_h = f"room_t2_help_{tag}"
        slash_msg_id = f"msg_t2_help_{tag}"
        await _insert_temp_room(db, room_h, f"T2 Help Room {tag}", "public", "principal_operator")
        try:
            await db.call(
                "execute",
                {
                    "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', '/help', 'principal_operator', '{\"command_status\": \"pending\"}'::jsonb, $3::double precision);",
                    "params": [slash_msg_id, room_h, time.time()],
                },
            )
            await wf.call("trigger_run", {
                "workflow_id": "room.orchestration.turn",
                "caller": "uds:test",
                "principal": admin_p,
                "context": {
                    "room_id": room_h,
                    "message_id": slash_msg_id,
                    "content": "/help",
                    "author_principal_id": "principal_operator",
                    "workspace_context": {"workspace_tab": "Workflow Studio", "open_modules": [{"class_path": "ui.workflow.dag_canvas"}]},
                },
            })
            msg_row = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [slash_msg_id]})
            meta = msg_row["data"]["metadata"]
            if isinstance(meta, str):
                meta = json.loads(meta)
            assert meta.get("command_status") == "completed"
            assert isinstance(meta.get("command_result"), dict) and meta["command_result"].get("kind") == "wingman_help_card"

            dry_with = _unwrap_wf(await wf.call("trigger_run", {
                "workflow_id": "cognition.core.turn",
                "caller": "uds:test",
                "principal": admin_p,
                "context": {
                    "content": "Help me debug this step",
                    "room_id": room_h,
                    "room_type": "sanctuary",
                    "persona_id": "principal_operator",
                    "author_principal_id": "principal_operator",
                    "dry_run": True,
                    "workspace_context": {
                        "workspace_tab": "Workflow Studio",
                        "open_modules": [{"class_path": "ui.workflow.dag_canvas"}],
                        "active_workflow": {"class_path": "room.public.history", "selected_step_id": "format_history"},
                        "user_role": "admin",
                    },
                },
            }))
            fp_with = dry_with.get("formatted_prompt", "")
            assert "[SCREEN HELP REFERENCE]" in fp_with
            assert "[ACTIVE WORKSPACE CONTEXT]" in fp_with
            assert "[AVAILABLE SLASH COMMANDS]" in fp_with
            assert "/help (docs.help.guide)" in fp_with
            assert "system.hypervisor.status" not in fp_with
            assert len(fp_with.split("### Screen Guide:")) <= 3  # max 2 injected guides

            dry_public = _unwrap_wf(await wf.call("trigger_run", {
                "workflow_id": "cognition.core.turn",
                "caller": "uds:test",
                "principal": admin_p,
                "context": {
                    "content": "Regular public room chat message",
                    "room_id": room_h,
                    "room_type": "public",
                    "persona_id": "principal_operator",
                    "author_principal_id": "principal_operator",
                    "dry_run": True,
                    "workspace_context": {
                        "workspace_tab": "Rooms & Chat",
                        "open_modules": [{"class_path": "ui.room.chat"}],
                        "user_role": "admin",
                    },
                },
            }))
            fp_public = dry_public.get("formatted_prompt", "")
            assert "[SCREEN HELP REFERENCE]" not in fp_public
            assert "[ACTIVE WORKSPACE CONTEXT]" not in fp_public
            assert "[AVAILABLE SLASH COMMANDS]" not in fp_public

            dry_without = _unwrap_wf(await wf.call("trigger_run", {
                "workflow_id": "cognition.core.turn",
                "caller": "uds:test",
                "principal": admin_p,
                "context": {
                    "content": "Hello without workspace context",
                    "room_id": room_h,
                    "persona_id": "principal_operator",
                    "author_principal_id": "principal_operator",
                    "dry_run": True,
                },
            }))
            fp_without = dry_without.get("formatted_prompt", "")
            assert "[SCREEN HELP REFERENCE]" not in fp_without
            assert "[ACTIVE WORKSPACE CONTEXT]" not in fp_without
            assert "[AVAILABLE SLASH COMMANDS]" not in fp_without
            assert len(fp_without) > 20

            # Denied / unknown slash commands must mark user message metadata as failed & publish stream update
            for bad_cmd in ("/system.hypervisor.status", "/status"):
                bad_mid = f"msg_t2_bad_{uuid.uuid4().hex[:8]}"
                await db.call(
                    "execute",
                    {
                        "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', $3::text, 'principal_operator', '{\"command_status\": \"pending\"}'::jsonb, $4::double precision);",
                        "params": [bad_mid, room_h, bad_cmd, time.time()],
                    },
                )
                with pytest.raises((CapabilityDeniedException, FlockError)):
                    await wf.call(
                        "trigger_run",
                        {
                            "workflow_id": "room.orchestration.turn",
                            "caller": "uds:test",
                            "principal": admin_p,
                            "context": {
                                "room_id": room_h,
                                "message_id": bad_mid,
                                "content": bad_cmd,
                                "author_principal_id": "principal_operator",
                            },
                        },
                    )
                bad_row = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [bad_mid]})
                bad_meta = bad_row["data"]["metadata"]
                if isinstance(bad_meta, str):
                    bad_meta = json.loads(bad_meta)
                assert bad_meta.get("status") == "failed", f"{bad_cmd} status must flip from pending to failed"
                assert bad_meta.get("command_status") == "failed"
                assert "/help" in str(bad_meta.get("error") or "")

            turn_row = await db.call("query_one", {"query": "SELECT data->'steps' AS steps FROM public.catalog_nodes WHERE class_path = 'room.orchestration.turn';", "params": []})
            bcast_denied = next(s for s in turn_row["data"]["steps"] if s.get("id") == "broadcast_denied_slash")
            assert bcast_denied["type"] == "bus_publish"
            assert bcast_denied["channel"] == "room:{{ run.context.room_id }}:stream"
            assert bcast_denied["message"]["type"] == "COMMAND_STATUS"
            assert bcast_denied["message"]["status"] == "failed"
        finally:
            await db.call("execute", {"query": "DELETE FROM public.messages WHERE room_id = $1::text;", "params": [room_h]})
            await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [room_h]})

        # 5. Zero '| default(' Jinja filter regression across Track 2 workflows
        wf_cps = (
            "room.message.pin",
            "room.message.unpin",
            "room.favorite.toggle",
            "room.primitive.fetch_history",
            "room.public.history",
            "room.primitive.list_accessible",
            "room.orchestration.turn",
            "docs.help.guide",
            "cognition.core.turn",
            "cognition.prompt.format",
        )
        rows = await db.call(
            "query",
            {"query": "SELECT class_path, data::text AS data_txt FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);", "params": [list(wf_cps)]},
        )
        by_cp = {r["class_path"]: r["data_txt"] for r in rows["data"]}
        for cp in wf_cps:
            assert cp in by_cp
            assert "| default(" not in by_cp[cp], f"{cp} must not contain '| default('"

        # 6. schema_ddl.sql idempotency ordering check
        ddl_txt = DDL_PATH.read_text(encoding="utf-8")
        pos_alt_at = ddl_txt.find("ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS pinned_at")
        pos_alt_by = ddl_txt.find("ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS pinned_by")
        pos_idx_pin = ddl_txt.find("CREATE INDEX IF NOT EXISTS idx_messages_room_pinned")
        assert 0 < pos_alt_at < pos_idx_pin
        assert 0 < pos_alt_by < pos_idx_pin
        assert "CREATE TABLE IF NOT EXISTS public.room_favorites" in ddl_txt

    asyncio.run(_run())
