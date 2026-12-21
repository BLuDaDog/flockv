#!/usr/bin/env python3
"""Track 4 / Batch 4B (#84 + #85) Operating Modes, Bulk Settings, & Overnight Tracker Triage tests."""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from sdk.exceptions import CapabilityDeniedException, FlockError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.cron_eval import cron_matches
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


def _decode_jsonb_scalar(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return val
    return val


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
            "principal_id": principal["principal_id"],
            "principal": principal,
            "context": context,
            "sync": True,
        },
    )


async def _load_role_caps(db: UdsClient) -> dict[str, list[str]]:
    roles: dict[str, list[str]] = {}
    for rn in ("guest", "member", "admin", "agent"):
        row = await db.call(
            "query_one",
            {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [f"identity.role.{rn}"]},
        )
        d = row["data"]["data"]
        if isinstance(d, str):
            d = json.loads(d)
        roles[rn] = list(d.get("capabilities") or [])
    return roles


async def _make_principals(db: UdsClient) -> dict[str, dict]:
    roles = await _load_role_caps(db)
    return {
        "guest": {"principal_id": "guest", "role_id": "guest", "capabilities": roles["guest"]},
        "member": {"principal_id": "principal_member", "role_id": "member", "capabilities": roles["member"]},
        "admin": {"principal_id": "principal_operator", "role_id": "admin", "capabilities": roles["admin"]},
    }


@pytest.mark.asyncio
async def test_track4b_catalog_ddl_edges_and_zero_default_contracts() -> None:
    """Verify kind='mode' DDL constraint, inherits_from edge, zero defaults, no raw '?', and RBAC."""
    db = UdsClient("/tmp/flock_ipc/database.sock")

    con_row = await db.call(
        "query_one",
        {
            "query": """
            SELECT pg_get_constraintdef(oid) AS def
            FROM pg_constraint
            WHERE conrelid = 'public.catalog_nodes'::regclass
              AND conname = 'catalog_nodes_kind_check';
            """,
            "params": [],
        },
    )
    assert "'mode'::text" in con_row["data"]["def"]

    edge_rows = await db.call(
        "query",
        {
            "query": """
            SELECT source_class_path, rel_type, target_class_path
            FROM public.catalog_edges
            WHERE source_class_path = 'tracker.mode.sleep'
              AND rel_type = 'inherits_from'
              AND target_class_path = 'system.mode.sleep';
            """,
            "params": [],
        },
    )
    assert len(edge_rows["data"]) == 1

    expected_wfs = [
        "system.mode.status",
        "system.mode.set",
        "system.mode.save_domain_profile",
        "system.settings.bulk_update",
        "tracker.ticket.analyze_inc",
        "tracker.ticket.plan_feat",
        "tracker.triage.drain",
    ]
    wf_rows = await db.call(
        "query",
        {
            "query": """
            SELECT class_path, kind, tier, is_locked, enabled, allowed_surfaces, data::text AS data_txt
            FROM public.catalog_nodes
            WHERE class_path = ANY($1::text[]);
            """,
            "params": [expected_wfs],
        },
    )
    by_cp = {r["class_path"]: r for r in wf_rows["data"]}
    assert set(by_cp.keys()) == set(expected_wfs)
    for cp, row in by_cp.items():
        assert row["kind"] == "workflow"
        assert row["tier"] == "primitive"
        assert row["is_locked"] is True
        assert row["enabled"] is True
        txt = row["data_txt"]
        assert "| default(" not in txt and "|default(" not in txt, f"Forbidden default filter in {cp}"

    roles = await _load_role_caps(db)
    assert "workflow.system.mode.status" in roles["member"]
    assert "dispatch:workflow:trigger:system.mode.status" in roles["member"]
    for rn in ("guest", "member", "agent"):
        assert "database.query" not in roles[rn]
        assert "database.execute_returning" not in roles[rn]
    assert "workflow.system.mode.set" not in roles["guest"]
    assert "workflow.system.mode.status" not in roles["guest"]


