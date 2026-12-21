#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 10A Verification Suite: Enterprise Business Portal Shell, Design Tokens, DB UI Prefs & RBAC Nav."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import uuid
from typing import Any

import aiohttp
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sdk.exceptions import FlockError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.oidc_auth import OidcAuthEngine, OidcAuthError
from tests.test_batch9b_oidc_and_sessions import _FakeDriver

INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
PORT_OFFSET = int(os.environ.get("FLOCK_PORT_OFFSET") or "10000")
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or f"/tmp/{INSTANCE}_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")
PORTAL_HTTP_URL = f"http://127.0.0.1:{8085 + PORT_OFFSET}"


async def _db_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cli = UdsClient(DB_SOCK, timeout=15.0)
    try:
        res = await cli.call("query", {"query": sql, "params": params or []})
        assert res.get("status") != "error", f"DB query error: {res}"
        return list(res.get("data") or [])
    finally:
        await cli.close()


async def _db_exec(sql: str, params: list[Any] | None = None) -> None:
    cli = UdsClient(DB_SOCK, timeout=15.0)
    try:
        res = await cli.call("execute", {"query": sql, "params": params or []})
        assert res.get("status") != "error", f"DB exec error: {res}"
    finally:
        await cli.close()


async def _trigger_wf(
    tag_or_id: str,
    context: dict[str, Any],
    *,
    principal_id: str = "principal_operator",
    role_id: str = "admin",
    caller: str = "http",
) -> Any:
    cli = UdsClient(WF_SOCK, timeout=30.0)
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
                    "origin_surface": caller,
                    "hop_surface": caller,
                },
                "sync": True,
            },
        )
    finally:
        await cli.close()


async def _assert_wf_failed_async(coro_fn, expected_code: str) -> None:
    try:
        res = await coro_fn()
    except FlockError as exc:
        assert expected_code in str(exc), f"Expected [{expected_code}], got {exc}"
        return
    data = res.get("data") if isinstance(res, dict) and isinstance(res.get("data"), dict) else {}
    err_msg = str((res or {}).get("error") or data.get("error") or data.get("error_message") or "")
    is_fail = (res or {}).get("status") in ("error", "failed") or data.get("status") in ("error", "failed")
    assert is_fail, f"Expected workflow failure [{expected_code}], got {res}"
    assert expected_code in err_msg, f"Expected [{expected_code}] in error '{err_msg}' (full: {res})"


def _assert_wf_failed(coro_fn, expected_code: str) -> None:
    asyncio.run(_assert_wf_failed_async(coro_fn, expected_code))


# ─────────────────────────────────────────────────────────────────────────────
# 1. Offline Unit Tests (oidc_auth unmapped_role_policy='guest' & Portal Config)
# ─────────────────────────────────────────────────────────────────────────────


def test_offline_oidc_unmapped_guest_and_portal_gateway_config() -> None:
    async def _run() -> None:
        drv = _FakeDriver()
        eng = OidcAuthEngine(drv)

        # 'guest' is valid in unmapped_role_policy and resolves unmapped logins to 'guest'
        drv.provider["data"]["unmapped_role_policy"] = "guest"
        cfg_guest = await eng.load_auth_runtime_config()
        assert cfg_guest.unmapped_role_policy == "guest"
        assert eng._resolve_role_from_claims({"groups": ["Unknown-Group"]}, cfg_guest) == "guest"

        # 'admin' MUST still be rejected [1004]
        drv.provider["data"]["unmapped_role_policy"] = "admin"
        with pytest.raises(OidcAuthError, match=r"\[1004\]"):
            await eng.load_auth_runtime_config()

        # Portal gateway config emits default_shell / default_theme / brand_accent cleanly
        drv.provider["data"]["unmapped_role_policy"] = "deny"
        orig_query = drv._query_database

        async def _patched_query(sql: str, params: list[Any]) -> Any:
            if "kind = 'worker'" in sql:
                return {
                    "data": {
                        "port": 8085,
                        "public_host": "flockv.com",
                        "default_shell": "enterprise",
                        "default_theme": "dark",
                        "brand_accent": "indigo",
                    }
                }
            return await orig_query(sql, params)

        drv._query_database = _patched_query  # type: ignore[method-assign]
        gw_cfg = await eng.compute_gateway_auth_config("http.portal", enable_oidc_auth=True)
        assert gw_cfg["default_shell"] == "enterprise"
        assert gw_cfg["default_theme"] == "dark"
        assert gw_cfg["brand_accent"] == "indigo"

        sess_unauth = await eng.handle_oidc_session({"session_cookie": "", "client_ip": "127.0.0.1"})
        assert sess_unauth["authenticated"] is False
        assert sess_unauth["default_shell"] == "enterprise"
        assert sess_unauth["default_theme"] == "dark"
        assert sess_unauth["brand_accent"] == "indigo"

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 2. Live Catalog & Schema Checks
# ─────────────────────────────────────────────────────────────────────────────


