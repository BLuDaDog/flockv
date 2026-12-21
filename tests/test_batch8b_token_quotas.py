#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 8B Test Suite (#98): Per-User & Per-Role Token Quotas + Active Metering + Portal Governance."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any
import uuid

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import release_deploy
from sdk.exceptions import FlockError, InvalidParamsError, QuotaExceededError
from sdk.ipc.client import UdsClient
from substrate.inference.drivers.workpool_router import dispatch_via_workpool_or_profile
from substrate.workflow.drivers import token_quota
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

IPC_DIR = os.environ.get("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc")
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")


class _MockEkv:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.kv[key] = str(value)
        return True

    async def exists(self, key: str) -> bool:
        return key in self.kv

    async def incr(self, key: str, amount: int = 1) -> int:
        cur = int(self.kv.get(key) or "0")
        nxt = cur + int(amount)
        self.kv[key] = str(nxt)
        return nxt

    async def expire(self, key: str, seconds: int) -> bool:
        return key in self.kv

    async def hget(self, key: str, field: str) -> str | None:
        return None

    async def hgetall(self, key: str) -> dict[str, str]:
        return {}


async def _db_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cli = UdsClient(DB_SOCK, timeout=10.0)
    try:
        res = await cli.call("query", {"query": sql, "params": params or []})
        return list(res.get("data") or [])
    finally:
        await cli.close()


async def _db_exec(sql: str, params: list[Any] | None = None) -> None:
    cli = UdsClient(DB_SOCK, timeout=10.0)
    try:
        await cli.call("execute", {"query": sql, "params": params or []})
    finally:
        await cli.close()


async def _trigger_wf(
    tag_or_id: str,
    context: dict[str, Any],
    *,
    principal_id: str = "principal_operator",
    role_id: str = "admin",
    caller: str = "http",
) -> dict[str, Any]:
    cli = UdsClient(WF_SOCK, timeout=20.0)
    try:
        return await cli.call(
            "trigger_run",
            {
                "tag_or_id": tag_or_id,
                "context": context,
                "caller": caller,
                "principal_id": principal_id,
                "principal": {
                    "principal_id": principal_id,
                    "role_id": role_id,
                    "role": role_id,
                },
                "sync": True,
            },
        )
    except FlockError as exc:
        return {"status": "error", "error": str(exc)}
    finally:
        await cli.close()


def _extract_error_msg(res: dict[str, Any]) -> str:
    if res.get("error"):
        return str(res["error"])
    data = res.get("data")
    if isinstance(data, dict):
        if data.get("error"):
            return str(data["error"])
        for entry in reversed(data.get("step_log") or []):
            if isinstance(entry, dict) and entry.get("error"):
                return str(entry["error"])
    return json.dumps(res)


def _is_completed(res: dict[str, Any]) -> bool:
    if res.get("status") not in ("ok", "completed"):
        return False
    data = res.get("data")
    if isinstance(data, dict):
        return data.get("status") in (None, "ok", "completed")
    return True


def _extract_result(res: dict[str, Any]) -> dict[str, Any]:
    d = res.get("data") if isinstance(res.get("data"), dict) else res
    if isinstance(d.get("declarative_output"), dict):
        return d["declarative_output"]
    out = d.get("output") if isinstance(d.get("output"), dict) else d
    if isinstance(out.get("result"), dict):
        return out["result"]
    return out if isinstance(out, dict) else {}


# ---------------------------------------------------------------------------
# 1. Pure Unit Tests: UTC Windows, Fail-Closed Config, Passive Metering, Pre-flight, EKV Hydration
# ---------------------------------------------------------------------------


def test_compute_utc_window_and_december_rollover() -> None:
    d_start, d_reset, d_key, d_ttl = token_quota.compute_utc_window(
        "daily_utc",
        datetime(2026, 12, 31, 23, 30, 0, tzinfo=timezone.utc),
    )
    assert d_start == datetime(2026, 12, 31, 0, 0, 0, tzinfo=timezone.utc)
    assert d_reset == datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert d_key == "20261231"
    assert d_ttl == 1800 + 300

    m_start, m_reset, m_key, _m_ttl = token_quota.compute_utc_window(
        "monthly_utc",
        datetime(2026, 12, 15, 8, 15, 0, tzinfo=timezone.utc),
    )
    assert m_start == datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert m_reset == datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert m_key == "202612"

    with pytest.raises(InvalidParamsError, match=r"\[1004\]"):
        token_quota.compute_utc_window("weekly_utc")


