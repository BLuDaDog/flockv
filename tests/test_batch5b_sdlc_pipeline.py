#!/usr/bin/env python3
"""Track 5 / Batch 5B (#88): Autonomous Workflow SDLC Pipeline & Cloud allowed_hosts Guard tests."""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

import pytest

from sdk.exceptions import CapabilityDeniedException, FlockError, InvalidParamsError
from sdk.ipc.client import UdsClient
from substrate.inference.drivers.cloud_api_client import validate_cloud_profile_contract
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.workflow_graph import compile_graph
from substrate.workflow.drivers.workflow_validator import validate_workflow_draft


def _decode_jsonb(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return val
    return val


def _unwrap_wf(res: dict) -> dict:
    data = res.get("data") if isinstance(res, dict) else {}
    decl = data.get("declarative_output") if isinstance(data, dict) else None
    if isinstance(decl, dict) and decl:
        return decl
    out = data.get("output") if isinstance(data, dict) else {}
    if isinstance(out, dict):
        out_decl = out.get("declarative_output")
        if isinstance(out_decl, dict) and out_decl:
            return out_decl
        if "result" in out and out["result"] is not None:
            return out["result"]
    return out if isinstance(out, dict) else {}


async def _load_principals(db: UdsClient) -> dict[str, dict]:
    roles: dict[str, dict] = {}
    for rn, pid in (("guest", "guest"), ("member", "principal_member"), ("admin", "principal_operator")):
        row = await db.call(
            "query_one",
            {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [f"identity.role.{rn}"]},
        )
        d = _decode_jsonb(row["data"]["data"])
        roles[rn] = {"principal_id": pid, "role_id": rn, "capabilities": list(d.get("capabilities") or [])}
    return roles


async def _run_wf(wf: UdsClient, workflow_id: str, principal: dict, context: dict, caller: str = "http") -> dict:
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


def _base_valid_draft(class_path: str = "tracker.sdlc_test.sample") -> dict[str, Any]:
    domain = class_path.split(".", 1)[0]
    return {
        "class_path": class_path,
        "domain": domain,
        "title": "SDLC Sample Workflow",
        "description": "Valid sample draft with explicit [1004] guard and prepared query.",
        "default_role": "member",
        "allowed_surfaces": ["uds", "http"],
        "input_schema": {
            "type": "object",
            "required": ["ticket_key"],
            "properties": {"ticket_key": {"type": "string"}},
        },
        "output_schema": {"type": "object"},
        "steps": [
            {
                "id": "guard",
                "type": "condition",
                "expression": "bool(run.context.ticket_key)",
                "on_true": "lookup",
                "on_false": "fail_missing",
            },
            {
                "id": "fail_missing",
                "type": "fail",
                "error_code": 1004,
                "error_message": "[1004] ticket_key is required.",
            },
            {
                "id": "lookup",
                "type": "service_dispatch",
                "substrate": "database",
                "action": "query",
                "params": {
                    "query": "SELECT node_id, title FROM public.catalog_nodes WHERE node_id = $1::text;",
                    "params": ["{{ run.context.ticket_key }}"],
                },
            },
        ],
    }


def test_bonus_cloud_allowed_hosts_unit_contract() -> None:
    """Cloud profile contract rejects mismatched api_base_url vs allowed_hosts and accepts exact/wildcard."""
    base = {
        "backend": "openai_api",
        "model_name": "gpt-4o-mini",
        "timeout_sec": 60,
        "api_base_url": "https://api.openai.com/v1",
        "secret_env_key": "OPENAI_API_KEY",
    }
    with pytest.raises(Exception, match="does not match allowed_hosts"):
        validate_cloud_profile_contract({**base, "allowed_hosts": ["api.anthropic.com"]})
    with pytest.raises(Exception, match="does not match allowed_hosts"):
        validate_cloud_profile_contract({**base, "allowed_hosts": ["*.anthropic.com"]})
    with pytest.raises(Exception, match="does not match allowed_hosts"):
        validate_cloud_profile_contract({**base, "allowed_hosts": ["openai.com"]})

    ok_exact = validate_cloud_profile_contract({**base, "allowed_hosts": ["api.openai.com"]})
    assert ok_exact["allowed_hosts"] == ["api.openai.com"]

    ok_wild = validate_cloud_profile_contract({**base, "allowed_hosts": ["*.openai.com"]})
    assert ok_wild["allowed_hosts"] == ["*.openai.com"]


@pytest.mark.asyncio
async def test_bonus_live_cognition_profile_save_allowed_hosts_guard() -> None:
    """Live cognition.engine.save rejects host mismatch ([1004]) and accepts wildcard match."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    principals = await _load_principals(db)
    eid = f"tmp_b5b_{uuid.uuid4().hex[:8]}"
    cp = f"cognition.engine.{eid}"
    base_ctx = {
        "engine_id": eid,
        "name": "Batch 5B Host Guard Test",
        "model_name": "gpt-4o-mini",
        "backend": "openai_api",
        "is_boot_preset": False,
        "max_model_len": 16384,
        "api_base_url": "https://api.openai.com/v1",
        "secret_env_key": "OPENAI_API_KEY",
    }
    try:
        with pytest.raises(FlockError, match="does not match allowed_hosts"):
            await _run_wf(
                wf,
                "cognition.engine.save",
                principals["admin"],
                {**base_ctx, "allowed_hosts": ["api.anthropic.com"]},
            )
        res = await _run_wf(
            wf,
            "cognition.engine.save",
            principals["admin"],
            {**base_ctx, "allowed_hosts": ["*.openai.com"]},
        )
        assert res.get("data", {}).get("status") == "completed"
    finally:
        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [cp]})
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_postgres_prepare_sql_live_uds() -> None:
    """PostgresDriver.prepare_sql validates parameterized SQL and rejects errors/multi-statement."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    try:
        ok = (await db.call("prepare_sql", {"query": "SELECT class_path, title FROM public.catalog_nodes WHERE domain = $1::text;"})).get("data")
        assert ok["valid"] is True
        assert ok["param_count"] == 1
        assert ok["param_types"] == ["text"]

        bad_col = (await db.call("prepare_sql", {"query": "SELECT no_such_col_xyz FROM public.catalog_nodes;"})).get("data")
        assert bad_col["valid"] is False
        assert "no_such_col_xyz" in bad_col["error"]

        multi = (await db.call("prepare_sql", {"query": "SELECT 1; SELECT 2;"})).get("data")
        assert multi["valid"] is False

        empty = (await db.call("prepare_sql", {"query": "   "})).get("data")
        assert empty["valid"] is False
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_workflow_validator_and_sdlc_verify_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Full positive + negative verification matrix including live database.prepare_sql & {} smoke guard."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    principals = await _load_principals(db)
    try:
        # 1. Live sdlc.workflow.verify positive check (split & combined syntax)
        good_split = _base_valid_draft("tracker.sdlc_test.good_split")
        r_good = _unwrap_wf(await _run_wf(wf, "sdlc.workflow.verify", principals["admin"], {"draft": good_split, "target_domain": "tracker"}))
        assert r_good["passed"] is True, r_good
        assert r_good["stats"]["sql_prepared"] == 1
        assert r_good["smoke_report"]["outcome"] == "guarded_1004_fail_closed"
        assert r_good["smoke_report"]["guarded_fail_closed"] is True

        # Side-effect-free {} smoke guard must stop at mutating DB step without writing anything
        unique_cp = f"tracker.smoke_noop_{uuid.uuid4().hex[:8]}"
        side_effect_draft = {
            "class_path": "tracker.sdlc_test.smoke_barrier",
            "domain": "tracker",
            "title": "Smoke Barrier Test",
            "description": "Stops before DB write",
            "allowed_surfaces": ["uds"],
            "steps": [
                {
                    "id": "prep",
                    "type": "transform",
                    "mapping": "{{ {'val': 'x'} }}",
                },
                {
                    "id": "should_not_run",
                    "type": "service_dispatch",
                    "action": "database.execute",
                    "params": {
                        "query": "UPDATE public.catalog_nodes SET title = $2::text WHERE class_path = $1::text AND domain = 'tracker';",
                        "params": [unique_cp, "mutated"],
                    },
                },
            ],
        }
        r_barrier = _unwrap_wf(await _run_wf(wf, "sdlc.workflow.verify", principals["admin"], {"draft": side_effect_draft}))
        assert r_barrier["passed"] is True, r_barrier
        assert r_barrier["smoke_report"]["outcome"] == "halted_at_side_effect_boundary"
        assert r_barrier["smoke_report"]["stopped_at_step"] == "should_not_run"

        # 2. Comprehensive negative matrix
        driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
        try:
            async def _check(bad_draft: dict, expected_code: str) -> None:
                rep = await validate_workflow_draft(driver, bad_draft)
                codes = {e["code"] for e in rep["errors"]}
                assert rep["passed"] is False, f"Expected failure for {expected_code}, got pass: {rep}"
                assert expected_code in codes, f"Expected {expected_code} in {codes}: {rep['errors']}"

            # switch using 'when'
            d = _base_valid_draft()
            d["steps"] = [{"id": "sw", "type": "switch", "mode": "distinct", "cases": [{"when": "true", "target": "end"}]}]
            await _check(d, "SWITCH_WHEN_FORBIDDEN")

            # condition missing 'expression' (using wrong key 'condition')
            d = _base_valid_draft()
            d["steps"][0] = {"id": "guard", "type": "condition", "condition": "true", "on_true": "lookup", "on_false": "fail_missing"}
            await _check(d, "CONDITION_MISSING_EXPRESSION")

            # zero-default violation
            d = _base_valid_draft()
            d["steps"][2]["params"]["params"] = ["{{ run.context.ticket_key | default('x') }}"]
            await _check(d, "ZERO_DEFAULT_VIOLATION")

            # invalid Jinja / unregistered filter
            d = _base_valid_draft()
            d["steps"][2]["params"]["params"] = ["{{ run.context.ticket_key | bogus_filter_xyz }}"]
            await _check(d, "UNREGISTERED_JINJA_FILTER")

            # secret leak
            d = _base_valid_draft()
            d["steps"][2]["params"]["params"] = ["sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz123456"]
            await _check(d, "SECRET_LEAK_DETECTED")

            # SQL template interpolation
            d = _base_valid_draft()
            d["steps"][2]["params"] = {"query": "SELECT node_id FROM public.catalog_nodes WHERE node_id = '{{ run.context.ticket_key }}';", "params": []}
            await _check(d, "SQL_TEMPLATE_INTERPOLATION_FORBIDDEN")

            # raw '?' JSONB operator
            d = _base_valid_draft()
            d["steps"][2]["params"] = {"query": "SELECT node_id FROM public.catalog_nodes WHERE data ? $1::text;", "params": ["k"]}
            await _check(d, "RAW_JSONB_QUESTION_FORBIDDEN")

            # DML inside database.query
            d = _base_valid_draft()
            d["steps"][2]["params"] = {"query": "UPDATE public.catalog_nodes SET title = $1::text WHERE domain = 'tracker';", "params": ["x"]}
            await _check(d, "DML_IN_READ_QUERY")

            # param count mismatch
            d = _base_valid_draft()
            d["steps"][2]["params"]["params"] = ["only_one", "extra_two"]
            await _check(d, "SQL_PARAM_COUNT_MISMATCH")

            # live prepare_sql failure on invalid column
            d = _base_valid_draft()
            d["steps"][2]["params"] = {"query": "SELECT bogus_col_999 FROM public.catalog_nodes WHERE node_id = $1::text;", "params": ["a"]}
            await _check(d, "SQL_PREPARE_FAILED")

            # cross-domain catalog write
            d = _base_valid_draft("tracker.sdlc_test.cross")
            d["steps"][2] = {
                "id": "lookup",
                "type": "service_dispatch",
                "action": "database.execute",
                "params": {"query": "UPDATE public.catalog_nodes SET title = $1::text WHERE domain = 'system';", "params": ["x"]},
            }
            await _check(d, "CROSS_DOMAIN_CATALOG_WRITE")

            # cross-domain state write
            d = _base_valid_draft("tracker.sdlc_test.cross_ekv")
            d["steps"][2] = {
                "id": "lookup",
                "type": "ephemeral_state",
                "op": "set",
                "key": "legislation:tampered",
                "value": "bad",
            }
            await _check(d, "CROSS_DOMAIN_STATE_WRITE")

            # invalid cron expression
            d = _base_valid_draft()
            d["allowed_surfaces"] = ["uds", "cron"]
            d["cron_expression"] = "*/5 * *"
            await _check(d, "INVALID_CRON_EXPRESSION")

            # missing catalog reference
            d = _base_valid_draft()
            d["steps"].append({"id": "call_missing", "type": "workflow_call", "tag_or_id": "tracker.does.not_exist_xyz", "context": {}})
            await _check(d, "MISSING_CATALOG_REF")
        finally:
            await driver.close()
    finally:
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_sdlc_end_to_end_self_heal_approve_reject_and_exhaustion(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Tests full sdlc.workflow.build lifecycle against live Postgres:
    1) Self-healing (bad iter 1 -> repaired iter 2 -> Tester approve -> approval_gate -> Admin approve -> workflow.studio.save disabled unlocked draft + FEAT comment)
    2) Admin rejection at approval_gate -> on_reject -> job status='rejected', no promoted workflow
    3) Exhaustion of max_iterations -> job status='failed', no promoted workflow
    """
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    principals = await _load_principals(db)

    seq_row = await db.call("query_one", {"query": "SELECT last_value, is_called FROM public.sdlc_job_seq;", "params": []})
    feat_seq_row = await db.call("query_one", {"query": "SELECT last_value, is_called FROM public.tracker_feat_seq;", "params": []})
    sdlc_seq_state = seq_row["data"]
    feat_seq_state = feat_seq_row["data"]

    created_job_ids: list[str] = []
    created_run_ids: list[str] = []
    created_wf_cps: list[str] = []
    created_ticket_keys: list[str] = []

    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    try:
        # Create a temporary FEAT ticket to verify end-to-end promotion comment
        feat_res = await _run_wf(
            wf,
            "tracker.ticket.create",
            principals["member"],
            {
                "ticket_type": "feature",
                "title": "Temporary SDLC Test Feature",
                "description": "Build a clean lookup workflow in tracker.",
                "severity": "medium",
                "component": "workflows",
                "source_surface": "portal",
            },
            caller="edge:test",
        )
        feat_key = _unwrap_wf(feat_res)["ticket_key"]
        created_ticket_keys.append(feat_key)

        mode_box = {"scenario": "heal_and_approve", "dev_calls": 0}
        target_cp_heal = f"tracker.sdlc_e2e.heal_{uuid.uuid4().hex[:6]}"
        target_cp_rej = f"tracker.sdlc_e2e.rej_{uuid.uuid4().hex[:6]}"
        target_cp_fail = f"tracker.sdlc_e2e.fail_{uuid.uuid4().hex[:6]}"
        created_wf_cps.extend([target_cp_heal, target_cp_rej, target_cp_fail])

        async def _stub_inference(prompt: str, model_profile: str, sampling_params: Any = None, **kwargs: Any) -> dict[str, Any]:
            if "SDLC PM Context Researcher" in prompt:
                return {
                    "status": "ok",
                    "data": {
                        "model": "stub-pm",
                        "text": json.dumps({
                            "selected_workflows": ["tracker.ticket.get"],
                            "selected_entities": ["tracker.ticket"],
                            "selected_substrates": ["database"],
                            "research_notes": "Use database.query with parameterized catalog_nodes SQL and [1004] guard.",
                        }),
                    },
                }
            if "FlockV Platform Architect" in prompt:
                return {
                    "status": "ok",
                    "data": {
                        "model": "stub-architect",
                        "text": json.dumps({
                            "summary": "Validate inputs fail-closed [1004] then run parameterized read query.",
                            "step_outline": [{"id": "guard", "purpose": "validate"}, {"id": "q", "purpose": "select"}],
                            "sql_queries": ["SELECT node_id FROM public.catalog_nodes WHERE node_id = $1::text;"],
                            "input_contract": {"required": ["ticket_key"]},
                            "risks": [],
                        }),
                    },
                }
            if "Declarative Workflow Developer" in prompt:
                mode_box["dev_calls"] += 1
                if mode_box["scenario"] == "exhaust":
                    bad = _base_valid_draft(target_cp_fail)
                    bad["steps"] = [{"id": "bad_sw", "type": "switch", "cases": [{"when": "true", "target": "end"}]}]
                    return {"status": "ok", "data": {"model": "stub-dev", "text": json.dumps(bad)}}

                if mode_box["scenario"] == "heal_and_approve" and mode_box["dev_calls"] == 1:
                    bad = _base_valid_draft(target_cp_heal)
                    bad["steps"][0] = {"id": "bad_sw", "type": "switch", "cases": [{"when": "true", "target": "end"}]}
                    bad["steps"][2]["params"]["query"] = "SELECT missing_col_iter1 FROM public.catalog_nodes WHERE node_id = $1::text;"
                    return {"status": "ok", "data": {"model": "stub-dev", "text": json.dumps(bad)}}

                cp = target_cp_heal if mode_box["scenario"] == "heal_and_approve" else target_cp_rej
                good = _base_valid_draft(cp)
                good["default_role"] = "admin" if mode_box["scenario"] == "heal_and_approve" else "member"
                return {"status": "ok", "data": {"model": "stub-dev", "text": json.dumps(good)}}

            if "Semantic QA Tester" in prompt:
                return {
                    "status": "ok",
                    "data": {
                        "model": "stub-tester",
                        "text": json.dumps({"approved": True, "summary": "Meets zero-default and domain contracts.", "issues": []}),
                    },
                }
            raise AssertionError(f"Unexpected prompt in stub inference: {prompt[:200]}")

        monkeypatch.setattr(driver, "_dispatch_inference_generate", _stub_inference)

        # Scenario 1: Self-healing (2 dev iterations) -> awaiting_approval -> approve -> promoted disabled unlocked draft + comment
        run_heal = await driver.trigger_run(
            tag_or_id="sdlc.workflow.build",
            context={
                "specification": "Fetch tracker ticket metadata safely with [1004] guard.",
                "target_class_path": target_cp_heal,
                "target_domain": "tracker",
                "title": "SDLC Healed Workflow",
                "source_ticket_id": feat_key,
                "default_role": "admin",
            },
            caller="http",
            principal_id=principals["admin"]["principal_id"],
            principal=principals["admin"],
            sync=True,
        )
        created_run_ids.append(run_heal["run_id"])
        assert run_heal["status"] == "awaiting_approval", run_heal
        assert run_heal.get("approval_id"), run_heal
        job_id_heal = run_heal["output"]["steps"]["init_job"][0]["job_id"]
        created_job_ids.append(job_id_heal)

        # Verify job state + approval ticket via live sdlc.job.get
        job_detail = _unwrap_wf(await _run_wf(wf, "sdlc.job.get", principals["admin"], {"job_id": job_id_heal}))
        assert job_detail["job"]["status"] == "awaiting_approval"
        assert job_detail["job"]["current_iteration"] == 2
        assert len(job_detail["job"]["iteration_history"]) == 2
        assert job_detail["job"]["iteration_history"][0]["verify_passed"] is False
        assert job_detail["job"]["iteration_history"][1]["verify_passed"] is True
        assert job_detail["approval"]["approval_id"] == run_heal["approval_id"]
        assert job_detail["approval"]["action"] == "sdlc.workflow.promote"

        # Verify live sdlc.job.list sees it
        listed = _unwrap_wf(await _run_wf(wf, "sdlc.job.list", principals["admin"], {"status": "awaiting_approval"}))
        assert any(j["job_id"] == job_id_heal for j in listed["jobs"])

        # Approve gate and verify promotion via workflow.studio.save
        resumed_ok = await driver.resume_run(
            run_heal["run_id"],
            decision="approved",
            approval_id=run_heal["approval_id"],
            sync=True,
            _approver_principal=principals["admin"],
        )
        assert resumed_ok["status"] == "completed", resumed_ok
        promo_out = resumed_ok.get("declarative_output") or (resumed_ok.get("output") or {}).get("result") or {}
        assert promo_out.get("status") == "promoted"
        assert promo_out.get("promoted_class_path") == target_cp_heal

        saved_wf = (await db.call("query_one", {"query": "SELECT enabled, is_locked, data->>'default_role' AS default_role FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [target_cp_heal]})).get("data")
        assert saved_wf["enabled"] is False, "Option 1A requires promoted draft to start disabled"
        assert saved_wf["is_locked"] is False, "Option 1A requires promoted draft unlocked"
        assert saved_wf["default_role"] == "admin"

        t_after = _unwrap_wf(await _run_wf(wf, "tracker.ticket.get", principals["admin"], {"ticket_key": feat_key}))
        comments = (t_after.get("ticket") or t_after).get("comments") or []
        assert any(job_id_heal in str(c.get("body") or "") and target_cp_heal in str(c.get("body") or "") for c in comments), t_after

        # Scenario 2: Reject at approval_gate -> on_reject -> job status='rejected', zero promotion
        mode_box = {"scenario": "reject", "dev_calls": 0}
        run_rej = await driver.trigger_run(
            tag_or_id="sdlc.workflow.build",
            context={
                "specification": "Rejected feature workflow.",
                "target_class_path": target_cp_rej,
                "target_domain": "tracker",
                "title": "SDLC Rejected Workflow",
            },
            caller="http",
            principal_id=principals["admin"]["principal_id"],
            principal=principals["admin"],
            sync=True,
        )
        created_run_ids.append(run_rej["run_id"])
        assert run_rej["status"] == "awaiting_approval"
        job_id_rej = run_rej["output"]["steps"]["init_job"][0]["job_id"]
        created_job_ids.append(job_id_rej)

        resumed_rej = await driver.resume_run(
            run_rej["run_id"],
            decision="rejected",
            approval_id=run_rej["approval_id"],
            sync=True,
            _approver_principal=principals["admin"],
        )
        assert resumed_rej["status"] == "completed", resumed_rej
        rej_out = resumed_rej.get("declarative_output") or (resumed_rej.get("output") or {}).get("result") or {}
        assert rej_out.get("status") == "rejected"

        not_saved = (await db.call("query_one", {"query": "SELECT class_path FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [target_cp_rej]})).get("data")
        assert not_saved is None

        # Scenario 3: Max-iterations exhaustion -> job status='failed', zero promotion
        mode_box = {"scenario": "exhaust", "dev_calls": 0}
        run_fail = await driver.trigger_run(
            tag_or_id="sdlc.workflow.build",
            context={
                "specification": "Always invalid workflow.",
                "target_class_path": target_cp_fail,
                "target_domain": "tracker",
                "title": "SDLC Exhausted Workflow",
            },
            caller="http",
            principal_id=principals["admin"]["principal_id"],
            principal=principals["admin"],
            sync=True,
        )
        created_run_ids.append(run_fail["run_id"])
        assert run_fail["status"] == "completed"
        job_id_fail = run_fail["output"]["steps"]["init_job"][0]["job_id"]
        created_job_ids.append(job_id_fail)
        fail_out = run_fail.get("declarative_output") or (run_fail.get("output") or {}).get("result") or {}
        assert fail_out.get("status") == "failed"

        fail_detail = _unwrap_wf(await _run_wf(wf, "sdlc.job.get", principals["admin"], {"job_id": job_id_fail}))
        assert fail_detail["job"]["status"] == "failed"
        assert fail_detail["job"]["current_iteration"] == fail_detail["job"]["max_iterations"]
        assert len(fail_detail["job"]["iteration_history"]) == fail_detail["job"]["max_iterations"]
    finally:
        await driver.close()
        for jid in created_job_ids:
            await db.call("execute", {"query": "DELETE FROM public.data_records WHERE class_path = 'sdlc.job' AND external_key = $1::text;", "params": [jid]})
        for cp in created_wf_cps:
            await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [cp]})
        for tk in created_ticket_keys:
            await db.call("execute", {"query": "DELETE FROM public.data_records WHERE class_path = 'tracker.ticket' AND external_key = $1::text;", "params": [tk]})
        if created_run_ids:
            await db.call("execute", {"query": "DELETE FROM public.workflow_approvals WHERE run_id = ANY($1::text[]);", "params": [created_run_ids]})
            await db.call("execute", {"query": "DELETE FROM public.workflow_runs WHERE run_id = ANY($1::text[]);", "params": [created_run_ids]})
        if sdlc_seq_state:
            await db.call("execute", {"query": "SELECT setval('public.sdlc_job_seq', $1::bigint, $2::boolean);", "params": [int(sdlc_seq_state["last_value"]), bool(sdlc_seq_state["is_called"])]})
        if feat_seq_state:
            await db.call("execute", {"query": "SELECT setval('public.tracker_feat_seq', $1::bigint, $2::boolean);", "params": [int(feat_seq_state["last_value"]), bool(feat_seq_state["is_called"])]})
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_sdlc_rbac_zero_defaults_settings_and_model_agnostic_sweep() -> None:
    """Verify member RBAC denials, [1004] missing input guards, studio $21 default_role, settings resolution, & zero 32B/14B/Qwen."""
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    principals = await _load_principals(db)
    temp_cp = f"tracker.studio_role_test_{uuid.uuid4().hex[:8]}"
    try:
        # 1. Non-admin denied on all sdlc.* workflows
        for wf_cp, ctx in (
            ("sdlc.workflow.verify", {"draft": _base_valid_draft()}),
            ("sdlc.job.list", {}),
            ("sdlc.job.get", {"job_id": "SDLC-0001"}),
            ("sdlc.workflow.build", {"specification": "x", "target_class_path": "tracker.x.y", "target_domain": "tracker", "title": "x"}),
        ):
            with pytest.raises(FlockError) as exc_info:
                await _run_wf(wf, wf_cp, principals["member"], ctx)
            assert any(c in str(exc_info.value) for c in ("1003", "2000", "denied")), f"{wf_cp}: {exc_info.value}"

        # 2. Missing required inputs return [1004]
        with pytest.raises(FlockError, match="1004"):
            await _run_wf(wf, "sdlc.workflow.verify", principals["admin"], {})
        with pytest.raises(FlockError, match="1004"):
            await _run_wf(wf, "sdlc.job.get", principals["admin"], {"job_id": "BAD"})
        with pytest.raises(FlockError, match="1004"):
            await _run_wf(wf, "sdlc.workflow.build", principals["admin"], {"target_domain": "tracker"})

        # 3. workflow.studio.save optional $21 default_role sets admin and preserves when omitted
        draft_steps = json.dumps(_base_valid_draft(temp_cp)["steps"])
        await _run_wf(
            wf,
            "workflow.studio.save",
            principals["admin"],
            {
                "class_path": temp_cp,
                "name": "Role Preservation Test",
                "description": "Temp test",
                "tier": "primitive",
                "steps_json_str": f"JSON:{draft_steps}",
                "allowed_surfaces": ["uds"],
                "enabled": False,
                "is_locked": False,
                "default_role": "admin",
            },
        )
        r1 = (await db.call("query_one", {"query": "SELECT data->>'default_role' AS dr FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [temp_cp]})).get("data")
        assert r1["dr"] == "admin"

        await _run_wf(
            wf,
            "workflow.studio.save",
            principals["admin"],
            {
                "class_path": temp_cp,
                "name": "Role Preservation Test Updated",
                "description": "Temp test 2",
                "tier": "primitive",
                "steps_json_str": f"JSON:{draft_steps}",
                "allowed_surfaces": ["uds"],
                "enabled": False,
                "is_locked": False,
            },
        )
        r2 = (await db.call("query_one", {"query": "SELECT data->>'default_role' AS dr FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [temp_cp]})).get("data")
        assert r2["dr"] == "admin"

        # 4. fn_resolve_setting for all 6 sdlc.* settings (including Batch 5C sdlc.pm_profile)
        cfg_row = (await db.call("query_one", {
            "query": """
                SELECT
                    public.fn_resolve_setting('sdlc.pm_profile')->>'value' AS pm,
                    public.fn_resolve_setting('sdlc.architect_profile')->>'value' AS arch,
                    public.fn_resolve_setting('sdlc.developer_profile')->>'value' AS dev,
                    public.fn_resolve_setting('sdlc.tester_profile')->>'value' AS test,
                    public.fn_resolve_setting('sdlc.max_iterations')->>'value' AS max_iter,
                    public.fn_resolve_setting('sdlc.default_publish_enabled')->>'value' AS pub_en;
            """,
            "params": [],
        })).get("data")
        assert cfg_row["pm"] and cfg_row["arch"] and cfg_row["dev"] and cfg_row["test"]
        assert int(cfg_row["max_iter"]) == 3
        assert str(cfg_row["pub_en"]).lower() == "false"

        # 5. Model-agnostic sweep across DB & files
        db_hits = (await db.call("query", {
            "query": """
                SELECT class_path FROM public.catalog_nodes
                WHERE (domain = 'sdlc' OR class_path = 'docs.guide.sdlc')
                  AND (title ~* '(32B|14B|Qwen)' OR description ~* '(32B|14B|Qwen)' OR data::text ~* '(32B|14B|Qwen)');
            """,
            "params": [],
        })).get("data")
        assert db_hits == []

        for rel in ("substrate/workflow/drivers/workflow_validator.py", "domains/portal/www/js/modules/sdlc_studio.js"):
            txt = Path(rel).read_text(encoding="utf-8")
            assert not re.search(r"\b(32B|14B)\b|Qwen", txt, re.IGNORECASE), f"Hardcoded model reference in {rel}"
    finally:
        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [temp_cp]})
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_validator_unsupported_step_type_actionable_hint_and_prepare_sql_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """DAG_SCHEMA_ERROR for unsupported step types returns corrective hints; SQL_PREPARE_FAILED preserves exact Postgres error."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    try:
        for bad_type in ("database.query", "sql", "http.request", "set_output"):
            draft = _base_valid_draft()
            draft["steps"] = [{"id": "bad_step", "type": bad_type}]
            rep = await validate_workflow_draft(driver, draft, target_domain="tracker", check_prepare=False, check_refs=False)
            assert rep["passed"] is False
            dag_errs = [e for e in rep["errors"] if e.get("code") == "DAG_SCHEMA_ERROR"]
            assert dag_errs, rep["errors"]
            msg = dag_errs[0]["message"]
            assert dag_errs[0]["step_id"] == "bad_step"
            for tok in ("service_dispatch", "substrate", "action", "params", "transform", "depends_on", "mapping", "output_key", "switch", "condition", "fail"):
                assert tok in msg, f"Missing '{tok}' hint in DAG_SCHEMA_ERROR: {msg}"

        draft_rec = _base_valid_draft()
        draft_rec["steps"][2]["params"] = {
            "query": "SELECT component FROM public.data_records WHERE class_path = $1::text;",
            "params": ["tracker.ticket"],
        }
        rep_rec = await validate_workflow_draft(driver, draft_rec, target_domain="tracker", check_prepare=True, check_refs=False)
        sql_errs = [e for e in rep_rec["errors"] if e.get("code") == "SQL_PREPARE_FAILED"]
        assert sql_errs, rep_rec["errors"]
        assert 'column "component" does not exist' in sql_errs[0]["message"]
        assert "public.data_records" in sql_errs[0]["message"] and "data->>" in sql_errs[0]["message"]

        draft_cat = _base_valid_draft()
        draft_cat["steps"][2]["params"] = {
            "query": "SELECT nonexistent_col_abc FROM public.catalog_nodes WHERE node_id = $1::text;",
            "params": ["n1"],
        }
        rep_cat = await validate_workflow_draft(driver, draft_cat, target_domain="tracker", check_prepare=True, check_refs=False)
        sql_errs_cat = [e for e in rep_cat["errors"] if e.get("code") == "SQL_PREPARE_FAILED"]
        assert sql_errs_cat, rep_cat["errors"]
        assert 'column "nonexistent_col_abc" does not exist' in sql_errs_cat[0]["message"]
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_sdlc_build_awareness_packet_and_prompt_grounding(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Batch 5C PM Catalog Index, bounded Hydrated Dossier, DCG compile, & Developer/Tester prompt contracts."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    db = UdsClient("/tmp/flock_ipc/database.sock")
    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    temp_job = f"SDLC-99{uuid.uuid4().hex[:2].upper()}"
    try:
        row = (await db.call(
            "query_one",
            {
                "query": "SELECT class_path, domain, title, description, tier, allowed_surfaces, input_schema, output_schema, data FROM public.catalog_nodes WHERE class_path = $1::text;",
                "params": ["sdlc.workflow.build"],
            },
        )).get("data")
        assert row is not None
        wf_data = _decode_jsonb(row["data"])
        steps = wf_data.get("steps") or []
        by_id = {s.get("id"): s for s in steps if isinstance(s, dict)}

        compiled = compile_graph(steps)
        assert "pm_research_prepare" in compiled.order
        assert "pm_research_prepare" in compiled.loop_edges.get("loop_decide", [])

        full_draft = {
            "class_path": row["class_path"],
            "domain": row["domain"],
            "title": row["title"],
            "description": row["description"],
            "tier": row["tier"],
            "default_role": wf_data.get("default_role"),
            "allowed_surfaces": _decode_jsonb(row["allowed_surfaces"]),
            "input_schema": _decode_jsonb(row["input_schema"]),
            "output_schema": _decode_jsonb(row["output_schema"]),
            "steps": steps,
        }
        v_rep = await validate_workflow_draft(driver, full_draft, target_domain="sdlc", check_prepare=True, check_refs=True, run_smoke=False)
        assert v_rep["passed"] is True, v_rep["errors"]

        # 1. PM Catalog Index includes enabled workflows, req/keys signatures, entities, & substrates within <=14.5K chars
        idx_sql = by_id["load_catalog_index"]["params"]["query"]
        for dom in ("tracker", "legislation", "system"):
            idx_rows = (await db.call("query", {"query": idx_sql, "params": [dom]})).get("data")
            idx_text = idx_rows[0]["index_text"]
            assert len(idx_text) <= 14500, f"{dom} catalog index too large: {len(idx_text)}"
            assert "room.primitive.append_message(keys:" in idx_text
            assert "hypervisor[" in idx_text and "list_containers" in idx_text
            assert "workflow.studio.save" in idx_text

        # 2. Hydrated PM Dossier enforces <= 3600 char hard cap & includes entity enums + substrate args
        await db.call("execute", {
            "query": """
                INSERT INTO public.data_records (class_path, domain, owner_principal_id, external_key, data, tags)
                VALUES ('sdlc.job', 'sdlc', 'principal_operator', $1::text, '{"job_id":"tmp","pm_research_count":1}'::jsonb, ARRAY['sdlc']::text[]);
            """,
            "params": [temp_job],
        })
        hyd_sql = by_id["hydrate_pm_dossier"]["params"]["query"]
        pm_choice_tracker = json.dumps({
            "selected_workflows": ["tracker.ticket.get", "room.primitive.append_message"],
            "selected_entities": ["tracker.ticket"],
            "selected_substrates": ["database"],
            "research_notes": "Filter tracker.ticket by exact status enum and pass content to append_message.",
        })
        hyd_tracker = (await db.call("execute_returning", {"query": hyd_sql, "params": [temp_job, "tracker", pm_choice_tracker, pm_choice_tracker]})).get("data")[0]
        dossier_raw = hyd_tracker["dossier_text"]
        dossier_str = dossier_raw if isinstance(dossier_raw, str) else json.dumps(dossier_raw)
        assert len(dossier_str) <= 3600, f"PM dossier exceeded 3600 chars: {len(dossier_str)}"
        assert "public.data_records" in dossier_str and "data->>" in dossier_str
        ent_list = _decode_jsonb(hyd_tracker["entity_schemas_text"])
        t_ent = next((e for e in ent_list if e.get("class_path") == "tracker.ticket"), None)
        assert t_ent is not None
        assert "bug" in t_ent["properties"]["ticket_type"]["enum"] and "open" in t_ent["properties"]["status"]["enum"]

        pm_choice_sys = json.dumps({
            "selected_workflows": ["system.health.check"],
            "selected_entities": [],
            "selected_substrates": ["hypervisor"],
            "research_notes": "Use service_dispatch hypervisor.list_containers.",
        })
        hyd_sys = (await db.call("execute_returning", {"query": hyd_sql, "params": [temp_job, "system", pm_choice_sys, pm_choice_sys]})).get("data")[0]
        sys_dossier_raw = hyd_sys["dossier_text"]
        sys_dossier_str = sys_dossier_raw if isinstance(sys_dossier_raw, str) else json.dumps(sys_dossier_raw)
        assert len(sys_dossier_str) <= 3600
        assert "list_containers(filter_labels,include_stopped_hours)" in sys_dossier_str

        # 3. Verify prompt contracts & rendered Developer prompt stays <= 7500 chars even under full dossier + retries
        arch_prompt = by_id["architect_design"]["params"]["prompt"]
        dev_prompt = by_id["developer_generate"]["params"]["prompt"]
        tester_prompt = by_id["tester_review"]["params"]["prompt"]
        for p_txt in (arch_prompt, dev_prompt, tester_prompt):
            assert not re.search(r"\b(32B|14B)\b|Qwen", p_txt, re.IGNORECASE)
            assert "| default(" not in p_txt

        for tok in ("effective_default_role", "target_domain", "target_class_path", "public.data_records", "data->>", "allowed_surfaces", "run.principal.role_id", "run.context.", "inputs.*", "workflow_call", "service_dispatch"):
            assert tok in arch_prompt and tok in dev_prompt, f"Missing '{tok}'"
        for tok in ("Semantic QA Tester", "ALREADY been proven valid", '"findings"', "entity_schemas_text"):
            assert tok in tester_prompt, f"Missing '{tok}' in tester prompt"

        jenv = driver._build_sandboxed_jinja_env(native=False)
        guard_ctx = {
            "target_class_path": "tracker.ticket.summary_counts",
            "target_domain": "tracker",
            "title": "Tracker Counts",
            "effective_default_role": "member",
            "specification": "Count open tickets",
        }
        rendered_dev = jenv.from_string(dev_prompt).render(
            steps={
                "guard_inputs": {"output": [guard_ctx]},
                "develop_step": {"output": [{
                    "iteration": 2,
                    "max_iterations": 3,
                    "architecture_text": "x" * 600,
                    "prior_draft_text": "y" * 400,
                    "prior_verify_text": "z" * 350,
                    "prior_tester_text": "q" * 600,
                }]},
                "hydrate_pm_dossier": {"output": [{"dossier_text": "d" * 2600}]},
            }
        )
        assert len(rendered_dev) <= 7500, f"Combined Developer prompt exceeded 7500 chars: {len(rendered_dev)}"
        assert "steps.q.output.cnt" in rendered_dev and "output_key" in rendered_dev
    finally:
        await db.call("execute", {"query": "DELETE FROM public.data_records WHERE class_path = 'sdlc.job' AND external_key = $1::text;", "params": [temp_job]})
        await driver.close()
        await db.close()


@pytest.mark.asyncio
async def test_disabled_workflow_error_and_async_dispatch_edge_ingress(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disabled workflow drafts return clear error; admin async_dispatch=true dispatches non-blocking via edge ingress."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    disabled_cp = f"tracker.sdlc_disabled_{uuid.uuid4().hex[:8]}"
    principals = await _load_principals(db)
    try:
        await db.call(
            "execute",
            {
                "query": """
                    INSERT INTO public.catalog_nodes (
                        node_id, class_path, domain, kind, tier, title, description,
                        owner_principal_id, enabled, is_locked, allowed_surfaces,
                        input_schema, output_schema, data
                    ) VALUES (
                        $1::text, $2::text, 'tracker', 'workflow', 'primitive',
                        'Disabled Draft Test', 'Draft disabled workflow',
                        'principal_operator', false, false, ARRAY['uds','http','edge']::text[],
                        '{"type":"object"}'::jsonb, '{"type":"object"}'::jsonb,
                        '{"tag":"disabled_test","tags":["component"],"tier":"primitive","default_role":"admin","steps":[{"id":"ok","type":"transform","mapping":{"ok":true},"output_key":"result"}]}'::jsonb
                    );
                """,
                "params": [f"wf_{disabled_cp.replace('.', '_')}", disabled_cp],
            },
        )
        with pytest.raises(InvalidParamsError, match="currently disabled \\(draft\\).*Enable it in Workflow Studio"):
            await driver._resolve_dag(disabled_cp, principal_id="principal_operator")
        with pytest.raises(InvalidParamsError, match="not found in registry"):
            await driver._resolve_dag("tracker.nonexistent_wf_xyz_999", principal_id="principal_operator")
        with pytest.raises(FlockError, match="currently disabled \\(draft\\)"):
            await _run_wf(wf, disabled_cp, principals["admin"], {})

        # Test _handle_edge_ingress non-blocking admin async_dispatch vs sync non-admin / non-async
        class _FakeState:
            async def hget(self, *_args: Any) -> Any:
                return None

        replies: list[dict[str, Any]] = []
        calls: list[dict[str, Any]] = []

        async def _fake_resolve_worker(_surf: str, _slug: str) -> tuple[str, bool]:
            return ("portal.gateway", True)

        async def _fake_worker_allows(_w: str, _cp: str) -> bool:
            return True

        async def _fake_resolve_dag(tgt: str, **_kw: Any) -> dict[str, Any]:
            return {"class_path": tgt, "allowed_surfaces": ["edge", "http", "uds"], "default_role": "admin"}

        def _fake_authz(*_a: Any, **_kw: Any) -> None:
            return None

        async def _fake_trigger_run(tag_or_id: str, **kw: Any) -> dict[str, Any]:
            calls.append({"tag": tag_or_id, **kw})
            if kw.get("sync") is False:
                return {"run_id": "run_async_123", "status": "running"}
            return {"run_id": "run_sync_456", "status": "completed", "output": {"result": {"ok": True}}}

        async def _fake_egress(_req_id: str, msg: dict[str, Any], **_kw: Any) -> None:
            replies.append(msg)

        monkeypatch.setattr(driver, "state", _FakeState())
        monkeypatch.setattr(driver, "_resolve_ingress_worker", _fake_resolve_worker)
        monkeypatch.setattr(driver, "_worker_allows_class_path", _fake_worker_allows)
        monkeypatch.setattr(driver, "_resolve_dag", _fake_resolve_dag)
        monkeypatch.setattr(driver, "_authorize_workflow_trigger", _fake_authz)
        monkeypatch.setattr(driver, "trigger_run", _fake_trigger_run)
        monkeypatch.setattr(driver, "_publish_edge_egress", _fake_egress)

        # 1. Admin + async_dispatch=true -> immediate dispatched reply
        async def _auth_admin(*_a: Any, **_kw: Any) -> dict[str, Any]:
            return dict(principals["admin"])

        monkeypatch.setattr(driver, "_authenticate_edge_schnorr", _auth_admin)
        await driver._handle_edge_ingress(
            "http:ingress:portal",
            {"request_id": "req_1", "class_path": "sdlc.workflow.build", "context": {"async_dispatch": True}},
        )
        assert len(calls) == 1 and calls[0]["sync"] is False and calls[0]["background"] is True
        assert replies[0]["result"] == {"status": "dispatched", "run_id": "run_async_123", "async": True}

        # 2. Non-admin + async_dispatch=true -> stays synchronous
        async def _auth_member(*_a: Any, **_kw: Any) -> dict[str, Any]:
            return dict(principals["member"])

        monkeypatch.setattr(driver, "_authenticate_edge_schnorr", _auth_member)
        await driver._handle_edge_ingress(
            "http:ingress:portal",
            {"request_id": "req_2", "class_path": "sdlc.workflow.build", "context": {"async_dispatch": True}},
        )
        assert len(calls) == 2 and calls[1]["sync"] is True
        assert replies[1]["result"] == {"ok": True}

        # 3. Admin + async_dispatch omitted -> stays synchronous
        monkeypatch.setattr(driver, "_authenticate_edge_schnorr", _auth_admin)
        await driver._handle_edge_ingress(
            "http:ingress:portal",
            {"request_id": "req_3", "class_path": "sdlc.workflow.build", "context": {}},
        )
        assert len(calls) == 3 and calls[2]["sync"] is True
    finally:
        await driver.close()
        await db.call("execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [disabled_cp]})
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_validator_rejects_unknown_inputs_var_and_allows_run_principal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Validator flags plain-AST and Jinja 'inputs.*' references and accepts 'run.principal.role_id'."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    try:
        # 1. Plain AST hallucination: inputs.caller_role == 'admin'
        bad_ast = _base_valid_draft()
        bad_ast["steps"][0] = {
            "id": "validate_role",
            "type": "condition",
            "expression": "inputs.caller_role == 'admin'",
            "on_true": "lookup",
            "on_false": "fail_missing",
        }
        rep_ast = await validate_workflow_draft(driver, bad_ast, target_domain="tracker", check_prepare=False, check_refs=False)
        assert rep_ast["passed"] is False
        unk_ast = [e for e in rep_ast["errors"] if e.get("code") == "UNKNOWN_TEMPLATE_VARIABLE"]
        assert unk_ast, rep_ast["errors"]
        assert "run.context." in unk_ast[0]["message"] and "run.principal.role_id" in unk_ast[0]["message"]

        # 2. Jinja hallucination: {{ inputs.caller_role }}
        bad_jinja = _base_valid_draft()
        bad_jinja["steps"][2]["params"]["params"] = ["{{ inputs.caller_role }}"]
        rep_jinja = await validate_workflow_draft(driver, bad_jinja, target_domain="tracker", check_prepare=False, check_refs=False)
        assert rep_jinja["passed"] is False
        unk_jinja = [e for e in rep_jinja["errors"] if e.get("code") == "UNKNOWN_TEMPLATE_VARIABLE"]
        assert unk_jinja, rep_jinja["errors"]
        assert "inputs" in unk_jinja[0]["message"] and "run.principal.role_id" in unk_jinja[0]["message"]

        # 3. Valid run.principal RBAC expression passes
        good_rbac = _base_valid_draft()
        good_rbac["steps"][0] = {
            "id": "guard_admin",
            "type": "condition",
            "expression": "{{ run.principal.role_id == 'admin' or run.principal.principal_id == 'system' }}",
            "on_true": "lookup",
            "on_false": "fail_missing",
        }
        rep_good = await validate_workflow_draft(driver, good_rbac, target_domain="tracker", check_prepare=True, check_refs=False)
        assert rep_good["passed"] is True, rep_good["errors"]
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_sdlc_broadcasts_and_approval_resolved_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """sdlc.workflow.build publishes SDLC_JOB_UPDATED across transitions and resume_run broadcasts APPROVAL_RESOLVED alias."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    db = UdsClient("/tmp/flock_ipc/database.sock")
    principals = await _load_principals(db)
    seq_state = (await db.call("query_one", {"query": "SELECT last_value, is_called FROM public.sdlc_job_seq;", "params": []}))["data"]

    class _SpyBus:
        def __init__(self) -> None:
            self.events: list[tuple[str, dict[str, Any]]] = []

        async def publish(self, channel: str, msg_str: str) -> None:
            try:
                parsed = json.loads(msg_str)
            except Exception:
                parsed = {"raw": msg_str}
            self.events.append((channel, parsed))

    spy_bus = _SpyBus()
    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0", bus=spy_bus)
    target_cp = f"tracker.sdlc_bcast_{uuid.uuid4().hex[:6]}"
    run_id = ""
    job_id = ""
    try:
        # 1. Verify catalog DAG declares bus_publish steps for all 9 states
        wf_row = (await db.call("query_one", {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'sdlc.workflow.build';", "params": []}))["data"]
        wf_steps = {s["id"]: s for s in _decode_jsonb(wf_row["data"])["steps"]}
        for expected_bcast in (
            "broadcast_sdlc_queued",
            "broadcast_sdlc_researching",
            "broadcast_sdlc_architecting",
            "broadcast_sdlc_developing",
            "broadcast_sdlc_verifying",
            "broadcast_sdlc_testing",
            "broadcast_sdlc_awaiting_approval",
            "broadcast_sdlc_promoted",
            "broadcast_sdlc_rejected",
            "broadcast_sdlc_failed",
        ):
            bs = wf_steps.get(expected_bcast)
            assert bs and bs["type"] == "bus_publish"
            assert bs["channel"] == "portal:events:broadcast"
            assert bs["message"]["type"] == "SDLC_JOB_UPDATED"

        # 2. Run live build -> awaiting_approval -> resume_run(rejected) and inspect published events
        async def _stub_inf(prompt: str, model_profile: str, *_a: Any, **_kw: Any) -> dict[str, Any]:
            if "SDLC PM Context Researcher" in prompt:
                return {"status": "ok", "data": {"text": json.dumps({"selected_workflows": ["tracker.ticket.get"], "selected_entities": ["tracker.ticket"], "selected_substrates": ["database"], "research_notes": "ok"})}}
            if "FlockV Platform Architect" in prompt:
                return {"status": "ok", "data": {"text": json.dumps({"summary": "ok", "step_outline": [], "sql_queries": [], "input_contract": {}, "risks": []})}}
            if "Declarative Workflow Developer" in prompt:
                return {"status": "ok", "data": {"text": json.dumps(_base_valid_draft(target_cp))}}
            if "Semantic QA Tester" in prompt:
                return {"status": "ok", "data": {"text": json.dumps({"approved": True, "summary": "ok", "findings": []})}}
            raise AssertionError(prompt[:120])

        monkeypatch.setattr(driver, "_dispatch_inference_generate", _stub_inf)
        r_build = await driver.trigger_run(
            tag_or_id="sdlc.workflow.build",
            context={"specification": "Bcast test", "target_domain": "tracker", "target_class_path": target_cp, "title": "Bcast Test"},
            caller="http",
            principal_id=principals["admin"]["principal_id"],
            principal=principals["admin"],
            sync=True,
        )
        run_id = r_build["run_id"]
        job_id = r_build["output"]["steps"]["init_job"][0]["job_id"]
        assert r_build["status"] == "awaiting_approval"

        sdlc_statuses = [
            ev.get("status")
            for ch, ev in spy_bus.events
            if ch == "portal:events:broadcast" and ev.get("type") == "SDLC_JOB_UPDATED" and ev.get("job_id") == job_id
        ]
        assert sdlc_statuses == ["researching", "architecting", "developing", "verifying", "testing", "awaiting_approval"], sdlc_statuses

        res_rej = await driver.resume_run(
            run_id,
            decision="rejected",
            approval_id=r_build["approval_id"],
            sync=True,
            _approver_principal=principals["admin"],
        )
        assert res_rej["status"] == "completed"

        appr_resolved = [
            ev
            for ch, ev in spy_bus.events
            if ch == "portal:events:broadcast" and ev.get("type") == "workflow:approval:resolved"
        ]
        assert len(appr_resolved) >= 1
        assert appr_resolved[0]["payload"]["event_alias"] == "APPROVAL_RESOLVED"

        sdlc_after = [
            ev.get("status")
            for ch, ev in spy_bus.events
            if ch == "portal:events:broadcast" and ev.get("type") == "SDLC_JOB_UPDATED" and ev.get("job_id") == job_id
        ]
        assert "rejected" in sdlc_after, sdlc_after
    finally:
        await driver.close()
        if job_id:
            await db.call("execute", {"query": "DELETE FROM public.data_records WHERE class_path = 'sdlc.job' AND external_key = $1::text;", "params": [job_id]})
        if run_id:
            await db.call("execute", {"query": "DELETE FROM public.workflow_approvals WHERE run_id = $1::text;", "params": [run_id]})
            await db.call("execute", {"query": "DELETE FROM public.workflow_runs WHERE run_id = $1::text;", "params": [run_id]})
        if seq_state:
            await db.call("execute", {"query": "SELECT setval('public.sdlc_job_seq', $1::bigint, $2::boolean);", "params": [int(seq_state["last_value"]), bool(seq_state["is_called"])]})
        await db.close()


@pytest.mark.asyncio
async def test_batch5c_validator_substrate_wf_call_list_access_and_transform(monkeypatch: pytest.MonkeyPatch) -> None:
    """Batch 5C validator guards: dynamic substrate manifests, service_dispatch hint, workflow_call targets/params, list [0], transform."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    try:
        def _guard_prefix(on_true: str) -> list[dict[str, Any]]:
            return [
                {"id": "c_admin", "type": "condition", "expression": "{{ run.principal.role_id == 'admin' }}", "on_true": on_true, "on_false": "fail_perm"},
                {"id": "fail_perm", "type": "fail", "error_code": 1003, "error_message": "[1003] Admin required."},
            ]

        # 1. service_dispatch hypervisor.list_containers passes cleanly with refs_checked >= 1
        d_hyp_ok = _base_valid_draft("system.batch5c.hyp_ok")
        d_hyp_ok["default_role"] = "admin"
        d_hyp_ok["input_schema"] = {"type": "object", "properties": {}}
        d_hyp_ok["steps"] = _guard_prefix("list_c") + [
            {"id": "list_c", "type": "service_dispatch", "substrate": "hypervisor", "action": "list_containers", "params": {"include_stopped_hours": 0}}
        ]
        r_hyp_ok = await validate_workflow_draft(driver, d_hyp_ok, target_domain="system")
        assert r_hyp_ok["passed"] is True, r_hyp_ok["errors"]
        assert r_hyp_ok["stats"]["refs_checked"] >= 1

        # 2. misplaced workflow_call hypervisor.list_containers -> MISSING_CATALOG_REF + service_dispatch hint
        d_hyp_bad = dict(d_hyp_ok)
        d_hyp_bad["steps"] = _guard_prefix("list_c") + [
            {"id": "list_c", "type": "workflow_call", "class_path": "hypervisor.list_containers", "params": {}}
        ]
        r_hyp_bad = await validate_workflow_draft(driver, d_hyp_bad, target_domain="system")
        assert r_hyp_bad["passed"] is False
        assert r_hyp_bad["errors"][0]["code"] == "MISSING_CATALOG_REF"
        assert "service_dispatch" in r_hyp_bad["errors"][0]["message"]
        assert "substrate='hypervisor'" in r_hyp_bad["errors"][0]["message"]
        assert "action='list_containers'" in r_hyp_bad["errors"][0]["message"]

        # 3. workflow_call using unsupported workflow_class_path -> MISSING_WORKFLOW_CALL_TARGET
        d_bad_key = _base_valid_draft("tracker.batch5c.bad_key")
        d_bad_key["steps"] = _guard_prefix("post_r") + [
            {"id": "post_r", "type": "workflow_call", "workflow_class_path": "room.primitive.append_message", "params": {"content": "hi"}}
        ]
        r_bad_key = await validate_workflow_draft(driver, d_bad_key, target_domain="tracker")
        assert r_bad_key["passed"] is False
        assert any(e["code"] == "MISSING_WORKFLOW_CALL_TARGET" and "workflow_class_path" in e["message"] for e in r_bad_key["errors"])

        # 4. workflow_call param validation (room.primitive.append_message undeclared 'message' + tracker.ticket.get missing required 'ticket_key')
        d_bad_msg = _base_valid_draft("tracker.batch5c.bad_msg")
        d_bad_msg["steps"] = _guard_prefix("post_r") + [
            {"id": "post_r", "type": "workflow_call", "class_path": "room.primitive.append_message", "params": {"message": "hi", "room_id": "r1", "emit_turn_event": False}}
        ]
        r_bad_msg = await validate_workflow_draft(driver, d_bad_msg, target_domain="tracker")
        assert r_bad_msg["passed"] is False
        assert any(e["code"] == "MISSING_WORKFLOW_CALL_PARAMS" and "content" in e["message"] for e in r_bad_msg["errors"])

        d_good_msg = _base_valid_draft("tracker.batch5c.good_msg")
        d_good_msg["steps"] = _guard_prefix("post_r") + [
            {"id": "post_r", "type": "workflow_call", "class_path": "room.primitive.append_message", "params": {"content": "hi", "room_id": "r1", "emit_turn_event": False}}
        ]
        r_good_msg = await validate_workflow_draft(driver, d_good_msg, target_domain="tracker")
        assert r_good_msg["passed"] is True, r_good_msg["errors"]
        assert r_good_msg["stats"]["refs_checked"] >= 1

        d_miss_req = _base_valid_draft("tracker.batch5c.miss_req")
        d_miss_req["steps"] = _guard_prefix("get_t") + [
            {"id": "get_t", "type": "workflow_call", "class_path": "tracker.ticket.get", "context": {"wrong_key": "INC-0001"}}
        ]
        r_miss_req = await validate_workflow_draft(driver, d_miss_req, target_domain="tracker")
        assert r_miss_req["passed"] is False
        assert any(e["code"] == "MISSING_WORKFLOW_CALL_PARAMS" and "ticket_key" in e["message"] for e in r_miss_req["errors"])

        # 5. database.query list output without [0] -> DATABASE_QUERY_LIST_ACCESS; [0] and query_one pass
        d_list_bad = _base_valid_draft("tracker.batch5c.list_bad")
        d_list_bad["steps"] = [
            {"id": "q_rows", "type": "service_dispatch", "substrate": "database", "action": "query", "params": {"query": "SELECT COUNT(*) AS cnt FROM public.catalog_nodes;", "params": []}},
            {"id": "fmt", "type": "transform", "depends_on": ["q_rows"], "mapping": {"cnt": "{{ steps.q_rows.output.cnt }}"}, "output_key": "result"},
        ]
        r_list_bad = await validate_workflow_draft(driver, d_list_bad, target_domain="tracker")
        assert r_list_bad["passed"] is False
        assert any(e["code"] == "DATABASE_QUERY_LIST_ACCESS" and "output[0].cnt" in e["message"] and "database.query_one" in e["message"] for e in r_list_bad["errors"])

        d_list_ok = _base_valid_draft("tracker.batch5c.list_ok")
        d_list_ok["steps"] = [
            {"id": "q_rows", "type": "service_dispatch", "substrate": "database", "action": "query", "params": {"query": "SELECT COUNT(*) AS cnt FROM public.catalog_nodes;", "params": []}},
            {"id": "fmt", "type": "transform", "depends_on": ["q_rows"], "mapping": {"cnt": "{{ steps.q_rows.output[0].cnt }}"}, "output_key": "result"},
        ]
        assert (await validate_workflow_draft(driver, d_list_ok, target_domain="tracker"))["passed"] is True

        d_one_ok = _base_valid_draft("tracker.batch5c.one_ok")
        d_one_ok["steps"] = [
            {"id": "q_row", "type": "service_dispatch", "substrate": "database", "action": "query_one", "params": {"query": "SELECT COUNT(*) AS cnt FROM public.catalog_nodes;", "params": []}},
            {"id": "fmt", "type": "transform", "depends_on": ["q_row"], "mapping": "{{ {'cnt': steps.q_row.output.cnt} }}", "output_key": "result"},
        ]
        assert (await validate_workflow_draft(driver, d_one_ok, target_domain="tracker"))["passed"] is True

        # 6. transform contract: empty transform rejected with INVALID_TRANSFORM_STEP
        d_bad_tx = _base_valid_draft("tracker.batch5c.bad_tx")
        d_bad_tx["steps"] = [{"id": "empty_tx", "type": "transform"}]
        r_bad_tx = await validate_workflow_draft(driver, d_bad_tx, target_domain="tracker")
        assert r_bad_tx["passed"] is False
        assert any(e["code"] == "INVALID_TRANSFORM_STEP" for e in r_bad_tx["errors"])
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_batch5c_live_escalation_clean_skipped_qa_and_prompt_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Tests Batch 5C live DCG escalation:
    - Iter 1 passes Verifier -> QA rejects with itemized findings[] -> retry_architect passes findings[] to Architect
    - Iter 2 fails Verifier with EMPTY_STEPS -> iteration_history clears skipped QA (no stale carry-over!) -> escalate_pm -> Dev Iter 3 omits raw garbage & respects <=7500 chars
    - Iter 3 passes Verifier + QA approves -> awaiting_approval
    """
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    principals = await _load_principals(db)
    seq_state = (await db.call("query_one", {"query": "SELECT last_value, is_called FROM public.sdlc_job_seq;", "params": []}))["data"]

    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    target_cp = f"tracker.batch5c_esc_{uuid.uuid4().hex[:6]}"
    run_id = ""
    job_id = ""
    seen: dict[str, list[str]] = {"pm": [], "arch": [], "dev": [], "qa": []}

    try:
        async def _stub_inf(prompt: str, model_profile: str, *_a: Any, **_kw: Any) -> dict[str, Any]:
            if "SDLC PM Context Researcher" in prompt:
                seen["pm"].append(prompt)
                return {
                    "status": "ok",
                    "data": {
                        "text": json.dumps({
                            "selected_workflows": ["tracker.ticket.get"],
                            "selected_entities": ["tracker.ticket"],
                            "selected_substrates": ["database"],
                            "research_notes": "PM pass retrieved tracker.ticket status enum.",
                        })
                    },
                }
            if "FlockV Platform Architect" in prompt:
                seen["arch"].append(prompt)
                return {
                    "status": "ok",
                    "data": {
                        "text": json.dumps({
                            "summary": "Fixed plan using tracker.ticket open status.",
                            "referenced_exemplars": ["tracker.ticket.get"],
                            "step_outline": [{"id": "guard", "purpose": "validate"}, {"id": "lookup", "purpose": "query"}],
                            "sql_queries": ["SELECT node_id FROM public.catalog_nodes WHERE node_id = $1::text;"],
                            "input_contract": {"required": ["ticket_key"]},
                            "risks": [],
                            "needs_more_examples": False,
                        })
                    },
                }
            if "Declarative Workflow Developer" in prompt:
                seen["dev"].append(prompt)
                assert len(prompt) <= 7500, f"Developer prompt exceeded 7500 chars: {len(prompt)}"
                idx = len(seen["dev"])
                if idx == 2:
                    # Simulate broken unparseable output leading to EMPTY_STEPS
                    return {"status": "ok", "data": {"text": "not valid json workflow draft at all"}}
                return {"status": "ok", "data": {"text": json.dumps(_base_valid_draft(target_cp))}}
            if "Semantic QA Tester" in prompt:
                seen["qa"].append(prompt)
                if len(seen["qa"]) == 1:
                    return {
                        "status": "ok",
                        "data": {
                            "text": json.dumps({
                                "approved": False,
                                "summary": "Status enum mismatch in SQL query.",
                                "findings": ["SQL filters status='pending' instead of tracker.ticket enum 'open'."],
                            })
                        },
                    }
                return {"status": "ok", "data": {"text": json.dumps({"approved": True, "summary": "Verified clean.", "findings": []})}}
            raise AssertionError(prompt[:160])

        monkeypatch.setattr(driver, "_dispatch_inference_generate", _stub_inf)
        r = await driver.trigger_run(
            tag_or_id="sdlc.workflow.build",
            context={"specification": "Query tracker metadata cleanly.", "target_domain": "tracker", "target_class_path": target_cp, "title": "Escalation Loop Test"},
            caller="http",
            principal_id=principals["admin"]["principal_id"],
            principal=principals["admin"],
            sync=True,
        )
        run_id = r["run_id"]
        job_id = r["output"]["steps"]["init_job"][0]["job_id"]
        assert r["status"] == "awaiting_approval", r

        assert len(seen["pm"]) == 2, f"Expected 2 PM passes (initial + EMPTY_STEPS escalation), got {len(seen['pm'])}"
        assert len(seen["arch"]) == 3, f"Expected 3 Architect passes (initial + QA retry_architect + PM escalation), got {len(seen['arch'])}"
        assert len(seen["dev"]) == 3
        assert len(seen["qa"]) == 2
        assert "SQL filters status='pending'" in seen["arch"][1], "QA findings[] must reach Architect on retry_architect"
        assert "Status enum mismatch in SQL query." in seen["arch"][1], "QA summary must reach Architect with findings[]"
        assert "Status enum mismatch in SQL query." in seen["dev"][1] and "SQL filters status='pending'" in seen["dev"][1], "QA summary + findings[] must reach Developer retry"
        assert "EMPTY_STEPS" in seen["pm"][1], "Escalation failure trace must reach PM on escalate_pm"
        assert "Draft Excerpt:" not in seen["dev"][2], "Broken prior draft after EMPTY_STEPS must be omitted"

        detail = _unwrap_wf(await _run_wf(wf, "sdlc.job.get", principals["admin"], {"job_id": job_id}))
        job = detail["job"]
        assert job["pm_research_count"] == 2
        assert 100 < job["pm_dossier_chars"] <= 3400
        hist = job["iteration_history"]
        assert len(hist) == 3
        # Iter 1: QA failed with itemized findings[]
        assert hist[0]["tester_skipped"] is False
        assert hist[0]["tester_approved"] is False
        assert hist[0]["tester_findings"] == ["SQL filters status='pending' instead of tracker.ticket enum 'open'."]
        # Iter 2: Verifier failed EMPTY_STEPS -> QA skipped cleanly with zero stale carry-over
        assert hist[1]["verify_passed"] is False
        assert hist[1]["tester_skipped"] is True
        assert hist[1]["tester_approved"] is False
        assert hist[1]["tester_feedback"] == ""
        assert hist[1]["tester_findings"] == []
        # Iter 3: Passed & approved
        assert hist[2]["verify_passed"] is True
        assert hist[2]["tester_skipped"] is False
        assert hist[2]["tester_approved"] is True
    finally:
        await driver.close()
        if job_id:
            await db.call("execute", {"query": "DELETE FROM public.data_records WHERE class_path = 'sdlc.job' AND external_key = $1::text;", "params": [job_id]})
        if run_id:
            await db.call("execute", {"query": "DELETE FROM public.workflow_approvals WHERE run_id = $1::text;", "params": [run_id]})
            await db.call("execute", {"query": "DELETE FROM public.workflow_runs WHERE run_id = $1::text;", "params": [run_id]})
        if seq_state:
            await db.call("execute", {"query": "SELECT setval('public.sdlc_job_seq', $1::bigint, $2::boolean);", "params": [int(seq_state["last_value"]), bool(seq_state["is_called"])]})
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_batch5c_hotfix_output_key_hint_default_role_and_canonical_workflow_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """depends_on/output_key hint, DEFAULT_ROLE_MISMATCH (direct, driver, live verify), canonical workflow_call, prompt bindings."""
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    db = UdsClient("/tmp/flock_ipc/database.sock")
    wf = UdsClient("/tmp/flock_ipc/workflow.sock")
    driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", state_url="redis://127.0.0.1:6379/0")
    principals = await _load_principals(db)
    try:
        # (a) depends_on referencing output_key -> actionable hint
        d = _base_valid_draft("tracker.hotfix.okey")
        d["steps"] = [
            {"id": "fetch_rows", "type": "service_dispatch", "substrate": "database", "action": "query_one", "output_key": "rows", "params": {"query": "SELECT 1 AS n;", "params": []}},
            {"id": "fmt", "type": "transform", "depends_on": ["rows"], "mapping": {"n": "{{ steps.fetch_rows.output.n }}"}, "output_key": "result"},
        ]
        rep = await validate_workflow_draft(driver, d, target_domain="tracker")
        gce = [e for e in rep["errors"] if e["code"] == "GRAPH_COMPILE_ERROR"]
        assert gce and "output_key of step 'fetch_rows'" in gce[0]["message"] and "NOT 'output_key'" in gce[0]["message"], rep["errors"]

        # (b) requested_default_role deterministic check
        ok = _base_valid_draft("tracker.hotfix.role")
        ok["default_role"] = "member"
        r_ok = await validate_workflow_draft(driver, ok, target_domain="tracker", requested_default_role="member")
        assert r_ok["passed"] is True, r_ok["errors"]
        r_bad = await validate_workflow_draft(driver, ok, target_domain="tracker", requested_default_role="admin")
        assert any(e["code"] == "DEFAULT_ROLE_MISMATCH" for e in r_bad["errors"])
        r_drv = await driver.validate_workflow(ok, target_domain="tracker", requested_default_role="guest")
        assert any(e["code"] == "DEFAULT_ROLE_MISMATCH" for e in r_drv["errors"])
        live = _unwrap_wf(await _run_wf(wf, "sdlc.workflow.verify", principals["admin"], {"draft": ok, "target_domain": "tracker", "requested_default_role": "admin"}))
        assert any(e["code"] == "DEFAULT_ROLE_MISMATCH" for e in live["errors"]), live
        live_ok = _unwrap_wf(await _run_wf(wf, "sdlc.workflow.verify", principals["admin"], {"draft": ok, "target_domain": "tracker", "requested_default_role": "member"}))
        assert live_ok["passed"] is True, live_ok

        # (c) canonical workflow_call (class_path + context) passes and reaches append_message params
        cw = _base_valid_draft("tracker.hotfix.wfcall")
        cw["steps"] = [
            {"id": "c", "type": "condition", "expression": "bool(run.context.ticket_key)", "on_true": "post", "on_false": "f"},
            {"id": "f", "type": "fail", "error_code": 1004, "error_message": "[1004] ticket_key is required."},
            {"id": "post", "type": "workflow_call", "class_path": "room.primitive.append_message",
             "context": {"room_id": "{{ run.context.ticket_key }}", "content": "digest", "emit_turn_event": False}},
        ]
        r_cw = await validate_workflow_draft(driver, cw, target_domain="tracker")
        assert r_cw["passed"] is True and r_cw["stats"]["refs_checked"] >= 1, r_cw["errors"]

        # (d) prompt bindings, tester profile, QA summary+findings context
        row = (await db.call("query_one", {"query": "SELECT data FROM public.catalog_nodes WHERE class_path='sdlc.workflow.build';", "params": []}))["data"]
        by = {s["id"]: s for s in _decode_jsonb(row["data"])["steps"]}
        tp = by["tester_review"]["params"]["prompt"]
        for tok in ("requested default_role", "effective_default_role", "ORDER BY observed_at DESC", "observed_at", "full sentence", "never to the caller"):
            assert tok in tp, tok
        for key in ("architect_design", "developer_generate"):
            pr = by[key]["params"]["prompt"]
            assert "observed_at" in pr and "class_path" in pr and "context" in pr, key
            assert "workflow_class_path" in pr
        assert by["verify_draft"]["params"]["requested_default_role"].endswith("effective_default_role }}")
        for sid in ("mark_architecting", "develop_step"):
            q = by[sid]["params"]["query"]
            assert "QA Summary" in q and "QA Findings" in q, sid
        prof = (await db.call("query_one", {"query": "SELECT public.fn_resolve_setting('sdlc.tester_profile')->>'value' AS v;", "params": []}))["data"]["v"]
        exists = (await db.call("query_one", {"query": "SELECT count(*) AS c FROM public.catalog_nodes WHERE kind='cognitive_profile' AND enabled=true AND (node_id=$1::text OR class_path=$1::text);", "params": [prof]}))["data"]["c"]
        assert exists >= 1
        for key in ("architect_design", "developer_generate", "tester_review"):
            assert not re.search(r"\b(32B|14B)\b|Qwen", by[key]["params"]["prompt"], re.IGNORECASE)
            assert "| default(" not in by[key]["params"]["prompt"]
        assert 'use ["uds", "http", "edge"] by default' in by["architect_design"]["params"]["prompt"]
        assert 'use ["uds","http","edge"]' in by["developer_generate"]["params"]["prompt"]
        assert "c.kind = 'workpool'" in by["guard_inputs"]["params"]["query"] or "w.kind = 'workpool'" in by["guard_inputs"]["params"]["query"]
        assert "Cumulative QA Findings" in by["develop_step"]["params"]["query"]
        assert "Cumulative QA Findings" in by["mark_architecting"]["params"]["query"]
    finally:
        await driver.close()
        await wf.close()
        await db.close()
