#!/usr/bin/env python3
"""Batch 2 Tests (#108, #112, #113, #107): Engine->Profile->Workpool Split, Tool-Loop Budgets & Parser, Deploy Sync & Core Agent Protocol."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any

import jinja2
import pytest

import cli.release_deploy as release_deploy
from sdk.exceptions import CapabilityDeniedException, DriverError, FlockError
from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from sdk.utils import sanitize_tool_syntax
from substrate.inference.drivers.vllm_driver import VllmDriver
from substrate.inference.drivers.workpool_router import resolve_workpool_or_profile
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

IPC_DIR = os.environ.get("FLOCK_IPC_DIR", "/tmp/flock_ipc")
WORKFLOW_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DATABASE_SOCK = os.path.join(IPC_DIR, "database.sock")


async def _db_query(db: UdsClient, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    res = await db.call("query", {"query": sql, "params": params or []})
    assert res.get("status") == "ok", f"DB query failed: {res}"
    return res.get("data") or []


async def _db_exec(db: UdsClient, sql: str, params: list[Any] | None = None) -> Any:
    res = await db.call("execute", {"query": sql, "params": params or []})
    assert res.get("status") == "ok", f"DB execute failed: {res}"
    return res.get("data")


async def _db_exec_ret(db: UdsClient, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    res = await db.call("execute_returning", {"query": sql, "params": params or []})
    assert res.get("status") == "ok", f"DB execute_returning failed: {res}"
    return res.get("data") or []


async def _run_wf(
    wf: UdsClient,
    class_path: str,
    context: dict[str, Any],
    principal_id: str = "principal_operator",
    caller: str = "uds",
) -> dict[str, Any]:
    res = await wf.call(
        "trigger_run",
        {
            "tag_or_id": class_path,
            "context": context,
            "caller": caller,
            "principal_id": principal_id,
            "sync": True,
        },
    )
    if res.get("status") != "ok":
        err = res.get("error") or {}
        raise FlockError(err.get("message") or str(res), code=err.get("code") or 500)
    data = res.get("data") or {}
    if data.get("status") != "completed":
        err_msg = data.get("error") or str(data)
        if "[1003]" in err_msg or "[2000]" in err_msg:
            raise CapabilityDeniedException(err_msg)
        raise FlockError(err_msg)
    out = data.get("output") or {}
    return out.get("result", out)


async def _get_admin_and_member(db: UdsClient) -> tuple[str, str]:
    admins = await _db_query(
        db,
        """
        SELECT node_id FROM public.catalog_nodes
        WHERE kind IN ('user', 'persona') AND enabled = true AND lower(COALESCE(data->>'role', '')) = 'admin'
        ORDER BY (node_id = 'principal_operator') DESC, node_id ASC LIMIT 1;
        """,
    )
    members = await _db_query(
        db,
        """
        SELECT node_id FROM public.catalog_nodes
        WHERE kind IN ('user', 'persona') AND enabled = true AND lower(COALESCE(data->>'role', '')) = 'member'
        ORDER BY node_id ASC LIMIT 1;
        """,
    )
    admin_pid = admins[0]["node_id"] if admins else "principal_operator"
    member_pid = members[0]["node_id"] if members else "ident_archimedes"
    return admin_pid, member_pid


# ─── #108 Unit Tests (VllmDriver & workpool_router) ──────────────────────────

@pytest.mark.asyncio
async def test_108_vllm_driver_engine_keying_eviction_and_disabled_fail_closed(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
    db_sock = str(tmp_path / "database.sock")

    async def mock_db_handler(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "query_one":
            sql = req.get("params", {}).get("query", "")
            params = req.get("params", {}).get("params") or [""]
            key = params[0]
            assert "v_cognitive_profiles_resolved" in sql
            if key == "prof_disabled_eng":
                return {
                    "status": "ok",
                    "data": {
                        "profile_id": "prof_disabled_eng",
                        "engine_id": "eng_off",
                        "engine_enabled": False,
                        "profile_enabled": True,
                        "backend": "vllm",
                        "model_name": "synthetic/disabled-model",
                        "device_id": "0",
                        "port": 8000,
                    },
                }
            if key == "prof_missing_eng":
                return {
                    "status": "ok",
                    "data": {
                        "profile_id": "prof_missing_eng",
                        "engine_id": None,
                        "engine_enabled": None,
                        "profile_enabled": True,
                        "backend": "vllm",
                    },
                }
            if key == "prof_active":
                return {
                    "status": "ok",
                    "data": {
                        "profile_id": "prof_active",
                        "engine_id": "eng_shared",
                        "engine_enabled": True,
                        "profile_enabled": True,
                        "backend": "vllm",
                        "model_name": "synthetic/active-model",
                        "device_id": "0",
                        "port": 8000,
                        "max_model_len": 8192,
                    },
                }
        return {"status": "ok", "data": None}

    db_srv = UdsServer(db_sock, mock_db_handler)
    await db_srv.serve()
    try:
        drv = VllmDriver(
            hypervisor_socket_path=str(tmp_path / "no_hyp.sock"),
            db_socket_path=db_sock,
            manage_containers="false",
        )
        # 1. Fail-closed when backing engine is disabled or missing
        with pytest.raises(DriverError, match=r"disabled|missing|\[1004\]"):
            await drv.resolve_profile("prof_disabled_eng")
        with pytest.raises(DriverError, match=r"missing|disabled|\[1004\]"):
            await drv.resolve_profile("prof_missing_eng")

        # 2. Active profile resolves engine metadata cleanly
        cfg = await drv.resolve_profile("prof_active")
        assert cfg["engine_id"] == "eng_shared"

        # 3. _resolve_container_target_key locks by physical container target
        dev0, cname0, lkey0 = drv._resolve_container_target_key({"backend": "vllm", "device_id": "0"}, "eng_a", "flockvsbx")
        dev1, cname1, lkey1 = drv._resolve_container_target_key({"backend": "vllm", "device_id": "gpu0"}, "eng_b", "flockvsbx")
        assert (dev0, cname0, lkey0) == (dev1, cname1, lkey1) == ("0", "flockvsbx_engine0", "ctr:flockvsbx_engine0")

        # 4. _record_active_worker keys by engine_id and evicts prior engine on same container/port
        drv._record_active_worker(
            "eng_a", "flockvsbx_engine0", "ctr:flockvsbx_engine0",
            {"engine_id": "eng_a", "container_name": "flockvsbx_engine0", "lock_key": "ctr:flockvsbx_engine0", "port": 8000, "backend": "vllm"},
        )
        assert "eng_a" in drv._active_workers
        drv._record_active_worker(
            "eng_b", "flockvsbx_engine0", "ctr:flockvsbx_engine0",
            {"engine_id": "eng_b", "container_name": "flockvsbx_engine0", "lock_key": "ctr:flockvsbx_engine0", "port": 8000, "backend": "llama_cpp"},
        )
        assert "eng_a" not in drv._active_workers
        assert "eng_b" in drv._active_workers

        # 5. workpool_router queries public.v_cognitive_profiles_resolved
        seen_sql: list[str] = []

        async def wp_db_handler(req: dict[str, Any]) -> dict[str, Any]:
            if req.get("action") == "query_one":
                sql = req.get("params", {}).get("query", "")
                seen_sql.append(sql)
                return {
                    "status": "ok",
                    "data": {
                        "class_path": "cognition.profile.prof_active",
                        "node_id": "prof_active",
                        "kind": "cognitive_profile",
                        "title": "Active",
                        "data": {
                            "profile_id": "prof_active",
                            "engine_id": "eng_shared",
                            "backend": "vllm",
                            "model_name": "synthetic/active-model",
                            "max_model_len": 8192,
                            "max_tokens": 1024,
                        },
                    },
                }
            return {"status": "ok", "data": []}

        wp_sock = str(tmp_path / "wp_db.sock")
        wp_srv = UdsServer(wp_sock, wp_db_handler)
        await wp_srv.serve()
        wp_client = UdsClient(wp_sock, timeout=5.0)
        try:
            res = await resolve_workpool_or_profile(wp_client, "prof_active")
            assert res is not None and res["kind"] == "cognitive_profile"
            assert res["member"]["profile_id"] == "prof_active"
            assert seen_sql and "v_cognitive_profiles_resolved" in seen_sql[0]
        finally:
            await wp_client.close()
            await wp_srv.stop()
    finally:
        await db_srv.stop()


# ─── #112 Unit Tests (Multi-Block Tool Parser & Sanitizer) ───────────────────

def test_112_multi_block_extract_tool_call_and_sanitize() -> None:
    drv = DagEngineDriver(db_socket_path="/tmp/nonexistent_db.sock", ipc_dir="/tmp", state_url="redis://127.0.0.1:6379/0")

    # 1. Clean single fenced tool_call
    clean_res = drv._extract_tool_call_detailed(
        "Let me check.\n```json\n{\"tool_call\": {\"name\": \"news.dashboard.list\", \"arguments\": {\"limit\": 5}}}\n```"
    )
    assert clean_res["has_tool"] is True
    assert clean_res["tool_name"] == "news.dashboard.list"
    assert clean_res["tool_arguments"] == {"limit": 5}
    assert clean_res["malformed"] is False
    assert clean_res["extra_tool_calls_count"] == 0

    # 2. Preceding non-tool code fence followed by tool_call fence (fence isolation!)
    mixed = (
        "Here is a sample snippet:\n"
        "```python\nprint('{\"not_a_tool\": 1}')\n```\n\n"
        "Now calling tool:\n"
        "```json\n{\"tool_call\": {\"name\": \"web.search\", \"arguments\": {\"query\": \"flock\"}}}\n```\n"
    )
    mixed_res = drv._extract_tool_call_detailed(mixed)
    assert mixed_res["has_tool"] is True
    assert mixed_res["tool_name"] == "web.search"
    assert mixed_res["malformed"] is False
    assert "print(" in mixed_res["clean_text"]

    # 3. Multiple tool calls across blocks report extra_tool_calls_count
    multi = (
        "```json\n{\"tool_call\": {\"name\": \"a.b\", \"arguments\": {}}}\n```\n"
        "```json\n{\"tool_call\": {\"name\": \"c.d\", \"arguments\": {\"x\": 1}}}\n```"
    )
    multi_res = drv._extract_tool_call_detailed(multi)
    assert multi_res["has_tool"] is True
    assert multi_res["tool_name"] == "a.b"
    assert multi_res["extra_tool_calls_count"] == 1

    # 4. Malformed fenced JSON returns malformed=True + explicit parse_error
    bad = "```json\n{\"tool_call\": {\"name\": \"a.b\", \"arguments\": {unquoted: 1}}\n```"
    bad_res = drv._extract_tool_call_detailed(bad)
    assert bad_res["has_tool"] is False
    assert bad_res["malformed"] is True
    assert bad_res["parse_error"]

    # 5. sanitize_tool_syntax preserves non-tool fences, strips tool fences + unclosed tail
    sample = (
        "Example output:\n```python\nx = 1\n```\n"
        "```json\n{\"tool_call\": {\"name\": \"a.b\", \"arguments\": {}}}\n```\n"
        "Final prose.\n"
        "```json\n{\"tool_call\": {\"name\": \"cut"
    )
    sanitized = sanitize_tool_syntax(sample)
    assert "```python\nx = 1\n```" in sanitized
    assert "Final prose." in sanitized
    assert "tool_call" not in sanitized


# ─── #113 Unit Tests (Caddy Hosts Detection & SNI Probe Retry) ───────────────

def test_113_release_deploy_caddy_hosts_changed_and_probe_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    pre = {
        "portal": (True, "portal.example.com", "http.wan", 8085),
        "web.searxng": (True, "", "system.worker", 8888),
    }
    post_same = dict(pre)
    assert release_deploy._detect_caddy_hosts_changed(pre, post_same) is False

    # Internal-only worker change does NOT force Caddy launch
    post_internal = dict(pre)
    post_internal["web.searxng"] = (True, "", "system.worker", 8889)
    assert release_deploy._detect_caddy_hosts_changed(pre, post_internal) is False

    # WAN public_host change DOES force Caddy launch in reload plan
    post_wan = dict(pre)
    post_wan["news"] = (True, "news.example.com", "http.wan", 8086)
    assert release_deploy._detect_caddy_hosts_changed(pre, post_wan) is True

    monkeypatch.setattr(release_deploy, "docker_container_running", lambda _name: False)
    plan = release_deploy._compute_reload_plan([], set(), "flockvsbx", caddy_hosts_changed=True)
    assert any(item["workflow"] == "http.caddy.launch" for item in plan["launch_workflows"])

    # SNI probe retry backoff recovers cleanly on transient failure
    attempts = {"n": 0}

    def fake_probe(*_args: Any, **_kwargs: Any) -> tuple[bool, int | str]:
        attempts["n"] += 1
        if attempts["n"] < 3:
            return False, "transient SSL EOF"
        return True, 200

    monkeypatch.setattr(release_deploy, "_probe_caddy_https", fake_probe)
    monkeypatch.setattr(release_deploy.time, "sleep", lambda _s: None)
    ok, code = release_deploy._probe_caddy_https_with_retry(
        "flockvsbx_caddy", "portal.example.com", 18443, 8443, max_attempts=5, backoff_schedule=(0.01,)
    )
    assert ok is True and code == 200 and attempts["n"] == 3


# ─── Live DB & Workflow Integration Tests (#108, #112, #113, #107) ───────────

@pytest.mark.asyncio
async def test_108_live_engine_profile_workpool_crud_migration_and_seed_protection() -> None:
    if not os.path.exists(WORKFLOW_SOCK) or not os.path.exists(DATABASE_SOCK):
        pytest.skip("Sandbox workflow/database UDS sockets not active")

    db = UdsClient(DATABASE_SOCK, timeout=15.0)
    wf = UdsClient(WORKFLOW_SOCK, timeout=30.0)
    admin_pid, member_pid = await _get_admin_and_member(db)

    suffix = uuid.uuid4().hex[:8]
    eid_local = f"tmp_b2_eng_{suffix}"
    eid_boot = f"tmp_b2_boot_{suffix}"
    pid_test = f"tmp_b2_prof_{suffix}"
    wp_test = f"tmp_b2_wp_{suffix}"

    try:
        # 1. cognition.engine.list returns seeded/migrated engines
        elist = await _run_wf(wf, "cognition.engine.list", {}, principal_id=admin_pid)
        assert any(e["engine_id"] == "default" for e in elist["engines"])

        # 2. Member denied [1003] on cognition.engine.save
        base_eng = {
            "engine_id": eid_local,
            "name": "Tmp B2 Local Engine",
            "model_name": "synthetic/b2-model",
            "backend": "vllm",
            "device_id": "9",
            "port": 28901,
            "max_model_len": 8192,
            "gpu_memory_utilization": 0.5,
            "quantization": "",
            "kv_cache_dtype": "",
            "is_boot_preset": False,
            "image": "vllm/vllm-openai:v0.7.2",
            "enable_prefix_caching": True,
            "enforce_eager": False,
        }
        with pytest.raises((CapabilityDeniedException, FlockError), match=r"\[(1003|2000)\]"):
            await _run_wf(wf, "cognition.engine.save", dict(base_eng), principal_id=member_pid)

        # 3. Save local engine & verify boot preset conflict guard against live enabled boot presets
        eng_saved = await _run_wf(wf, "cognition.engine.save", dict(base_eng), principal_id=admin_pid)
        assert eng_saved["engine"]["engine_id"] == eid_local

        existing_boot = await _db_query(
            db,
            """
            SELECT data->>'device_id' AS dev, (data->>'port')::int AS port
            FROM public.catalog_nodes
            WHERE kind = 'cognitive_engine' AND enabled = true AND COALESCE((data->>'is_boot_preset')::boolean, false) = true
            LIMIT 1;
            """,
        )
        if existing_boot:
            conflict_dev = dict(base_eng, engine_id=eid_boot, device_id=existing_boot[0]["dev"], port=28999, is_boot_preset=True)
            with pytest.raises(FlockError, match=r"\[1004\]"):
                await _run_wf(wf, "cognition.engine.save", conflict_dev, principal_id=admin_pid)
            conflict_port = dict(base_eng, engine_id=eid_boot, device_id="8", port=existing_boot[0]["port"], is_boot_preset=True)
            with pytest.raises(FlockError, match=r"\[1004\]"):
                await _run_wf(wf, "cognition.engine.save", conflict_port, principal_id=admin_pid)

        # 4. Bind slim profile to engine -> uses_engine edge + v_cognitive_profiles_resolved
        psaved = await _run_wf(
            wf,
            "cognition.profile.save",
            {
                "profile_id": pid_test,
                "name": "Tmp B2 Profile",
                "engine_id": eid_local,
                "task": "text_to_text",
                "temperature": 0.6,
                "top_p": 0.9,
                "max_tokens": 1024,
                "timeout_sec": 120,
                "reasoning_effort": "low",
                "is_default": False,
            },
            principal_id=admin_pid,
        )
        assert psaved["profile"]["engine_id"] == eid_local
        assert psaved["profile"]["backend"] == "vllm"

        edges = await _db_query(
            db,
            "SELECT rel_type, target_class_path FROM public.catalog_edges WHERE source_class_path = $1;",
            [f"cognition.profile.{pid_test}"],
        )
        assert any(e["rel_type"] == "uses_engine" and e["target_class_path"] == f"cognition.engine.{eid_local}" for e in edges)

        # 5. Cannot delete default engine or engine bound by profile [1009]
        with pytest.raises(FlockError, match=r"\[1009\]"):
            await _run_wf(wf, "cognition.engine.delete", {"engine_id": "default"}, principal_id=admin_pid)
        with pytest.raises(FlockError, match=r"\[1009\]"):
            await _run_wf(wf, "cognition.engine.delete", {"engine_id": eid_local}, principal_id=admin_pid)

        # 6. Bind profile into workpool -> cannot delete profile [1009]
        await _run_wf(
            wf,
            "cognition.workpool.save",
            {"pool_id": wp_test, "title": "Tmp B2 Pool", "description": "Tmp B2 Pool", "strategy": "priority_fallback", "members": [pid_test], "cooldown_sec": 30, "enabled": True},
            principal_id=admin_pid,
        )
        with pytest.raises(FlockError, match=r"\[1009\]"):
            await _run_wf(wf, "cognition.profile.delete", {"profile_id": pid_test}, principal_id=admin_pid)

        # Delete workpool -> delete profile -> delete engine succeeds cleanly
        await _run_wf(wf, "cognition.workpool.delete", {"pool_id": wp_test}, principal_id=admin_pid)
        pdel = await _run_wf(wf, "cognition.profile.delete", {"profile_id": pid_test}, principal_id=admin_pid)
        assert pdel["deleted_profile_id"] == pid_test
        edel = await _run_wf(wf, "cognition.engine.delete", {"engine_id": eid_local}, principal_id=admin_pid)
        assert edel["deleted_engine_id"] == eid_local

        # 7. fn_migrate_profiles_to_engines idempotency + BOOL_OR(is_boot_preset) dedup check
        def _decode_mig(rows: list[dict[str, Any]]) -> dict[str, Any]:
            val = rows[0].get("fn_migrate_profiles_to_engines")
            if isinstance(val, str):
                return json.loads(val)
            return val if isinstance(val, dict) else rows[0]

        idem = _decode_mig(await _db_exec_ret(db, "SELECT public.fn_migrate_profiles_to_engines();"))
        assert idem["created_engines"] == 0 and idem["migrated_profiles"] == 0

        mig_p1 = f"tmp_mig_a_{suffix}"
        mig_p2 = f"tmp_mig_b_{suffix}"
        created_eng_id = f"tmp_mig_a_{suffix}"
        for idx, (mp, boot_flag) in enumerate(((mig_p1, True), (mig_p2, False))):
            pdata = {
                "profile_id": mp,
                "name": f"Mig Test {idx}",
                "model_name": f"synthetic/mig-{suffix}",
                "backend": "vllm",
                "task": "text_to_text",
                "device_id": "77",
                "port": 28977,
                "max_model_len": 4096,
                "gpu_memory_utilization": 0.4,
                "quantization": "",
                "kv_cache_dtype": "",
                "image": "vllm/vllm-openai:v0.7.2",
                "enable_prefix_caching": True,
                "enforce_eager": False,
                "is_boot_preset": boot_flag,
                "temperature": 0.5,
                "top_p": 0.9,
                "max_tokens": 512,
                "timeout_sec": 60,
            }
            await _db_exec(
                db,
                """
                INSERT INTO public.catalog_nodes (
                    class_path, parent_class_path, node_id, kind, domain, tier, title,
                    description, owner_principal_id, enabled, is_locked, allowed_surfaces,
                    input_schema, output_schema, data
                ) VALUES (
                    $1, 'cognition.profile', $2, 'cognitive_profile', 'cognition', 'system', $3,
                    'Temp migration test', 'principal_operator', true, false, ARRAY['uds']::text[],
                    '{}'::jsonb, '{}'::jsonb, $4::jsonb
                );
                """,
                [f"cognition.profile.{mp}", mp, f"Mig {mp}", json.dumps(pdata)],
            )
        mig_out = _decode_mig(await _db_exec_ret(db, "SELECT public.fn_migrate_profiles_to_engines();"))
        assert mig_out["created_engines"] == 1
        assert mig_out["migrated_profiles"] == 2
        resolved = await _db_query(
            db,
            "SELECT profile_id, engine_id, is_boot_preset FROM public.v_cognitive_profiles_resolved WHERE profile_id = ANY($1::text[]);",
            [[mig_p1, mig_p2]],
        )
        assert len(resolved) == 2
        assert len({r["engine_id"] for r in resolved}) == 1
        assert all(r["is_boot_preset"] is True for r in resolved)
        created_eng_id = resolved[0]["engine_id"]

        # 8. Export bundle seed-if-missing check: bundle exports only baseline engines/profiles (never custom ones)
        exp = await _run_wf(
            wf,
            "system.package.export_bundle",
            {"scope_mode": "full_system", "domains": [], "include_settings": False},
            principal_id=admin_pid,
        )
        bundle = exp["bundle"] if isinstance(exp, dict) and "bundle" in exp else exp
        exp_eng_cps = {e["class_path"] for e in bundle.get("engines", [])}
        exp_prof_cps = {p["class_path"] for p in bundle.get("profiles", [])}
        assert f"cognition.engine.{created_eng_id}" not in exp_eng_cps
        assert f"cognition.profile.{mig_p1}" not in exp_prof_cps
        assert "cognition.engine.default" in exp_eng_cps
        assert "cognition.profile.default" in exp_prof_cps
    finally:
        for tbl_cp in [f"cognition.profile.{pid_test}", f"cognition.workpool.{wp_test}", f"cognition.profile.tmp_mig_a_{suffix}", f"cognition.profile.tmp_mig_b_{suffix}"]:
            await _db_exec(db, "DELETE FROM public.catalog_nodes WHERE class_path = $1;", [tbl_cp])
        # Delete any temp engines created by either CRUD or migration test
        await _db_exec(
            db,
            "DELETE FROM public.catalog_nodes WHERE kind = 'cognitive_engine' AND (class_path = $1 OR data->>'model_name' = $2);",
            [f"cognition.engine.{eid_local}", f"synthetic/mig-{suffix}"],
        )
        await _db_exec(
            db,
            "DELETE FROM public.catalog_revisions WHERE class_path LIKE $1;",
            [f"%{suffix}%"],
        )
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_112_tool_loop_dynamic_budget_sql_and_retry_guard() -> None:
    if not os.path.exists(DATABASE_SOCK):
        pytest.skip("Sandbox database.sock not active")

    db = UdsClient(DATABASE_SOCK, timeout=15.0)
    rows = await _db_query(
        db,
        """
        SELECT data->'steps' AS steps
        FROM public.catalog_nodes
        WHERE class_path = 'cognition.core.tool_loop';
        """,
    )
    steps = rows[0]["steps"] if isinstance(rows[0]["steps"], list) else json.loads(rows[0]["steps"])
    step_by_id = {s["id"]: s for s in steps}
    budget_sql = step_by_id["resolve_budget"]["params"]["query"]

    # Verify DAG retry bound & no duplicate parse-retry steps in cognition.core.tool_loop
    step_ids = [s["id"] for s in steps]
    assert step_ids.count("append_parse_error") == 1
    assert step_ids.count("record_parse_retry") == 1
    retry_case = next(c for c in step_by_id["route_tool_state"]["cases"] if c["id"] == "case_malformed_retry")
    assert "parse_retry_count" in retry_case["expression"] and "< 1" in retry_case["expression"]

    # Capture original values for the 7 tool_loop settings so we restore cleanly in finally
    setting_cps = [
        "cognition.tool_loop_chars_per_token",
        "cognition.tool_loop_prompt_budget_mode",
        "cognition.tool_loop_prompt_budget_value",
        "cognition.tool_loop_obs_budget_mode",
        "cognition.tool_loop_obs_budget_value",
        "cognition.tool_loop_introspect_budget_mode",
        "cognition.tool_loop_introspect_budget_value",
    ]
    orig_rows = await _db_query(
        db,
        "SELECT class_path, data->'value' AS val FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);",
        [setting_cps],
    )
    orig_map: dict[str, Any] = {}
    for r in orig_rows:
        raw_v = r["val"]
        if isinstance(raw_v, str):
            try:
                raw_v = json.loads(raw_v)
            except ValueError:
                pass
        orig_map[r["class_path"]] = raw_v
    assert set(orig_map.keys()) == set(setting_cps)

    async def set_cfg(updates: dict[str, Any]) -> None:
        for cp, v in updates.items():
            await _db_exec(
                db,
                "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $2::jsonb) WHERE class_path = $1;",
                [cp, json.dumps(v)],
            )

    try:
        # 1. Default percent mode: 32768 mml, 4096 max_tokens, cpt=3.0 -> avail_tokens=28672, avail_chars=86016
        # 80% prompt = 68812; 20% obs = 17203; 30% introspect = 25804
        res = (await _db_query(db, budget_sql, ["default", "32768", "4096"]))[0]
        assert res["budget_valid"] is True
        assert res["prompt_char_budget"] > 0
        assert res["obs_char_budget"] <= res["prompt_char_budget"]
        assert res["introspect_char_budget"] <= res["prompt_char_budget"]

        # 2. Chars mode + capping invariant (obs/introspect larger than prompt get capped <= prompt)
        await set_cfg({
            "cognition.tool_loop_prompt_budget_mode": "chars",
            "cognition.tool_loop_prompt_budget_value": 10000,
            "cognition.tool_loop_obs_budget_mode": "chars",
            "cognition.tool_loop_obs_budget_value": 25000,
            "cognition.tool_loop_introspect_budget_mode": "percent",
            "cognition.tool_loop_introspect_budget_value": 95,
        })
        capped = (await _db_query(db, budget_sql, ["default", "32768", "4096"]))[0]
        assert capped["budget_valid"] is True
        assert capped["prompt_char_budget"] == 10000
        assert capped["obs_char_budget"] == 10000
        assert capped["introspect_char_budget"] == 10000

        # 3. Fail-closed [1004]: DB setting trigger enforces min/max bounds, and resolve_budget catches invalid percent (>100) or chars (<500)
        for bad in (
            {"cognition.tool_loop_prompt_budget_mode": "percent", "cognition.tool_loop_prompt_budget_value": 101},
            {"cognition.tool_loop_obs_budget_mode": "chars", "cognition.tool_loop_obs_budget_value": 499},
        ):
            await set_cfg(orig_map)
            await set_cfg(bad)
            bad_res = (await _db_query(db, budget_sql, ["default", "32768", "4096"]))[0]
            assert bad_res["budget_valid"] is False, f"Expected budget_valid=False for {bad}, got {bad_res}"

        for bad_trigger in (
            {"cognition.tool_loop_prompt_budget_value": 0},
            {"cognition.tool_loop_obs_budget_value": 500001},
            {"cognition.tool_loop_chars_per_token": 1.0},
            {"cognition.tool_loop_chars_per_token": 5.0},
        ):
            with pytest.raises(FlockError, match=r"\[1004\]"):
                await set_cfg(bad_trigger)
    finally:
        await set_cfg(orig_map)
        await db.close()


@pytest.mark.asyncio
async def test_113_and_107_setting_metadata_option_a_and_core_agent_protocol() -> None:
    if not os.path.exists(WORKFLOW_SOCK) or not os.path.exists(DATABASE_SOCK):
        pytest.skip("Sandbox workflow/database UDS sockets not active")

    db = UdsClient(DATABASE_SOCK, timeout=15.0)
    wf = UdsClient(WORKFLOW_SOCK, timeout=30.0)
    admin_pid, _ = await _get_admin_and_member(db)

    suffix = uuid.uuid4().hex[:8]
    tmp_setting_cp = f"system.tmp_meta_merge_{suffix}"
    tmp_setting_nid = f"tmp_meta_merge_{suffix}"

    try:
        # 1. Verify cognition.skill.core_agent_protocol contract (#107)
        skill_rows = await _db_query(
            db,
            "SELECT enabled, is_locked, data->>'instructions' AS instructions FROM public.catalog_nodes WHERE class_path = 'cognition.skill.core_agent_protocol';",
        )
        assert len(skill_rows) == 1
        assert skill_rows[0]["enabled"] is True
        assert skill_rows[0]["is_locked"] is False
        assert "system.domain.introspect" in skill_rows[0]["instructions"]

        # Delete protection [1009]
        with pytest.raises(FlockError, match=r"\[1009\]"):
            await _run_wf(wf, "cognition.skill.delete", {"skill_id": "core_agent_protocol"}, principal_id=admin_pid)

        # Prompt format renders OPERATIONAL INVARIANTS above Available Domains without \n\n\n
        fmt_rows = await _db_query(db, "SELECT data FROM public.catalog_nodes WHERE class_path = 'cognition.prompt.format';")
        fmt_tpl = fmt_rows[0]["data"]["steps"][0]["pipeline"][0]["template"]
        rendered = jinja2.Environment().from_string(fmt_tpl).render(
            run={
                "context": {
                    "identity": {"is_persona": False},
                    "core_protocol_instructions": skill_rows[0]["instructions"],
                    "domains": [{"domain": "web", "description": "Web tools"}],
                    "authorized_substrates": {},
                    "content": "ping",
                },
                "principal": {"principal_id": admin_pid},
            },
            steps={},
        )
        assert "\n\n\n" not in rendered
        assert "\n\nOPERATIONAL INVARIANTS:\n1. Turn Framing" in rendered
        assert "\n\nAvailable Domains:\n- web: Web tools<|im_end|>" in rendered

        # Seed-if-missing protection in import_bundle for core_agent_protocol
        keep_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["cognition"],
            "include_settings": False,
            "nodes": [],
            "settings": [],
            "seed_skills": [
                {
                    "class_path": "cognition.skill.core_agent_protocol",
                    "parent_class_path": "cognition.skill",
                    "node_id": "core_agent_protocol",
                    "kind": "skill",
                    "domain": "cognition",
                    "tier": "system",
                    "title": "Overwritten Title Should Not Apply",
                    "description": "Should not overwrite",
                    "owner_principal_id": "principal_operator",
                    "enabled": True,
                    "is_locked": False,
                    "allowed_surfaces": ["uds", "edge"],
                    "data": {"instructions": "OVERWRITTEN"},
                }
            ],
        }
        imp_keep = await _run_wf(
            wf,
            "system.package.import_bundle",
            {"bundle": keep_bundle, "import_mode": "merge", "dry_run": False},
            principal_id=admin_pid,
        )
        assert imp_keep["counts"]["kept_skills"] >= 1
        after_skill = await _db_query(
            db,
            "SELECT data->>'instructions' AS instructions FROM public.catalog_nodes WHERE class_path = 'cognition.skill.core_agent_protocol';",
        )
        assert after_skill[0]["instructions"] == skill_rows[0]["instructions"]

        # 2. Setting Metadata Merge Option A (#113)
        await _db_exec(
            db,
            """
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, enabled, is_locked,
                allowed_surfaces, input_schema, output_schema, data
            ) VALUES (
                $1, 'system.setting', $2, 'setting', 'system', 'system',
                'Old Setting Title', 'Old desc', 'principal_operator', true, false,
                ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb,
                '{"value_type":"integer","value":50,"min":0,"max":100,"description":"Old desc"}'::jsonb
            );
            """,
            [tmp_setting_cp, tmp_setting_nid],
        )

        # Case A: live value (50) satisfies updated bounds [10, 200] -> applies metadata & constraints
        compat_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["system"],
            "include_settings": True,
            "nodes": [],
            "settings": [
                {
                    "class_path": tmp_setting_cp,
                    "parent_class_path": "system.setting",
                    "node_id": tmp_setting_nid,
                    "kind": "setting",
                    "domain": "system",
                    "tier": "system",
                    "title": "Updated Title Compat",
                    "description": "New compat desc",
                    "owner_principal_id": "principal_operator",
                    "enabled": True,
                    "is_locked": False,
                    "data": {"value_type": "integer", "value": 99, "min": 10, "max": 200, "description": "New compat desc"},
                }
            ],
        }
        compat_res = await _run_wf(
            wf,
            "system.package.import_bundle",
            {"bundle": compat_bundle, "import_mode": "merge", "dry_run": False},
            principal_id=admin_pid,
        )
        assert compat_res["counts"]["updated_setting_metadata"] == 1
        assert not compat_res.get("setting_metadata_warnings")
        s_row = (await _db_query(db, "SELECT title, data FROM public.catalog_nodes WHERE class_path = $1;", [tmp_setting_cp]))[0]
        assert s_row["title"] == "Updated Title Compat"
        assert s_row["data"]["value"] == 50  # Live value NEVER overwritten
        assert s_row["data"]["min"] == 10 and s_row["data"]["max"] == 200

        # Case B: live value (50) violates new bounds [100, 300] -> Option A keeps old constraints + emits warning
        incompat_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["system"],
            "include_settings": True,
            "nodes": [],
            "settings": [
                {
                    "class_path": tmp_setting_cp,
                    "parent_class_path": "system.setting",
                    "node_id": tmp_setting_nid,
                    "kind": "setting",
                    "domain": "system",
                    "tier": "system",
                    "title": "Updated Title Conflict",
                    "description": "Conflicting bounds desc",
                    "owner_principal_id": "principal_operator",
                    "enabled": True,
                    "is_locked": False,
                    "data": {"value_type": "integer", "value": 150, "min": 100, "max": 300, "description": "Conflicting bounds desc"},
                }
            ],
        }
        incompat_res = await _run_wf(
            wf,
            "system.package.import_bundle",
            {"bundle": incompat_bundle, "import_mode": "merge", "dry_run": False},
            principal_id=admin_pid,
        )
        assert incompat_res["counts"]["updated_setting_metadata"] == 1
        warnings = incompat_res.get("setting_metadata_warnings") or []
        assert any(tmp_setting_cp in str(w) for w in warnings)
        s_row2 = (await _db_query(db, "SELECT title, data FROM public.catalog_nodes WHERE class_path = $1;", [tmp_setting_cp]))[0]
        assert s_row2["title"] == "Updated Title Conflict"
        assert s_row2["data"]["value"] == 50  # Still untouched!
        assert s_row2["data"]["min"] == 10 and s_row2["data"]["max"] == 200  # Existing valid constraints preserved
    finally:
        await _db_exec(db, "DELETE FROM public.catalog_nodes WHERE class_path = $1;", [tmp_setting_cp])
        await _db_exec(db, "DELETE FROM public.catalog_revisions WHERE class_path = $1;", [tmp_setting_cp])
        await wf.close()
        await db.close()