def test_live_catalog_portal_config_nav_and_save_preferences() -> None:
    async def _run() -> None:
        # 1) Zero orphan 'portal' domain/settings (Q1=A)
        orphan = await _db_query(
            "SELECT class_path FROM public.catalog_nodes WHERE domain = 'portal' OR class_path LIKE 'portal.%';"
        )
        assert orphan == [], f"Unexpected orphan portal catalog rows: {orphan}"

        # 2) http.portal worker has explicit shell/theme/accent config
        portal_rows = await _db_query(
            "SELECT data FROM public.catalog_nodes WHERE class_path = 'http.portal' AND kind = 'worker' LIMIT 1;"
        )
        assert len(portal_rows) == 1
        pdata = portal_rows[0]["data"]
        if isinstance(pdata, str):
            pdata = json.loads(pdata)
        assert pdata.get("default_shell") in ("workspace", "enterprise")
        assert pdata.get("default_theme") in ("light", "dark")
        assert pdata.get("brand_accent") in ("teal", "blue", "indigo", "emerald")

        # 3) All 37 enabled ui_modules have declarative data.nav metadata
        mods = await _db_query(
            "SELECT class_path, data->'nav' AS nav FROM public.catalog_nodes "
            "WHERE kind = 'ui_module' AND enabled = true AND class_path != 'system.default.ui_module';"
        )
        assert len(mods) >= 37
        for row in mods:
            nav = row["nav"]
            if isinstance(nav, str):
                nav = json.loads(nav)
            assert isinstance(nav, dict), f"{row['class_path']} missing data.nav object"
            for req in ("section", "section_label", "section_order", "page", "page_label", "page_icon", "page_order", "layout", "role"):
                assert req in nav and nav[req] not in (None, ""), f"{row['class_path']} data.nav missing '{req}'"

        # 4) identity.public.save_preferences contract (locked, guest default_role, zero | default(...))
        wf_rows = await _db_query(
            "SELECT is_locked, allowed_surfaces, data::text AS data_txt "
            "FROM public.catalog_nodes WHERE class_path = 'identity.public.save_preferences' AND kind = 'workflow';"
        )
        assert len(wf_rows) == 1
        assert wf_rows[0]["is_locked"] is True
        assert set(wf_rows[0]["allowed_surfaces"]) >= {"uds", "http", "edge"}
        raw_wf = wf_rows[0]["data_txt"]
        wf_txt = raw_wf if isinstance(raw_wf, str) else json.dumps(raw_wf)
        assert "| default(" not in wf_txt and "|default(" not in wf_txt
        wf_data = raw_wf if isinstance(raw_wf, dict) else json.loads(raw_wf)
        assert wf_data.get("default_role") == "guest"
        auth_step = next(s for s in wf_data["steps"] if s["id"] == "guard_authenticated")
        assert "'guest'" in auth_step["expression"] and "'ident_guest'" in auth_step["expression"]

        # 5) Role ACLs on guest & member
        roles = await _db_query(
            "SELECT class_path, data->'capabilities' AS caps FROM public.catalog_nodes "
            "WHERE class_path IN ('identity.role.guest', 'identity.role.member');"
        )
        by_role = {r["class_path"]: json.loads(r["caps"]) if isinstance(r["caps"], str) else list(r["caps"]) for r in roles}
        assert "workflow.identity.public.save_preferences" in by_role["identity.role.guest"]
        assert "dispatch:workflow:trigger:identity.public.save_preferences" in by_role["identity.role.guest"]
        assert "dispatch:workflow:trigger:identity.public.save_preferences" in by_role["identity.role.member"]

    asyncio.run(_run())


