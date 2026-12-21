# SPDX-License-Identifier: Apache-2.0
"""Batch 3 End-to-End Test Suite: Rooms, Presence, Boot, Broadcast Mentions & Catalog Cleanup."""

from __future__ import annotations

import json
import os
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sdk.exceptions import FlockError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


IPC_DIR = os.environ.get("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")


def _unwrap_wf_result(res: dict[str, Any]) -> dict[str, Any]:
    data = res.get("data") if isinstance(res, dict) else {}
    if isinstance(data, dict):
        if data.get("declarative_output") is not None:
            return data["declarative_output"]
        out = data.get("output")
        if isinstance(out, dict):
            if out.get("declarative_output") is not None:
                return out["declarative_output"]
            if "result" in out and out["result"] is not None:
                return out["result"]
            return out
    return {}


async def _run_wf(
    wf: UdsClient,
    workflow_id: str,
    principal: dict[str, Any],
    context: dict[str, Any],
    caller: str = "http",
) -> dict[str, Any]:
    return await wf.call(
        "trigger_run",
        {
            "workflow_id": workflow_id,
            "caller": caller,
            "principal_id": principal["principal_id"],
            "principal": principal,
            "context": context,
            "sync": True,
        },
    )


def _is_wf_ok(res: dict[str, Any]) -> bool:
    top_ok = res.get("status") in ("ok", "completed")
    inner_st = (res.get("data") or {}).get("status") if isinstance(res.get("data"), dict) else None
    return bool(top_ok and inner_st in (None, "completed", "ok"))


async def _run_wf_expect_fail(
    wf: UdsClient,
    workflow_id: str,
    principal: dict[str, Any],
    context: dict[str, Any],
    caller: str = "http",
) -> None:
    try:
        res = await _run_wf(wf, workflow_id, principal, context, caller=caller)
    except FlockError:
        return
    inner_st = (res.get("data") or {}).get("status") if isinstance(res.get("data"), dict) else None
    assert (res.get("status") in ("error", "failed")) or (inner_st in ("error", "failed")), f"Expected {workflow_id} to fail, got {res}"


async def _load_role_caps(db: UdsClient) -> dict[str, list[str]]:
    roles: dict[str, list[str]] = {}
    for rn in ("guest", "member", "admin", "agent"):
        row = await db.call(
            "query_one",
            {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [f"identity.role.{rn}"]},
        )
        d = (row.get("data") or {}).get("data") or {}
        if isinstance(d, str):
            d = json.loads(d)
        roles[rn] = list(d.get("capabilities") or [])
    return roles


async def _create_test_user(db: UdsClient, uid: str, role: str = "member", display_name: str = "") -> str:
    pid = f"ident_test_b3_{uid}"
    cp = f"identity.user.{pid}"
    dname = display_name or f"TestUser_{uid}"
    await db.call(
        "execute",
        {
            "query": """
                INSERT INTO public.catalog_nodes (
                    node_id, kind, domain, class_path, parent_class_path, tier,
                    title, description, owner_principal_id, version_num,
                    enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
                ) VALUES (
                    $1::text, 'user', 'identity', $2::text, 'identity.user', 'primitive',
                    $3::text, 'Batch 3 ephemeral user', 'system', 1,
                    true, false, ARRAY['portal']::text[], '{}'::jsonb, '{}'::jsonb,
                    jsonb_build_object('principal_id', $1::text, 'role', $4::text, 'type', 'user', 'display_name', $3::text)
                )
                ON CONFLICT (class_path) DO NOTHING;
            """,
            "params": [pid, cp, dname, role],
        },
    )
    return pid