@pytest.mark.asyncio
async def test_track4b_sql_resolution_recursion_guard_and_cron_tick(monkeypatch) -> None:
    """Verify cron validator, Guard 1 recursion safety, mode precedence, and DagEngineDriver._run_cron_tick."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    admin = (await _make_principals(db))["admin"]

    # 1. fn_is_valid_cron_expr
    cron_chk = await db.call(
        "query_one",
        {
            "query": """
            SELECT
                public.fn_is_valid_cron_expr('10,40 * * * *') AS ok1,
                public.fn_is_valid_cron_expr('*/5 * * * 0-6') AS ok2,
                public.fn_is_valid_cron_expr('paused') AS bad1,
                public.fn_is_valid_cron_expr('') AS bad2,
                public.fn_is_valid_cron_expr('99 * * * *') AS bad3,
                public.fn_is_valid_cron_expr('* * *') AS bad4;
            """,
            "params": [],
        },
    )
    c = cron_chk["data"]
    assert c["ok1"] is True and c["ok2"] is True
    assert c["bad1"] is False and c["bad2"] is False and c["bad3"] is False and c["bad4"] is False

    # 2. Guard 1: core mode settings return base without recursion
    for scp in ("system.mode_auto_enabled", "system.mode_timezone", "system.mode_idle_minutes", "system.mode_override"):
        res = await db.call(
            "query_one",
            {"query": "SELECT public.fn_resolve_setting($1::text) AS r;", "params": [scp]},
        )
        r = res["data"]["r"]
        if isinstance(r, str):
            r = json.loads(r)
        assert r["effective_source"] == "base"
        assert r["active_mode"] is None

    # Save original system.mode_* settings to restore cleanly in finally
    orig_auto_row = await db.call(
        "query_one",
        {"query": "SELECT data->'value' AS v FROM public.catalog_nodes WHERE class_path = 'system.mode_auto_enabled';", "params": []},
    )
    orig_tz_row = await db.call(
        "query_one",
        {"query": "SELECT data->>'value' AS v FROM public.catalog_nodes WHERE class_path = 'system.mode_timezone';", "params": []},
    )
    orig_auto = _decode_jsonb_scalar(orig_auto_row["data"]["v"])
    orig_tz = orig_tz_row["data"]["v"]
    temp_mode_cp = "system.mode.test_auto_wrap"
    temp_room = f"rm_t4b_{uuid.uuid4().hex[:8]}"

    try:
        # 3. Baseline -> Manual Sleep -> Overlay -> Expired override
        ov_res = _unwrap_wf(await _run_wf(wf, "system.mode.set", admin, {"mode": "sleep", "expires_in_minutes": 30}, caller="http"))
        assert ov_res["previous_mode"] == "default"
        assert ov_res["active_mode"] == "sleep"
        assert ov_res["source"] == "manual_override"

        max_sleep = await db.call("query_one", {"query": "SELECT public.fn_resolve_setting('tracker.triage_max_per_tick') AS r;", "params": []})
        ms = max_sleep["data"]["r"]
        if isinstance(ms, str):
            ms = json.loads(ms)
        assert ms["value"] == 5 and ms["base_value"] == 3 and ms["effective_source"] == "mode:tracker.mode.sleep"

        # Cron resolver & DagEngineDriver._run_cron_tick in sleep vs default mode
        cron_sleep = await db.call(
            "query_one",
            {"query": "SELECT cron_expression, active_mode, schedule_source FROM public.fn_resolve_cron_workflows() WHERE class_path = 'tracker.triage.drain';", "params": []},
        )
        assert cron_sleep["data"]["cron_expression"] == "10,40 * * * *"
        assert cron_sleep["data"]["active_mode"] == "sleep"
        assert cron_sleep["data"]["schedule_source"] == "mode:tracker.mode.sleep"

        # Test DagEngineDriver._run_cron_tick() in sleep mode vs default ('paused') mode with mocked trigger_run
        driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
        fired_sleep: list[tuple[str, dict]] = []

        async def _fake_trigger_run(*, tag_or_id: str, context: dict, caller: str, principal_id: str, background: bool):
            fired_sleep.append((tag_or_id, dict(context)))
            return {"run_id": f"mock_{tag_or_id}"}

        monkeypatch.setattr(driver, "trigger_run", _fake_trigger_run)
        tick_sleep = await driver._run_cron_tick(datetime(2026, 11, 28, 2, 10, 0, tzinfo=timezone.utc))
        assert "tracker.triage.drain" in tick_sleep
        drain_calls = [ctx for tag, ctx in fired_sleep if tag == "tracker.triage.drain"]
        assert len(drain_calls) == 1
        assert drain_calls[0]["active_mode"] == "sleep"
        assert drain_calls[0]["schedule_source"] == "mode:tracker.mode.sleep"

        # Clear manual override -> returns to default ('paused' skipped silently by _run_cron_tick)
        clr_res = _unwrap_wf(await _run_wf(wf, "system.mode.set", admin, {"mode": "auto", "expires_in_minutes": 0}, caller="http"))
        assert clr_res["previous_mode"] == "sleep"
        assert clr_res["active_mode"] == "default"
        assert clr_res["source"] == "baseline"

        fired_def: list[tuple[str, dict]] = []

        async def _fake_trigger_def(*, tag_or_id: str, context: dict, caller: str, principal_id: str, background: bool):
            fired_def.append((tag_or_id, dict(context)))
            return {"run_id": f"mock_{tag_or_id}"}

        monkeypatch.setattr(driver, "trigger_run", _fake_trigger_def)
        tick_def = await driver._run_cron_tick(datetime(2026, 11, 28, 2, 40, 0, tzinfo=timezone.utc))
        assert "tracker.triage.drain" not in tick_def

        # Expired override falls back cleanly
        expired_ov = {"mode": "sleep", "expires_at": time.time() - 60.0, "set_by": "principal_operator", "updated_at": time.time() - 120.0}
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $1::jsonb, true) WHERE class_path = 'system.mode_override';", "params": [json.dumps(expired_ov)]},
        )
        exp_st = _unwrap_wf(await _run_wf(wf, "system.mode.status", admin, {}, caller="http"))
        assert exp_st["active_mode"] == "default" and exp_st["override"]["is_active"] is False

        # Reset override cleanly before testing auto_schedule
        await _run_wf(wf, "system.mode.set", admin, {"mode": "auto", "expires_in_minutes": 0}, caller="http")

        # 4. Auto-schedule midnight wraparound & yield_on_interactive test
        # Pick wraparound window guaranteed to cover current UTC hour (start = (h + 23) % 24, end = (h + 2) % 24)
        cur_utc_h = int((await db.call("query_one", {"query": "SELECT EXTRACT(HOUR FROM (clock_timestamp() AT TIME ZONE 'UTC'))::int AS h;", "params": []}))["data"]["h"])
        start_h = (cur_utc_h + 23) % 24
        end_h = (cur_utc_h + 2) % 24
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '\"UTC\"'::jsonb, true) WHERE class_path = 'system.mode_timezone';", "params": []},
        )
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', 'true'::jsonb, true) WHERE class_path = 'system.mode_auto_enabled';", "params": []},
        )
        wrap_data = {
            "label": "Test Wrap",
            "icon": "🌌",
            "is_baseline": False,
            "auto_schedule": {"start_hour": start_h, "end_hour": end_h, "priority": 90, "yield_on_interactive": False},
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
                    $1::text, 'system.mode', 'mode_test_auto_wrap', 'mode', 'system', 'system',
                    'Test Wrap Mode', 'Temp wraparound mode test', 'principal_operator', 1, true,
                    false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, $2::jsonb,
                    EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
                );
                """,
                "params": [temp_mode_cp, json.dumps(wrap_data)],
            },
        )
        auto_st = _unwrap_wf(await _run_wf(wf, "system.mode.status", admin, {}, caller="http"))
        assert auto_st["active_mode"] == "test_auto_wrap"
        assert auto_st["source"] == "auto_schedule"

        # Enable yield_on_interactive + insert a fresh user message -> yields to 'default'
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
                    $1::text, 'room.public', $2::text, 'room', 'room', 'user',
                    'Temp Yield Room', 'Temp room', 'principal_operator', 1, true,
                    false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, '{"type":"public"}'::jsonb,
                    $3::double precision, $3::double precision
                );
                """,
                "params": [f"room.public.{temp_room}", temp_room, time.time()],
            },
        )
        await db.call(
            "execute",
            {
                "query": "INSERT INTO public.messages (message_id, room_id, role, content, author_principal_id, metadata, created_at) VALUES ($1::text, $2::text, 'user', 'ping', 'principal_member', '{}'::jsonb, $3::double precision);",
                "params": [f"msg_t4b_{uuid.uuid4().hex[:8]}", temp_room, time.time()],
            },
        )
        wrap_data["auto_schedule"]["yield_on_interactive"] = True
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = $2::jsonb WHERE class_path = $1::text;", "params": [temp_mode_cp, json.dumps(wrap_data)]},
        )
        yield_st = _unwrap_wf(await _run_wf(wf, "system.mode.status", admin, {}, caller="http"))
        assert yield_st["active_mode"] == "default"
        assert yield_st["source"] == "yielded_interactive"
        assert yield_st["yielded_mode"] == "test_auto_wrap"

        # Invalid timezone fails closed [1004]
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '\"Mars/Olympus_Mons\"'::jsonb, true) WHERE class_path = 'system.mode_timezone';", "params": []},
        )
        with pytest.raises(FlockError, match=r"1004|Unknown PostgreSQL timezone"):
            await _run_wf(wf, "system.mode.status", admin, {}, caller="http")
    finally:
        await db.call("execute", {"query": "DELETE FROM public.messages WHERE room_id = $1::text;", "params": [temp_room]})
        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [temp_room]})
        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [temp_mode_cp]})
        await db.call("execute", {"query": "DELETE FROM public.catalog_revisions WHERE class_path = $1::text;", "params": [temp_mode_cp]})
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $1::jsonb, true) WHERE class_path = 'system.mode_timezone';", "params": [json.dumps(orig_tz)]},
        )
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $1::jsonb, true) WHERE class_path = 'system.mode_auto_enabled';", "params": [json.dumps(orig_auto)]},
        )
        await db.call(
            "execute",
            {"query": "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $1::jsonb, true) WHERE class_path = 'system.mode_override';", "params": [json.dumps({"mode": None, "expires_at": None, "set_by": None, "updated_at": None})]},
        )


@pytest.mark.asyncio
async def test_track4b_rbac_validation_bulk_update_and_mode_profile() -> None:
    """Verify RBAC + [1004] validation across system.mode.*, bulk_update, and tracker triage."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")

    principals = await _make_principals(db)
    guest = principals["guest"]
    member = principals["member"]
    admin = principals["admin"]

    # Member allowed system.mode.status; guest denied
    mem_st = _unwrap_wf(await _run_wf(wf, "system.mode.status", member, {}, caller="edge:test"))
    assert mem_st["status"] == "ok"
    with pytest.raises((CapabilityDeniedException, FlockError), match=r"\[(1003|2000)\]"):
        await _run_wf(wf, "system.mode.status", guest, {}, caller="edge:test")

    # Member denied admin-only endpoints
    for wf_cp, ctx in [
        ("system.mode.set", {"mode": "sleep", "expires_in_minutes": 10}),
        ("system.mode.save_domain_profile", {"class_path": "tracker.mode.tmp", "extends": "system.mode.sleep", "title": "t", "description": "d", "enabled": True, "schedules": {}, "settings": {}}),
        ("system.settings.bulk_update", {"domain": "tracker", "updates": [{"class_path": "tracker.triage_max_per_tick", "value": 4}]}),
        ("tracker.ticket.analyze_inc", {"ticket_key": "INC-0001", "model_profile": "heavy_reasoning", "force": False}),
        ("tracker.ticket.plan_feat", {"ticket_key": "FEAT-0002", "model_profile": "heavy_reasoning", "force": False}),
        ("tracker.triage.drain", {"max_tickets": 1, "model_profile": "heavy_reasoning"}),
    ]:
        with pytest.raises((CapabilityDeniedException, FlockError), match=r"\[(1003|2000)\]"):
            await _run_wf(wf, wf_cp, member, ctx, caller="edge:test")

    # Invalid inputs fail [1004]
    with pytest.raises(FlockError, match=r"\[1004\]"):
        await _run_wf(wf, "system.mode.set", admin, {"mode": "nonexistent", "expires_in_minutes": 10}, caller="http")
    with pytest.raises(FlockError, match=r"\[1004\]"):
        await _run_wf(wf, "system.mode.set", admin, {"mode": "sleep", "expires_in_minutes": 9999}, caller="http")
    with pytest.raises(FlockError, match=r"\[1004\]"):
        await _run_wf(wf, "tracker.triage.drain", admin, {"max_tickets": 1}, caller="http")
    with pytest.raises(FlockError, match=r"\[1004\]"):
        await _run_wf(
            wf,
            "system.settings.bulk_update",
            admin,
            {"domain": "tracker", "updates": [{"class_path": "tracker.triage_max_per_tick", "value": 99}]},
            caller="http",
        )
    with pytest.raises(FlockError, match=r"\[1004\]"):
        await _run_wf(
            wf,
            "system.mode.save_domain_profile",
            admin,
            {
                "class_path": "tracker.mode.badtest",
                "extends": "system.mode.sleep",
                "title": "Bad",
                "description": "Invalid cron",
                "enabled": True,
                "schedules": {"tracker.triage.drain": "99 * * * *"},
                "settings": {},
            },
            caller="http",
        )

    # Valid round-trip: bulk_update & save_domain_profile (restored cleanly)
    orig_max_row = await db.call("query_one", {"query": "SELECT data->'value' AS v FROM public.catalog_nodes WHERE class_path = 'tracker.triage_max_per_tick';", "params": []})
    orig_max = int(_decode_jsonb_scalar(orig_max_row["data"]["v"]))
    temp_prof_cp = "tracker.mode.test_prof"
    try:
        bulk_res = _unwrap_wf(
            await _run_wf(
                wf,
                "system.settings.bulk_update",
                admin,
                {"domain": "tracker", "updates": [{"class_path": "tracker.triage_max_per_tick", "value": 7}]},
                caller="http",
            )
        )
        assert bulk_res["updated_count"] == 1
        assert bulk_res["updated"][0]["value"] == 7

        sl_res = _unwrap_wf(await _run_wf(wf, "system.settings.list", admin, {"domain": "tracker"}, caller="http"))
        max_item = [s for s in sl_res["settings"] if s["class_path"] == "tracker.triage_max_per_tick"][0]
        assert max_item["value"] == 7 and max_item["effective_value"] == 7

        save_prof = _unwrap_wf(
            await _run_wf(
                wf,
                "system.mode.save_domain_profile",
                admin,
                {
                    "class_path": temp_prof_cp,
                    "extends": "system.mode.sleep",
                    "title": "Temp Test Profile",
                    "description": "Validates mode profile upsert and inherits_from edge",
                    "enabled": True,
                    "schedules": {"tracker.triage.drain": "paused"},
                    "settings": {"tracker.triage_max_per_tick": 2},
                },
                caller="http",
            )
        )
        assert save_prof["status"] == "saved"
        edge_chk = await db.call(
            "query",
            {"query": "SELECT 1 FROM public.catalog_edges WHERE source_class_path = $1::text AND rel_type = 'inherits_from' AND target_class_path = 'system.mode.sleep';", "params": [temp_prof_cp]},
        )
        assert len(edge_chk["data"]) == 1
    finally:
        await _run_wf(
            wf,
            "system.settings.bulk_update",
            admin,
            {"domain": "tracker", "updates": [{"class_path": "tracker.triage_max_per_tick", "value": orig_max}]},
            caller="http",
        )
        await db.call("execute", {"query": "DELETE FROM public.catalog_edges WHERE source_class_path = $1::text;", "params": [temp_prof_cp]})
        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [temp_prof_cp]})
        await db.call("execute", {"query": "DELETE FROM public.catalog_revisions WHERE class_path = $1::text;", "params": [temp_prof_cp]})