@pytest.mark.asyncio
async def test_load_quota_runtime_config_fail_closed_and_passive_metering() -> None:
    async def bad_query(_sql: str, _params: list[Any]) -> list[dict[str, Any]]:
        return [{"enabled_row": None, "window_row": None}]

    with pytest.raises(InvalidParamsError, match=r"\[1004\]"):
        await token_quota.load_quota_runtime_config(bad_query)

    async def invalid_win_query(_sql: str, _params: list[Any]) -> list[dict[str, Any]]:
        return [{"enabled_row": {"value": False}, "window_row": {"value": "hourly"}}]

    with pytest.raises(InvalidParamsError, match=r"\[1004\]"):
        await token_quota.load_quota_runtime_config(invalid_win_query)

    # Guardrail 1: passive metering inserts durable row even when enabled=False or role=admin (exempt)
    inserted: list[tuple[str, list[Any]]] = []
    ekv = _MockEkv()

    async def ok_query(sql: str, params: list[Any]) -> list[dict[str, Any]]:
        if "fn_resolve_setting" in sql:
            return [{"enabled_row": {"value": False}, "window_row": {"value": "daily_utc"}}]
        if "fn_resolve_principal_token_quota" in sql:
            pid = params[0]
            return [{
                "quota": {
                    "principal_id": pid,
                    "role_id": "admin" if pid == "principal_operator" else "member",
                    "exempt": pid == "principal_operator",
                    "token_quota_local": None,
                    "token_quota_cloud": None if pid == "principal_operator" else 100,
                    "local_source": "exempt" if pid == "principal_operator" else "unlimited",
                    "cloud_source": "exempt" if pid == "principal_operator" else "role_default",
                }
            }]
        return [{"used": 0}]

    async def cap_exec(sql: str, params: list[Any]) -> list[dict[str, Any]]:
        inserted.append((sql, params))
        return []

    cfg = await token_quota.load_quota_runtime_config(ok_query)
    assert cfg == {"enabled": False, "window": "daily_utc"}

    # Even with enabled=False and exempt=True admin, record_token_usage still records row
    rec_admin = await token_quota.record_token_usage(
        cap_exec,
        ok_query,
        ekv,
        {"principal_id": "principal_operator", "role_id": "admin"},
        is_cloud=True,
        backend="gemini_api",
        engine_id="eng_cloud",
        profile_id="prof_cloud",
        workflow_class_path="cognition.core.turn",
        room_id="room_1",
        usage={"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
        config=cfg,
    )
    assert rec_admin["ledger_recorded"] is True
    assert rec_admin["total_tokens"] == 150
    assert len(inserted) == 1
    assert ekv.kv == {}, "Cold EKV key must remain unset after passive insert to prevent partial-sum drift"


@pytest.mark.asyncio
async def test_preflight_blocking_and_cold_ekv_hydration() -> None:
    ekv = _MockEkv()
    db_sum = {"local": 0, "cloud": 0}
    user_quota = {"local": 1000, "cloud": 0, "exempt": False}

    async def q_fn(sql: str, params: list[Any]) -> list[dict[str, Any]]:
        if "fn_resolve_setting" in sql:
            return [{"enabled_row": {"value": True}, "window_row": {"value": "daily_utc"}}]
        if "fn_resolve_principal_token_quota" in sql:
            return [{
                "quota": {
                    "principal_id": params[0],
                    "role_id": "member",
                    "exempt": user_quota["exempt"],
                    "token_quota_local": user_quota["local"],
                    "token_quota_cloud": user_quota["cloud"],
                    "local_source": "user_override",
                    "cloud_source": "user_override",
                }
            }]
        is_cloud = bool(params[1])
        return [{"used": db_sum["cloud"] if is_cloud else db_sum["local"]}]

    async def e_fn(_sql: str, params: list[Any]) -> list[dict[str, Any]]:
        if bool(params[4]):
            db_sum["cloud"] += int(params[13])
        else:
            db_sum["local"] += int(params[13])
        return []

    caller = {"principal_id": "ident_u1", "role_id": "member"}
    now = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)

    # 1. Limit == 0 immediately blocks with [1010] QuotaExceededError
    with pytest.raises(QuotaExceededError) as exc0:
        await token_quota.check_quota_preflight(q_fn, ekv, caller, is_cloud=True, backend="gemini_api", now_utc=now)
    assert exc0.value.code == 1010
    assert "blocked" in str(exc0.value).lower()

    # 2. Seed prior DB usage below limit (700/1000 local) BEFORE EKV is hydrated
    db_sum["local"] = 700
    pre = await token_quota.check_quota_preflight(q_fn, ekv, caller, is_cloud=False, backend="vllm", now_utc=now)
    assert pre["allowed"] is True and pre["used"] == 700
    expected_key = token_quota.ekv_quota_key("daily_utc", "20261213", "ident_u1", False)
    assert ekv.kv[expected_key] == "700", "Cold EKV must hydrate exact SQL ledger sum"

    # 3. Record 350 more tokens on warm EKV -> EKV increments to 1050, next preflight blocks [1010]
    await token_quota.record_token_usage(
        e_fn, q_fn, ekv, caller,
        is_cloud=False, backend="vllm", engine_id="eng0", profile_id="p0",
        usage={"prompt_tokens": 250, "completion_tokens": 100, "total_tokens": 350},
        now_utc=now,
    )
    assert ekv.kv[expected_key] == "1050"
    with pytest.raises(QuotaExceededError) as exc_over:
        await token_quota.check_quota_preflight(q_fn, ekv, caller, is_cloud=False, backend="vllm", now_utc=now)
    assert exc_over.value.code == 1010
    assert "1,050 / 1,000" in str(exc_over.value)


