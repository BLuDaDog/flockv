# SPDX-License-Identifier: Apache-2.0
"""Batch 13B regression tests: declarative kind='report', CBAC discovery, Core ops reports & sealed-pack round-trip."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
from typing import Any

import pytest

import cli.release_deploy as rd
from sdk import pack_seal
from sdk.crypto_pqc import SUITE_MLDSA87, get_default_provider
from sdk.ipc.client import UdsClient


def _db_q(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    ipc_dir = rd._resolve_live_ipc_dir(os.environ.get("FLOCK_IPC_DIR", "/tmp/flock_ipc"))
    return asyncio.run(rd._uds_db_query(ipc_dir, sql, params))


def _pg_psql(sql: str) -> str:
    return rd.docker_exec(
        f"{os.environ['FLOCK_INSTANCE']}_postgres",
        ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock"],
        stdin_bytes=sql.encode("utf-8"),
    ).decode("utf-8", errors="replace").strip()


def _trigger_wf(
    tag: str,
    context: dict[str, Any],
    *,
    principal_id: str = "principal_operator",
    caller: str = "uds",
) -> dict[str, Any]:
    ipc_dir = rd._resolve_live_ipc_dir(os.environ.get("FLOCK_IPC_DIR", "/tmp/flock_ipc"))

    async def _run() -> dict[str, Any]:
        wf = UdsClient(os.path.join(ipc_dir, "workflow.sock"), timeout=60.0)
        try:
            res = await wf.call(
                "trigger_run",
                {
                    "tag_or_id": tag,
                    "context": context,
                    "caller": caller,
                    "principal_id": principal_id,
                    "sync": True,
                },
            )
        finally:
            await wf.close()
        if res.get("status") != "ok":
            raise RuntimeError(f"Workflow {tag} UDS call failed: {res}")
        data = res.get("data", res)
        if data.get("status") != "completed":
            raise RuntimeError(f"Workflow {tag} failed: {data.get('error') or data}")
        return data.get("output", {}).get("result")

    return asyncio.run(_run())


def test_b13b_catalog_kind_report_edges_and_template() -> None:
    # Constraint & managed kind check
    chk = _pg_psql(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = 'public.catalog_nodes'::regclass AND conname = 'catalog_nodes_kind_check';"
    )
    assert "'report'" in chk
    assert _pg_psql("SELECT public.fn_is_managed_catalog_node('demo.health', 'report', 'system', 'demo')::text;") == "true"
    assert _pg_psql("SELECT count(*)::text FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND prosecdef = true;") == "0"

    # Template & flat 3 Core reports
    r_rows = _db_q(
        "SELECT class_path, parent_class_path, domain, is_locked, enabled, data "
        "FROM public.catalog_nodes WHERE kind = 'report' ORDER BY class_path;"
    )
    by_cp = {r["class_path"]: r for r in r_rows}
    for expected in ("system.default.report", "workflow.execution_health", "cognition.token_usage", "tracker.issue_metrics"):
        assert expected in by_cp
    for core_rpt, dom in (
        ("workflow.execution_health", "workflow"),
        ("cognition.token_usage", "cognition"),
        ("tracker.issue_metrics", "tracker"),
    ):
        assert ".report." not in core_rpt
        assert by_cp[core_rpt]["parent_class_path"] == dom
        assert by_cp[core_rpt]["is_locked"] is True

    # Automatic calls_workflow edges from sync_catalog_edges_fn() section 3j
    edges = _db_q(
        "SELECT source_class_path, target_class_path, metadata FROM public.catalog_edges "
        "WHERE rel_type = 'calls_workflow' AND source_class_path = ANY($1::text[]) ORDER BY source_class_path;",
        [["workflow.execution_health", "cognition.token_usage", "tracker.issue_metrics"]],
    )
    e_map = {e["source_class_path"]: e["target_class_path"] for e in edges}
    assert e_map == {
        "workflow.execution_health": "workflow.report.execution_health",
        "cognition.token_usage": "cognition.report.token_usage",
        "tracker.issue_metrics": "tracker.report.issue_metrics",
    }

    # UI module nav & zero | default(...) in 4 new workflows
    ui_row = _db_q("SELECT data FROM public.catalog_nodes WHERE class_path = 'ui.system.reports';")[0]
    ui_data = ui_row["data"] if isinstance(ui_row["data"], dict) else json.loads(ui_row["data"])
    assert ui_data["nav"]["section"] == "knowledge"
    assert ui_data["nav"]["page_order"] == 15
    assert ui_data["nav"]["page_icon"] == "bar-chart-2"

    wf_rows = _db_q(
        "SELECT class_path, data FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);",
        [["system.report.list", "workflow.report.execution_health", "cognition.report.token_usage", "tracker.report.issue_metrics"]],
    )
    assert len(wf_rows) == 4
    for wf in wf_rows:
        raw = json.dumps(wf["data"])
        assert "| default(" not in raw and "|default(" not in raw


def test_b13b_report_list_rbac_and_core_report_execution() -> None:
    # Admin sees all 3 Core reports and never system.default.report
    admin_list = _trigger_wf("system.report.list", {})
    admin_cps = {r["class_path"] for r in admin_list["reports"]}
    assert {"workflow.execution_health", "cognition.token_usage", "tracker.issue_metrics"}.issubset(admin_cps)
    assert "system.default.report" not in admin_cps

    # Member sees tracker.issue_metrics ONLY (not admin-only workflow or cognition reports)
    mem_list = _trigger_wf("system.report.list", {}, principal_id="ident_edge_82fb8096", caller="edge")
    mem_cps = {r["class_path"] for r in mem_list["reports"]}
    assert "tracker.issue_metrics" in mem_cps
    assert "workflow.execution_health" not in mem_cps
    assert "cognition.token_usage" not in mem_cps

    # Guest denied on system.report.list
    with pytest.raises(Exception) as g_exc:
        _trigger_wf("system.report.list", {}, principal_id="ident_edge_3f9fada1", caller="edge")
    assert any(t in str(g_exc.value) for t in ("1003", "2000", "Forbidden", "denied"))

    # Execute all 3 Core reports as admin
    eh = _trigger_wf("workflow.report.execution_health", {"window": "7d", "status_filter": "all"})
    assert "total_runs" in eh["kpis"] and "p95_duration_ms" in eh["kpis"]
    assert isinstance(eh["series"]["daily_trend"], list)
    assert isinstance(eh["rows"], list)

    tu = _trigger_wf("cognition.report.token_usage", {"window": "all", "deployment": "all"})
    assert "total_tokens" in tu["kpis"] and "request_count" in tu["kpis"]
    assert isinstance(tu["series"]["by_engine"], list)
    assert isinstance(tu["rows"], list)

    im = _trigger_wf("tracker.report.issue_metrics", {"window": "all", "ticket_type": "all"}, principal_id="ident_edge_82fb8096", caller="edge")
    assert "total_tickets" in im["kpis"] and "open_tickets" in im["kpis"]
    assert isinstance(im["series"]["by_severity"], list)
    assert isinstance(im["rows"], list)

    # Member denied [1003] on admin-only reports even when holding workflow.cognition.*
    for restricted, ctx in (
        ("workflow.report.execution_health", {"window": "7d", "status_filter": "all"}),
        ("cognition.report.token_usage", {"window": "7d", "deployment": "all"}),
    ):
        with pytest.raises(Exception) as m_exc:
            _trigger_wf(restricted, ctx, principal_id="ident_edge_82fb8096", caller="edge")
        assert any(t in str(m_exc.value) for t in ("1003", "2000", "Forbidden", "denied"))

    # Fail-closed [1004] on invalid parameters
    with pytest.raises(Exception) as bad_exc:
        _trigger_wf("workflow.report.execution_health", {"window": "999y", "status_filter": "all"})
    assert "1004" in str(bad_exc.value) or "enum" in str(bad_exc.value).lower() or "schema" in str(bad_exc.value).lower()


def test_b13b_sealed_pack_report_roundtrip(tmp_path: Path) -> None:
    pack_id = "acme.reports_test"
    prov = get_default_provider()
    priv_der, pub_der = prov.generate_signing_keypair()
    trust_file = tmp_path / "pack_publishers.json"
    trust_file.write_text(
        json.dumps(
            {
                "publishers": [
                    {
                        "publisher_id": "acme-test",
                        "key_id": "k-rpt-1",
                        "suite": SUITE_MLDSA87,
                        "public_key_spki_b64": base64.b64encode(pub_der).decode("ascii"),
                        "allowed_prefixes": ["acme."],
                        "not_after": "2099-01-01T00:00:00Z",
                        "revoked": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    bundle = {
        "bundle_version": "2.0",
        "scope_mode": "domains",
        "domains": ["acme"],
        "include_settings": False,
        "nodes": [
            {
                "class_path": "acme",
                "parent_class_path": "$INSTANCE",
                "node_id": "dom_acme_rpt_test",
                "kind": "domain",
                "domain": "acme",
                "tier": "system",
                "title": "Acme Test Domain",
                "description": "Ephemeral sealed report test domain.",
                "owner_principal_id": "system",
                "enabled": True,
                "is_locked": True,
                "allowed_surfaces": [],
                "input_schema": {},
                "output_schema": {},
                "data": {},
            },
            {
                "class_path": "acme.health_wf",
                "parent_class_path": "acme",
                "node_id": "wf_acme_health_test",
                "kind": "workflow",
                "domain": "acme",
                "tier": "primitive",
                "title": "Acme Health Query",
                "description": "Ephemeral sealed report backing workflow.",
                "owner_principal_id": "system",
                "enabled": True,
                "is_locked": True,
                "allowed_surfaces": ["uds", "http", "edge"],
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
                "output_schema": {},
                "data": {"tag": "health_wf", "tier": "primitive", "steps": []},
            },
            {
                "class_path": "acme.health",
                "parent_class_path": "acme",
                "node_id": "rpt_acme_health_test",
                "kind": "report",
                "domain": "acme",
                "tier": "system",
                "title": "Acme Health Report",
                "description": "Ephemeral sealed declarative report.",
                "owner_principal_id": "system",
                "enabled": True,
                "is_locked": True,
                "allowed_surfaces": [],
                "input_schema": {},
                "output_schema": {},
                "data": {
                    "data_workflow": "acme.health_wf",
                    "required_cap": "workflow.acme.health_wf",
                    "default_role": "admin",
                    "parameters": [],
                    "layout": {"kpis": [], "charts": [], "table": {"rows_key": "rows", "columns": []}},
                    "export_formats": ["csv", "json"],
                },
            },
        ],
        "settings": [],
    }

    sealed = pack_seal.seal_bundle(
        bundle,
        pack_id=pack_id,
        publisher_id="acme-test",
        key_id="k-rpt-1",
        pack_version="1.0.0",
        pack_seq=1,
        private_key_pkcs8_der=priv_der,
    )
    ver = pack_seal.verify_sealed_bundle(sealed, trust_file_path=trust_file, use_cache=False)
    assert ver["pack_id"] == pack_id

    try:
        man_lit = json.dumps(ver["manifest_json"]).replace("'", "''")
        nodes_lit = json.dumps(ver["stamped_nodes"]).replace("'", "''")
        _pg_psql(
            f"SELECT public.fn_package_import_sealed_pack('{man_lit}'::jsonb, '{nodes_lit}'::jsonb, 1797000000.0);"
        )

        # Verify kind_rank ordering emitted calls_workflow edge for the sealed report on install
        edge_cnt = _pg_psql(
            "SELECT count(*)::text FROM public.catalog_edges "
            "WHERE source_class_path = 'acme.health' AND rel_type = 'calls_workflow' AND target_class_path = 'acme.health_wf';"
        )
        assert edge_cnt == "1"

        # Verify system.report.list surfaces it as sealed with pack_id
        admin_list = _trigger_wf("system.report.list", {})
        match = next((r for r in admin_list["reports"] if r["class_path"] == "acme.health"), None)
        assert match is not None
        assert match["is_sealed"] is True
        assert match["pack_id"] == pack_id
    finally:
        _pg_psql(f"SELECT public.fn_package_uninstall_pack('{pack_id}', 'test_b13b_cleanup');")
        assert _pg_psql("SELECT count(*)::text FROM public.pack_installs;") == "0"
        assert _pg_psql("SELECT count(*)::text FROM public.catalog_nodes WHERE domain = 'acme';") == "0"
