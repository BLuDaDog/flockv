#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 15B Verification Suite: Atomic Unsealed Domain Uninstall, Air-Gap Scrub & aiohttp 302 Hygiene."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import uuid
import warnings

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import release_deploy as rd
from sdk import edge_gateway
from sdk.exceptions import CapabilityDeniedException, FlockError, InvalidParamsError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or f"/tmp/{INSTANCE}_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")


def _run(coro):
    return asyncio.run(coro)


async def _db_call(action: str, query: str, params: list | None = None):
    c = UdsClient(DB_SOCK, timeout=15.0)
    try:
        return await c.call(action, {"query": query, "params": params or []})
    finally:
        await c.close()


async def _wf_call(action: str, params: dict):
    c = UdsClient(WF_SOCK, timeout=20.0)
    try:
        return await c.call(action, params)
    finally:
        await c.close()


def _unwrap_wf_res(res: dict):
    if res.get("status") == "error":
        raise FlockError(str(res.get("error") or res))
    data = res.get("data", res)
    if isinstance(data, dict) and data.get("status") == "failed":
        raise FlockError(str(data.get("error") or data))
    if isinstance(data, dict) and isinstance(data.get("output"), dict):
        out = data["output"]
        rc = ((out.get("run") or {}).get("context") or {}) if isinstance(out.get("run"), dict) else {}
        if isinstance(rc, dict) and "result" in rc:
            return rc["result"]
        return out
    return data


def test_b15b_uninstall_guards_rbac_and_zero_secdef():
    async def _go():
        secdef = await _db_call(
            "query_one",
            "SELECT count(*)::int AS cnt FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.prosecdef;",
        )
        assert secdef["data"]["cnt"] == 0

        # T1 & admin guards on driver helper
        drv = DagEngineDriver.__new__(DagEngineDriver)
        with pytest.raises(CapabilityDeniedException, match="1003"):
            await drv.uninstall_package_domain(
                domain="gameserver",
                confirm_domain="gameserver",
                purge_data_records=False,
                _t1_authorized=False,
                _caller_principal={"principal_id": "principal_operator", "role_id": "admin"},
            )
        for role in ("member", "guest"):
            with pytest.raises(CapabilityDeniedException, match="1003"):
                await drv.uninstall_package_domain(
                    domain="gameserver",
                    confirm_domain="gameserver",
                    purge_data_records=False,
                    _t1_authorized=True,
                    _caller_principal={"principal_id": f"test_{role}", "role_id": role},
                )

        # Workflow definition checks: locked, zero '| default'
        wf = await _db_call("query_one", "SELECT is_locked, data::text AS dtxt FROM public.catalog_nodes WHERE class_path = 'system.package.uninstall_domain';")
        assert wf["data"] and wf["data"]["is_locked"] is True
        dtxt = wf["data"]["dtxt"] if isinstance(wf["data"]["dtxt"], str) else json.dumps(wf["data"]["dtxt"])
        assert "| default" not in dtxt and "|default" not in dtxt

        # Core-14 rejection [1005], validation errors [1004]
        for core_dom in ("system", "identity", "room"):
            with pytest.raises(FlockError, match="1005"):
                _unwrap_wf_res(await _wf_call("trigger_run", {
                    "tag_or_id": "system.package.uninstall_domain",
                    "context": {"domain": core_dom, "confirm_domain": core_dom, "purge_data_records": False},
                }))
        for bad_ctx in (
            {"domain": "nonexistent_b15b", "confirm_domain": "other", "purge_data_records": False},
            {"domain": "nonexistent_b15b", "confirm_domain": "nonexistent_b15b", "purge_data_records": "false"},
            {"domain": "nonexistent_b15b_missing", "confirm_domain": "nonexistent_b15b_missing", "purge_data_records": False},
        ):
            with pytest.raises(FlockError, match="1004"):
                _unwrap_wf_res(await _wf_call("trigger_run", {
                    "tag_or_id": "system.package.uninstall_domain",
                    "context": bad_ctx,
                }))

    _run(_go())


