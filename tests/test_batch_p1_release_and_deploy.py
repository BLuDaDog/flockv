#!/usr/bin/env python3
"""Batch P1 tests: Production Release & Deployment Pipeline + GPU Cron Kill Switches."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from cli.release_deploy import _compute_reload_plan, docker_exec
from sdk.exceptions import FlockError
from sdk.ipc.client import UdsClient

REPO_ROOT = Path(__file__).resolve().parent.parent
IPC_DIR = os.environ.get("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc")
WORKFLOW_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DATABASE_SOCK = os.path.join(IPC_DIR, "database.sock")
INIT_SQL_PATH = REPO_ROOT / "substrate" / "database" / "schema" / "init.sql"
DDL_SQL_PATH = REPO_ROOT / "substrate" / "database" / "schema" / "schema_ddl.sql"
BUNDLE_JSON_PATH = REPO_ROOT / "substrate" / "database" / "release_bundle.json"

GPU_CRON_WORKFLOWS = (
    "legislation.pipeline.sync",
    "legislation.pipeline.sync_federal_register",
    "legislation.pipeline.analyze_backlog",
    "legislation.pipeline.sync_indicators",
    "legislation.ingest.congress_backfill",
    "legislation.ingest.fr_backfill",
    "legislation.ingest.members",
    "legislation.ingest.house_votes",
    "legislation.ingest.senate_votes",
    "legislation.ingest.usaspending",
    "legislation.ingest.fec",
    "legislation.ingest.lda",
    "news.pipeline.sync",
)


def _db_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    async def _run() -> list[dict[str, Any]]:
        client = UdsClient(DATABASE_SOCK, timeout=30.0)
        res = await client.call("query", {"query": sql, "params": params or []})
        assert res.get("status") == "ok", f"DB query failed: {res}"
        return res.get("data") or []

    return asyncio.run(_run())


def _db_exec(sql: str, params: list[Any] | None = None) -> Any:
    async def _run() -> Any:
        client = UdsClient(DATABASE_SOCK, timeout=30.0)
        res = await client.call("execute", {"query": sql, "params": params or []})
        assert res.get("status") == "ok", f"DB execute failed: {res}"
        return res.get("data")

    return asyncio.run(_run())


def _trigger_live(
    class_path: str,
    context: dict[str, Any],
    principal_id: str = "principal_operator",
    caller: str = "uds",
    timeout: float = 60.0,
) -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        client = UdsClient(WORKFLOW_SOCK, timeout=timeout)
        res = await client.call(
            "trigger_run",
            {
                "tag_or_id": class_path,
                "context": context,
                "caller": caller,
                "principal_id": principal_id,
                "sync": True,
            },
        )
        assert res.get("status") == "ok", f"trigger_run unexpected envelope: {res}"
        return res["data"]

    return asyncio.run(_run())


_COPY_UNESCAPE = {"\\": "\\", "n": "\n", "r": "\r", "t": "\t"}


def _extract_copy_block(init_txt: str, table_name: str) -> tuple[list[str], list[str]]:
    m = re.search(
        rf"^COPY {re.escape(table_name)} \(([^)]+)\) FROM stdin;\n(.*?)\n\\\.\n",
        init_txt,
        re.MULTILINE | re.DOTALL,
    )
    assert m, f"init.sql missing COPY {table_name} block"
    cols = [c.strip() for c in m.group(1).split(",")]
    lines = [ln for ln in m.group(2).splitlines() if ln]
    return cols, lines


def _parse_init_catalog_rows() -> dict[str, dict[str, Any]]:
    txt = INIT_SQL_PATH.read_text(encoding="utf-8")
    cols, lines = _extract_copy_block(txt, "public.catalog_nodes")
    cp_idx = cols.index("class_path")
    kind_idx = cols.index("kind")
    enabled_idx = cols.index("enabled")
    data_idx = cols.index("data")
    rows: dict[str, dict[str, Any]] = {}
    for line in lines:
        fields = line.split("\t")
        raw_data = re.sub(r"\\([\\nrt])", lambda mm: _COPY_UNESCAPE[mm.group(1)], fields[data_idx])
        rows[fields[cp_idx]] = {
            "kind": fields[kind_idx],
            "enabled": fields[enabled_idx] == "t",
            "data": json.loads(raw_data),
        }
    return rows


def test_p1_kill_switch_settings_and_artifacts():
    rows = _db_query(
        """
        SELECT class_path, kind, enabled, is_locked, data
        FROM public.catalog_nodes
        WHERE class_path = ANY($1::text[])
        ORDER BY class_path;
        """,
        [
            [
                "legislation.pipeline_enabled",
                "news.pipeline_enabled",
                "legislation.alert_enabled",
                "news.digest_enabled",
            ]
        ],
    )
    by_cp = {r["class_path"]: (r | {"data": json.loads(r["data"]) if isinstance(r["data"], str) else r["data"]}) for r in rows}
    assert set(by_cp.keys()) == {
        "legislation.pipeline_enabled",
        "news.pipeline_enabled",
        "legislation.alert_enabled",
        "news.digest_enabled",
    }

    for cp in ("legislation.pipeline_enabled", "news.pipeline_enabled"):
        rec = by_cp[cp]
        assert rec["kind"] == "setting"
        assert rec["enabled"] is True
        assert rec["is_locked"] is False
        assert rec["data"].get("value_type") == "boolean"
        assert rec["data"].get("value") is False

    assert by_cp["legislation.alert_enabled"]["data"].get("value") is True
    assert by_cp["news.digest_enabled"]["data"].get("value") is True

    # Core-14 release_bundle.json & init.sql seed Core operational toggles as false and exclude non-Core domains
    bundle = json.loads(BUNDLE_JSON_PATH.read_text(encoding="utf-8"))
    b_settings = {s["class_path"]: s for s in bundle["settings"]}
    b_nodes = {n["class_path"]: n for n in bundle["nodes"]}
    init_rows = _parse_init_catalog_rows()
    assert bundle["scope_mode"] == "domains"
    assert b_nodes["http.portal"]["data"]["public_host"] == "localhost"
    assert b_nodes["http.caddy"]["enabled"] is False
    assert init_rows["http.portal"]["data"]["public_host"] == "localhost"
    assert init_rows["http.caddy"]["enabled"] is False
    for cp in (
        "system.mode_auto_enabled",
        "cognition.token_quota_enabled",
    ):
        assert b_settings[cp]["data"]["value"] is False, f"{cp} must be false in release_bundle.json"
        assert init_rows[cp]["data"]["value"] is False, f"{cp} must be false in init.sql"
    for cp in (
        "legislation.pipeline_enabled",
        "legislation.fec_enabled",
        "legislation.lda_enabled",
        "news.pipeline_enabled",
        "legislation.alert_enabled",
        "news.digest_enabled",
    ):
        assert cp not in b_settings, f"Non-Core toggle {cp} must not be in Core-14 release_bundle.json"
        assert cp not in init_rows, f"Non-Core toggle {cp} must not be in Core-14 init.sql"
    assert b_settings["system.mode_override"]["data"]["value"]["mode"] is None, "system.mode_override.mode must be null in release_bundle.json"
    assert init_rows["system.mode_override"]["data"]["value"]["mode"] is None, "system.mode_override.mode must be null in init.sql"

    # Zero | default(...) Jinja filters across updated P1 workflows
    wf_rows = _db_query(
        """
        SELECT class_path, data::text AS data_txt
        FROM public.catalog_nodes
        WHERE class_path = ANY($1::text[]);
        """,
        [list(GPU_CRON_WORKFLOWS) + ["system.package.export_bundle", "system.package.import_bundle"]],
    )
    assert len(wf_rows) == 15
    for r in wf_rows:
        txt = r["data_txt"]
        assert "| default(" not in txt and "|default(" not in txt, f"Found forbidden default filter in {r['class_path']}"


def test_p1_gpu_crons_skip_fail_closed_and_manual_bypass():
    for wf_cp in GPU_CRON_WORKFLOWS:
        run = _trigger_live(wf_cp, {}, principal_id="system", caller="cron")
        assert run["status"] == "completed", f"Cron skip failed for {wf_cp}: {run}"
        result = run["output"]["result"]
        assert result["status"] == "skipped", f"Expected skipped for {wf_cp}, got {result}"
        assert result["reason"] == "pipeline_disabled", f"Expected pipeline_disabled for {wf_cp}, got {result}"
        assert result["workflow"] == wf_cp

    # Manual admin invocation still works normally even while <domain>.pipeline_enabled == false
    prof_rows = _db_query(
        "SELECT data->>'value' AS v FROM public.catalog_nodes WHERE class_path = 'legislation.cognitive_profile';"
    )
    prof = prof_rows[0]["v"]
    manual_run = _trigger_live(
        "legislation.pipeline.analyze_backlog",
        {
            "max_analyze": 0,
            "include_ceremonial": False,
            "include_procedural": False,
            "model_profile": prof,
            "reanalyze_stale": False,
            "stale_only": False,
        },
        principal_id="principal_operator",
        caller="http",
    )
    assert manual_run["status"] == "completed"
    assert manual_run["output"]["result"]["status"] == "ok"
    assert manual_run["output"]["result"]["analyzed_count"] == 0

    # Fail closed [1004] when a pipeline_enabled setting row is temporarily disabled
    try:
        _db_exec(
            "UPDATE public.catalog_nodes SET enabled = false WHERE class_path = 'news.pipeline_enabled' AND kind = 'setting';"
        )
        with pytest.raises(FlockError, match=r"\[1004\]"):
            _trigger_live("news.pipeline.sync", {}, principal_id="system", caller="cron")
    finally:
        _db_exec(
            "UPDATE public.catalog_nodes SET enabled = true WHERE class_path = 'news.pipeline_enabled' AND kind = 'setting';"
        )


def test_p1_package_v2_export_and_import_contracts():
    non_admin_rows = _db_query(
        "SELECT node_id FROM public.catalog_nodes WHERE kind = 'user' AND COALESCE(data->>'role', '') <> 'admin' LIMIT 1;"
    )
    assert non_admin_rows, "Expected at least one non-admin test user in catalog_nodes"
    non_admin_pid = non_admin_rows[0]["node_id"]

    # RBAC ([2000] DAG capability gate / [1003] SQL admin role gate)
    with pytest.raises(FlockError, match=r"\[(1003|2000)\]"):
        _trigger_live(
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": ["news"], "include_settings": True},
            principal_id=non_admin_pid,
            caller="http",
        )
    with pytest.raises(FlockError, match=r"\[(1003|2000)\]"):
        _trigger_live(
            "system.package.import_bundle",
            {"bundle": {}, "import_mode": "merge", "dry_run": True},
            principal_id=non_admin_pid,
            caller="http",
        )

    # Zero-default / strict [1004] input validation
    with pytest.raises(FlockError, match=r"\[1004\]"):
        _trigger_live(
            "system.package.export_bundle",
            {"scope_mode": "full_system", "domains": ["news"], "include_settings": True},
        )
    with pytest.raises(FlockError, match=r"\[1004\]"):
        _trigger_live(
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": [], "include_settings": False},
        )
    with pytest.raises(FlockError, match=r"\[1004\]"):
        _trigger_live(
            "system.package.import_bundle",
            {"bundle": {}, "import_mode": "bad_mode", "dry_run": True},
        )

    # Scoped domain export
    news_exp = _trigger_live(
        "system.package.export_bundle",
        {"scope_mode": "domains", "domains": ["news"], "include_settings": True},
    )["output"]["result"]
    assert news_exp["bundle_version"] == "2.0"
    assert news_exp["scope_mode"] == "domains"
    assert news_exp["domains"] == ["news"]
    assert all(n["domain"] == "news" for n in news_exp["nodes"])
    assert all(s["domain"] == "news" for s in news_exp["settings"])

    # Full-system export checks
    full_exp = _trigger_live(
        "system.package.export_bundle",
        {"scope_mode": "full_system", "domains": [], "include_settings": True},
    )["output"]["result"]
    assert full_exp["bundle_version"] == "2.0"
    node_cps = {n["class_path"] for n in full_exp["nodes"]}
    assert "identity.system.instance" not in node_cps
    assert not any(n["kind"] in ("user", "room", "context_anchor") for n in full_exp["nodes"])
    assert not any(cp.startswith(("identity.user.", "node.test_", "room.moderation_state.", "room.skill_chip.")) for cp in node_cps)
    assert any(n["parent_class_path"] == "$INSTANCE" for n in full_exp["nodes"])
    personas = [n for n in full_exp["nodes"] if n["kind"] == "persona"]
    assert len(personas) >= 3
    for p in personas:
        assert "npub" not in p["data"] and "npubs" not in p["data"]

    exp_settings = {s["class_path"]: s for s in full_exp["settings"]}
    for cp in ("legislation.pipeline_enabled", "legislation.fec_enabled", "legislation.lda_enabled", "news.pipeline_enabled", "legislation.alert_enabled", "news.digest_enabled", "system.mode_auto_enabled"):
        assert exp_settings[cp]["data"]["value"] is False
    assert exp_settings["system.mode_override"]["data"]["value"]["mode"] is None

    # 0-drift dry-run and 0-revision churn no-op apply against live instance
    dry = _trigger_live(
        "system.package.import_bundle",
        {"bundle": full_exp, "import_mode": "sync_scoped", "dry_run": True},
    )["output"]["result"]
    assert dry["status"] == "dry_run"
    assert dry["counts"] == {
        "to_insert": 0,
        "to_update": 0,
        "to_seed_settings": 0,
        "to_keep_settings": dry["counts"]["to_keep_settings"],
        "to_update_setting_metadata": 0,
        "to_seed_modes": 0,
        "to_keep_modes": dry["counts"]["to_keep_modes"],
        "to_seed_workpools": 0,
        "to_keep_workpools": dry["counts"]["to_keep_workpools"],
        "to_seed_engines": 0,
        "to_keep_engines": dry["counts"]["to_keep_engines"],
        "to_seed_profiles": 0,
        "to_keep_profiles": dry["counts"]["to_keep_profiles"],
        "to_seed_skills": 0,
        "to_keep_skills": dry["counts"]["to_keep_skills"],
        "to_seed_auth_providers": 0,
        "to_keep_auth_providers": dry["counts"]["to_keep_auth_providers"],
        "to_prune": 0,
        "blocked_prunes": 0,
    }

    rev_before = int(_db_query("SELECT COUNT(*)::int AS cnt FROM public.catalog_revisions;")[0]["cnt"])
    applied = _trigger_live(
        "system.package.import_bundle",
        {"bundle": full_exp, "import_mode": "sync_scoped", "dry_run": False},
    )["output"]["result"]
    rev_after = int(_db_query("SELECT COUNT(*)::int AS cnt FROM public.catalog_revisions;")[0]["cnt"])
    assert rev_after == rev_before, f"Unexpected catalog_revisions churn on no-op import: {rev_before} -> {rev_after}"
    assert applied["counts"]["inserted"] == 0
    assert applied["counts"]["updated"] == 0
    assert applied["counts"]["pruned"] == 0
    assert applied["counts"]["blocked_prunes"] == 0
    assert applied["counts"]["seeded_settings"] == 0

    # Live operational alert/digest toggles must remain untouched (true)
    live_toggles = _db_query(
        """
        SELECT class_path, data->'value' AS val
        FROM public.catalog_nodes
        WHERE class_path IN ('legislation.alert_enabled', 'news.digest_enabled');
        """
    )
    for row in live_toggles:
        val = json.loads(row["val"]) if isinstance(row["val"], str) else row["val"]
        assert val is True, f"Live setting {row['class_path']} unexpectedly overwritten!"


def test_p1_package_v2_synthetic_domain_merge_prune_and_blocked_prunes():
    dom_node = {
        "class_path": "pkgtest",
        "parent_class_path": "$INSTANCE",
        "node_id": "dom_pkgtest",
        "kind": "domain",
        "domain": "pkgtest",
        "tier": "user",
        "title": "Package Test Domain",
        "description": "Synthetic isolated domain for Batch P1 package sync tests",
        "owner_principal_id": "principal_operator",
        "enabled": True,
        "is_locked": False,
        "allowed_surfaces": [],
        "input_schema": {},
        "output_schema": {},
        "data": {"color": "#64748b", "icon": "box"},
    }
    ent_node = {
        "class_path": "pkgtest.item",
        "parent_class_path": "pkgtest",
        "node_id": "ent_pkgtest_item",
        "kind": "entity",
        "domain": "pkgtest",
        "tier": "user",
        "title": "Package Test Item",
        "description": "Test entity",
        "owner_principal_id": "principal_operator",
        "enabled": True,
        "is_locked": False,
        "allowed_surfaces": [],
        "input_schema": {"type": "object", "required": ["label"], "properties": {"label": {"type": "string"}}},
        "output_schema": {},
        "data": {"embed_fields": [], "external_key_pattern": "item:{{ label }}"},
    }
    wf_node = {
        "class_path": "pkgtest.noop",
        "parent_class_path": "pkgtest",
        "node_id": "wf_pkgtest_noop",
        "kind": "workflow",
        "domain": "pkgtest",
        "tier": "primitive",
        "title": "Package Test Noop",
        "description": "Test workflow",
        "owner_principal_id": "principal_operator",
        "enabled": True,
        "is_locked": False,
        "allowed_surfaces": ["uds"],
        "input_schema": {"type": "object", "properties": {}},
        "output_schema": {},
        "data": {"steps": []},
    }
    set_node = {
        "class_path": "pkgtest.flag",
        "parent_class_path": "pkgtest",
        "node_id": "set_pkgtest_flag",
        "kind": "setting",
        "domain": "pkgtest",
        "tier": "user",
        "title": "Package Test Flag",
        "description": "Test setting",
        "owner_principal_id": "system",
        "enabled": True,
        "is_locked": False,
        "allowed_surfaces": [],
        "input_schema": {},
        "output_schema": {},
        "data": {"value_type": "string", "value": "seeded", "description": "Test setting"},
    }

    try:
        bundle_full = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["pkgtest"],
            "include_settings": True,
            "nodes": [dom_node, ent_node, wf_node],
            "settings": [set_node],
        }
        res_merge = _trigger_live(
            "system.package.import_bundle",
            {"bundle": bundle_full, "import_mode": "merge", "dry_run": False},
        )["output"]["result"]
        assert res_merge["counts"]["inserted"] == 3
        assert res_merge["counts"]["seeded_settings"] == 1

        # Customize setting live -> re-import with different seed value must preserve customized value
        _db_exec(
            "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '\"customized\"'::jsonb, true) WHERE class_path = 'pkgtest.flag';"
        )
        set_other = dict(set_node, data={"value_type": "string", "value": "other", "description": "Test setting"})
        res_keep = _trigger_live(
            "system.package.import_bundle",
            {
                "bundle": dict(bundle_full, settings=[set_other]),
                "import_mode": "merge",
                "dry_run": False,
            },
        )["output"]["result"]
        assert res_keep["seeded_settings"] == []
        assert res_keep["kept_settings"] == ["pkgtest.flag"]
        live_flag = _db_query("SELECT data->>'value' AS v FROM public.catalog_nodes WHERE class_path = 'pkgtest.flag';")[0]["v"]
        assert live_flag == "customized"

        # Scoped prune of pkgtest.noop while keeping pkgtest, pkgtest.item, and pkgtest.flag
        bundle_no_wf = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["pkgtest"],
            "include_settings": True,
            "nodes": [dom_node, ent_node],
            "settings": [set_other],
        }
        dry_prune = _trigger_live(
            "system.package.import_bundle",
            {"bundle": bundle_no_wf, "import_mode": "sync_scoped", "dry_run": True},
        )["output"]["result"]
        assert [p["class_path"] for p in dry_prune["to_prune"]] == ["pkgtest.noop"]

        app_prune = _trigger_live(
            "system.package.import_bundle",
            {"bundle": bundle_no_wf, "import_mode": "sync_scoped", "dry_run": False},
        )["output"]["result"]
        assert [p["class_path"] for p in app_prune["pruned"]] == ["pkgtest.noop"]
        assert not _db_query("SELECT 1 FROM public.catalog_nodes WHERE class_path = 'pkgtest.noop';")
        assert _db_query("SELECT 1 FROM public.catalog_nodes WHERE class_path = 'pkgtest.flag';")

        # Live data_records row backing pkgtest.item must block pruning cleanly in dry_run & fail closed [1009] on apply
        _db_exec(
            """
            INSERT INTO public.data_records (record_id, class_path, domain, external_key, data, owner_principal_id, created_at, updated_at)
            VALUES ('rec_pkgtest_1', 'pkgtest.item', 'pkgtest', 'item:lock', '{"label":"lock"}'::jsonb, 'principal_operator', NOW(), NOW())
            ON CONFLICT (record_id) DO NOTHING;
            """
        )
        bundle_empty = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["pkgtest"],
            "include_settings": False,
            "nodes": [],
            "settings": [],
        }
        dry_blk = _trigger_live(
            "system.package.import_bundle",
            {"bundle": bundle_empty, "import_mode": "sync_scoped", "dry_run": True},
        )["output"]["result"]
        blk_map = {b["class_path"]: b for b in dry_blk["blocked_prunes"]}
        assert blk_map["pkgtest.item"]["reason"] == "live_data_records"
        assert blk_map["pkgtest"]["reason"] == "live_children"

        with pytest.raises(FlockError, match=r"\[1009\]"):
            _trigger_live(
                "system.package.import_bundle",
                {"bundle": bundle_empty, "import_mode": "sync_scoped", "dry_run": False},
            )
        # Atomic rollback preserved pkgtest & pkgtest.item
        rem_cps = {r["class_path"] for r in _db_query("SELECT class_path FROM public.catalog_nodes WHERE domain = 'pkgtest';")}
        assert {"pkgtest", "pkgtest.item", "pkgtest.flag"}.issubset(rem_cps)
    finally:
        _db_exec("DELETE FROM public.data_records WHERE class_path = 'pkgtest.item';")
        _db_exec("DELETE FROM public.catalog_nodes WHERE domain = 'pkgtest' AND kind <> 'domain';")
        _db_exec("DELETE FROM public.catalog_nodes WHERE class_path = 'pkgtest';")
        _db_exec("DELETE FROM public.catalog_revisions WHERE class_path = 'pkgtest' OR class_path LIKE 'pkgtest.%';")


def test_p1_release_artifacts_ddl_init_cli_reload_plan_and_deploy_dry_run():
    instance_rows = _db_query("SELECT class_path FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;")
    instance = instance_rows[0]["class_path"]

    # 1. Idempotent schema_ddl.sql re-application against live Postgres
    ddl_bytes = DDL_SQL_PATH.read_bytes()
    docker_exec(
        f"{instance}_postgres",
        ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-U", "flock", "-d", "flock"],
        stdin_bytes=ddl_bytes,
    )

    # 2. Slim init.sql hygiene
    init_txt = INIT_SQL_PATH.read_text(encoding="utf-8")
    for required_tok in ("identity.user.principal_operator", "room.sanctuary.sanctuary", "identity.system.instance"):
        assert required_tok in init_txt, f"init.sql missing required seed node token {required_tok}"
    for forbidden_tok in (
        "COPY public.catalog_revisions ",
        "COPY public.artifacts ",
        "COPY public.workflow_runs ",
        "\\restrict ",
        "\\unrestrict ",
    ):
        assert forbidden_tok not in init_txt, f"init.sql must not contain {forbidden_tok!r}"

    init_nodes = _parse_init_catalog_rows()
    assert "identity.user.principal_operator" in init_nodes
    assert "room.sanctuary.sanctuary" in init_nodes
    assert "identity.system.instance" in init_nodes
    assert not any(v["kind"] == "context_anchor" for v in init_nodes.values())
    assert not any(cp.startswith("ident_edge_") or "ident_edge_" in cp for cp in init_nodes)
    assert not any(v["kind"] != "user" and cp.startswith("identity.user.") for cp, v in init_nodes.items())
    assert not any(v["kind"] == "user" and cp != "identity.user.principal_operator" and cp != "identity.user.operator" for cp, v in init_nodes.items())
    _, edge_lines = _extract_copy_block(init_txt, "public.catalog_edges")
    assert all("ident_edge_" not in ln and "context_anchor" not in ln for ln in edge_lines)

    # 3. .gitignore covers data/backups/ and flock.env.example removes FLOCK_PORTAL_PORT
    ig_proc = subprocess.run(
        ["git", "-c", f"safe.directory={REPO_ROOT}", "check-ignore", "-v", "data/backups/pre_deploy_test.sql.gz"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ig_proc.returncode == 0, f"data/backups/ not gitignored: {ig_proc.stdout} {ig_proc.stderr}"
    env_example = (REPO_ROOT / "flock.env.example").read_text(encoding="utf-8")
    assert "FLOCK_PORTAL_PORT" not in env_example

    # 4. Targeted reload plan unit checks
    edge_plan = _compute_reload_plan(["sdk/edge_gateway.py"], set(), instance)
    assert edge_plan["restart_containers"] == []
    assert edge_plan["launch_workflows"] == [
        {"workflow": "http.gateway.launch", "context": {"worker_class_path": "household.gateway"}},
        {"workflow": "http.gateway.launch", "context": {"worker_class_path": "http.portal"}},
        {"workflow": "legislation.portal.launch", "context": {}},
        {"workflow": "news.portal.launch", "context": {}},
    ]

    wf_plan = _compute_reload_plan(
        [
            "substrate/workflow/drivers/dag_engine_driver.py",
            "substrate/database/drivers/postgres_driver.py",
            "substrate/inference/drivers/vllm_driver.py",
            "substrate/postgres/init.sql",
            "substrate/ekv/redis.conf",
            "substrate/engine0/config.json",
            "substrate/engine1/config.json",
            "substrate/embed0/config.json",
        ],
        set(),
        instance,
    )
    assert wf_plan["restart_containers"] == [
        f"{instance}_database",
        f"{instance}_inference",
        f"{instance}_workflow",
    ]
    for protected in ("postgres", "ekv", "engine0", "engine1", "embed0"):
        assert f"{instance}_{protected}" not in wf_plan["restart_containers"]
    assert wf_plan["launch_workflows"] == []

    portal_plan = _compute_reload_plan(["domains/portal/www/js/modules/core_rooms_admin.js"], set(), instance)
    assert portal_plan == {"restart_containers": [], "launch_workflows": []}

    # 5. Live CLI deploy --dry-run --no-pull passes with 0 drift & healthy portals
    dep_proc = subprocess.run(
        [sys.executable, "cli/launcher.py", "deploy", "--dry-run", "--no-pull"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[✓] Deploy dry-run complete." in dep_proc.stdout
    assert '"to_insert": 0, "to_update": 0' in dep_proc.stdout


def test_p1_deploy_safe_preserves_instance_local_portal_host_and_auth_fields():
    import copy

    orig_portal_rows = _db_query(
        "SELECT class_path, description, data FROM public.catalog_nodes WHERE class_path = 'http.portal' LIMIT 1;"
    )
    assert len(orig_portal_rows) == 1
    orig_desc = str(orig_portal_rows[0]["description"] or "")
    orig_data = orig_portal_rows[0]["data"]
    if isinstance(orig_data, str):
        orig_data = json.loads(orig_data)

    orig_auth_rows = _db_query(
        "SELECT class_path, data FROM public.catalog_nodes WHERE class_path = 'identity.provider.oidc_default' LIMIT 1;"
    )
    assert len(orig_auth_rows) == 1
    orig_auth_data = orig_auth_rows[0]["data"]
    if isinstance(orig_auth_data, str):
        orig_auth_data = json.loads(orig_auth_data)

    try:
        # 1. http.portal: conflicting public_host/default_shell/default_theme/brand_accent produce 0 drift & are preserved
        exp = _trigger_live(
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": ["http"], "include_settings": False},
        )["output"]["result"]
        bundle = copy.deepcopy(exp)
        portal_node = next(n for n in bundle["nodes"] if n["class_path"] == "http.portal")
        portal_node["data"]["public_host"] = "drift.example.com"
        portal_node["data"]["default_shell"] = "workspace" if orig_data.get("default_shell") != "workspace" else "enterprise"
        portal_node["data"]["default_theme"] = "dark" if orig_data.get("default_theme") != "dark" else "light"
        portal_node["data"]["brand_accent"] = "indigo" if orig_data.get("brand_accent") != "indigo" else "teal"

        dry = _trigger_live(
            "system.package.import_bundle",
            {"bundle": bundle, "import_mode": "merge", "dry_run": True},
        )["output"]["result"]
        assert "http.portal" not in [u["class_path"] for u in dry["to_update"]], dry["to_update"]

        # Apply with a changed description -> description updates, instance-local fields stay intact
        portal_node["description"] = f"{orig_desc} [b11e2-check]"
        applied = _trigger_live(
            "system.package.import_bundle",
            {"bundle": bundle, "import_mode": "merge", "dry_run": False},
        )["output"]["result"]
        assert "http.portal" in [u["class_path"] for u in applied["updated"]], applied["updated"]
        after_rows = _db_query(
            "SELECT description, data FROM public.catalog_nodes WHERE class_path = 'http.portal' LIMIT 1;"
        )
        after_data = after_rows[0]["data"]
        if isinstance(after_data, str):
            after_data = json.loads(after_data)
        assert after_rows[0]["description"] == f"{orig_desc} [b11e2-check]"
        for k in ("public_host", "default_shell", "default_theme", "brand_accent"):
            if orig_data.get(k):
                assert after_data.get(k) == orig_data.get(k), f"{k} was overwritten: {after_data.get(k)} != {orig_data.get(k)}"

        # 2. Synthetic pkgtest worker: empty public_host fills once, then preserves on subsequent conflicting import
        inst_root = _db_query("SELECT class_path FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;")[0]["class_path"]
        w_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["pkgtest"],
            "include_settings": False,
            "nodes": [
                {
                    "class_path": "pkgtest",
                    "parent_class_path": inst_root,
                    "node_id": "dom_pkgtest",
                    "kind": "domain",
                    "domain": "pkgtest",
                    "tier": "primitive",
                    "title": "Package Test",
                    "description": "Temp domain",
                    "owner_principal_id": "principal_operator",
                    "enabled": True,
                    "is_locked": False,
                    "allowed_surfaces": [],
                    "input_schema": {},
                    "output_schema": {},
                    "data": {},
                },
                {
                    "class_path": "pkgtest.gw",
                    "parent_class_path": "pkgtest",
                    "node_id": "wrk_pkgtest_gw",
                    "kind": "worker",
                    "domain": "pkgtest",
                    "tier": "primitive",
                    "title": "Pkgtest Worker",
                    "description": "Temp worker",
                    "owner_principal_id": "principal_operator",
                    "enabled": True,
                    "is_locked": False,
                    "allowed_surfaces": [],
                    "input_schema": {},
                    "output_schema": {},
                    "data": {"public_host": ""},
                },
            ],
            "settings": [],
        }
        _trigger_live("system.package.import_bundle", {"bundle": w_bundle, "import_mode": "merge", "dry_run": False})

        # Fill empty public_host from bundle
        w_bundle_fill = copy.deepcopy(w_bundle)
        w_bundle_fill["nodes"][1]["data"]["public_host"] = "filled.example.com"
        _trigger_live("system.package.import_bundle", {"bundle": w_bundle_fill, "import_mode": "merge", "dry_run": False})
        filled_data = _db_query("SELECT data FROM public.catalog_nodes WHERE class_path = 'pkgtest.gw';")[0]["data"]
        if isinstance(filled_data, str):
            filled_data = json.loads(filled_data)
        assert filled_data["public_host"] == "filled.example.com"

        # Subsequent conflicting public_host -> 0 drift & preserved
        w_bundle_override = copy.deepcopy(w_bundle)
        w_bundle_override["nodes"][1]["data"]["public_host"] = "override.example.com"
        w_dry = _trigger_live("system.package.import_bundle", {"bundle": w_bundle_override, "import_mode": "merge", "dry_run": True})["output"]["result"]
        assert "pkgtest.gw" not in [u["class_path"] for u in w_dry["to_update"]], w_dry["to_update"]
        _trigger_live("system.package.import_bundle", {"bundle": w_bundle_override, "import_mode": "merge", "dry_run": False})
        kept_data = _db_query("SELECT data FROM public.catalog_nodes WHERE class_path = 'pkgtest.gw';")[0]["data"]
        if isinstance(kept_data, str):
            kept_data = json.loads(kept_data)
        assert kept_data["public_host"] == "filled.example.com"

        # 3. auth_providers seed-if-missing preserves redirect_base_url & unmapped_role_policy
        ap_exp = _trigger_live(
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": ["identity"], "include_settings": False},
        )["output"]["result"]
        ap_bundle = copy.deepcopy(ap_exp)
        if ap_bundle.get("auth_providers"):
            ap_node = next(a for a in ap_bundle["auth_providers"] if a["class_path"] == "identity.provider.oidc_default")
            ap_node["data"]["redirect_base_url"] = "https://evil.example.com"
            ap_node["data"]["unmapped_role_policy"] = "guest" if orig_auth_data.get("unmapped_role_policy") != "guest" else "deny"
            ap_res = _trigger_live(
                "system.package.import_bundle",
                {"bundle": ap_bundle, "import_mode": "merge", "dry_run": False},
            )["output"]["result"]
            assert "identity.provider.oidc_default" in ap_res["kept_auth_providers"], ap_res["kept_auth_providers"]
            after_auth = _db_query("SELECT data FROM public.catalog_nodes WHERE class_path = 'identity.provider.oidc_default';")[0]["data"]
            if isinstance(after_auth, str):
                after_auth = json.loads(after_auth)
            assert after_auth.get("redirect_base_url") == orig_auth_data.get("redirect_base_url")
            assert after_auth.get("unmapped_role_policy") == orig_auth_data.get("unmapped_role_policy")
    finally:
        _db_exec(
            "UPDATE public.catalog_nodes SET description = $1::text, data = $2::jsonb WHERE class_path = 'http.portal';",
            [orig_desc, json.dumps(orig_data)],
        )
        _db_exec("DELETE FROM public.catalog_nodes WHERE domain = 'pkgtest' AND kind <> 'domain';")
        _db_exec("DELETE FROM public.catalog_nodes WHERE class_path = 'pkgtest';")
        _db_exec("DELETE FROM public.catalog_revisions WHERE class_path = 'pkgtest' OR class_path LIKE 'pkgtest.%';")


def test_p1_clean_install_postgres_seed_mount_and_bootstrap(monkeypatch):
    import inspect
    import subprocess as _sp
    from cli import launcher as _launcher

    # 1. substrate/postgres/manifest.json mounts init.sql read-only into docker-entrypoint-initdb.d
    pg_manifest_path = REPO_ROOT / "substrate" / "postgres" / "manifest.json"
    pg_manifest = json.loads(pg_manifest_path.read_text(encoding="utf-8"))
    pg_manifest["_slug"] = "postgres"
    mounts = pg_manifest["runtime"]["mounts"]
    init_m = next((m for m in mounts if m["target"] == "/docker-entrypoint-initdb.d/01_init.sql"), None)
    data_m = next((m for m in mounts if m["target"] == "/var/lib/postgresql/data"), None)
    assert init_m is not None and init_m["mode"] == "ro" and init_m["source"].endswith("substrate/database/schema/init.sql")
    assert data_m is not None and data_m["mode"] == "rw" and data_m["source"].endswith("data/postgres")

    cmd, c_name, _ = _launcher._build_run_command("docker", "flockvdemo_net", pg_manifest)
    joined_cmd = " ".join(cmd)
    assert c_name.endswith("_postgres")
    assert ":/docker-entrypoint-initdb.d/01_init.sql:ro" in joined_cmd

    # 2. _wait_postgres_ready probes TCP (127.0.0.1:5432) so it never races docker-entrypoint-initdb.d
    wait_src = inspect.getsource(_launcher._wait_postgres_ready)
    assert "pg_isready -h 127.0.0.1 -p 5432" in wait_src
    assert "psql -h 127.0.0.1 -p 5432" in wait_src

    # 3. _ensure_postgres_catalog_seeded: no-op on populated DB, runs init.sql only on empty DB
    calls_pop = []
    def _fake_run_populated(argv, **kwargs):
        calls_pop.append(argv)
        return _sp.CompletedProcess(argv, 0, stdout="t\n", stderr="")
    monkeypatch.setattr(_launcher.subprocess, "run", _fake_run_populated)
    assert _launcher._ensure_postgres_catalog_seeded("docker", "flockvsbx_postgres", "flock", "flock") is False
    assert len(calls_pop) == 1 and "-f" not in calls_pop[0]

    calls_empty = []
    def _fake_run_empty(argv, **kwargs):
        calls_empty.append(argv)
        if "to_regclass" in " ".join(argv):
            return _sp.CompletedProcess(argv, 0, stdout="f\n", stderr="")
        return _sp.CompletedProcess(argv, 0, stdout="", stderr="")
    monkeypatch.setattr(_launcher.subprocess, "run", _fake_run_empty)
    assert _launcher._ensure_postgres_catalog_seeded("docker", "flockvdemo_postgres", "flock", "flock") is True
    assert len(calls_empty) == 2 and "-f" in calls_empty[1] and "/docker-entrypoint-initdb.d/01_init.sql" in calls_empty[1]

    # 4. build_reconcile_instance_node_sql validates inputs and guards no-op updates
    sql = _launcher.build_reconcile_instance_node_sql("flockvdemo", 20000)
    assert "v_new_cp text := 'flockvdemo'" in sql and "v_new_offset int := 20000" in sql
    assert "IF v_old_cp = v_new_cp AND v_cur_inst = v_new_cp AND v_cur_offset = v_new_offset::text THEN" in sql
    assert "UPDATE public.catalog_nodes" in sql and "catalog_edges" in sql and "catalog_revisions" in sql
    with pytest.raises(ValueError):
        _launcher.build_reconcile_instance_node_sql("bad-name; DROP", 20000)
    with pytest.raises(ValueError):
        _launcher.build_reconcile_instance_node_sql("flockvdemo", -1)
    with pytest.raises(ValueError):
        _launcher.build_reconcile_instance_node_sql("flockvdemo", True)  # type: ignore[arg-type]
