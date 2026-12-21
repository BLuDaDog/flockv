#!/usr/bin/env python3
"""Track 5 / Batch 5D tests: Named Cognitive Workpools, Router Failover/RR/Preflight, & Portable Releases."""

from __future__ import annotations

import asyncio
import json
import os
import re
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import jinja2
import pytest

from cli.launcher import ensure_ekv_sovereign_secret
from cli.release_deploy import PORTABLE_PROFILE_SETTINGS, _docker_json_request
from sdk.exceptions import DriverConnectionError, DriverError, FlockError, InvalidParamsError
from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
from substrate.inference.drivers.workpool_router import (
    COOLDOWN_KEY_PREFIX,
    RR_KEY_TEMPLATE,
    check_context_fits,
    dispatch_via_workpool_or_profile,
    is_cooldown_worthy_error,
    order_members_for_dispatch,
)
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.workflow_validator import validate_workflow_draft

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_SOCK = "/tmp/flock_ipc/workflow.sock"
DATABASE_SOCK = "/tmp/flock_ipc/database.sock"


def _decode(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return val
    return val


def _unwrap_wf(res: dict[str, Any]) -> dict[str, Any]:
    data = res.get("data") if isinstance(res, dict) else {}
    decl = data.get("declarative_output") if isinstance(data, dict) else None
    if isinstance(decl, dict) and decl:
        return decl
    out = data.get("output") if isinstance(data, dict) else {}
    if isinstance(out, dict):
        if isinstance(out.get("declarative_output"), dict) and out["declarative_output"]:
            return out["declarative_output"]
        if "result" in out and out["result"] is not None:
            return out["result"]
    return out if isinstance(out, dict) else {}


def _live_ekv_url() -> str:
    _, ekv_vals = ensure_ekv_sovereign_secret(REPO_ROOT)
    user = urllib.parse.quote(ekv_vals.get("FLOCK_EKV_SOVEREIGN_USER") or "default", safe="")
    pw = urllib.parse.quote(ekv_vals.get("FLOCK_EKV_SOVEREIGN_PASS") or "", safe="")
    inst = os.environ.get("FLOCK_INSTANCE", "flockvsbx")
    st, info = _docker_json_request("GET", f"/containers/{inst}_ekv/json")
    host_port = "16379"
    if st == 200 and isinstance(info, dict):
        bindings = ((info.get("NetworkSettings") or {}).get("Ports") or {}).get("6379/tcp") or []
        if bindings and bindings[0].get("HostPort"):
            host_port = str(bindings[0]["HostPort"])
    return f"redis://{user}:{pw}@127.0.0.1:{host_port}/0" if pw else f"redis://127.0.0.1:{host_port}/0"


async def _load_principals(db: UdsClient) -> dict[str, dict[str, Any]]:
    roles: dict[str, dict[str, Any]] = {}
    for rn, pid in (("member", "principal_member"), ("admin", "principal_operator")):
        row = await db.call(
            "query_one",
            {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [f"identity.role.{rn}"]},
        )
        d = _decode(row["data"]["data"])
        roles[rn] = {"principal_id": pid, "role_id": rn, "capabilities": list(d.get("capabilities") or [])}
    return roles


async def _run_wf(wf: UdsClient, wf_cp: str, principal: dict[str, Any], ctx: dict[str, Any], *, caller: str = "http") -> dict[str, Any]:
    return await wf.call(
        "trigger_run",
        {
            "workflow_id": wf_cp,
            "caller": caller,
            "principal_id": principal["principal_id"],
            "principal": principal,
            "context": ctx,
            "sync": True,
        },
    )


class _FakeEkvState:
    """In-memory async EKV stub tracking set(ex=), get, incr, and keys."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        if ex is not None:
            self.ttls[key] = int(ex)
        return True

    async def incr(self, key: str, amount: int = 1) -> int:
        nxt = int(self.kv.get(key, "0")) + int(amount)
        self.kv[key] = str(nxt)
        return nxt

    async def del_key(self, key: str) -> bool:
        existed = key in self.kv
        self.kv.pop(key, None)
        self.ttls.pop(key, None)
        return existed


@pytest.mark.asyncio
async def test_batch5d_workpool_catalog_primitives_and_live_workflows() -> None:
    """Verify workpool catalog rows, T1 workflows, zero-default [1004] guards, anti-nesting, & live cooldown TTL."""
    db = UdsClient(DATABASE_SOCK, timeout=30.0)
    wf = UdsClient(WORKFLOW_SOCK, timeout=30.0)
    ekv = RedisStateDriver(url=_live_ekv_url())
    principals = await _load_principals(db)

    suffix = uuid.uuid4().hex[:8]
    pool_a = f"tmp_wp_a_{suffix}"
    pool_b = f"tmp_wp_b_{suffix}"
    temp_setting = f"cognition.tmp_wp_ref_{suffix}"
    temp_cd_key = f"{COOLDOWN_KEY_PREFIX}default"
    created_cooldown = False

    try:
        # 1. Baseline class, workpool, setting, UI module, & T1 workflows
        rows = (
            await db.call(
                "query",
                {
                    "query": """
                        SELECT class_path, node_id, kind, enabled, is_locked, data
                        FROM public.catalog_nodes
                        WHERE class_path = ANY($1::text[])
                        ORDER BY class_path;
                    """,
                    "params": [[
                        "cognition.workpool",
                        "cognition.workpool.default",
                        "room.orchestrator_workpool",
                        "ui.cognition.workpool_list",
                        "ui.cognition.workpool_editor",
                        "cognition.workpool.list",
                        "cognition.workpool.save",
                        "cognition.workpool.delete",
                    ]],
                },
            )
        ).get("data") or []
        by_cp = {r["class_path"]: r for r in rows}
        assert set(by_cp.keys()) == {
            "cognition.workpool",
            "cognition.workpool.default",
            "room.orchestrator_workpool",
            "ui.cognition.workpool_list",
            "ui.cognition.workpool_editor",
            "cognition.workpool.list",
            "cognition.workpool.save",
            "cognition.workpool.delete",
        }
        wp_def = by_cp["cognition.workpool.default"]
        assert wp_def["kind"] == "workpool"
        assert wp_def["node_id"] == "workpool_default"
        assert wp_def["is_locked"] is False
        wp_def_data = _decode(wp_def["data"])
        assert wp_def_data["pool_id"] == "default"
        assert wp_def_data["strategy"] == "priority_fallback"
        assert isinstance(wp_def_data["members"], list) and "default" in wp_def_data["members"]
        assert _decode(by_cp["room.orchestrator_workpool"]["data"])["value"] == "default"

        wp_list_ui = by_cp["ui.cognition.workpool_list"]
        wp_list_data = _decode(wp_list_ui["data"])
        assert wp_list_ui["kind"] == "ui_module" and wp_list_ui["is_locked"] is True
        assert wp_list_data["default_slot"] == "left"
        assert wp_list_data["roles"] == ["admin", "member"]

        wp_ed_ui = by_cp["ui.cognition.workpool_editor"]
        wp_ed_data = _decode(wp_ed_ui["data"])
        assert wp_ed_ui["kind"] == "ui_module" and wp_ed_ui["is_locked"] is True
        assert wp_ed_data["default_slot"] == "center"
        assert wp_ed_data["roles"] == ["admin"]

        legacy_ui = await db.call(
            "query",
            {"query": "SELECT class_path FROM public.catalog_nodes WHERE class_path = 'ui.cognition.workpools';"},
        )
        assert (legacy_ui.get("data") or []) == []
        assert "ui.cognition.workpool_list" in principals["member"]["capabilities"]
        assert "ui.cognition.workpool_editor" not in principals["member"]["capabilities"]
        assert "ui.cognition.workpools" not in principals["member"]["capabilities"]

        for wf_cp in ("cognition.workpool.list", "cognition.workpool.save", "cognition.workpool.delete"):
            d_txt = json.dumps(_decode(by_cp[wf_cp]["data"]))
            assert "| default(" not in d_txt and "|default(" not in d_txt

        # 2. Non-admin RBAC denial
        with pytest.raises(FlockError, match=r"\[(1003|2000)\]"):
            await _run_wf(
                wf,
                "cognition.workpool.save",
                principals["member"],
                {
                    "pool_id": pool_a,
                    "title": "Member Attempt",
                    "description": "Denied",
                    "strategy": "priority_fallback",
                    "members": ["default"],
                    "cooldown_sec": 60,
                    "enabled": True,
                },
            )
        with pytest.raises(FlockError, match=r"\[(1003|2000)\]"):
            await _run_wf(wf, "cognition.workpool.delete", principals["member"], {"pool_id": pool_a})

        # 3. Strict zero-default / invalid [1004] checks on save
        invalid_payloads = [
            {"pool_id": "BAD", "title": "T", "description": "", "strategy": "priority_fallback", "members": ["default"], "cooldown_sec": 60, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "random", "members": ["default"], "cooldown_sec": 60, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "priority_fallback", "members": [], "cooldown_sec": 60, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "priority_fallback", "members": ["default", "default"], "cooldown_sec": 60, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "priority_fallback", "members": ["missing_profile_xyz"], "cooldown_sec": 60, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "priority_fallback", "members": ["cognition.workpool.default"], "cooldown_sec": 60, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "priority_fallback", "members": ["workpool_default"], "cooldown_sec": 60, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "priority_fallback", "members": ["default"], "cooldown_sec": -1, "enabled": True},
            {"pool_id": pool_a, "title": "T", "description": "", "strategy": "priority_fallback", "members": ["default"], "cooldown_sec": 601, "enabled": True},
            {"pool_id": "default", "title": "Default", "description": "", "strategy": "priority_fallback", "members": ["default"], "cooldown_sec": 60, "enabled": False},
        ]
        non_text_rows = (
            await db.call(
                "query",
                {
                    "query": """
                        SELECT node_id
                        FROM public.catalog_nodes
                        WHERE kind = 'cognitive_profile'
                          AND enabled = true
                          AND COALESCE(data->>'task', '') <> 'text_to_text'
                        ORDER BY node_id;
                    """
                },
            )
        ).get("data") or []
        for nt in non_text_rows:
            invalid_payloads.append(
                {
                    "pool_id": pool_a,
                    "title": "NonText",
                    "description": "",
                    "strategy": "priority_fallback",
                    "members": [nt["node_id"]],
                    "cooldown_sec": 60,
                    "enabled": True,
                }
            )
        assert non_text_rows, "Expected at least one enabled non-text cognitive_profile in catalog to verify [1004] rejection"

        for bad in invalid_payloads:
            with pytest.raises(FlockError, match=r"\[1004\]"):
                await _run_wf(wf, "cognition.workpool.save", principals["admin"], bad)

        # 4. Save pool_a cleanly, verify anti-nesting against pool_a
        saved = _unwrap_wf(
            await _run_wf(
                wf,
                "cognition.workpool.save",
                principals["admin"],
                {
                    "pool_id": pool_a,
                    "title": "Temp Test Workpool A",
                    "description": "Waterfall test pool",
                    "strategy": "priority_fallback",
                    "members": ["default"],
                    "cooldown_sec": 0,
                    "enabled": True,
                },
            )
        )
        assert saved["saved"] is True
        assert saved["workpool"]["pool_id"] == pool_a
        assert saved["workpool"]["class_path"] == f"cognition.workpool.{pool_a}"
        assert saved["workpool"]["cooldown_sec"] == 0

        with pytest.raises(FlockError, match=r"\[1004\].*Nested workpools"):
            await _run_wf(
                wf,
                "cognition.workpool.save",
                principals["admin"],
                {
                    "pool_id": pool_b,
                    "title": "Nested Attempt",
                    "description": "Should reject pool_a member",
                    "strategy": "round_robin",
                    "members": [pool_a],
                    "cooldown_sec": 30,
                    "enabled": True,
                },
            )

        # 5. Live EKV cooldown surfaced through cognition.workpool.list
        if not await ekv.get(temp_cd_key):
            await ekv.set(temp_cd_key, "HTTP 503 test", ex=45)
            created_cooldown = True
        listed = _unwrap_wf(await _run_wf(wf, "cognition.workpool.list", principals["member"], {}))
        assert listed["cooldowns"]["default"]["ttl_sec"] > 0
        wp_map = {w["pool_id"]: w for w in listed["workpools"]}
        assert "default" in wp_map and pool_a in wp_map
        assert wp_map[pool_a]["member_details"][0]["cooldown_ttl_sec"] > 0

        # 6. Delete protections: 'default' rejected, actively referenced pool rejected, unreferenced deleted cleanly
        with pytest.raises(FlockError, match=r"\[1004\]"):
            await _run_wf(wf, "cognition.workpool.delete", principals["admin"], {"pool_id": "default"})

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
                        $1::text, 'cognition', $2::text, 'setting', 'cognition', 'user',
                        'Tmp Ref', 'Tmp Ref', 'system', 1, true, false, '{}'::text[],
                        '{}'::jsonb, '{}'::jsonb, $3::text::jsonb,
                        EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
                    );
                """,
                "params": [temp_setting, f"set_tmp_{suffix}", json.dumps({"value": pool_a, "value_type": "string"})],
            },
        )
        with pytest.raises(FlockError, match=r"\[1004\].*referenced by"):
            await _run_wf(wf, "cognition.workpool.delete", principals["admin"], {"pool_id": pool_a})

        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [temp_setting]})
        deleted = _unwrap_wf(await _run_wf(wf, "cognition.workpool.delete", principals["admin"], {"pool_id": pool_a}))
        assert deleted["deleted"] is True and deleted["pool_id"] == pool_a
    finally:
        if created_cooldown:
            await ekv.del_key(temp_cd_key)
        await ekv.close()
        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);", "params": [[temp_setting, f"cognition.workpool.{pool_a}", f"cognition.workpool.{pool_b}"]]})
        await db.call("execute", {"query": "DELETE FROM public.catalog_revisions WHERE class_path = ANY($1::text[]);", "params": [[temp_setting, f"cognition.workpool.{pool_a}", f"cognition.workpool.{pool_b}"]]})
        await db.close()
        await wf.close()