# ─────────────────────────────────────────────────────────────────────────────
# 3. Live Workflow Tests: save_preferences, save_identity Protection & bootstrap
# ─────────────────────────────────────────────────────────────────────────────


def test_live_save_preferences_and_bootstrap_workspace() -> None:
    test_pid = f"ident_test_b10a_{uuid.uuid4().hex[:8]}"
    test_guest_pid = f"ident_test_b10a_guest_{uuid.uuid4().hex[:8]}"
    test_mod_cp = f"ui.system.test_b10a_{uuid.uuid4().hex[:8]}"

    async def _run() -> None:
        # Provision temporary member user, persisted guest-role user, & disabled ui_module
        await _trigger_wf(
            "identity.primitive.save_identity",
            {
                "target_principal_id": test_pid,
                "display_name": "Batch10A Test User",
                "identity_type": "user",
                "target_role": "member",
                "metadata": {"avatar_icon": "👤", "tagline": "QA"},
            },
        )
        await _trigger_wf(
            "identity.primitive.save_identity",
            {
                "target_principal_id": test_guest_pid,
                "display_name": "Batch10A Guest User",
                "identity_type": "user",
                "target_role": "guest",
                "metadata": {"avatar_icon": "👤", "tagline": "Guest QA"},
            },
        )
        await _db_exec(
            """
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled,
                is_locked, allowed_surfaces, input_schema, output_schema, data,
                created_at, updated_at
            ) VALUES (
                $1::text, 'system', $2::text, 'ui_module', 'system', 'system',
                'Disabled Test Module', 'Batch 10A test', 'principal_operator', 1, false,
                false, ARRAY['edge']::text[], '{}'::jsonb, '{}'::jsonb,
                '{"category":"System","icon":"box","order_idx":999,"required_cap":"ui.system.logs","default_slot":"center"}'::jsonb,
                1, 1
            );
            """,
            [test_mod_cp, f"ui_test_{uuid.uuid4().hex[:8]}"],
        )

        # A. Save UI preferences as member user
        save_res = await _trigger_wf(
            "identity.public.save_preferences",
            {"theme": "dark", "sidebar_collapsed": True},
            principal_id=test_pid,
            role_id="member",
        )
        assert save_res.get("status") != "error", f"save_preferences failed: {save_res}"
        save_inner = save_res.get("data") or {}
        assert save_inner.get("status") == "completed", f"Unexpected save_preferences status: {save_res}"
        res_data = save_inner.get("output") or save_inner.get("result") or {}
        assert res_data.get("saved") is True
        assert res_data.get("principal_id") == test_pid
        prefs = res_data.get("ui_prefs")
        if isinstance(prefs, str):
            prefs = json.loads(prefs)
        assert prefs["theme"] == "dark"
        assert prefs["sidebar_collapsed"] is True

        # B. bootstrap_workspace as member reflects ui_prefs, portal_config, nav, and hides disabled ui_module
        boot_member = await _trigger_wf(
            "system.public.bootstrap_workspace",
            {},
            principal_id=test_pid,
            role_id="member",
        )
        bm_data = boot_member.get("data") or {}
        assert bm_data.get("status") == "completed", f"bootstrap_workspace failed: {boot_member}"
        bm = (bm_data.get("output") or {}).get("result") or bm_data.get("result") or {}
        assert bm.get("surface") in ("uds", "http", "edge"), f"Missing bootstrap surface: {bm.get('surface')}"
        p_cfg = bm.get("portal_config")
        assert isinstance(p_cfg, list) and len(p_cfg) == 1
        assert p_cfg[0]["default_theme"] in ("light", "dark")
        assert p_cfg[0]["brand_accent"] in ("teal", "blue", "indigo", "emerald")
        caller = bm.get("caller_identity")
        assert isinstance(caller, list) and len(caller) == 1
        c_prefs = caller[0].get("ui_prefs")
        if isinstance(c_prefs, str):
            c_prefs = json.loads(c_prefs)
        assert c_prefs["theme"] == "dark" and c_prefs["sidebar_collapsed"] is True
        member_mod_cps = {m["class_path"] for m in (bm.get("ui_modules") or [])}
        assert test_mod_cp not in member_mod_cps
        sample_room_mod = next(m for m in bm["ui_modules"] if m["class_path"] == "ui.room.list")
        assert sample_room_mod["domain"] == "room"
        assert isinstance(sample_room_mod["order_idx"], int)
        assert sample_room_mod["nav"] is not None

        # C. bootstrap_workspace as admin MUST see disabled ui_module for ui.system.ui_control_panel
        boot_admin = await _trigger_wf(
            "system.public.bootstrap_workspace",
            {},
            principal_id="principal_operator",
            role_id="admin",
        )
        ba_data = boot_admin.get("data") or {}
        ba = (ba_data.get("output") or {}).get("result") or ba_data.get("result") or {}
        assert ba.get("surface") in ("uds", "http", "edge"), f"Missing admin bootstrap surface: {ba.get('surface')}"
        admin_mod_cps = {m["class_path"] for m in (ba.get("ui_modules") or [])}
        assert test_mod_cp in admin_mod_cps

        # D. Self-service identity.primitive.save_identity preserves existing ui_prefs & blocks tampering
        self_ok = await _trigger_wf(
            "identity.primitive.save_identity",
            {
                "target_principal_id": test_pid,
                "display_name": "Batch10A Updated",
                "identity_type": "user",
                "target_role": "member",
                "metadata": {"avatar_icon": "🙂", "tagline": "Updated"},
            },
            principal_id=test_pid,
            role_id="member",
        )
        assert self_ok.get("status") != "error", f"self save_identity failed: {self_ok}"
        row_after = await _db_query(
            "SELECT data->'ui_prefs' AS ui_prefs FROM public.catalog_nodes WHERE node_id = $1::text LIMIT 1;",
            [test_pid],
        )
        after_prefs = row_after[0]["ui_prefs"]
        if isinstance(after_prefs, str):
            after_prefs = json.loads(after_prefs)
        assert after_prefs["theme"] == "dark" and after_prefs["sidebar_collapsed"] is True

        # Persisted guest-role user CAN save preferences (validates identity.role.guest ACLs)
        guest_ok = await _trigger_wf(
            "identity.public.save_preferences",
            {"theme": "light", "sidebar_collapsed": True},
            principal_id=test_guest_pid,
            role_id="guest",
        )
        assert guest_ok.get("status") != "error", f"persisted guest save_preferences failed: {guest_ok}"
        g_out = (guest_ok.get("data") or {}).get("output") or {}
        assert g_out.get("saved") is True and g_out.get("principal_id") == test_guest_pid

        # Tampering with ui_prefs via save_identity must fail [1003]
        await _assert_wf_failed_async(
            lambda: _trigger_wf(
                "identity.primitive.save_identity",
                {
                    "target_principal_id": test_pid,
                    "display_name": "Batch10A Updated",
                    "identity_type": "user",
                    "target_role": "member",
                    "metadata": {"ui_prefs": {"theme": "light", "sidebar_collapsed": False}},
                },
                principal_id=test_pid,
                role_id="member",
            ),
            "1003",
        )

    try:
        asyncio.run(_run())
    finally:
        async def _cleanup() -> None:
            await _db_exec(
                "DELETE FROM public.catalog_nodes WHERE node_id IN ($1::text, $2::text) OR class_path = $3::text;",
                [test_pid, test_guest_pid, test_mod_cp],
            )
        asyncio.run(_cleanup())
        orphan_ui = asyncio.run(_db_query(
            "SELECT count(*)::int AS cnt FROM public.catalog_nodes WHERE class_path IN ('ui', 'ui.system') OR domain = 'ui';"
        ))
        assert orphan_ui == [{"cnt": 0}], f"Orphan ui/ui.system rows detected: {orphan_ui}"

    # E. Fail-closed rejections outside cleanup
    _assert_wf_failed(
        lambda: _trigger_wf("identity.public.save_preferences", {"theme": "neon", "sidebar_collapsed": True}),
        "1004",
    )
    _assert_wf_failed(
        lambda: _trigger_wf("identity.public.save_preferences", {"theme": "light", "sidebar_collapsed": "yes"}),
        "1004",
    )
    _assert_wf_failed(
        lambda: _trigger_wf("identity.public.save_preferences", {"theme": "light"}),
        "1004",
    )

    # Synthetic unpersisted 'ident_guest' must be rejected cleanly (never mutating any catalog row)
    async def _check_synthetic_guest_denied() -> None:
        try:
            res = await _trigger_wf(
                "identity.public.save_preferences",
                {"theme": "dark", "sidebar_collapsed": False},
                principal_id="ident_guest",
                role_id="guest",
            )
        except FlockError as exc:
            assert "1003" in str(exc) or "does not exist" in str(exc) or "denied" in str(exc).lower()
            return
        data = res.get("data") if isinstance(res, dict) and isinstance(res.get("data"), dict) else {}
        err_msg = str((res or {}).get("error") or data.get("error") or "")
        is_fail = (res or {}).get("status") in ("error", "failed") or data.get("status") in ("error", "failed")
        assert is_fail, f"Expected synthetic guest rejection, got {res}"
        assert "1003" in err_msg or "does not exist" in err_msg or "denied" in err_msg.lower()

    asyncio.run(_check_synthetic_guest_denied())

    # Verify Jinja guard_authenticated explicitly rejects synthetic 'guest' and 'ident_guest'
    import jinja2
    async def _check_jinja_guard() -> None:
        rows = await _db_query(
            "SELECT data FROM public.catalog_nodes WHERE class_path = 'identity.public.save_preferences' LIMIT 1;"
        )
        wf_data = rows[0]["data"]
        if isinstance(wf_data, str):
            wf_data = json.loads(wf_data)
        expr = next(s["expression"] for s in wf_data["steps"] if s["id"] == "guard_authenticated")
        env = jinja2.Environment()
        raw_expr = expr.strip()[2:-2].strip()
        tpl = env.compile_expression(raw_expr)
        assert tpl(run={"principal": {"principal_id": "guest"}}) is False
        assert tpl(run={"principal": {"principal_id": "ident_guest"}}) is False
        assert tpl(run={"principal": {"principal_id": "  "}}) is False
        assert tpl(run={"principal": {"principal_id": "ident_member_123"}}) is True

    asyncio.run(_check_jinja_guard())