def test_b15b_atomic_unsealed_uninstall_with_and_without_records():
    tag = uuid.uuid4().hex[:8]
    dom = f"b15b_ephem_{tag}"
    dom_empty = f"b15b_empty_{tag}"
    rec1 = f"rec_b15b_1_{tag}"
    rec2 = f"rec_b15b_2_{tag}"
    ext_child = f"system.b15b_ext_child_{tag}"

    async def _seed_dom(dslug: str, with_worker: bool = True):
        nodes = [
            (dslug, "flockvsbx", f"dom_{dslug}", "domain", dslug, "system", dslug, "ephemeral domain", "{}"),
            (f"{dslug}.item", dslug, f"ent_{dslug}_item", "entity", dslug, "system", "Item", "ephemeral entity", "{}"),
            (f"{dslug}.hello", dslug, f"wf_{dslug}_hello", "workflow", dslug, "user", "Hello", "ephemeral wf", json.dumps({"steps": [{"id": "s1", "type": "transform", "mapping": {"ok": True}}]})),
        ]
        if with_worker:
            nodes.append((f"{dslug}.portal", dslug, f"wrk_{dslug}_portal", "worker", dslug, "system", "Portal", "ephemeral worker", "{}"))
        for cp, parent, nid, kind, domain, tier, title, desc, data_j in nodes:
            await _db_call(
                "execute",
                "INSERT INTO public.catalog_nodes ("
                "  class_path, parent_class_path, node_id, kind, domain, tier, title, description,"
                "  owner_principal_id, version_num, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data, created_at, updated_at"
                ") VALUES ($1::text, $2::text, $3::text, $4::text, $5::text, $6::text, $7::text, $8::text,"
                "  'principal_operator', 1, true, false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, $9::jsonb, 1, 1);",
                [cp, parent, nid, kind, domain, tier, title, desc, data_j],
            )

    async def _go():
        try:
            # Resolve live instance root class_path
            root_r = await _db_call("query_one", "SELECT class_path FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;")
            inst_cp = root_r["data"]["class_path"]

            await _seed_dom(dom, with_worker=True)
            await _db_call("execute", "UPDATE public.catalog_nodes SET parent_class_path = $1::text WHERE class_path = $2::text;", [inst_cp, dom])
            await _seed_dom(dom_empty, with_worker=False)
            await _db_call("execute", "UPDATE public.catalog_nodes SET parent_class_path = $1::text WHERE class_path = $2::text;", [inst_cp, dom_empty])

            # Insert 2 data_records + 1 data_edges link for dom
            await _db_call(
                "execute",
                "INSERT INTO public.data_records (record_id, class_path, domain, owner_principal_id, data) "
                "VALUES ($1::text, $3::text, $4::text, 'principal_operator', '{\"n\":1}'::jsonb), "
                "       ($2::text, $3::text, $4::text, 'principal_operator', '{\"n\":2}'::jsonb);",
                [rec1, rec2, f"{dom}.item", dom],
            )
            await _db_call(
                "execute",
                "INSERT INTO public.data_edges (edge_id, source_record_id, relation_type, target_record_id, domain, owner_principal_id) "
                "VALUES ($1::text, $2::text, 'relates_to', $3::text, $4::text, 'principal_operator');",
                [f"edge_b15b_{tag}", rec1, rec2, dom],
            )

            # Inventory reports data_record_count & worker_count
            inv = _unwrap_wf_res(await _wf_call("trigger_run", {"tag_or_id": "system.package.list_installed", "context": {}}))
            row_dom = next((d for d in inv["unsealed_domains"] if d["domain"] == dom), None)
            assert row_dom is not None
            assert row_dom["data_record_count"] == 2
            assert row_dom["worker_count"] == 1

            reg = _unwrap_wf_res(await _wf_call("trigger_run", {"tag_or_id": "system.package.registry_index", "context": {}}))
            reg_meta = reg["installed_unsealed_meta"]
            assert reg_meta[dom]["data_record_count"] == 2 and reg_meta[dom]["worker_count"] == 1

            # Cross-domain external child blocks uninstall [1005]
            await _db_call(
                "execute",
                "INSERT INTO public.catalog_nodes ("
                "  class_path, parent_class_path, node_id, kind, domain, tier, title, description,"
                "  owner_principal_id, version_num, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data, created_at, updated_at"
                ") VALUES ($1::text, $2::text, $3::text, 'class', 'system', 'system', 'ext', 'ext',"
                "  'principal_operator', 1, true, false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, '{}'::jsonb, 1, 1);",
                [ext_child, dom, f"ext_{tag}"],
            )
            with pytest.raises(FlockError, match="1005"):
                _unwrap_wf_res(await _wf_call("trigger_run", {
                    "tag_or_id": "system.package.uninstall_domain",
                    "context": {"domain": dom, "confirm_domain": dom, "purge_data_records": True},
                }))
            await _db_call("execute", "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", [ext_child])

            # Q1=A: purge_data_records=False fails closed [1005] with exact count & leaves ALL nodes + records intact
            with pytest.raises(FlockError, match=r"1005.*2 saved data_records"):
                _unwrap_wf_res(await _wf_call("trigger_run", {
                    "tag_or_id": "system.package.uninstall_domain",
                    "context": {"domain": dom, "confirm_domain": dom, "purge_data_records": False},
                }))
            still_n = await _db_call("query_one", "SELECT count(*)::int AS cnt FROM public.catalog_nodes WHERE domain = $1::text;", [dom])
            still_r = await _db_call("query_one", "SELECT count(*)::int AS cnt FROM public.data_records WHERE domain = $1::text;", [dom])
            assert still_n["data"]["cnt"] == 4 and still_r["data"]["cnt"] == 2

            # purge_data_records=True atomically deletes nodes + records + data_edges + logs PACK_DOMAIN_UNINSTALLED
            out = _unwrap_wf_res(await _wf_call("trigger_run", {
                "tag_or_id": "system.package.uninstall_domain",
                "context": {"domain": dom, "confirm_domain": dom, "purge_data_records": True},
            }))
            assert out["status"] == "uninstalled"
            assert out["domain"] == dom
            assert out["removed_nodes"] == 4
            assert out["removed_data_records"] == 2
            assert out["running_workers"] == [f"{dom}.portal"]
            assert f"{dom}.portal" in out["running_workers_notice"]
            assert dom in out["disk_files_notice"]

            gone_n = await _db_call("query_one", "SELECT count(*)::int AS cnt FROM public.catalog_nodes WHERE domain = $1::text;", [dom])
            gone_r = await _db_call("query_one", "SELECT count(*)::int AS cnt FROM public.data_records WHERE domain = $1::text;", [dom])
            assert gone_n["data"]["cnt"] == 0 and gone_r["data"]["cnt"] == 0

            aud = await _db_call("query_one", "SELECT action, payload::text AS ptxt FROM public.audit_ledger WHERE resource = $1::text AND action = 'PACK_DOMAIN_UNINSTALLED';", [dom])
            assert aud["data"] is not None

            # 0-record domain succeeds cleanly with purge_data_records=False
            out2 = _unwrap_wf_res(await _wf_call("trigger_run", {
                "tag_or_id": "system.package.uninstall_domain",
                "context": {"domain": dom_empty, "confirm_domain": dom_empty, "purge_data_records": False},
            }))
            assert out2["status"] == "uninstalled" and out2["removed_nodes"] == 3 and out2["removed_data_records"] == 0
            assert out2["running_workers_notice"] == ""
        finally:
            await _db_call("execute", "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", [ext_child])
            await _db_call("execute", "DELETE FROM public.data_records WHERE domain = ANY($1::text[]);", [[dom, dom_empty]])
            await _db_call("execute", "DELETE FROM public.catalog_nodes WHERE domain = ANY($1::text[]);", [[dom, dom_empty]])
            await _db_call("execute", "DELETE FROM public.audit_ledger WHERE resource = ANY($1::text[]) AND action = 'PACK_DOMAIN_UNINSTALLED';", [[dom, dom_empty]])

    _run(_go())