@pytest.mark.asyncio
async def test_batch5d_workpool_router_waterfall_rr_and_context_preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify priority_fallback cooldown waterfall, round_robin EKV rotation, context overflow skip, and workpool precedence."""
    # Error classification checks
    assert is_cooldown_worthy_error(DriverConnectionError("socket down")) is True
    assert is_cooldown_worthy_error(TimeoutError("timed out")) is True
    assert is_cooldown_worthy_error(DriverError("Cloud inference returned HTTP 429: rate limit")) is True
    assert is_cooldown_worthy_error(DriverError("Cloud inference returned HTTP 503: unavailable")) is True
    assert is_cooldown_worthy_error(InvalidParamsError("[1004] bad prompt")) is False
    assert is_cooldown_worthy_error(DriverError("maximum context length exceeded")) is False
    assert is_cooldown_worthy_error(DriverError("returned HTTP 400: invalid json")) is False

    fits_small, _, _ = check_context_fits("x" * 10000, 2048, 256)
    fits_large, _, _ = check_context_fits("x" * 10000, 32000, 256)
    assert fits_small is False and fits_large is True

    state = _FakeEkvState()
    m1 = {"profile_id": "p_cloud_1", "name": "Cloud 1", "data": {"backend": "openai_api", "model_name": "m1", "max_model_len": 32000}, "endpoint_data": None, "max_model_len": 32000}
    m2 = {"profile_id": "p_local_2", "name": "Local 2", "data": {"backend": "vllm", "model_name": "m2", "max_model_len": 32000}, "endpoint_data": None, "max_model_len": 32000}
    m3 = {"profile_id": "p_cloud_3", "name": "Cloud 3", "data": {"backend": "gemini_api", "model_name": "m3", "max_model_len": 32000}, "endpoint_data": None, "max_model_len": 32000}

    # 1. Waterfall failover + cooldown skip + all-cooling recovery try
    calls: list[str] = []
    fail_set = {"p_cloud_1"}

    async def fake_cloud(prof_data, prompt, sampling_params=None, endpoint_data=None):
        pid = prof_data["model_name"]
        calls.append(pid)
        if (pid == "m1" and "p_cloud_1" in fail_set) or (pid == "m3" and "p_cloud_3" in fail_set):
            raise DriverError("Cloud inference returned HTTP 503: upstream unavailable")
        return {"text": f"ok:{pid}", "model": pid, "usage": {"total_tokens": 5}, "finish_reason": "stop"}

    async def fake_local(prof_id, prompt, sampling_params, timeout=180.0):
        calls.append(prof_id)
        if prof_id in fail_set:
            raise DriverConnectionError("vllm connection refused")
        return {"status": "ok", "data": {"text": f"ok:{prof_id}", "model": "local-m2", "usage": {"total_tokens": 7}, "finish_reason": "stop"}}

    wf_pool = {"kind": "workpool", "pool_id": "wp_wf", "strategy": "priority_fallback", "cooldown_sec": 60, "members": [m1, m2]}
    res1 = await dispatch_via_workpool_or_profile(
        prompt="hello", model_profile="wp_wf", state=state, _cloud_caller=fake_cloud, _local_caller=fake_local, _resolved_override=wf_pool
    )
    assert res1["data"]["workpool_id"] == "wp_wf"
    assert res1["data"]["strategy"] == "priority_fallback"
    assert res1["data"]["profile_used"] == "p_local_2"
    assert calls == ["m1", "p_local_2"]
    assert f"{COOLDOWN_KEY_PREFIX}p_cloud_1" in state.kv and state.ttls[f"{COOLDOWN_KEY_PREFIX}p_cloud_1"] == 60
    assert res1["data"]["attempts"][0]["cooldown_applied"] is True

    # Next call skips cooling p_cloud_1 immediately
    calls.clear()
    res2 = await dispatch_via_workpool_or_profile(
        prompt="hello again", model_profile="wp_wf", state=state, _cloud_caller=fake_cloud, _local_caller=fake_local, _resolved_override=wf_pool
    )
    assert calls == ["p_local_2"]
    assert res2["data"]["attempts"][0] == {"profile_id": "p_cloud_1", "status": "skipped_cooldown"}
    assert res2["data"]["profile_used"] == "p_local_2"

    # All members in cooldown -> still tries priority order before failing closed
    calls.clear()
    await state.set(f"{COOLDOWN_KEY_PREFIX}p_local_2", "down", ex=60)
    fail_set = {"p_cloud_1", "p_local_2"}
    with pytest.raises(DriverError, match=r"\[5003\] Workpool 'wp_wf'.*exhausted"):
        await dispatch_via_workpool_or_profile(
            prompt="all cooling", model_profile="wp_wf", state=state, _cloud_caller=fake_cloud, _local_caller=fake_local, _resolved_override=wf_pool
        )
    assert calls == ["m1", "p_local_2"]

    # 2. Round-robin atomic EKV rotation & circular failover
    state_rr = _FakeEkvState()
    fail_set = set()
    calls.clear()
    rr_pool = {"kind": "workpool", "pool_id": "wp_rr", "strategy": "round_robin", "cooldown_sec": 30, "members": [m1, m2, m3]}
    used_seq = []
    for _ in range(3):
        out = await dispatch_via_workpool_or_profile(
            prompt="rr", model_profile="wp_rr", state=state_rr, _cloud_caller=fake_cloud, _local_caller=fake_local, _resolved_override=rr_pool
        )
        used_seq.append(out["data"]["profile_used"])
    assert used_seq == ["p_cloud_1", "p_local_2", "p_cloud_3"]
    assert state_rr.kv[RR_KEY_TEMPLATE.format(pool_id="wp_rr")] == "3"

    # Fail p_cloud_1 on 4th turn -> cascades circularly to p_local_2
    fail_set = {"p_cloud_1"}
    calls.clear()
    out4 = await dispatch_via_workpool_or_profile(
        prompt="rr failover", model_profile="wp_rr", state=state_rr, _cloud_caller=fake_cloud, _local_caller=fake_local, _resolved_override=rr_pool
    )
    assert out4["data"]["profile_used"] == "p_local_2" and calls == ["m1", "p_local_2"]

    # 3. Context-window overflow cascades WITHOUT setting cooldown
    state_ctx = _FakeEkvState()
    m_small = {"profile_id": "p_small", "name": "Small", "data": {"backend": "vllm", "model_name": "small", "max_model_len": 2048}, "endpoint_data": None, "max_model_len": 2048}
    m_big = {"profile_id": "p_big", "name": "Big", "data": {"backend": "gemini_api", "model_name": "big", "max_model_len": 128000}, "endpoint_data": None, "max_model_len": 128000}
    fail_set = set()
    calls.clear()
    ctx_pool = {"kind": "workpool", "pool_id": "wp_ctx", "strategy": "priority_fallback", "cooldown_sec": 60, "members": [m_small, m_big]}
    ctx_out = await dispatch_via_workpool_or_profile(
        prompt="Z" * 16000, model_profile="wp_ctx", sampling_params={"max_tokens": 512}, state=state_ctx, _cloud_caller=fake_cloud, _local_caller=fake_local, _resolved_override=ctx_pool
    )
    assert ctx_out["data"]["profile_used"] == "p_big"
    assert calls == ["big"]
    assert ctx_out["data"]["attempts"][0]["status"] == "context_overflow"
    assert ctx_out["data"]["attempts"][0]["cooldown_applied"] is False
    assert f"{COOLDOWN_KEY_PREFIX}p_small" not in state_ctx.kv

    # 4. Workpool precedence on 'default' & E2E UdsServer check via DagEngineDriver._dispatch_inference_generate
    db_sock = str(tmp_path / "db.sock")
    inf_sock = str(tmp_path / "inf.sock")
    seen_inf: list[str] = []

    async def db_handler(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "query_one":
            return {
                "status": "ok",
                "data": {
                    "class_path": "cognition.workpool.default",
                    "node_id": "workpool_default",
                    "kind": "workpool",
                    "title": "Default",
                    "data": {"pool_id": "default", "strategy": "priority_fallback", "members": ["p_local_mock"], "cooldown_sec": 30},
                },
            }
        if req.get("action") == "query":
            return {
                "status": "ok",
                "data": [{
                    "class_path": "cognition.profile.p_local_mock",
                    "node_id": "p_local_mock",
                    "title": "Local Mock",
                    "data": {"backend": "vllm", "model_name": "mock-model", "max_model_len": 32000},
                }],
            }
        return {"status": "ok", "data": None}

    async def inf_handler(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "generate":
            seen_inf.append(req["params"]["model_profile"])
            return {"status": "ok", "data": {"text": "wp-e2e-ok", "model": "mock-model", "usage": {}, "finish_reason": "stop"}}
        return {"status": "ok"}

    s_db = UdsServer(db_sock, db_handler)
    s_inf = UdsServer(inf_sock, inf_handler)
    await s_db.serve()
    await s_inf.serve()
    try:
        drv = DagEngineDriver(db_socket_path=db_sock, state_url="redis://127.0.0.1:1/0")
        monkeypatch.setattr(drv, "_resolve_substrate_socket", lambda sub: db_sock if sub == "database" else inf_sock)
        drv.state = _FakeEkvState()
        res = await drv._dispatch_inference_generate("hello default workpool", "default")
        assert res["data"]["text"] == "wp-e2e-ok"
        assert res["data"]["workpool_id"] == "default"
        assert res["data"]["profile_used"] == "p_local_mock"
        assert seen_inf == ["p_local_mock"]
    finally:
        await s_db.stop()
        await s_inf.stop()


@pytest.mark.asyncio
async def test_batch5d_callers_validator_and_sdlc_polish() -> None:
    """Verify workflow_validator workpool resolution, cognition.identity.resolve cleanup, caller SQL, & SDLC polish."""
    db = UdsClient(DATABASE_SOCK, timeout=30.0)
    wf = UdsClient(WORKFLOW_SOCK, timeout=30.0)
    driver = DagEngineDriver(db_socket_path=DATABASE_SOCK, state_url="redis://127.0.0.1:1/0")
    principals = await _load_principals(db)
    tmp_job_id = f"SDLC-9{int(uuid.uuid4().hex[:3], 16) % 900 + 100}"
    try:
        # 1. workflow_validator accepts enabled workpools without MISSING_CATALOG_REF
        draft = {
            "class_path": "tracker.b5d.wp_check",
            "domain": "tracker",
            "title": "Workpool Ref Check",
            "description": "Validates kind=workpool resolution.",
            "default_role": "member",
            "allowed_surfaces": ["uds", "http", "edge"],
            "input_schema": {"type": "object", "required": ["k"], "properties": {"k": {"type": "string"}}},
            "output_schema": {"type": "object"},
            "steps": [
                {"id": "c", "type": "condition", "expression": "bool(run.context.k)", "on_true": "g", "on_false": "f"},
                {"id": "f", "type": "fail", "error_code": 1004, "error_message": "[1004] k required."},
                {"id": "g", "type": "service_dispatch", "substrate": "inference", "action": "generate", "params": {"prompt": "{{ run.context.k }}", "model_profile": "cognition.workpool.default"}},
                {"id": "g2", "type": "service_dispatch", "substrate": "inference", "action": "generate", "depends_on": ["g"], "params": {"prompt": "hi", "model_profile": "default"}},
            ],
        }
        rep = await validate_workflow_draft(driver, draft, target_domain="tracker", check_refs=True, check_prepare=False, run_smoke=False)
        assert rep["passed"] is True and rep["stats"]["refs_checked"] >= 2, rep["errors"]

        # 2. cognition.identity.resolve clean of heavy_reasoning & | default(, uses room.orchestrator_workpool
        id_res = await db.call("query_one", {"query": "SELECT data FROM public.catalog_nodes WHERE class_path='cognition.identity.resolve';"})
        id_txt = json.dumps(_decode(id_res["data"]["data"]))
        assert "heavy_reasoning" not in id_txt
        assert "| default(" not in id_txt and "|default(" not in id_txt
        assert "room.orchestrator_workpool" in id_txt

        # Call cognition.identity.resolve live with workpool override (internal uds surface)
        resolved = _unwrap_wf(await _run_wf(wf, "cognition.identity.resolve", principals["admin"], {"cognitive_profile_id": "default"}, caller="uds"))
        ctx_out = resolved.get("cognition_context") if isinstance(resolved.get("cognition_context"), dict) else resolved
        assert ctx_out["profile_id"] == "default"

        # 3. Verify all updated caller workflows accept kind='workpool'
        caller_rows = (
            await db.call(
                "query",
                {
                    "query": "SELECT class_path, data::text AS dtxt FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);",
                    "params": [[
                        "legislation.research.read_full_text",
                        "web.fetch",
                        "tracker.ticket.analyze_inc",
                        "tracker.ticket.plan_feat",
                        "legislation.pipeline.analyze_backlog",
                        "tracker.triage.drain",
                        "sdlc.workflow.build",
                    ]],
                },
            )
        ).get("data") or []
        for r in caller_rows:
            dtxt = r["dtxt"] if isinstance(r["dtxt"], str) else json.dumps(r["dtxt"])
            assert "workpool" in dtxt, f"{r['class_path']} must support workpool resolution"
            assert "| default(" not in dtxt and "|default(" not in dtxt, f"Forbidden default filter in {r['class_path']}"

        # 4. SDLC cumulative QA findings SQL execution & worst-case prompt cap <= 7,500 chars
        sdlc_row = await db.call("query_one", {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'sdlc.workflow.build';"})
        sdlc_data = _decode(sdlc_row["data"]["data"])
        by_id = {s["id"]: s for s in sdlc_data["steps"]}

        hist = [
            {"iteration": 1, "tester_skipped": False, "tester_feedback": "Iter1 summary", "tester_findings": ["Must use data->>'ticket_type' rather than data->>'type'."]},
            {"iteration": 2, "tester_skipped": True, "tester_feedback": "SKIPPED", "tester_findings": ["SHOULD_NEVER_APPEAR"]},
        ]
        await db.call(
            "execute",
            {
                "query": """
                    INSERT INTO public.data_records (class_path, domain, owner_principal_id, external_key, data, tags, created_at, updated_at)
                    VALUES ('sdlc.job', 'sdlc', 'principal_operator', $1::text, $2::text::jsonb, ARRAY['sdlc']::text[], clock_timestamp(), clock_timestamp());
                """,
                "params": [tmp_job_id, json.dumps({"job_id": tmp_job_id, "status": "verifying", "current_iteration": 2, "max_iterations": 4, "iteration_history": hist, "tester_verdict": {"skipped": True, "summary": "SHOULD_NEVER_APPEAR"}, "verification_report": {}, "architecture_spec": {}, "latest_draft": {}})],
            },
        )
        dev_res = await db.call("execute_returning", {"query": by_id["develop_step"]["params"]["query"], "params": [tmp_job_id]})
        prior_qa = dev_res["data"][0]["prior_tester_text"]
        assert "ticket_type" in prior_qa
        assert "SHOULD_NEVER_APPEAR" not in prior_qa

        arch_res = await db.call("execute_returning", {"query": by_id["mark_architecting"]["params"]["query"], "params": [tmp_job_id]})
        assert "ticket_type" in arch_res["data"][0]["prior_qa_findings"]

        worst = jinja2.Template(by_id["developer_generate"]["params"]["prompt"]).render(
            steps={
                "guard_inputs": {"output": [{"target_class_path": "tracker.reports.open_ticket_summary", "target_domain": "tracker", "title": "Open Tracker Ticket Summary With Long Title", "effective_default_role": "member", "specification": "S" * 350}]},
                "develop_step": {"output": [{"iteration": 3, "max_iterations": 4, "architecture_text": "A" * 600, "prior_verify_text": "V" * 350, "prior_tester_text": "T" * 600, "prior_draft_text": "D" * 400}]},
                "hydrate_pm_dossier": {"output": [{"dossier_text": "P" * 2600}]},
            }
        )
        assert len(worst) <= 7500, f"Developer prompt exceeded 7500 chars: {len(worst)}"
    finally:
        await db.call("execute", {"query": "DELETE FROM public.data_records WHERE class_path = 'sdlc.job' AND external_key = $1::text;", "params": [tmp_job_id]})
        await driver.close()
        await wf.close()
        await db.close()


def test_batch5d_portable_release_exports_and_sandbox_cleanup() -> None:
    """Verify portable release defaults in bundle/init.sql, DDL workpool kind, & cleaned sandbox test state."""
    bundle = json.loads((REPO_ROOT / "substrate" / "database" / "release_bundle.json").read_text(encoding="utf-8"))
    ddl_txt = (REPO_ROOT / "substrate" / "database" / "schema" / "schema_ddl.sql").read_text(encoding="utf-8")
    init_txt = (REPO_ROOT / "substrate" / "database" / "schema" / "init.sql").read_text(encoding="utf-8")

    assert "'workpool'::text" in ddl_txt
    assert "fn_is_managed_workpool_node" in ddl_txt

    # Exactly 1 portable baseline workpool in bundle
    assert bundle.get("counts", {}).get("workpools") == 1
    assert [w["class_path"] for w in bundle.get("workpools", [])] == ["cognition.workpool.default"]
    assert bundle["workpools"][0]["data"]["members"] == ["default"]

    # All 10 AI-routing settings exported as "default" in release_bundle.json & init.sql
    assert len(PORTABLE_PROFILE_SETTINGS) == 10
    b_settings = {s["class_path"]: s for s in bundle.get("settings", [])}
    for cp in PORTABLE_PROFILE_SETTINGS:
        assert b_settings[cp]["data"]["value"] == "default", f"{cp} must export 'default' in release_bundle.json"

    # Check init.sql COPY rows for settings & workpools
    m = re.search(r"^COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;\n(.*?)\n\\\.\n", init_txt, re.MULTILINE | re.DOTALL)
    assert m
    cols = [c.strip() for c in m.group(1).split(",")]
    cp_i, kind_i, data_i = cols.index("class_path"), cols.index("kind"), cols.index("data")
    unesc = {"\\": "\\", "n": "\n", "r": "\r", "t": "\t"}
    init_rows = {}
    init_workpools = []
    for line in m.group(2).splitlines():
        if not line:
            continue
        fields = line.split("\t")
        raw_d = re.sub(r"\\([\\nrt])", lambda mm: unesc[mm.group(1)], fields[data_i])
        parsed = json.loads(raw_d)
        init_rows[fields[cp_i]] = parsed
        if fields[kind_i] == "workpool":
            init_workpools.append(fields[cp_i])
    assert init_workpools == ["cognition.workpool.default"]
    assert init_rows["cognition.workpool.default"]["members"] == ["default"]
    for cp in PORTABLE_PROFILE_SETTINGS:
        assert init_rows[cp]["value"] == "default", f"{cp} must export 'default' in init.sql"

    # Sandbox live values must still be preserved, and test SDLC artifacts cleaned up
    async def _check_live() -> None:
        db = UdsClient(DATABASE_SOCK, timeout=30.0)
        try:
            r = await db.call("query_one", {"query": "SELECT data->>'value' AS v FROM public.catalog_nodes WHERE class_path = 'sdlc.architect_profile';"})
            assert r["data"]["v"] == "geminiapi", f"Sandbox live setting was not preserved: {r}"
            leftover_wfs = (
                await db.call(
                    "query",
                    {
                        "query": """
                            SELECT class_path FROM public.catalog_nodes
                            WHERE class_path = ANY($1::text[]);
                        """,
                        "params": [[
                            "legislation.reports.high_impact_summary",
                            "household.reports.pending_chores",
                            "system.hypervisor.running_summary",
                            "news.reports.recent_high_importance",
                        ]],
                    },
                )
            ).get("data") or []
            assert leftover_wfs == [], f"Leftover sandbox workflows: {leftover_wfs}"
            jobs = (await db.call("query", {"query": "SELECT external_key FROM public.data_records WHERE class_path = 'sdlc.job';"})).get("data") or []
            assert jobs == [], f"Leftover SDLC jobs: {jobs}"
        finally:
            await db.close()

    asyncio.run(_check_live())