# ─────────────────────────────────────────────────────────────────────────────
# 4. Live HTTP Gateway Routing & Static Asset Smoke Test
# ─────────────────────────────────────────────────────────────────────────────


def test_live_http_portal_shells_and_assets() -> None:
    async def _run() -> None:
        portal_rows = await _db_query(
            "SELECT data->>'default_shell' AS default_shell FROM public.catalog_nodes WHERE class_path = 'http.portal' AND kind = 'worker' LIMIT 1;"
        )
        default_shell = (portal_rows[0].get("default_shell") if portal_rows else "") or "workspace"
        root_boot = "enterprise_boot.js" if default_shell == "enterprise" else "portal_boot.js"
        async with aiohttp.ClientSession() as sess:
            for path, needle in (
                ("/enterprise.html", "enterprise_boot.js"),
                ("/workspace.html", "portal_boot.js"),
                ("/index.html", "portal_boot.js"),
                ("/", root_boot),
                ("/css/portal_tokens.css", "--bg-main"),
                ("/css/enterprise_shell.css", ".ent-sidebar"),
                ("/js/svg_icons.js", "createSvgIcon"),
                ("/js/theme_init.js", "flock_ent_theme"),
                ("/favicon.svg", "#0f766e"),
            ):
                async with sess.get(f"{PORTAL_HTTP_URL}{path}", timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    assert resp.status == 200, f"GET {path} returned HTTP {resp.status}"
                    assert "Content-Security-Policy" in resp.headers
                    body = await resp.text()
                    assert needle in body, f"GET {path} missing expected content '{needle}'"
                    if path == "/favicon.svg":
                        assert "image/svg+xml" in resp.headers.get("Content-Type", "")
                        assert body.count("<path") == 4
                    if path in ("/enterprise.html", "/workspace.html"):
                        assert "/favicon.svg?v=1796500047" in body
                    if path == "/enterprise.html":
                        assert "My Profile" in body
                        assert "CNSA 2.0 SSO" not in body

    asyncio.run(_run())


def test_batch10b_catalog_ui_modules_no_dark_fallback_and_global_wingman() -> None:
    async def _run() -> None:
        rows = await _db_query(
            """
            SELECT class_path, data->'nav' AS nav
            FROM public.catalog_nodes
            WHERE kind = 'ui_module'
            ORDER BY class_path
            """
        )
        assert len(rows) > 0
        fallback_rows = [
            r["class_path"]
            for r in rows
            if isinstance(r.get("nav"), dict) and "ops_dark_fallback" in r["nav"]
        ]
        assert fallback_rows == [], f"Unexpected ops_dark_fallback on ui_module nodes: {fallback_rows}"

        wingman = next((r for r in rows if r["class_path"] == "ui.room.wingman"), None)
        assert wingman is not None, "ui.room.wingman catalog node missing"
        nav = wingman.get("nav") or {}
        assert nav.get("role") == "global_drawer"
        assert nav.get("section") == "global"
        assert nav.get("page") == "wingman"
        assert nav.get("page_icon") == "wingman"
        assert nav.get("drawer_icon") == "wingman"

        topo = next((r for r in rows if r["class_path"] == "ui.system.topology_rings"), None)
        assert topo is not None, "ui.system.topology_rings catalog node missing"
        topo_nav = topo.get("nav") or {}
        assert topo_nav.get("section") == "administration"
        assert topo_nav.get("page") == "topology"
        assert topo_nav.get("page_label") == "Topology"
        assert topo_nav.get("page_icon") == "network"
        assert topo_nav.get("layout") == "single"
        assert topo_nav.get("role") == "primary"

        hyp = next((r for r in rows if r["class_path"] == "ui.system.hypervisor"), None)
        assert hyp is not None, "ui.system.hypervisor catalog node missing"
        hyp_nav = hyp.get("nav") or {}
        assert hyp_nav.get("section") == "administration"
        assert hyp_nav.get("page") == "hosts"
        assert hyp_nav.get("page_label") == "Containers & Hosts"
        assert hyp_nav.get("page_icon") == "server"
        assert hyp_nav.get("layout") == "single"
        assert hyp_nav.get("role") == "primary"

    asyncio.run(_run())

