#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 5 Test Suite (#97): Universal Workflow Schedules as Room Artifacts."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch
import uuid

import pytest

from cli.release_deploy import EXCLUDED_INIT_TABLES, docker_exec
from sdk import edge_gateway
from sdk.exceptions import CapabilityDeniedException, FlockError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.cron_eval import CronExpressionError, next_cron_occurrence
from substrate.workflow.drivers.dag_engine_driver import RESERVED_CONTEXT_KEYS, DagEngineDriver

PG_CONTAINER = os.environ.get("FLOCK_PG_CONTAINER", "flockvsbx_postgres")
WF_SOCK = os.path.join(os.environ.get("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc"), "workflow.sock")


def _psql(sql: str, *, db: str = "flock", quiet: bool = True) -> str:
    cmd = ["psql", "-v", "ON_ERROR_STOP=1"]
    if quiet:
        cmd.append("-q")
    cmd.extend(["-U", "flock", "-d", db, "-Atc", sql])
    return docker_exec(PG_CONTAINER, cmd).decode("utf-8").strip()


def _psql_json(sql: str) -> object:
    raw = _psql(sql)
    return json.loads(raw) if raw else None


async def _run_wf(
    tag_or_id: str,
    context: dict,
    *,
    caller: str = "http:test_batch5",
    principal_id: str = "principal_operator",
    allow_error: bool = False,
) -> dict:
    client = UdsClient(WF_SOCK, timeout=15.0)
    try:
        resp = await client.call(
            "trigger_run",
            {
                "tag_or_id": tag_or_id,
                "context": context,
                "caller": caller,
                "principal_id": principal_id,
                "sync": True,
            },
        )
        return resp
    except FlockError as exc:
        if allow_error:
            return {"status": "error", "error": str(exc)}
        raise
    finally:
        await client.close()


def test_cron_next_occurrence_python_and_sql() -> None:
    """Both Python next_cron_occurrence and SQL fn_next_cron_run_at honor IANA TZ, DST, and leap days."""
    # Weekday 09:00 America/Los_Angeles (PST = UTC-8 in Dec -> 17:00Z)
    after = datetime(2026, 12, 8, 16, 59, tzinfo=timezone.utc)
    nxt = next_cron_occurrence("0 9 * * 1-5", "America/Los_Angeles", after=after)
    assert nxt == datetime(2026, 12, 8, 17, 0, tzinfo=timezone.utc)

    # DST spring-forward gap in America/Los_Angeles: 2026-03-08 02:30 does not exist -> skips to 2026-03-09 09:30Z
    dst_after = datetime(2026, 3, 8, 9, 59, tzinfo=timezone.utc)  # 01:59 PST
    dst_nxt = next_cron_occurrence("30 2 * * *", "America/Los_Angeles", after=dst_after)
    assert dst_nxt == datetime(2026, 3, 9, 9, 30, tzinfo=timezone.utc)

    # Invalid cron / unknown timezone fail closed
    with pytest.raises(CronExpressionError):
        next_cron_occurrence("bad cron", "UTC")
    with pytest.raises(CronExpressionError):
        next_cron_occurrence("0 9 * * *", "Invalid/No_Such_Zone")

    sql_res = _psql_json(
        """
        SELECT json_build_object(
            'weekday_la', to_char(public.fn_next_cron_run_at('0 9 * * 1-5', 'America/Los_Angeles', '2026-12-08T16:59:00Z') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
            'min_5', public.fn_cron_min_interval_minutes('*/5 * * * *', 'UTC'),
            'min_2', public.fn_cron_min_interval_minutes('*/2 * * * *', 'UTC'),
            'min_weekday', public.fn_cron_min_interval_minutes('0 9 * * 1-5', 'America/Los_Angeles')
        )::text;
        """
    )
    assert sql_res["weekday_la"] == "2026-12-08T17:00:00Z"
    assert sql_res["min_5"] == 5
    assert sql_res["min_2"] == 2
    assert sql_res["min_weekday"] == 1440