async def _create_test_room(
    db: UdsClient,
    room_id: str,
    room_type: str,
    owner_pid: str,
    *,
    invited: list[str] | None = None,
    room_roles: dict[str, str] | None = None,
    is_locked: bool = False,
    title: str = "",
) -> str:
    cp = f"room.{room_type}.{room_id}"
    data_obj = {
        "type": room_type,
        "invited": invited or [],
        "skills": [],
        "artifacts": [],
        "metadata": {
            "room_roles": room_roles or {},
            "muted": [],
            "banned": [],
            "mute_all": False,
        },
    }
    if room_type == "sanctuary":
        persona_row = await db.call(
            "query_one",
            {"query": "SELECT node_id FROM public.catalog_nodes WHERE kind = 'persona' ORDER BY node_id ASC LIMIT 1;", "params": []},
        )
        p_id = str((persona_row.get("data") or {}).get("node_id") or "")
        if p_id:
            data_obj["default_persona_id"] = p_id

    await db.call(
        "execute",
        {
            "query": """
                INSERT INTO public.catalog_nodes (
                    node_id, kind, domain, class_path, parent_class_path, tier,
                    title, description, owner_principal_id, version_num,
                    enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
                ) VALUES (
                    $1::text, 'room', 'room', $2::text, 'room', 'primitive',
                    $3::text, 'Batch 3 ephemeral room', $4::text, 1,
                    true, $5::boolean, ARRAY['portal']::text[], '{}'::jsonb, '{}'::jsonb,
                    $6::jsonb
                );
            """,
            "params": [room_id, cp, title or f"Room {room_id}", owner_pid, is_locked, json.dumps(data_obj)],
        },
    )
    return room_id


async def _cleanup_test_entities(db: UdsClient, room_ids: list[str], user_ids: list[str]) -> None:
    for rid in room_ids:
        try:
            await db.call(
                "execute",
                {"query": "UPDATE public.catalog_nodes SET is_locked = false WHERE kind = 'room' AND node_id = $1::text;", "params": [rid]},
            )
            await db.call("execute", {"query": "SELECT public.fn_delete_room_cascade($1::text);", "params": [rid]})
        except Exception:
            pass
    for uid in user_ids:
        try:
            await db.call("execute", {"query": "DELETE FROM public.room_memberships WHERE principal_id = $1::text;", "params": [uid]})
            await db.call("execute", {"query": "DELETE FROM public.room_membership_bootstrap WHERE principal_id = $1::text;", "params": [uid]})
            await db.call("execute", {"query": "DELETE FROM public.messages WHERE author_principal_id = $1::text;", "params": [uid]})
            await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE kind = 'user' AND node_id = $1::text;", "params": [uid]})
        except Exception:
            pass