# ---------------------------------------------------------------------------
# 2. Hybrid Workpool Cloud->Local Fallback & Caller-vs-Persona Attribution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hybrid_workpool_cloud_quota_fallback_to_local() -> None:
    resolved_pool = {
        "kind": "workpool",
        "pool_id": "hybrid_pool",
        "strategy": "priority_fallback",
        "cooldown_sec": 60,
        "members": [
            {
                "profile_id": "prof_cloud_gem",
                "engine_id": "eng_cloud_gem",
                "max_model_len": 32768,
                "data": {"backend": "gemini_api", "model_name": "gemini-test", "api_base_url": "https://example.com"},
                "endpoint_data": None,
            },
            {
                "profile_id": "prof_local_vllm",
                "engine_id": "eng_local_vllm",
                "max_model_len": 32768,
                "data": {"backend": "vllm", "model_name": "local-test"},
                "endpoint_data": None,
            },
        ],
    }

    async def preflight_block_cloud(*, is_cloud: bool, **_kw: Any) -> dict[str, Any]:
        if is_cloud:
            raise QuotaExceededError("[1010] Cloud token quota exceeded (limit: 0)")
        return {"allowed": True}

    async def mock_cloud(*_args: Any, **_kw: Any) -> dict[str, Any]:
        raise AssertionError("Over-quota cloud candidate must not be invoked")

    async def mock_local(*_args: Any, **_kw: Any) -> dict[str, Any]:
        return {"text": "Local reply", "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}

    state = _MockEkv()
    res = await dispatch_via_workpool_or_profile(
        prompt="Hello hybrid pool",
        model_profile="hybrid_pool",
        state=state,
        quota_preflight=preflight_block_cloud,
        _cloud_caller=mock_cloud,
        _local_caller=mock_local,
        _resolved_override=resolved_pool,
    )
    assert res and res["status"] == "ok"
    data = res["data"]
    assert data["profile_used"] == "prof_local_vllm"
    assert data["backend"] == "vllm"
    assert data["is_cloud"] is False
    assert data["attempts"][0]["status"] == "quota_exceeded"
    assert data["attempts"][0]["cooldown_applied"] is False
    assert data["attempts"][1]["status"] == "ok"

    # When ALL candidates fail quota, re-raise QuotaExceededError directly
    async def preflight_block_all(**_kw: Any) -> dict[str, Any]:
        raise QuotaExceededError("[1010] All quotas exceeded")

    with pytest.raises(QuotaExceededError, match=r"\[1010\]"):
        await dispatch_via_workpool_or_profile(
            prompt="Blocked completely",
            model_profile="hybrid_pool",
            state=state,
            quota_preflight=preflight_block_all,
            _cloud_caller=mock_cloud,
            _local_caller=mock_local,
            _resolved_override=resolved_pool,
        )


# ---------------------------------------------------------------------------
# 3. Live Sandbox Checks: Settings, DDL, Role/Identity Contracts, & cognition.quota.status
# ---------------------------------------------------------------------------


def test_release_deploy_quota_guards() -> None:
    assert "public.token_usage_ledger" in release_deploy.EXCLUDED_INIT_TABLES
    assert "cognition.token_quota_enabled" in release_deploy.TOGGLE_SETTINGS


@pytest.mark.skipif(not (os.path.exists(DB_SOCK) and os.path.exists(WF_SOCK)), reason="Live UDS sockets not present")
@pytest.mark.asyncio
async def test_live_catalog_seed_roles_settings_and_workflows() -> None:
    rows = await _db_query(
        """
        SELECT class_path, kind, is_locked, enabled, data
        FROM public.catalog_nodes
        WHERE class_path IN (
            'cognition.token_quota_enabled',
            'cognition.token_quota_window',
            'cognition.quota',
            'cognition.quota.status',
            'identity.role.member',
            'identity.role.guest',
            'room.orchestration.turn'
        )
        ORDER BY class_path;
        """
    )
    by_cp = {}
    for r in rows:
        d = r["data"] if isinstance(r["data"], dict) else json.loads(r["data"])
        by_cp[r["class_path"]] = (r, d)

    assert set(by_cp.keys()) == {
        "cognition.quota",
        "cognition.quota.status",
        "cognition.token_quota_enabled",
        "cognition.token_quota_window",
        "identity.role.guest",
        "identity.role.member",
        "room.orchestration.turn",
    }

    en_row, en_d = by_cp["cognition.token_quota_enabled"]
    assert en_row["is_locked"] is False
    assert en_d["value"] is False and en_d["value_type"] == "boolean"

    win_row, win_d = by_cp["cognition.token_quota_window"]
    assert win_row["is_locked"] is False
    assert win_d["value"] == "daily_utc"
    assert win_d["allowed_values"] == ["daily_utc", "monthly_utc"]

    _, mem_d = by_cp["identity.role.member"]
    assert mem_d["token_quota_local"] is None
    assert mem_d["token_quota_cloud"] == 100000

    _, gst_d = by_cp["identity.role.guest"]
    assert gst_d["token_quota_local"] == 50000
    assert gst_d["token_quota_cloud"] == 0

    q_row, q_d = by_cp["cognition.quota.status"]
    assert q_row["is_locked"] is True and q_d["ai_invokable"] is True
    assert q_d["default_role"] == "member"
    assert "| default(" not in json.dumps(q_d) and "|default(" not in json.dumps(q_d)

    _, turn_d = by_cp["room.orchestration.turn"]
    turn_raw = json.dumps(turn_d)
    assert "persist_quota_notice" in turn_raw and "broadcast_quota_notice" in turn_raw
    assert "| default(" not in turn_raw and "|default(" not in turn_raw


@pytest.mark.skipif(not (os.path.exists(DB_SOCK) and os.path.exists(WF_SOCK)), reason="Live UDS sockets not present")
@pytest.mark.asyncio
async def test_live_role_save_identity_sec13_and_quota_status_end_to_end() -> None:
    suffix = uuid.uuid4().hex[:8]
    temp_role_id = f"b8b_role_{suffix}"
    temp_role_cp = f"identity.role.{temp_role_id}"
    temp_user_id = f"ident_b8b_{suffix}"
    temp_user_cp = f"identity.user.{temp_user_id}"

    try:
        # 1. Non-admin denied on save_role [1003]
        r_nonadm = await _trigger_wf(
            "identity.primitive.save_role",
            {
                "target_role_id": temp_role_id,
                "display_name": "Nope",
                "description": "Nope",
                "capabilities_raw": "[]",
                "require_approval_for_raw": "[]",
            },
            principal_id="ident_edge_82fb8096",
            role_id="member",
        )
        assert not _is_completed(r_nonadm)
        err_nonadm = _extract_error_msg(r_nonadm)
        assert "[2000]" in err_nonadm or "[1003]" in err_nonadm or "only admins" in err_nonadm.lower()

        # Admin attempting to alter protected 'admin' role fails [1003]
        r_adm_prot = await _trigger_wf(
            "identity.primitive.save_role",
            {
                "target_role_id": "admin",
                "display_name": "Hacked Admin",
                "description": "Nope",
                "capabilities_raw": '["*"]',
                "require_approval_for_raw": "[]",
            },
        )
        assert not _is_completed(r_adm_prot)
        assert "[1003]" in _extract_error_msg(r_adm_prot)

        # 2. Invalid quota values rejected [1004]
        for bad_q in (-1, 12.5, True, "abc"):
            r_bad_q = await _trigger_wf(
                "identity.primitive.save_role",
                {
                    "target_role_id": temp_role_id,
                    "display_name": "Bad Quota Role",
                    "description": "Invalid",
                    "capabilities_raw": '["workflow.cognition.quota.status"]',
                    "require_approval_for_raw": "[]",
                    "token_quota_local": bad_q,
                },
            )
            assert not _is_completed(r_bad_q), f"Expected [1004] for {bad_q!r}"
            assert "[1004]" in _extract_error_msg(r_bad_q)

        # 3. Valid custom role creation with local=5000, cloud=0
        r_role_create = await _trigger_wf(
            "identity.primitive.save_role",
            {
                "target_role_id": temp_role_id,
                "display_name": "Batch 8B Role",
                "description": "Temporary test role",
                "capabilities_raw": '["workflow.cognition.*", "dispatch:workflow:trigger:cognition.*"]',
                "require_approval_for_raw": "[]",
                "token_quota_local": 5000,
                "token_quota_cloud": 0,
            },
        )
        assert _is_completed(r_role_create), f"Role create failed: {r_role_create}"
        role_res = _extract_result(r_role_create).get("role", {})
        assert role_res["token_quota_local"] == 5000
        assert role_res["token_quota_cloud"] == 0

        # list_roles returns token_quota_local/cloud including exact 0
        r_lroles = await _trigger_wf("identity.primitive.list_roles", {})
        assert _is_completed(r_lroles)
        listed_roles = _extract_result(r_lroles).get("roles") or []
        found_role = next(x for x in listed_roles if x["role_id"] == temp_role_id)
        assert found_role["token_quota_local"] == 5000
        assert found_role["token_quota_cloud"] == 0

        # Omitting quota keys on save_role preserves existing role caps; explicit None clears to null
        r_role_omit = await _trigger_wf(
            "identity.primitive.save_role",
            {
                "target_role_id": temp_role_id,
                "display_name": "Batch 8B Role Renamed",
                "description": "Still 5000/0",
                "capabilities_raw": '["workflow.cognition.*", "dispatch:workflow:trigger:cognition.*"]',
                "require_approval_for_raw": "[]",
            },
        )
        assert _is_completed(r_role_omit)
        omit_role = _extract_result(r_role_omit).get("role", {})
        assert omit_role["token_quota_local"] == 5000 and omit_role["token_quota_cloud"] == 0

        # 4. Admin creates temp user on member role -> inherits role defaults (unlimited local / 100k cloud)
        r_user_create = await _trigger_wf(
            "identity.primitive.save_identity",
            {
                "target_principal_id": temp_user_id,
                "display_name": "Batch8B User",
                "identity_type": "user",
                "target_role": "member",
                "metadata_raw": "JSON:" + json.dumps({"avatar_icon": "🧪", "tagline": "quota test"}),
            },
        )
        assert _is_completed(r_user_create), f"User create failed: {r_user_create}"

        q_def = await _db_query("SELECT public.fn_resolve_principal_token_quota($1::text) AS q;", [temp_user_id])
        qd0 = q_def[0]["q"] if isinstance(q_def[0]["q"], dict) else json.loads(q_def[0]["q"])
        assert qd0["exempt"] is False
        assert qd0["token_quota_local"] is None and qd0["local_source"] == "unlimited"
        assert qd0["token_quota_cloud"] == 100000 and qd0["cloud_source"] == "role_default"

        # 5. SEC-13: non-admin attempting to set token_quota_local/cloud/exempt -> [1003]
        for tamper in (
            {"token_quota_local": 999999},
            {"token_quota_cloud": 999999},
            {"token_quota_exempt": True},
        ):
            r_tamper = await _trigger_wf(
                "identity.primitive.save_identity",
                {
                    "target_principal_id": temp_user_id,
                    "display_name": "Batch8B Tamper",
                    "identity_type": "user",
                    "target_role": "member",
                    "metadata_raw": "JSON:" + json.dumps({"avatar_icon": "🧪", **tamper}),
                },
                principal_id=temp_user_id,
                role_id="member",
                caller="edge",
            )
            assert not _is_completed(r_tamper), f"Expected [1003] SEC-13 block for {tamper}"
            assert "[1003]" in _extract_error_msg(r_tamper)

        # Invalid quota types rejected [1004] even for admin
        for bad_u in (
            {"token_quota_local": -5},
            {"token_quota_local": 10.5},
            {"token_quota_local": True},
            {"token_quota_cloud": "500"},
            {"token_quota_exempt": "yes"},
        ):
            r_bad_u = await _trigger_wf(
                "identity.primitive.save_identity",
                {
                    "target_principal_id": temp_user_id,
                    "display_name": "Batch8B BadQ",
                    "identity_type": "user",
                    "target_role": "member",
                    "metadata_raw": "JSON:" + json.dumps(bad_u),
                },
            )
            assert not _is_completed(r_bad_u), f"Expected [1004] for {bad_u}"
            assert "[1004]" in _extract_error_msg(r_bad_u)

        # Admin sets user overrides (local=2500, cloud=0) -> member self-edit preserves overrides cleanly
        r_ov = await _trigger_wf(
            "identity.primitive.save_identity",
            {
                "target_principal_id": temp_user_id,
                "display_name": "Batch8B User",
                "identity_type": "user",
                "target_role": "member",
                "metadata_raw": "JSON:" + json.dumps({"avatar_icon": "🧪", "token_quota_local": 2500, "token_quota_cloud": 0, "token_quota_exempt": False}),
            },
        )
        assert _is_completed(r_ov)

        r_self_ok = await _trigger_wf(
            "identity.primitive.save_identity",
            {
                "target_principal_id": temp_user_id,
                "display_name": "Batch8B SelfRenamed",
                "identity_type": "user",
                "target_role": "member",
                "metadata_raw": "JSON:" + json.dumps({"avatar_icon": "🚀", "tagline": "clean self update"}),
            },
            principal_id=temp_user_id,
            role_id="member",
            caller="edge",
        )
        assert _is_completed(r_self_ok), f"Member self-edit failed when admin overrides exist: {r_self_ok}"

        q_ov = await _db_query("SELECT public.fn_resolve_principal_token_quota($1::text) AS q;", [temp_user_id])
        qd1 = q_ov[0]["q"] if isinstance(q_ov[0]["q"], dict) else json.loads(q_ov[0]["q"])
        assert qd1["token_quota_local"] == 2500 and qd1["local_source"] == "user_override"
        assert qd1["token_quota_cloud"] == 0 and qd1["cloud_source"] == "user_override"

        # 6. Insert ledger usage rows (2 current window + 1 stale 40d old) and query cognition.quota.status
        b_start, b_reset, _bk, _ttl = token_quota.compute_utc_window("daily_utc")
        await _db_exec(
            """
            INSERT INTO public.token_usage_ledger (
                usage_id, principal_id, role_id, bucket_start, is_cloud, backend,
                engine_id, profile_id, prompt_tokens, completion_tokens, total_tokens, created_at
            ) VALUES
                ($1::text, $4::text, 'member', ($5::text)::timestamptz, false, 'vllm', 'eng0', 'p0', 300, 100, 400, clock_timestamp()),
                ($2::text, $4::text, 'member', ($5::text)::timestamptz, true, 'gemini_api', 'eng_c', 'pc', 100, 50, 150, clock_timestamp()),
                ($3::text, $4::text, 'member', (($5::text)::timestamptz - INTERVAL '40 days'), false, 'vllm', 'eng0', 'p0', 900, 100, 1000, clock_timestamp() - INTERVAL '40 days');
            """,
            [f"tok_b8b_{suffix}_a", f"tok_b8b_{suffix}_b", f"tok_b8b_{suffix}_old", temp_user_id, b_start.isoformat()],
        )

        # Member reads own status cleanly + UTC boundary parity matches compute_utc_window
        r_mem_st = await _trigger_wf(
            "cognition.quota.status",
            {},
            principal_id=temp_user_id,
            role_id="member",
            caller="http",
        )
        assert _is_completed(r_mem_st), f"cognition.quota.status member failed: {r_mem_st}"
        st_m = _extract_result(r_mem_st)
        assert st_m["principal_id"] == temp_user_id
        assert st_m["bucket_start"] == b_start.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert st_m["reset_at"] == b_reset.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert st_m["limits"] == {"local": 2500, "cloud": 0}
        assert st_m["used"]["local"] == 400
        assert st_m["used"]["cloud"] == 150
        assert st_m["used"]["total"] == 550
        assert st_m["remaining"]["local"] == 2100
        assert st_m["remaining"]["cloud"] == 0
        assert st_m["top_consumers"] is None

        # Member denied foreign lookup or list_top [1003]
        for bad_ctx in ({"principal_id": "principal_operator"}, {"list_top": True}):
            r_for = await _trigger_wf("cognition.quota.status", bad_ctx, principal_id=temp_user_id, role_id="member")
            assert not _is_completed(r_for)
            assert "[1003]" in _extract_error_msg(r_for)

        # Guest denied [1003]
        r_gst = await _trigger_wf("cognition.quota.status", {}, principal_id="guest", role_id="guest")
        assert not _is_completed(r_gst)
        assert "[1003]" in _extract_error_msg(r_gst) or "forbidden" in _extract_error_msg(r_gst).lower() or "denied" in _extract_error_msg(r_gst).lower()

        # Invalid top_limit rejected [1004]
        for bad_lim in (999, True):
            r_bl = await _trigger_wf("cognition.quota.status", {"list_top": True, "top_limit": bad_lim})
            assert not _is_completed(r_bl)
            assert "[1004]" in _extract_error_msg(r_bl)

        # Admin views target user + top_consumers
        r_adm_st = await _trigger_wf(
            "cognition.quota.status",
            {"principal_id": temp_user_id, "list_top": True, "top_limit": 5},
        )
        assert _is_completed(r_adm_st)
        st_a = _extract_result(r_adm_st)
        assert st_a["principal_id"] == temp_user_id
        assert isinstance(st_a["top_consumers"], list)
        assert any(t["principal_id"] == temp_user_id and t["total_tokens"] == 550 for t in st_a["top_consumers"])

        # Admin clears role local quota cleanly via explicit None while leaving cloud=0 intact
        r_role_clear = await _trigger_wf(
            "identity.primitive.save_role",
            {
                "target_role_id": temp_role_id,
                "display_name": "Batch 8B Role Cleared",
                "description": "Local unlimited, cloud blocked",
                "capabilities_raw": '["workflow.cognition.*"]',
                "require_approval_for_raw": "[]",
                "token_quota_local": None,
            },
        )
        assert _is_completed(r_role_clear)
        clr_role = _extract_result(r_role_clear).get("role", {})
        assert clr_role["token_quota_local"] is None and clr_role["token_quota_cloud"] == 0
    finally:
        await _db_exec("DELETE FROM public.token_usage_ledger WHERE principal_id = $1::text OR usage_id LIKE $2::text;", [temp_user_id, f"tok_b8b_{suffix}%"])
        await _db_exec("DELETE FROM public.catalog_nodes WHERE class_path IN ($1::text, $2::text);", [temp_user_cp, temp_role_cp])
        await _trigger_wf("identity.cache.hydrate", {}, caller="uds")


@pytest.mark.skipif(not (os.path.exists(DB_SOCK) and os.path.exists(WF_SOCK)), reason="Live UDS sockets not present")
@pytest.mark.asyncio
async def test_dag_driver_caller_vs_persona_attribution() -> None:
    """Verify _dispatch_inference_generate attributes usage to invoking caller principal, not AI persona."""
    state_url = os.environ.get("FLOCK_STATE_URL") or "redis://127.0.0.1:16379/0"
    driver = DagEngineDriver(db_socket_path=DB_SOCK, ipc_dir=IPC_DIR, state_url=state_url, state=_MockEkv())
    caller_pid = f"ident_caller_{uuid.uuid4().hex[:8]}"
    await _db_exec(
        """
        INSERT INTO public.catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',
            'Attr Caller', 'Test', $2::text, 1, true, false,
            ARRAY['uds','http','edge']::text[], '{}'::jsonb, '{}'::jsonb,
            jsonb_build_object('principal_id', $2::text, 'role', 'member', 'type', 'user'),
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        );
        """,
        [f"identity.user.{caller_pid}", caller_pid],
    )
    try:
        from unittest.mock import AsyncMock, patch

        fake_pool_res = {
            "status": "ok",
            "data": {
                "text": "attributed reply",
                "usage": {"prompt_tokens": 11, "completion_tokens": 9, "total_tokens": 20},
                "backend": "vllm",
                "is_cloud": False,
                "engine_used": "eng_attr",
                "profile_used": "prof_attr",
                "workpool_id": None,
            },
        }
        with patch("substrate.workflow.drivers.dag_engine_driver.dispatch_via_workpool_or_profile", new=AsyncMock(return_value=fake_pool_res)):
            await driver._dispatch_inference_generate(
                "Hello Robin",
                "default",
                principal={"principal_id": caller_pid, "role_id": "member"},
                room_id="room_public_58eee9",
                workflow_class_path="cognition.core.turn",
            )
        rows = await _db_query(
            "SELECT principal_id, role_id, total_tokens, workflow_class_path, room_id FROM public.token_usage_ledger WHERE principal_id = $1::text;",
            [caller_pid],
        )
        assert len(rows) == 1
        assert rows[0]["principal_id"] == caller_pid
        assert rows[0]["role_id"] == "member"
        assert rows[0]["total_tokens"] == 20
        assert rows[0]["workflow_class_path"] == "cognition.core.turn"
    finally:
        await _db_exec("DELETE FROM public.token_usage_ledger WHERE principal_id = $1::text;", [caller_pid])
        await _db_exec("DELETE FROM public.catalog_nodes WHERE node_id = $1::text;", [caller_pid])


@pytest.mark.skipif(not (os.path.exists(DB_SOCK) and os.path.exists(WF_SOCK)), reason="Live UDS sockets not present")
@pytest.mark.asyncio
async def test_dag_driver_preflight_blocks_and_room_turn_posts_quota_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify [1010] QuotaExceededError inside cognition.core.turn surfaces a chat notice via live room.orchestration.turn DAG."""
    from unittest.mock import AsyncMock, patch

    # 1. Verify _dispatch_inference_generate raises QuotaExceededError when preflight blocks direct cloud profile
    state_url = os.environ.get("FLOCK_STATE_URL") or "redis://127.0.0.1:16379/0"
    driver = DagEngineDriver(db_socket_path=DB_SOCK, ipc_dir=IPC_DIR, state_url=state_url, state=_MockEkv())

    with (
        patch(
            "substrate.workflow.drivers.dag_engine_driver.load_quota_runtime_config",
            new=AsyncMock(return_value={"enabled": True, "window": "daily_utc"}),
        ),
        patch(
            "substrate.workflow.drivers.dag_engine_driver.resolve_principal_quota",
            new=AsyncMock(
                return_value={
                    "principal_id": "ident_qblock",
                    "role_id": "member",
                    "exempt": False,
                    "token_quota_local": None,
                    "token_quota_cloud": 0,
                    "local_source": "unlimited",
                    "cloud_source": "user_override",
                }
            ),
        ),
        pytest.raises(QuotaExceededError, match=r"\[1010\]"),
    ):
        async def _fake_router(*_a: Any, **kw: Any) -> dict[str, Any]:
            pf = kw.get("quota_preflight")
            assert pf is not None
            await pf(is_cloud=True, backend="gemini_api", engine_id="eng_c", profile_id="p_c", workpool_id=None)
            raise AssertionError("Should have raised QuotaExceededError before returning")

        with patch("substrate.workflow.drivers.dag_engine_driver.dispatch_via_workpool_or_profile", new=_fake_router):
            await driver._dispatch_inference_generate(
                "Blocked cloud turn",
                "p_c",
                principal={"principal_id": "ident_qblock", "role_id": "member"},
                workflow_class_path="cognition.core.turn",
            )

    # 2. Run actual live room.orchestration.turn DAG definition in-memory while raising QuotaExceededError from child cognition.core.turn
    dag_rows = await _db_query(
        "SELECT class_path, domain, data FROM public.catalog_nodes WHERE class_path = 'room.orchestration.turn' LIMIT 1;"
    )
    assert len(dag_rows) == 1
    turn_dag = dag_rows[0]["data"] if isinstance(dag_rows[0]["data"], dict) else json.loads(dag_rows[0]["data"])

    published: list[tuple[str, Any]] = []
    persisted_notices: list[list[Any]] = []

    class _MemBus:
        async def publish(self, channel: str, message: Any) -> None:
            published.append((channel, message))

    class _MemDb:
        async def query(self, query: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
            ql = query.lower()
            if "caller_is_member" in ql:
                return [{"mute_all": False, "is_muted": False, "is_banned": False, "caller_is_mod": False, "caller_is_member": True}]
            if "history_window" in ql:
                return [{"room_id": "room_qtest", "name": "Q Test", "type": "sanctuary", "default_persona_id": "ident_robin", "history_window": 10}]
            if "string_agg" in ql:
                return [{"transcript": ""}]
            if "context_anchor" in ql:
                return []
            if "kind = 'persona'" in ql or "p.kind = 'persona'" in ql:
                return [{"principal_id": "ident_robin", "display_name": "Robin", "type": "persona", "metadata": {}, "is_persona": True, "biography": "", "cadence": {}}]
            return []

        async def query_one(self, query: str, params: list[Any] | None = None) -> dict[str, Any] | None:
            rows = await self.query(query, params)
            return rows[0] if rows else None

        async def execute_returning(self, query: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
            ql = query.lower()
            if "insert into messages" in ql and "quota_exceeded" in ql:
                persisted_notices.append(list(params or []))
                return [{"message_id": "msg_qnotice_1", "created_at": 1796500000.0}]
            if "insert into messages" in ql:
                raise AssertionError(f"Assistant turn must NOT persist on quota error: {query}")
            return []

        async def execute(self, query: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
            return []

        async def log_audit_event(self, **_kw: Any) -> None:
            return None

    mem_db = _MemDb()

    class _FakeDbUds:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        async def call(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
            q = str(payload.get("query") or "")
            p = list(payload.get("params") or [])
            if action == "query":
                return {"status": "ok", "data": await mem_db.query(q, p)}
            if action == "execute_returning":
                return {"status": "ok", "data": await mem_db.execute_returning(q, p)}
            if action == "execute":
                return {"status": "ok", "data": await mem_db.execute(q, p)}
            return {"status": "ok", "data": []}

        async def close(self) -> None:
            return None

    orig_exists = os.path.exists
    monkeypatch.setattr("substrate.workflow.drivers.dag_engine_driver.UdsClient", _FakeDbUds)
    monkeypatch.setattr("os.path.exists", lambda p: True if p == "/tmp/mock_q_db.sock" else orig_exists(p))

    iso_driver = DagEngineDriver(
        db_socket_path="/tmp/mock_q_db.sock",
        ipc_dir=IPC_DIR,
        state_url=state_url,
        state=_MockEkv(),
        db=mem_db,
        bus=_MemBus(),
    )
    iso_driver._resolve_dag = AsyncMock(return_value={
        "class_path": "room.orchestration.turn",
        "domain": "room",
        "tier": "primitive",
        "is_locked": True,
        "allowed_surfaces": ["uds", "bus", "http", "edge"],
        "steps": turn_dag["steps"],
        "default_role": "member",
    })
    orig_trigger = iso_driver.trigger_run

    async def _trigger_with_child_quota(tag_or_id: str | None = None, context: dict[str, Any] | None = None, caller: str = "uds", **kw: Any) -> dict[str, Any]:
        if tag_or_id == "cognition.core.turn":
            raise QuotaExceededError("[1010] Cloud token quota exceeded: 100,000 / 100,000 tokens used in daily_utc window (resets 2026-12-14T00:00:00Z).")
        return await orig_trigger(tag_or_id=tag_or_id, context=context, caller=caller, **kw)

    iso_driver.trigger_run = _trigger_with_child_quota  # type: ignore[method-assign]
    run_out = await orig_trigger(
        tag_or_id="room.orchestration.turn",
        context={"room_id": "room_qtest", "content": "@Robin hello"},
        caller="edge",
        sync=True,
        _principal={"principal_id": "ident_qblock", "role_id": "member", "capabilities": ["workflow.*", "state.*", "substrate.database.*", "dispatch:workflow:trigger:*"]},
    )
    assert run_out["status"] == "completed", f"Expected graceful completion with notice, got {run_out}"
    assert len(persisted_notices) == 1, f"Expected 1 persisted quota notice, steps={run_out.get('output', {}).get('steps')}"
    assert "[1010]" in str(persisted_notices[0][1])
    assert any(
        ch == "room:room_qtest:stream"
        and json.loads(msg if isinstance(msg, str) else json.dumps(msg)).get("data", {}).get("metadata", {}).get("quota_exceeded") is True
        for ch, msg in published
    ), f"Expected ROOM_MESSAGE quota_exceeded notice, got {published}"