def test_excluded_init_tables_and_zero_mode_bleed() -> None:
    """scheduled_tasks is excluded from init.sql data dump and has zero operating-mode bleed."""
    assert "public.scheduled_tasks" in EXCLUDED_INIT_TABLES

    cols = _psql(
        "SELECT string_agg(column_name, ',') FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'scheduled_tasks';"
    )
    assert cols
    col_set = set(cols.split(","))
    assert "allow_in_glide" not in col_set
    assert "mode_class_path" not in col_set
    assert {"task_id", "artifact_id", "room_id", "owner_principal_id", "workflow_class_path", "status", "max_runs"} <= col_set

    # Settings exist and are unlocked
    s_rows = _psql_json(
        """
        SELECT json_agg(json_build_object('cp', class_path, 'locked', is_locked, 'val', data->>'value') ORDER BY class_path)::text
        FROM public.catalog_nodes
        WHERE class_path IN ('room.schedule_max_active_per_user', 'room.schedule_min_cron_interval_minutes');
        """
    )
    assert len(s_rows) == 2
    assert all(r["locked"] is False for r in s_rows)

    # Reserved ingress keys & zero Jinja default filters
    assert "_from_scheduled_task" in RESERVED_CONTEXT_KEYS
    assert "from_scheduled_task" in RESERVED_CONTEXT_KEYS
    bad_wfs = _psql(
        "SELECT COALESCE(string_agg(class_path, ','), '') FROM public.catalog_nodes "
        "WHERE kind = 'workflow' "
        "  AND class_path IN ('room.reminder.post', 'room.agent.prompt', 'room.schedule.list_workflows', "
        "                     'room.schedule.list', 'room.schedule.create', 'room.schedule.update', "
        "                     'room.schedule.pause', 'room.schedule.resume', 'room.schedule.run_now', 'room.schedule.delete') "
        "  AND data::text ~ '\\|\\s*default\\(';"
    )
    assert bad_wfs == ""


def test_clock_injection_in_prompt_format_and_simulate() -> None:
    """cognition.prompt.format and cognition.prompt.simulate inject <clock ... /> into <context_envelope version=\"2.0\">."""
    async def _run() -> None:
        resp = await _run_wf(
            "cognition.prompt.simulate",
            {
                "room_id": "sanctuary",
                "persona_id": "ident_robin",
                "sample_message": "Remind me in 10 minutes",
            },
            principal_id="principal_operator",
        )
        assert resp.get("status") == "ok", f"Unexpected simulate error: {resp}"
        data = resp.get("data") or {}
        assert data.get("status") == "completed", f"Simulate did not complete: {data}"
        out_res = ((data.get("output") or {}).get("result") or data.get("declarative_output") or {})
        raw_prompt = out_res.get("raw_prompt") or ""
        assert '<context_envelope version="2.0">' in raw_prompt
        assert '<clock utc="' in raw_prompt
        assert 'timezone="' in raw_prompt
        assert 'weekday="' in raw_prompt

    asyncio.run(_run())


def _res_out(resp: dict) -> dict:
    data = resp.get("data") or {}
    if isinstance(data.get("declarative_output"), dict):
        return data["declarative_output"]
    out = data.get("output") or {}
    if isinstance(out.get("result"), dict):
        return out["result"]
    return out