@pytest.mark.asyncio
async def test_batch3_catalog_cleanup_and_default_room() -> None:
    db = UdsClient(DB_SOCK)
    try:
        rows_res = await db.call(
            "query",
            {
                "query": """
                    SELECT class_path, parent_class_path, domain
                    FROM public.catalog_nodes
                    WHERE class_path IN ('ui.cognition.engine_list', 'ui.cognition.engine_editor')
                    ORDER BY class_path;
                """,
                "params": [],
            },
        )
        rows = rows_res.get("data") if isinstance(rows_res.get("data"), list) else []
        assert len(rows) == 2
        for r in rows:
            assert r["parent_class_path"] == "cognition.engine"
            assert r["domain"] == "cognition"

        edges_res = await db.call(
            "query",
            {
                "query": """
                    SELECT source_class_path, target_class_path, rel_type
                    FROM public.catalog_edges
                    WHERE source_class_path = 'cognition.engine'
                      AND target_class_path IN ('ui.cognition.engine_list', 'ui.cognition.engine_editor')
                      AND rel_type = 'ui_module';
                """,
                "params": [],
            },
        )
        edges = edges_res.get("data") if isinstance(edges_res.get("data"), list) else []
        assert len(edges) == 2

        orphans = await db.call(
            "query",
            {
                "query": "SELECT class_path FROM public.catalog_nodes WHERE class_path IN ('ui', 'ui.cognition', 'system.setting');",
                "params": [],
            },
        )
        assert (orphans.get("data") or []) == []

        def_room = await db.call(
            "query_one",
            {
                "query": "SELECT kind, is_locked, data->>'value' AS val FROM public.catalog_nodes WHERE class_path = 'room.default_room';",
                "params": [],
            },
        )
        dr = def_room.get("data") or {}
        assert dr["kind"] == "setting"
        assert dr["is_locked"] is False
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_batch3_membership_bootstrap_idempotent_and_default_room() -> None:
    db = UdsClient(DB_SOCK)
    tag = uuid.uuid4().hex[:8]
    user_a = f"a_{tag}"
    user_b = f"b_{tag}"
    pub_room = f"room_b3_pub_{tag}"
    def_room = f"room_b3_def_{tag}"
    created_users: list[str] = []
    created_rooms: list[str] = []
    orig_def_row = await db.call(
        "query_one",
        {"query": "SELECT data->>'value' AS val FROM public.catalog_nodes WHERE class_path = 'room.default_room';", "params": []},
    )
    orig_def_val = str((orig_def_row.get("data") or {}).get("val") or "sanctuary")

    try:
        pid_a = await _create_test_user(db, user_a, role="member")
        created_users.append(pid_a)
        await _create_test_room(db, pub_room, "public", "principal_operator")
        created_rooms.append(pub_room)
        await _create_test_room(db, def_room, "public", "principal_operator")
        created_rooms.append(def_room)

        # First bootstrap joins existing non-banned public rooms once
        await db.call("execute", {"query": "SELECT public.fn_bootstrap_principal_rooms($1::text);", "params": [pid_a]})
        m1 = await db.call(
            "query_one",
            {"query": "SELECT 1 AS ok FROM public.room_memberships WHERE principal_id = $1::text AND room_id = $2::text;", "params": [pid_a, pub_room]},
        )
        assert (m1.get("data") or {}).get("ok") == 1

        # Simulate explicit leave, then re-run global migration -> must NOT re-join pub_room
        await db.call(
            "execute",
            {"query": "DELETE FROM public.room_memberships WHERE principal_id = $1::text AND room_id = $2::text;", "params": [pid_a, pub_room]},
        )
        await db.call("execute", {"query": "SELECT public.fn_migrate_room_memberships();", "params": []})
        m2 = await db.call(
            "query_one",
            {"query": "SELECT 1 AS ok FROM public.room_memberships WHERE principal_id = $1::text AND room_id = $2::text;", "params": [pid_a, pub_room]},
        )
        assert m2.get("data") is None

        # Verify room.default_room auto-join for a fresh principal when pointed to an eligible public room
        await db.call(
            "execute",
            {
                "query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', to_jsonb($1::text)) WHERE class_path = 'room.default_room';",
                "params": [def_room],
            },
        )
        pid_b = await _create_test_user(db, user_b, role="member")
        created_users.append(pid_b)
        await db.call("execute", {"query": "SELECT public.fn_bootstrap_principal_rooms($1::text);", "params": [pid_b]})
        m3 = await db.call(
            "query_one",
            {"query": "SELECT 1 AS ok FROM public.room_memberships WHERE principal_id = $1::text AND room_id = $2::text;", "params": [pid_b, def_room]},
        )
        assert (m3.get("data") or {}).get("ok") == 1
    finally:
        await db.call(
            "execute",
            {
                "query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', to_jsonb($1::text)) WHERE class_path = 'room.default_room';",
                "params": [orig_def_val],
            },
        )
        await _cleanup_test_entities(db, created_rooms, created_users)
        await db.close()