def test_b15b_release_scrub_and_no_aiohttp_redirect_warning(monkeypatch):
    # 1. PORTABLE_STRING_SETTINGS sets community default for system.pack_registry_url
    expected_reg = rd.DEFAULT_PACK_REGISTRY_URL
    assert rd.PORTABLE_STRING_SETTINGS.get("system.pack_registry_url") == expected_reg

    # 2. release_bundle.json & init.sql carry default community system.pack_registry_url
    bundle = json.loads((REPO_ROOT / "substrate/database/release_bundle.json").read_text(encoding="utf-8"))
    reg_s = [s for s in bundle.get("settings", []) if s.get("class_path") == "system.pack_registry_url"]
    assert len(reg_s) == 1 and reg_s[0]["data"]["value"] == expected_reg
    init_txt = (REPO_ROOT / "substrate/database/schema/init.sql").read_text(encoding="utf-8")
    init_reg_lines = [ln for ln in init_txt.splitlines() if ln.startswith("system.pack_registry_url\t")]
    assert len(init_reg_lines) == 1 and f'"value": "{expected_reg}"' in init_reg_lines[0]

    # 3. edge_gateway 302 redirects emit zero aiohttp HTTPException deprecation warnings
    async def _go():
        async def _fake_req():
            return None

        async def _fake_pub(payload, timeout_sec=15.0):
            if payload.get("type") == "oidc_login":
                return {"status": "ok", "http_status": 302, "location": "https://idp.example/auth", "set_tx_cookie": "tx1"}
            return {"status": "error", "http_status": 403, "error": "expired", "redirect_error_code": "invite_expired", "clear_tx_cookie": True}

        monkeypatch.setattr(edge_gateway, "_require_oidc_enabled_on_worker", _fake_req)
        monkeypatch.setattr(edge_gateway, "_publish_and_await_ingress", _fake_pub)
        monkeypatch.setattr(edge_gateway, "_check_rate_limit", lambda *a, **k: True)

        app = web.Application()
        app.router.add_get("/auth/oidc/login", edge_gateway.handle_oidc_login)
        app.router.add_get("/auth/oidc/callback", edge_gateway.handle_oidc_callback)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            async with TestClient(TestServer(app)) as cli:
                r1 = await cli.get("/auth/oidc/login", allow_redirects=False)
                assert r1.status == 302 and r1.headers["Location"] == "https://idp.example/auth"
                r2 = await cli.get("/auth/oidc/callback?state=s&code=c", headers={"Accept": "text/html"}, allow_redirects=False)
                assert r2.status == 302 and r2.headers["Location"] == "/?auth_error=invite_expired"
        bad = [w for w in caught if "returning HTTPException" in str(w.message)]
        assert bad == [], f"Unexpected aiohttp DeprecationWarning: {bad}"

    _run(_go())