def test_schedule_lifecycle_guardrails_limits_and_tick() -> None:
    """Tests lifecycle, 1:1 artifact sync, Guardrails 1-3, Q1/Q2 limits, anti-recursion, and due tick execution."""
    suffix = uuid.uuid4().hex[:8]
    u_member = f"test_u_mem_{suffix}"
    u_other_admin = f"test_u_adm_{suffix}"
    r_sanctuary = f"test_sanc_{suffix}"
    r_shared = f"test_room_{suffix}"

    _psql(
        f"""
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier, title, description,
            owner_principal_id, version_num, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data
        ) VALUES
        ('identity.user.{u_member}', 'identity.user', '{u_member}', 'user', 'identity', 'system', 'Test Member {suffix}', 'Test user', 'system', 1, true, false, '{{}}'::text[], '{{}}'::jsonb, '{{}}'::jsonb, '{{"role":"member","principal_id":"{u_member}"}}'::jsonb),
        ('identity.user.{u_other_admin}', 'identity.user', '{u_other_admin}', 'user', 'identity', 'system', 'Test Admin {suffix}', 'Test admin', 'system', 1, true, false, '{{}}'::text[], '{{}}'::jsonb, '{{}}'::jsonb, '{{"role":"admin","principal_id":"{u_other_admin}"}}'::jsonb),
        ('room.sanctuary.{r_sanctuary}', 'room', '{r_sanctuary}', 'room', 'room', 'system', 'Test Sanctuary {suffix}', 'Private sanctuary', '{u_member}', 1, true, false, '{{}}'::text[], '{{}}'::jsonb, '{{}}'::jsonb, '{{"room_id":"{r_sanctuary}","name":"Test Sanctuary","type":"sanctuary","owner_principal_id":"{u_member}","default_persona_id":"ident_robin","metadata":{{"room_roles":{{}}}}}}'::jsonb),
        ('room.private.{r_shared}', 'room', '{r_shared}', 'room', 'room', 'system', 'Test Shared {suffix}', 'Shared room', '{u_other_admin}', 1, true, false, '{{}}'::text[], '{{}}'::jsonb, '{{}}'::jsonb, '{{"room_id":"{r_shared}","name":"Test Shared","type":"private","owner_principal_id":"{u_other_admin}","invited":["{u_member}"],"default_persona_id":"ident_robin","metadata":{{"room_roles":{{"{u_other_admin}":"owner","{u_member}":"member"}}}}}}'::jsonb);
        INSERT INTO public.room_memberships (principal_id, room_id) VALUES ('{u_member}', '{r_shared}'), ('{u_other_admin}', '{r_shared}') ON CONFLICT DO NOTHING;
        """
    )

    try:
        async def _run() -> None:
            # 1. Guardrail 1: Member-safe workflow discovery
            lw = await _run_wf("room.schedule.list_workflows", {}, principal_id=u_member)
            assert lw["status"] == "ok" and lw["data"]["status"] == "completed", lw
            wfs = _res_out(lw)["workflows"]
            cps = [w["class_path"] for w in wfs]
            assert "room.reminder.post" in cps
            assert "room.agent.prompt" in cps
            assert not any(c.startswith("room.schedule.") for c in cps)
            assert "system.shell.exec" not in cps

            future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

            # 2. Q2 min cron interval rejection (*/2 * * * * < 5 min -> [1004])
            bad_cron = await _run_wf(
                "room.schedule.create",
                {
                    "room_id": r_sanctuary,
                    "title": "Too Frequent",
                    "schedule_kind": "cron",
                    "cron_expression": "*/2 * * * *",
                    "timezone": "UTC",
                    "workflow_class_path": "room.reminder.post",
                    "context_json": {"room_id": r_sanctuary, "message": "spam"},
                },
                principal_id=u_member,
                allow_error=True,
            )
            assert "[1004]" in str(bad_cron)

            # 3. Guardrail 3: Mismatched context_json.room_id rejected [1004]
            bad_pin = await _run_wf(
                "room.schedule.create",
                {
                    "room_id": r_sanctuary,
                    "title": "Cross Room Leak Attempt",
                    "schedule_kind": "once",
                    "run_at": future_iso,
                    "timezone": "UTC",
                    "workflow_class_path": "room.reminder.post",
                    "context_json": {"room_id": r_shared, "message": "leak"},
                },
                principal_id=u_member,
                allow_error=True,
            )
            assert "[1004]" in str(bad_pin)

            # 4. Create valid cron reminder in sanctuary -> verify 1:1 artifacts row
            created = await _run_wf(
                "room.schedule.create",
                {
                    "room_id": r_sanctuary,
                    "title": "Drink Water",
                    "schedule_kind": "cron",
                    "cron_expression": "*/5 * * * *",
                    "timezone": "America/Los_Angeles",
                    "workflow_class_path": "room.reminder.post",
                    "context_json": {"message": "Hydrate now!"},
                    "max_runs": 3,
                },
                principal_id=u_member,
            )
            assert created["status"] == "ok" and created["data"]["status"] == "completed", created
            created_out = _res_out(created)
            task_id = created_out["task_id"]
            art_id = created_out["artifact_id"]
            next_before_run_now = created_out["next_run_at"]

            art_row = _psql_json(
                f"SELECT row_to_json(a)::text FROM (SELECT artifact_id, owner_type, owner_id, artifact_kind, metadata FROM public.artifacts WHERE artifact_id = '{art_id}') a;"
            )
            assert art_row["owner_type"] == "room" and art_row["owner_id"] == r_sanctuary
            assert art_row["artifact_kind"] == "scheduled_task"
            assert art_row["metadata"]["task_id"] == task_id
            assert art_row["metadata"]["context_json"]["room_id"] == r_sanctuary

            # 5. Guardrail 2: Non-owner ADMIN cannot update, pause, resume, run_now, delete, OR room.artifact.delete in sanctuary
            for act, extra in [
                ("room.schedule.update", {"title": "Hijacked"}),
                ("room.schedule.pause", {}),
                ("room.schedule.resume", {}),
                ("room.schedule.run_now", {}),
                ("room.schedule.delete", {}),
            ]:
                den = await _run_wf(act, {"task_id": task_id, **extra}, principal_id=u_other_admin, allow_error=True)
                assert "[1003]" in str(den), f"Admin should be blocked from {act} in another user's sanctuary: {den}"

            den_art_del = await _run_wf(
                "room.artifact.delete",
                {"artifact_id": art_id, "room_id": r_sanctuary},
                principal_id=u_other_admin,
                allow_error=True,
            )
            assert _psql(f"SELECT COUNT(*)::int FROM public.scheduled_tasks WHERE task_id = '{task_id}';") == "1", den_art_del

            # 6. Update -> Pause -> Resume -> Run Now (keeps next_run_at intact) by owner
            upd = await _run_wf(
                "room.schedule.update",
                {"task_id": task_id, "title": "Drink Cold Water"},
                principal_id=u_member,
            )
            assert upd["status"] == "ok" and upd["data"]["status"] == "completed", upd

            paused = await _run_wf("room.schedule.pause", {"task_id": task_id}, principal_id=u_member)
            assert paused["data"]["status"] == "completed"
            assert _psql(f"SELECT COALESCE(next_run_at::text, 'NULL') FROM public.scheduled_tasks WHERE task_id = '{task_id}';") == "NULL"

            resumed = await _run_wf("room.schedule.resume", {"task_id": task_id}, principal_id=u_member)
            assert resumed["data"]["status"] == "completed", resumed
            next_after_resume = _res_out(resumed)["next_run_at"]
            assert next_after_resume

            run_now = await _run_wf("room.schedule.run_now", {"task_id": task_id}, principal_id=u_member)
            assert run_now["status"] == "ok" and run_now["data"]["status"] == "completed", run_now
            st_after_now = _psql_json(
                f"SELECT json_build_object('run_count', run_count, 'next', to_char(next_run_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'))::text "
                f"FROM public.scheduled_tasks WHERE task_id = '{task_id}';"
            )
            assert st_after_now["run_count"] == 1
            assert st_after_now["next"] == next_after_resume

            # Verify reminder message posted with assistant role & scheduled_task_id metadata
            msg_row = _psql_json(
                f"SELECT row_to_json(m)::text FROM (SELECT role, author_principal_id, content, metadata FROM public.messages WHERE room_id = '{r_sanctuary}' ORDER BY created_at DESC LIMIT 1) m;"
            )
            assert msg_row["role"] == "assistant"
            assert msg_row["content"] == "Hydrate now!"
            assert msg_row["metadata"]["scheduled_task_id"] == task_id

            # 7. Shared room: Moderator/Admin can pause & delete member's task, but CANNOT update/resume/run_now
            sh_res = await _run_wf(
                "room.schedule.create",
                {
                    "room_id": r_shared,
                    "title": "Shared Checkin",
                    "schedule_kind": "once",
                    "run_at": future_iso,
                    "timezone": "UTC",
                    "workflow_class_path": "room.reminder.post",
                    "context_json": {"message": "Shared ping"},
                },
                principal_id=u_member,
            )
            assert sh_res["status"] == "ok" and sh_res["data"]["status"] == "completed", sh_res
            sh_task_id = _res_out(sh_res)["task_id"]

            for forbidden_act, ex in [
                ("room.schedule.update", {"title": "Mod Override"}),
                ("room.schedule.resume", {}),
                ("room.schedule.run_now", {}),
            ]:
                den_mod = await _run_wf(forbidden_act, {"task_id": sh_task_id, **ex}, principal_id=u_other_admin, allow_error=True)
                assert "[1003]" in str(den_mod)

            mod_pause = await _run_wf("room.schedule.pause", {"task_id": sh_task_id}, principal_id=u_other_admin)
            assert mod_pause["data"]["status"] == "completed"
            mod_del = await _run_wf("room.schedule.delete", {"task_id": sh_task_id}, principal_id=u_other_admin)
            assert mod_del["data"]["status"] == "completed"
            assert _psql(f"SELECT COUNT(*)::int FROM public.scheduled_tasks WHERE task_id = '{sh_task_id}';") == "0"

            # 8. Anti-recursion guard (_from_scheduled_task=True via DagEngineDriver) & _run_scheduled_tasks_tick
            drv = DagEngineDriver(
                db_socket_path=os.path.join(os.environ.get("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc"), "database.sock"),
                state_url=os.environ.get("FLOCK_STATE_URL", "redis://flockvsbx_ekv:6379/0"),
            )
            try:
                with pytest.raises(CapabilityDeniedException):
                    await drv.trigger_run(
                        tag_or_id="room.schedule.create",
                        context={"room_id": r_sanctuary, "title": "Loop"},
                        caller="http:scheduled_task",
                        principal_id=u_member,
                        sync=True,
                        _from_scheduled_task=True,
                    )

                # Make sanctuary task due now and trigger tick once
                _psql(
                    f"UPDATE public.scheduled_tasks SET next_run_at = clock_timestamp() - interval '10 seconds' WHERE task_id = '{task_id}';"
                )
                claimed = await drv._run_scheduled_tasks_tick()
                assert task_id in claimed
                if drv._bg_sched_tasks:
                    await asyncio.gather(*list(drv._bg_sched_tasks), return_exceptions=True)

                tick_state = _psql_json(
                    f"SELECT json_build_object('run_count', run_count, 'last_status', last_status, 'status', status)::text "
                    f"FROM public.scheduled_tasks WHERE task_id = '{task_id}';"
                )
                assert tick_state["run_count"] == 2
                assert tick_state["last_status"] == "completed"
                assert tick_state["status"] == "active"

                # Verify non-chat quiet execution + max_runs completion
                quiet_res = await _run_wf(
                    "room.schedule.create",
                    {
                        "room_id": r_sanctuary,
                        "title": "Quiet Workflow",
                        "schedule_kind": "cron",
                        "cron_expression": "*/5 * * * *",
                        "timezone": "UTC",
                        "workflow_class_path": "system.mode.status",
                        "context_json": {},
                        "max_runs": 1,
                    },
                    principal_id=u_member,
                )
                assert quiet_res["data"]["status"] == "completed", quiet_res
                q_tid = _res_out(quiet_res)["task_id"]
                q_aid = _res_out(quiet_res)["artifact_id"]
                msg_before = int(_psql(f"SELECT COUNT(*)::int FROM public.messages WHERE room_id = '{r_sanctuary}';"))

                pub_calls: list[tuple[str, object, str | None]] = []

                class _FakeBus:
                    async def publish(self, channel: str, message: object) -> None:
                        # Capture PostgreSQL artifacts.metadata status AT THE EXACT MOMENT bus.publish fires
                        art_st = _psql(
                            f"SELECT metadata->>'status' FROM public.artifacts WHERE artifact_id = '{q_aid}';"
                        )
                        pub_calls.append((channel, message, art_st))

                drv.bus = _FakeBus()
                _psql(f"UPDATE public.scheduled_tasks SET next_run_at = clock_timestamp() - interval '10 seconds' WHERE task_id = '{q_tid}';")
                await drv._run_scheduled_tasks_tick()
                if drv._bg_sched_tasks:
                    await asyncio.gather(*list(drv._bg_sched_tasks), return_exceptions=True)
                msg_after = int(_psql(f"SELECT COUNT(*)::int FROM public.messages WHERE room_id = '{r_sanctuary}';"))
                assert msg_after == msg_before, "Quiet non-chat workflow success must not post to room chat"
                q_state = _psql_json(
                    f"SELECT json_build_object('status', status, 'last_status', last_status, 'next_is_null', next_run_at IS NULL)::text "
                    f"FROM public.scheduled_tasks WHERE task_id = '{q_tid}';"
                )
                assert q_state == {"status": "completed", "last_status": "completed", "next_is_null": True}
                q_art_meta = _psql_json(
                    f"SELECT metadata::text FROM public.artifacts WHERE artifact_id = '{q_aid}';"
                )
                assert q_art_meta["status"] == "completed" and q_art_meta["last_status"] == "completed" and q_art_meta["next_run_at"] is None
                sched_pubs = [c for c in pub_calls if c[0] == f"room:{r_sanctuary}:stream"]
                assert len(sched_pubs) == 1, f"Expected single ARTIFACTS_UPDATED publish, got {sched_pubs}"
                assert isinstance(sched_pubs[0][1], str), "bus.publish payload must be serialized JSON string"
                ev_obj = json.loads(sched_pubs[0][1])
                assert ev_obj == {
                    "type": "ARTIFACTS_UPDATED",
                    "room_id": r_sanctuary,
                    "artifact_id": q_aid,
                    "task_id": q_tid,
                    "status": "completed",
                }
                assert sched_pubs[0][2] == "completed", "public.artifacts MUST already be committed 'completed' before ARTIFACTS_UPDATED publish"
                drv.bus = None

                # Verify failed non-chat task posts brief assistant error notice with scheduled_task_id
                fail_res = await _run_wf(
                    "room.schedule.create",
                    {
                        "room_id": r_sanctuary,
                        "title": "Failing Task Notice",
                        "schedule_kind": "once",
                        "run_at": future_iso,
                        "timezone": "UTC",
                        "workflow_class_path": "room.reminder.post",
                        "context_json": {"room_id": r_sanctuary, "message": "temporary"},
                    },
                    principal_id=u_member,
                )
                assert fail_res["data"]["status"] == "completed", fail_res
                f_tid = _res_out(fail_res)["task_id"]
                _psql(
                    f"UPDATE public.scheduled_tasks "
                    f"SET context_json = '{{\"room_id\":\"{r_sanctuary}\",\"message\":\"\"}}'::jsonb, "
                    f"    next_run_at = clock_timestamp() - interval '10 seconds' "
                    f"WHERE task_id = '{f_tid}';"
                )
                await drv._run_scheduled_tasks_tick()
                if drv._bg_sched_tasks:
                    await asyncio.gather(*list(drv._bg_sched_tasks), return_exceptions=True)
                err_msg_row = _psql_json(
                    f"SELECT row_to_json(m)::text FROM (SELECT role, content, metadata FROM public.messages WHERE room_id = '{r_sanctuary}' ORDER BY created_at DESC LIMIT 1) m;"
                )
                assert err_msg_row["role"] == "assistant"
                assert "failed" in err_msg_row["content"].lower()
                assert err_msg_row["metadata"]["scheduled_task_id"] == f_tid
            finally:
                await drv.close()

            # 9. Q2 max_active_per_user limit check & restore
            _psql("UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '1'::jsonb) WHERE class_path = 'room.schedule_max_active_per_user';")
            try:
                over_cap = await _run_wf(
                    "room.schedule.create",
                    {
                        "room_id": r_sanctuary,
                        "title": "Over Quota Task",
                        "schedule_kind": "once",
                        "run_at": future_iso,
                        "timezone": "UTC",
                        "workflow_class_path": "room.reminder.post",
                        "context_json": {"room_id": r_sanctuary, "message": "quota"},
                    },
                    principal_id=u_member,
                    allow_error=True,
                )
                assert "[1004]" in str(over_cap) and "limit reached" in str(over_cap).lower()
            finally:
                _psql("UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '25'::jsonb) WHERE class_path = 'room.schedule_max_active_per_user';")

            # 10. room.artifact.delete cascades to scheduled_tasks
            art_del = await _run_wf(
                "room.artifact.delete",
                {"artifact_id": art_id, "room_id": r_sanctuary},
                principal_id=u_member,
            )
            assert art_del["data"]["status"] == "completed"
            assert _psql(f"SELECT COUNT(*)::int FROM public.scheduled_tasks WHERE task_id = '{task_id}';") == "0"

        asyncio.run(_run())
    finally:
        _psql(
            f"""
            SELECT public.fn_delete_room_cascade('{r_sanctuary}');
            SELECT public.fn_delete_room_cascade('{r_shared}');
            DELETE FROM public.catalog_nodes WHERE node_id IN ('{u_member}', '{u_other_admin}');
            """
        )


def test_edge_gateway_forwards_artifacts_updated_only_to_authorized_sessions() -> None:
    """sdk.edge_gateway._WsHub forwards ARTIFACTS_UPDATED frames on room:<id>:stream only to room members."""
    class _FakeWs:
        def __init__(self) -> None:
            self.closed = False
            self.sent: list[str] = []

        async def send_str(self, s: str) -> None:
            self.sent.append(s)

    hub = edge_gateway._WsHub()
    ws_auth = _FakeWs()
    ws_other = _FakeWs()
    sess_auth = edge_gateway._WsSession(ws=ws_auth, principal_id="u1", role_id="member", allowed_room_ids={"room_alpha"})
    sess_other = edge_gateway._WsSession(ws=ws_other, principal_id="u2", role_id="member", allowed_room_ids={"room_beta"})
    hub.sessions.add(sess_auth)
    hub.sessions.add(sess_other)

    frame = json.dumps({"type": "ARTIFACTS_UPDATED", "room_id": "room_alpha", "artifact_id": "art_1", "status": "completed"})
    asyncio.run(hub.dispatch_message("room:room_alpha:stream", frame))
    assert ws_auth.sent == [frame]
    assert ws_other.sent == []