@pytest.mark.asyncio
async def test_track4b_live_32b_inc_rca_feat_plan_and_drain() -> None:
    """Live 32B end-to-end test on synthetic INC + FEAT tickets (live sandbox tickets untouched)."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock", timeout=180.0)
    principals = await _make_principals(db)
    member = principals["member"]
    admin = principals["admin"]

    orig_max_row = await db.call("query_one", {"query": "SELECT data->'value' AS v FROM public.catalog_nodes WHERE class_path = 'tracker.triage_max_per_tick';", "params": []})
    orig_max = int(_decode_jsonb_scalar(orig_max_row["data"]["v"]))
    created_keys: list[str] = []

    try:
        # 1. Create synthetic critical INC, failed critical INC (must be skipped by cron drain), critical drain INC, and synthetic FEAT
        inc_1 = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.create",
                member,
                {
                    "ticket_type": "bug",
                    "severity": "critical",
                    "component": "rooms",
                    "title": "[T4B TEST] Blank artifact table grid after ROOM_MANIFEST_UPDATED",
                    "description": "Opening a CSV table artifact and switching tabs replaces selectedArtifact with summary object missing metadata.content.",
                    "source_surface": "portal",
                    "context_snapshot": {
                        "workspace_tab": "Rooms & Chat",
                        "open_modules": [{"class_path": "ui.room.artifacts", "slot": "right"}],
                        "recent_errors": [{"endpoint": "room/artifact/list", "message": "metadata.content undefined"}],
                    },
                },
            )
        )["ticket_key"]
        created_keys.append(inc_1)

        feat_1 = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.create",
                member,
                {
                    "ticket_type": "feature",
                    "severity": "medium",
                    "component": "system",
                    "title": "[T4B TEST] Operating mode status summary widget in Class Explorer",
                    "description": "Add a read-only mode summary widget showing active system.mode and domain override schedules inside Class Explorer.",
                    "source_surface": "portal",
                    "context_snapshot": {"workspace_tab": "System & Topology"},
                },
            )
        )["ticket_key"]
        created_keys.append(feat_1)

        # Verify Guard 3: tracker.ticket.get resolves triage_model_profile from fn_resolve_setting
        get_inc = _unwrap_wf(await _run_wf(wf, "tracker.ticket.get", admin, {"ticket_key": inc_1}))
        resolved_profile = get_inc["triage_model_profile"]
        assert isinstance(resolved_profile, str) and len(resolved_profile) > 0

        # Reject mismatched ticket_type [1004]
        with pytest.raises(FlockError, match=r"\[1004\]"):
            await _run_wf(wf, "tracker.ticket.analyze_inc", admin, {"ticket_key": feat_1, "model_profile": resolved_profile, "force": False})
        with pytest.raises(FlockError, match=r"\[1004\]"):
            await _run_wf(wf, "tracker.ticket.plan_feat", admin, {"ticket_key": inc_1, "model_profile": resolved_profile, "force": False})

        # 2. Live 32B INC RCA
        rca_res = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.analyze_inc",
                admin,
                {"ticket_key": inc_1, "model_profile": resolved_profile, "force": False},
            )
        )
        assert rca_res["status"] == "analyzed", f"Unexpected analyze_inc result: {rca_res}"
        assert rca_res["ai_triage_status"] == "completed"
        assert "Root Cause Hypothesis" in rca_res["rca_summary"]
        assert "Suggested Fix" in rca_res["rca_summary"]

        # force=False skips cleanly
        skip_res = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.analyze_inc",
                admin,
                {"ticket_key": inc_1, "model_profile": resolved_profile, "force": False},
            )
        )
        assert skip_res["status"] == "already_analyzed"

        # force=True re-runs
        rerun_res = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.analyze_inc",
                admin,
                {"ticket_key": inc_1, "model_profile": resolved_profile, "force": True},
            )
        )
        assert rerun_res["status"] == "analyzed"

        # 3. Live 32B FEAT Enhancement Plan
        plan_res = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.plan_feat",
                admin,
                {"ticket_key": feat_1, "model_profile": resolved_profile, "force": False},
            )
        )
        assert plan_res["status"] == "planned", f"Unexpected plan_feat result: {plan_res}"
        assert plan_res["ai_triage_status"] == "completed"
        assert "Automated Enhancement Proposal" in plan_res["enhancement_plan"]
        assert "Recommended First Step" in plan_res["enhancement_plan"]

        # 4. Priority-ordered cron drain test with max_tickets=1 so live medium/low tickets stay untouched
        inc_failed = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.create",
                member,
                {
                    "ticket_type": "bug",
                    "severity": "critical",
                    "component": "portal",
                    "title": "[T4B TEST] Failed critical ticket must not auto-retry",
                    "description": "Pre-marked ai_triage_status=failed so cron drain skips it.",
                    "source_surface": "portal",
                },
            )
        )["ticket_key"]
        created_keys.append(inc_failed)
        await _run_wf(wf, "tracker.ticket.update", admin, {"ticket_key": inc_failed, "ai_triage_status": "failed"})

        inc_drain = _unwrap_wf(
            await _run_wf(
                wf,
                "tracker.ticket.create",
                member,
                {
                    "ticket_type": "bug",
                    "severity": "critical",
                    "component": "workflows",
                    "title": "[T4B TEST] Critical drain target bug",
                    "description": "Cron drain with max_tickets=1 should pick this critical bug first.",
                    "source_surface": "portal",
                },
            )
        )["ticket_key"]
        created_keys.append(inc_drain)

        await _run_wf(
            wf,
            "system.settings.bulk_update",
            admin,
            {"domain": "tracker", "updates": [{"class_path": "tracker.triage_max_per_tick", "value": 1}]},
            caller="http",
        )
        drain_res = _unwrap_wf(await _run_wf(wf, "tracker.triage.drain", admin, {}, caller="cron"))
        assert drain_res["status"] == "completed"
        assert drain_res["selected_count"] == 1
        assert drain_res["processed_keys"] == [inc_drain]
        assert drain_res["succeeded_count"] == 1 and drain_res["failed_count"] == 0

        # Confirm failed ticket stayed untouched ('failed')
        chk_fail = _unwrap_wf(await _run_wf(wf, "tracker.ticket.get", admin, {"ticket_key": inc_failed}))
        assert chk_fail["ticket"]["ai_triage_status"] == "failed"
    finally:
        await _run_wf(
            wf,
            "system.settings.bulk_update",
            admin,
            {"domain": "tracker", "updates": [{"class_path": "tracker.triage_max_per_tick", "value": orig_max}]},
            caller="http",
        )
        await db.call(
            "execute",
            {"query": "DELETE FROM public.data_records WHERE class_path = 'tracker.ticket' AND external_key = ANY($1::text[]);", "params": [created_keys]},
        )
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
        await db.call("execute", {"query": f"SELECT setval('public.tracker_inc_seq', {max(1, inc_n)}, {'true' if inc_n > 0 else 'false'});", "params": []})
        await db.call("execute", {"query": f"SELECT setval('public.tracker_feat_seq', {max(1, feat_n)}, {'true' if feat_n > 0 else 'false'});", "params": []})


@pytest.mark.asyncio
async def test_track4c_legislation_and_news_sleep_opt_in_and_rca_noise_filter() -> None:
    """Verify legislation/news sleep opt-in modes, fn_resolve_setting wiring, zero GPU cron collisions, and RCA noise-filter rubric."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    admin = (await _make_principals(db))["admin"]

    # 1. Verify mode nodes & inherits_from -> system.mode.sleep edges for tracker, legislation, news
    mode_rows = await db.call(
        "query",
        {
            "query": """
            SELECT class_path, parent_class_path, kind, domain, is_locked, enabled
            FROM public.catalog_nodes
            WHERE class_path = ANY($1::text[])
            ORDER BY class_path;
            """,
            "params": [["legislation.mode.sleep", "news.mode.sleep", "tracker.mode.sleep"]],
        },
    )
    assert [r["class_path"] for r in mode_rows["data"]] == [
        "legislation.mode.sleep",
        "news.mode.sleep",
        "tracker.mode.sleep",
    ]
    for mr in mode_rows["data"]:
        assert mr["kind"] == "mode"
        assert mr["is_locked"] is False
        assert mr["enabled"] is True

    edge_rows = await db.call(
        "query",
        {
            "query": """
            SELECT source_class_path
            FROM public.catalog_edges
            WHERE rel_type = 'inherits_from'
              AND target_class_path = 'system.mode.sleep'
            ORDER BY source_class_path;
            """,
            "params": [],
        },
    )
    sources = [r["source_class_path"] for r in edge_rows["data"]]
    assert {"legislation.mode.sleep", "news.mode.sleep", "tracker.mode.sleep"}.issubset(set(sources))

    # 2. Verify zero '| default(' across pipelines + RCA noise-filter rubric in tracker.ticket.analyze_inc
    wf_check = await db.call(
        "query",
        {
            "query": """
            SELECT class_path, data::text AS data_txt
            FROM public.catalog_nodes
            WHERE class_path = ANY($1::text[])
            ORDER BY class_path;
            """,
            "params": [
                [
                    "legislation.pipeline.sync",
                    "legislation.pipeline.sync_federal_register",
                    "legislation.pipeline.analyze_backlog",
                    "legislation.pipeline.sync_indicators",
                    "news.pipeline.sync",
                    "tracker.ticket.analyze_inc",
                ]
            ],
        },
    )
    assert len(wf_check["data"]) == 6
    by_cp = {
        r["class_path"]: (r["data_txt"] if isinstance(r["data_txt"], str) else json.dumps(r["data_txt"]))
        for r in wf_check["data"]
    }
    for cp, txt in by_cp.items():
        assert "| default(" not in txt and "|default(" not in txt, f"Forbidden default filter in {cp}"
    inc_obj = json.loads(by_cp["tracker.ticket.analyze_inc"])
    rca_prompt = [s["params"]["prompt"] for s in inc_obj["steps"] if s["id"] == "run_llm_rca"][0]
    assert "STRICT EVIDENCE & NOISE-FILTER RUBRIC" in rca_prompt
    assert '"confidence": "low"' in rca_prompt

    async def _cron_map() -> dict[str, dict]:
        res = await db.call(
            "query",
            {"query": "SELECT class_path, cron_expression, active_mode, schedule_source FROM public.fn_resolve_cron_workflows();", "params": []},
        )
        return {r["class_path"]: r for r in res["data"]}

    async def _setting_map() -> dict[str, dict]:
        out: dict[str, dict] = {}
        for scp in (
            "legislation.ingest_limit",
            "legislation.max_analyze",
            "legislation.fr_max_analyze",
            "news.max_stories_per_run",
            "tracker.triage_max_per_tick",
        ):
            r = await db.call("query_one", {"query": "SELECT public.fn_resolve_setting($1::text) AS r;", "params": [scp]})
            out[scp] = _decode_jsonb_scalar(r["data"]["r"])
        return out

    async def _resolve_policy_sql(cp: str, params: list[str]) -> dict:
        row = await db.call(
            "query_one",
            {"query": "SELECT data->'steps'->0->'params'->>'query' AS q FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [cp]},
        )
        res = await db.call("query_one", {"query": row["data"]["q"], "params": params})
        return res["data"]

    try:
        # 3. Baseline ('default') resolution checks
        cron_def = await _cron_map()
        assert cron_def["legislation.pipeline.sync"]["cron_expression"] == "0 */4 * * *"
        assert cron_def["legislation.pipeline.sync"]["schedule_source"] == "baseline"
        assert cron_def["legislation.pipeline.analyze_backlog"]["cron_expression"] == "15,45 * * * *"
        assert cron_def["legislation.pipeline.analyze_backlog"]["schedule_source"] == "baseline"
        assert cron_def["news.pipeline.sync"]["cron_expression"] == "52 */2 * * *"
        assert cron_def["news.pipeline.sync"]["schedule_source"] == "baseline"
        assert cron_def["tracker.triage.drain"]["cron_expression"] == "paused"

        set_def = await _setting_map()
        assert set_def["legislation.ingest_limit"]["value"] == 20 and set_def["legislation.ingest_limit"]["effective_source"] == "base"
        assert set_def["legislation.max_analyze"]["value"] == 5 and set_def["legislation.max_analyze"]["effective_source"] == "base"
        assert set_def["legislation.fr_max_analyze"]["value"] == 3 and set_def["legislation.fr_max_analyze"]["effective_source"] == "base"
        assert set_def["news.max_stories_per_run"]["value"] == 6 and set_def["news.max_stories_per_run"]["effective_source"] == "base"
        assert set_def["tracker.triage_max_per_tick"]["value"] == 3 and set_def["tracker.triage_max_per_tick"]["effective_source"] == "base"

        pol_def_sync = await _resolve_policy_sql("legislation.pipeline.sync", ["system", "system", "cron", "", "", "", "", ""])
        pol_def_backlog = await _resolve_policy_sql("legislation.pipeline.analyze_backlog", ["system", "system", "cron", "", "", "", "", "", ""])
        pol_def_fr = await _resolve_policy_sql("legislation.pipeline.sync_federal_register", ["system", "system", "cron", "", "", "", "", "", "", "", "", ""])
        pol_def_news = await _resolve_policy_sql("news.pipeline.sync", ["system", "system", "cron"])
        assert pol_def_sync["ingest_limit"] == 20
        assert pol_def_backlog["max_analyze"] == 5
        assert pol_def_fr["max_analyze"] == 3
        assert pol_def_news["max_stories_per_run"] == 6

        # 4. Activate 'sleep' mode and verify domain_profiles, crons, settings, & resolve_sync_policy wiring
        set_sleep = _unwrap_wf(await _run_wf(wf, "system.mode.set", admin, {"mode": "sleep", "expires_in_minutes": 30}, caller="http"))
        assert set_sleep["active_mode"] == "sleep"

        st_res = _unwrap_wf(await _run_wf(wf, "system.mode.status", admin, {}, caller="http"))
        doms = {dp["domain"] for dp in st_res["domain_profiles"]}
        assert {"legislation", "news", "tracker"}.issubset(doms)

        cron_sleep = await _cron_map()
        assert cron_sleep["tracker.triage.drain"]["cron_expression"] == "10,40 * * * *"
        assert cron_sleep["tracker.triage.drain"]["schedule_source"] == "mode:tracker.mode.sleep"
        assert cron_sleep["legislation.pipeline.sync"]["cron_expression"] == "0 */1 * * *"
        assert cron_sleep["legislation.pipeline.sync"]["schedule_source"] == "mode:legislation.mode.sleep"
        assert cron_sleep["legislation.pipeline.analyze_backlog"]["cron_expression"] == "15,45 * * * *"
        assert cron_sleep["legislation.pipeline.analyze_backlog"]["schedule_source"] == "mode:legislation.mode.sleep"
        assert cron_sleep["news.pipeline.sync"]["cron_expression"] == "52 */1 * * *"
        assert cron_sleep["news.pipeline.sync"]["schedule_source"] == "mode:news.mode.sleep"

        # Verify zero GPU cron minute-slot collisions across a full 4-hour overnight window (00:00..03:59)
        gpu_crons = {
            cp: cron_sleep[cp]["cron_expression"]
            for cp in (
                "tracker.triage.drain",
                "legislation.pipeline.sync",
                "legislation.pipeline.sync_federal_register",
                "legislation.pipeline.analyze_backlog",
                "news.pipeline.sync",
            )
        }
        t0 = datetime(2026, 11, 28, 0, 0, 0, tzinfo=timezone.utc)
        for m in range(240):
            dt = t0 + timedelta(minutes=m)
            firing = [cp for cp, expr in gpu_crons.items() if cron_matches(expr, dt)]
            assert len(firing) <= 1, f"GPU cron collision at {dt.isoformat()}: {firing}"

        set_sleep_map = await _setting_map()
        assert set_sleep_map["legislation.ingest_limit"]["value"] == 100
        assert set_sleep_map["legislation.ingest_limit"]["base_value"] == 20
        assert set_sleep_map["legislation.ingest_limit"]["effective_source"] == "mode:legislation.mode.sleep"
        assert set_sleep_map["legislation.max_analyze"]["value"] == 10
        assert set_sleep_map["legislation.max_analyze"]["base_value"] == 5
        assert set_sleep_map["legislation.max_analyze"]["effective_source"] == "mode:legislation.mode.sleep"
        assert set_sleep_map["legislation.fr_max_analyze"]["value"] == 6
        assert set_sleep_map["legislation.fr_max_analyze"]["base_value"] == 3
        assert set_sleep_map["legislation.fr_max_analyze"]["effective_source"] == "mode:legislation.mode.sleep"
        assert set_sleep_map["news.max_stories_per_run"]["value"] == 12
        assert set_sleep_map["news.max_stories_per_run"]["base_value"] == 6
        assert set_sleep_map["news.max_stories_per_run"]["effective_source"] == "mode:news.mode.sleep"
        assert set_sleep_map["tracker.triage_max_per_tick"]["value"] == 5
        assert set_sleep_map["tracker.triage_max_per_tick"]["effective_source"] == "mode:tracker.mode.sleep"

        pol_slp_sync = await _resolve_policy_sql("legislation.pipeline.sync", ["system", "system", "cron", "", "", "", "", ""])
        pol_slp_backlog = await _resolve_policy_sql("legislation.pipeline.analyze_backlog", ["system", "system", "cron", "", "", "", "", "", ""])
        pol_slp_fr = await _resolve_policy_sql("legislation.pipeline.sync_federal_register", ["system", "system", "cron", "", "", "", "", "", "", "", "", ""])
        pol_slp_news = await _resolve_policy_sql("news.pipeline.sync", ["system", "system", "cron"])
        assert pol_slp_sync["ingest_limit"] == 100
        assert pol_slp_backlog["max_analyze"] == 10
        assert pol_slp_fr["max_analyze"] == 6
        assert pol_slp_news["max_stories_per_run"] == 12

        # Manual invocation of analyze_backlog with empty {} must still fail [1004] (zero-default)
        with pytest.raises(FlockError, match=r"\[1004\]"):
            await _run_wf(wf, "legislation.pipeline.analyze_backlog", admin, {}, caller="http")
    finally:
        await _run_wf(wf, "system.mode.set", admin, {"mode": "auto", "expires_in_minutes": 0}, caller="http")