@pytest.mark.asyncio
async def test_batch3_room_discover_join_leave_and_delete_workflows() -> None:
    db = UdsClient(DB_SOCK)
    wf = UdsClient(WF_SOCK)
    tag = uuid.uuid4().hex[:8]
    created_users: list[str] = []
    created_rooms: list[str] = []

    try:
        roles = await _load_role_caps(db)
        member_pid = await _create_test_user(db, f"mem_{tag}", role="member")
        admin_pid = await _create_test_user(db, f"adm_{tag}", role="admin")
        created_users.extend([member_pid, admin_pid])

        pub_id = await _create_test_room(db, f"room_pub_{tag}", "public", admin_pid)
        priv_id = await _create_test_room(db, f"room_priv_{tag}", "private", admin_pid, invited=[member_pid])
        sanc_id = await _create_test_room(db, f"sanc_{tag}", "sanctuary", member_pid)
        lock_id = await _create_test_room(db, f"room_lock_{tag}", "public", admin_pid, is_locked=True)
        created_rooms.extend([pub_id, priv_id, sanc_id, lock_id])

        # Mark both bootstrapped and join pub_id + priv_id initially
        await db.call("execute", {"query": "SELECT public.fn_bootstrap_principal_rooms($1::text);", "params": [member_pid]})
        for rid in (pub_id, priv_id):
            await db.call(
                "execute",
                {"query": "INSERT INTO public.room_memberships (principal_id, room_id) VALUES ($1::text, $2::text) ON CONFLICT DO NOTHING;", "params": [member_pid, rid]},
            )

        member_prin = {"principal_id": member_pid, "role_id": "member", "capabilities": roles["member"]}
        admin_prin = {"principal_id": admin_pid, "role_id": "admin", "capabilities": roles["admin"]}

        # Leave public room -> excluded from room.public.list, visible in room.public.discover (is_joined=False)
        leave_pub = await _run_wf(wf, "room.public.leave", member_prin, {"room_id": pub_id})
        assert _is_wf_ok(leave_pub)

        lst_after = _unwrap_wf_result(await _run_wf(wf, "room.public.list", member_prin, {}))
        listed_ids = {r["room_id"] for r in lst_after.get("rooms", [])}
        assert pub_id not in listed_ids
        assert priv_id in listed_ids
        assert sanc_id in listed_ids

        disc_after = _unwrap_wf_result(await _run_wf(wf, "room.public.discover", member_prin, {}))
        by_disc = {r["room_id"]: r for r in disc_after.get("rooms", [])}
        assert pub_id in by_disc and by_disc[pub_id]["is_joined"] is False
        assert priv_id in by_disc and by_disc[priv_id]["is_joined"] is True

        # Leave invited private room -> remains discoverable as rejoinable (Guardrail 1), and join restores it
        leave_priv = await _run_wf(wf, "room.public.leave", member_prin, {"room_id": priv_id})
        assert _is_wf_ok(leave_priv)
        disc_priv = _unwrap_wf_result(await _run_wf(wf, "room.public.discover", member_prin, {}))
        by_disc_priv = {r["room_id"]: r for r in disc_priv.get("rooms", [])}
        assert priv_id in by_disc_priv and by_disc_priv[priv_id]["is_joined"] is False

        join_priv = await _run_wf(wf, "room.public.join", member_prin, {"room_id": priv_id})
        assert _is_wf_ok(join_priv)

        # Leave sanctuary -> fails closed
        await _run_wf_expect_fail(wf, "room.public.leave", member_prin, {"room_id": sanc_id})

        # Delete locked room -> blocked
        await _run_wf_expect_fail(wf, "room.public.delete", admin_prin, {"room_id": lock_id})

        # Non-owner admin cannot delete member's sanctuary
        await _run_wf_expect_fail(wf, "room.public.delete", admin_prin, {"room_id": sanc_id})

        # Non-owner standard member cannot delete admin's public room
        await _run_wf_expect_fail(wf, "room.public.delete", member_prin, {"room_id": pub_id})

        # Owner can delete their own unlocked sanctuary + cascade cleans memberships/messages/node
        del_own_sanc = await _run_wf(wf, "room.public.delete", member_prin, {"room_id": sanc_id})
        assert _is_wf_ok(del_own_sanc)
        sanc_chk = await db.call("query_one", {"query": "SELECT 1 AS ok FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [sanc_id]})
        assert sanc_chk.get("data") is None

        # Admin can delete unlocked non-sanctuary public room
        del_adm_pub = await _run_wf(wf, "room.public.delete", admin_prin, {"room_id": pub_id})
        assert _is_wf_ok(del_adm_pub)
        pub_chk = await db.call("query_one", {"query": "SELECT 1 AS ok FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [pub_id]})
        assert pub_chk.get("data") is None
    finally:
        await _cleanup_test_entities(db, created_rooms, created_users)
        await db.close()
        await wf.close()


@pytest.mark.asyncio
async def test_batch3_append_message_mentions_and_turn_gating() -> None:
    db = UdsClient(DB_SOCK)
    wf = UdsClient(WF_SOCK)
    tag = uuid.uuid4().hex[:8]
    created_users: list[str] = []
    created_rooms: list[str] = []

    try:
        roles = await _load_role_caps(db)
        mem_pid = await _create_test_user(db, f"m_{tag}", role="member")
        own_pid = await _create_test_user(db, f"o_{tag}", role="member")
        created_users.extend([mem_pid, own_pid])

        pub_id = await _create_test_room(db, f"room_msg_{tag}", "public", own_pid)
        sanc_id = await _create_test_room(db, f"sanc_msg_{tag}", "sanctuary", mem_pid)
        created_rooms.extend([pub_id, sanc_id])

        persona_row = await db.call(
            "query_one",
            {"query": "SELECT node_id FROM public.catalog_nodes WHERE kind = 'persona' ORDER BY node_id ASC LIMIT 1;", "params": []},
        )
        persona_pid = str((persona_row.get("data") or {}).get("node_id") or "")
        persona_slug = persona_pid.removeprefix("ident_")

        mem_prin = {"principal_id": mem_pid, "role_id": "member", "capabilities": roles["member"]}
        own_prin = {"principal_id": own_pid, "role_id": "member", "capabilities": roles["member"]}
        guest_prin = {"principal_id": "guest", "role_id": "guest", "capabilities": roles["guest"]}
        admin_prin = {"principal_id": "principal_operator", "role_id": "admin", "capabilities": roles["admin"]}

        # Human member @here -> ["here"]; standard member @all -> []
        res_here = _unwrap_wf_result(await _run_wf(wf, "room.primitive.append_message", mem_prin, {"room_id": pub_id, "role": "user", "content": "Check this @here please"}, caller="uds"))
        row_here = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [res_here["message_id"]]})
        meta_here = row_here["data"]["metadata"]
        if isinstance(meta_here, str):
            meta_here = json.loads(meta_here)
        assert meta_here.get("room_mentions") == ["here"]

        res_mem_all = _unwrap_wf_result(await _run_wf(wf, "room.primitive.append_message", mem_prin, {"room_id": pub_id, "role": "user", "content": "Notice @all ping"}, caller="uds"))
        row_mem_all = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [res_mem_all["message_id"]]})
        meta_mem_all = row_mem_all["data"]["metadata"]
        if isinstance(meta_mem_all, str):
            meta_mem_all = json.loads(meta_mem_all)
        assert (meta_mem_all.get("room_mentions") or []) == []

        # Room owner @all -> ["all"]
        res_own_all = _unwrap_wf_result(await _run_wf(wf, "room.primitive.append_message", own_prin, {"room_id": pub_id, "role": "user", "content": "Urgent @all update"}, caller="uds"))
        row_own_all = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [res_own_all["message_id"]]})
        meta_own_all = row_own_all["data"]["metadata"]
        if isinstance(meta_own_all, str):
            meta_own_all = json.loads(meta_own_all)
        assert meta_own_all.get("room_mentions") == ["all"]

        # Sanctuary suppresses broadcast room_mentions
        res_sanc = _unwrap_wf_result(await _run_wf(wf, "room.primitive.append_message", mem_prin, {"room_id": sanc_id, "role": "user", "content": "Solo @here @all"}, caller="uds"))
        row_sanc = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [res_sanc["message_id"]]})
        meta_sanc = row_sanc["data"]["metadata"]
        if isinstance(meta_sanc, str):
            meta_sanc = json.loads(meta_sanc)
        assert (meta_sanc.get("room_mentions") or []) == []

        # Guest (via room.public.post) & Persona & System compatibility (Guardrail 2): succeed, guest/persona never set room_mentions
        res_guest = _unwrap_wf_result(await _run_wf(wf, "room.public.post", guest_prin, {"room_id": pub_id, "content": "Guest saying @here"}, caller="http"))
        row_guest = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [res_guest["message_id"]]})
        meta_guest = row_guest["data"]["metadata"]
        if isinstance(meta_guest, str):
            meta_guest = json.loads(meta_guest)
        assert (meta_guest.get("room_mentions") or []) == []

        res_sys = await _run_wf(wf, "room.primitive.append_message", admin_prin, {"room_id": pub_id, "role": "assistant", "author_principal_id": "system", "content": "System message"}, caller="uds")
        assert _is_wf_ok(res_sys)

        if persona_pid:
            res_per = _unwrap_wf_result(await _run_wf(wf, "room.primitive.append_message", admin_prin, {"room_id": pub_id, "role": "assistant", "author_principal_id": persona_pid, "content": "Persona @here echo"}, caller="uds"))
            row_per = await db.call("query_one", {"query": "SELECT metadata FROM public.messages WHERE message_id = $1::text;", "params": [res_per["message_id"]]})
            meta_per = row_per["data"]["metadata"]
            if isinstance(meta_per, str):
                meta_per = json.loads(meta_per)
            assert (meta_per.get("room_mentions") or []) == []

            # room.orchestration.turn mention extraction + SQL resolution ignores @here/@all and code spans
            turn_wf = await db.call(
                "query_one",
                {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'room.orchestration.turn';", "params": []},
            )
            turn_data = turn_wf["data"]["data"]
            if isinstance(turn_data, str):
                turn_data = json.loads(turn_data)
            ext_step = next(s for s in turn_data["steps"] if s["id"] == "extract_mentions")
            res_step = next(s for s in turn_data["steps"] if s["id"] == "resolve_mentioned_identity")
            res_sql = res_step["params"]["query"]

            engine = DagEngineDriver(db_socket_path=DB_SOCK)
            try:
                def _run_extract(txt: str) -> list[str]:
                    res = engine._execute_transform_operations(
                        ext_step["operations"],
                        {"run": {"context": {"content": txt}}},
                    )
                    return list(res) if isinstance(res, list) else []

                # Only @here/@all -> 0 tokens
                assert _run_extract("Hello @here and @all!") == []
                # Inside inline code & fenced block -> 0 tokens
                assert _run_extract(f"`@{persona_slug}`\n```py\n@{persona_slug}\n```") == []
                # Combined @here + @persona -> resolves ONLY valid persona
                toks = _run_extract(f"Attention @here and @{persona_slug}!")
                assert toks == [persona_slug]
                resolved = await db.call("query", {"query": res_sql, "params": [json.dumps(toks)]})
                resolved_rows = resolved.get("data") or []
                assert len(resolved_rows) == 1
                assert resolved_rows[0]["principal_id"] == persona_pid
                assert resolved_rows[0]["is_persona"] is True
            finally:
                await engine.close()
    finally:
        await _cleanup_test_entities(db, created_rooms, created_users)
        await db.close()
        await wf.close()


@pytest.mark.asyncio
async def test_batch3_ws_auth_scoped_allowed_room_ids() -> None:
    db = UdsClient(DB_SOCK)
    tag = uuid.uuid4().hex[:8]
    created_users: list[str] = []
    created_rooms: list[str] = []

    try:
        user_pid = await _create_test_user(db, f"ws_{tag}", role="member")
        other_pid = await _create_test_user(db, f"ws_oth_{tag}", role="member")
        created_users.extend([user_pid, other_pid])

        pub_joined = await _create_test_room(db, f"ws_pj_{tag}", "public", other_pid)
        pub_unjoined = await _create_test_room(db, f"ws_pu_{tag}", "public", other_pid)
        sanc_own = await _create_test_room(db, f"ws_so_{tag}", "sanctuary", user_pid)
        sanc_other = await _create_test_room(db, f"ws_sx_{tag}", "sanctuary", other_pid)
        created_rooms.extend([pub_joined, pub_unjoined, sanc_own, sanc_other])

        await db.call(
            "execute",
            {"query": "INSERT INTO public.room_memberships (principal_id, room_id) VALUES ($1::text, $2::text) ON CONFLICT DO NOTHING;", "params": [user_pid, pub_joined]},
        )

        # Resolve active ingress surface & site slug dynamically (model/site-agnostic)
        wrow = await db.call(
            "query_one",
            {
                "query": """
                    SELECT lower(COALESCE(NULLIF(trim(w.data->>'surface'), ''), NULLIF(trim(p.data->>'surface'), ''), 'http')) AS surface,
                           COALESCE(NULLIF(trim(w.data->>'site_slug'), ''), NULLIF(trim(w.data->>'slug'), ''), 'rooms') AS site_slug
                    FROM public.catalog_nodes w
                    LEFT JOIN public.catalog_nodes p ON p.class_path = NULLIF(trim(w.data->>'extends'), '')
                    WHERE w.kind = 'worker'
                      AND w.enabled = true
                      AND COALESCE((w.data->>'enable_ws')::boolean, false) = true
                    LIMIT 1;
                """,
                "params": [],
            },
        )
        surface = str((wrow.get("data") or {}).get("surface") or "http")
        site_slug = str((wrow.get("data") or {}).get("site_slug") or "rooms")

        class _State:
            async def hget(self, _k: str, _f: str):
                return None

        engine = DagEngineDriver(db_socket_path=DB_SOCK)
        engine.state = _State()
        replies: list[dict[str, Any]] = []
        engine._publish_edge_egress = AsyncMock(side_effect=lambda _rid, msg, **_kw: replies.append(msg))  # type: ignore[method-assign]

        try:
            # 1. Authenticated principal -> only joined public room + own sanctuary
            engine._authenticate_edge_schnorr = AsyncMock(return_value={"principal_id": user_pid, "role_id": "member"})  # type: ignore[method-assign]
            await engine._handle_edge_ingress(
                f"{surface}:ingress:{site_slug}",
                {"type": "ws_auth", "request_id": "req_ws_mem"},
            )
            assert replies and replies[-1]["status"] == "ok"
            allowed_mem = set(replies[-1]["allowed_room_ids"])
            assert pub_joined in allowed_mem
            assert sanc_own in allowed_mem
            assert pub_unjoined not in allowed_mem
            assert sanc_other not in allowed_mem

            # 2. Guest -> only non-banned public rooms (no sanctuaries)
            engine._authenticate_edge_schnorr = AsyncMock(return_value={"principal_id": "guest", "role_id": "guest"})  # type: ignore[method-assign]
            await engine._handle_edge_ingress(
                f"{surface}:ingress:{site_slug}",
                {"type": "ws_auth", "request_id": "req_ws_guest"},
            )
            allowed_guest = set(replies[-1]["allowed_room_ids"])
            assert pub_joined in allowed_guest
            assert pub_unjoined in allowed_guest
            assert sanc_own not in allowed_guest
            assert sanc_other not in allowed_guest
        finally:
            await engine.close()
    finally:
        await _cleanup_test_entities(db, created_rooms, created_users)
        await db.close()


def test_batch3_cmd_deploy_runs_membership_migration_after_import_bundle(monkeypatch, tmp_path):
    """Batch 3.1 regression: cmd_deploy must run fn_migrate_room_memberships strictly AFTER import_bundle seeds room.default_room."""
    import cli.release_deploy as rd

    bundle_dir = tmp_path / "substrate" / "database"
    (bundle_dir / "schema").mkdir(parents=True, exist_ok=True)
    (bundle_dir / "schema" / "schema_ddl.sql").write_text("-- dummy ddl\n", encoding="utf-8")
    (bundle_dir / "release_bundle.json").write_text(
        json.dumps({"format": "flock_release_bundle_v2", "nodes": []}),
        encoding="utf-8",
    )

    events: list[str] = []
    seeded_default_room = {"seeded": False}
    schema_mode = {"v2": True}

    def _reset_run(seeded: bool, *, v2: bool = True) -> None:
        events.clear()
        seeded_default_room["seeded"] = seeded
        schema_mode["v2"] = v2

    def _fake_docker_exec(_ctr: str, cmd: list[str], stdin_bytes: bytes | None = None, timeout: float = 300.0) -> bytes:
        cmd_str = " ".join(str(x) for x in cmd)
        if "fn_migrate_room_memberships" in cmd_str:
            assert seeded_default_room["seeded"], (
                "fn_migrate_room_memberships() must NOT run before room.default_room is seeded"
            )
            events.append("docker_exec:fn_migrate_room_memberships")
            return b'{"status":"ok"}\n'
        return b"-- mock\n"

    async def _fake_uds_db_query(_ipc_dir: str, sql: str, params=None):
        norm = " ".join(str(sql).split()).lower()
        if "input_schema" in norm and "system.package.import_bundle" in norm:
            events.append("db:check_import_bundle_schema")
            req = ["bundle", "import_mode", "dry_run"] if schema_mode["v2"] else ["bundle"]
            return [{"input_schema": {"required": req}}]
        if "pg_proc" in norm and "fn_package_import_bundle" in norm:
            return [{"1": 1}]
        if "fn_package_import_bundle" in norm:
            if ", false)" in norm:
                seeded_default_room["seeded"] = True
            events.append("db:fn_package_import_bundle")
            return [{"res": {"status": "ok", "counts": {"to_insert": 0, "to_update": 0}}}]
        if "port_offset" in norm and "from public.catalog_nodes" in norm:
            events.append("db:check_instance_offset")
            return [{"class_path": "inst_main", "port_offset": 10000}]
        if "from public.catalog_nodes" in norm and "kind = 'worker'" in norm:
            return []
        events.append(f"db:other:{norm[:48]}")
        return [{"ok": 1}]

    async def _fake_uds_trigger_wf(_ipc_dir: str, class_path: str, context: dict[str, Any], timeout: float = 120.0):
        dry = bool((context or {}).get("dry_run"))
        events.append(f"wf:{class_path}:dry={dry}")
        if class_path == "system.package.import_bundle" and not dry:
            seeded_default_room["seeded"] = True
        return {
            "status": "ok",
            "counts": {
                "to_insert": 0,
                "to_update": 0,
                "to_prune": 0,
                "blocked_prune_count": 0,
            },
        }

    monkeypatch.setattr(rd, "CONTAINER_ROOT", tmp_path)
    monkeypatch.setattr(rd, "_env_required", lambda: ("flockvsbx", str(tmp_path), "/tmp/fake_ipc", 10000))
    monkeypatch.setattr(rd, "_apply_s3_pre_sync_infra", lambda *a, **kw: None)
    monkeypatch.setattr(rd, "docker_container_running", lambda _name: True)
    monkeypatch.setattr(rd, "docker_exec", _fake_docker_exec)
    monkeypatch.setattr(rd, "docker_restart_container", lambda _name: None)
    monkeypatch.setattr(rd, "docker_network_connect", lambda *a, **kw: None)
    monkeypatch.setattr(rd, "_uds_db_query", _fake_uds_db_query)
    monkeypatch.setattr(rd, "_uds_trigger_wf", _fake_uds_trigger_wf)

    # (a) v2 apply mode: migration runs strictly AFTER system.package.import_bundle & only once default room is seeded
    _reset_run(seeded=False, v2=True)
    rd.cmd_deploy(["--no-pull"])
    assert "wf:system.package.import_bundle:dry=False" in events
    assert "docker_exec:fn_migrate_room_memberships" in events
    imp_idx = events.index("wf:system.package.import_bundle:dry=False")
    mig_idx = events.index("docker_exec:fn_migrate_room_memberships")
    assert imp_idx < mig_idx, f"Expected import_bundle before fn_migrate_room_memberships, got order={events}"

    # (b) v1->v2 bootstrap apply mode: migration runs strictly AFTER fn_package_import_bundle
    _reset_run(seeded=False, v2=False)
    rd.cmd_deploy(["--no-pull"])
    assert "db:fn_package_import_bundle" in events
    assert "docker_exec:fn_migrate_room_memberships" in events
    boot_idx = events.index("db:fn_package_import_bundle")
    boot_mig_idx = events.index("docker_exec:fn_migrate_room_memberships")
    assert boot_idx < boot_mig_idx, f"Expected fn_package_import_bundle before fn_migrate_room_memberships, got order={events}"

    # (c) Dry-run mode: migration must NOT execute at all
    _reset_run(seeded=False, v2=True)
    rd.cmd_deploy(["--dry-run", "--no-pull"])
    assert "wf:system.package.import_bundle:dry=True" in events
    assert "docker_exec:fn_migrate_room_memberships" not in events, (
        f"Dry-run must not run fn_migrate_room_memberships, got order={events}"
    )
