# SPDX-License-Identifier: Apache-2.0
"""Batch 15C tests: Mobile SSO refresh persistence, cookie Expires/Cache-Control,
OIDC session probe 503 vs 401 handling, and admin role-change oidc_role_sync protection."""

from __future__ import annotations

import asyncio
from email.utils import parsedate_to_datetime
import hashlib
import http.cookies
import json
import logging
import os
import sys
import tempfile
import uuid
from typing import Any

from aiohttp import test_utils, web
import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from sdk import edge_gateway as gw
from sdk.crypto_pqc import get_default_provider
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.oidc_auth import (
    OidcAuthEngine,
    OidcAuthError,
    OidcRuntimeConfig,
    SESSION_COOKIE_NAME,
)

INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or f"/tmp/{INSTANCE}_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")


class _FakeEkv:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        return True

    async def delete(self, key: str) -> bool:
        return self.kv.pop(key, None) is not None

    async def sadd(self, key: str, *members: str) -> int:
        s = self.sets.setdefault(key, set())
        before = len(s)
        for m in members:
            s.add(str(m))
        return len(s) - before

    async def srem(self, key: str, *members: str) -> int:
        s = self.sets.get(key, set())
        removed = 0
        for m in members:
            if str(m) in s:
                s.remove(str(m))
                removed += 1
        return removed

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def expire(self, key: str, seconds: int) -> bool:
        return True

    async def hget(self, key: str, field: str) -> str | None:
        return None


class _FakeDriver:
    def __init__(self, state: _FakeEkv) -> None:
        self.state = state
        self.bus = None
        self.users: dict[tuple[str, str], dict[str, Any]] = {}
        self.roles: set[str] = {"admin", "member", "guest"}
        self.exec_log: list[tuple[str, list[Any]]] = []

    async def _query_database(self, q: str, p: list[Any]) -> dict[str, Any] | None:
        if "identity.auth_mode" in q:
            return {
                "auth_mode": "hybrid",
                "active_auth_provider": "identity.provider.oidc_default",
                "session_ttl_sec": 28800,
                "session_idle_ttl_sec": 3600,
            }
        if "session_idle_ttl_sec" in q:
            return {"idle_ttl_sec": 3600}
        if "class_path = 'http.portal'" in q:
            return {"data": {"default_shell": "enterprise", "default_theme": "light", "brand_accent": "teal"}}
        if "data->'oidc'->>'iss'" in q and len(p) == 2:
            return self.users.get((p[0], p[1]))
        if "kind = 'role'" in q and p:
            return {"node_id": p[0]} if p[0] in self.roles else None
        if "data->'ui_prefs'" in q:
            return {"ui_prefs": None}
        return None

    async def _execute_database_query(self, q: str, p: list[Any], action: str = "execute") -> Any:
        self.exec_log.append((q, list(p)))
        if "jsonb_set(data, '{role}'" in q and len(p) == 2:
            pid, new_role = p[0], p[1]
            for u in self.users.values():
                if u.get("node_id") == pid:
                    u["data"]["role"] = new_role
        return []

    async def _load_principal_from_db(self, pid: str, **kw: Any) -> dict[str, Any]:
        return {
            "principal_id": pid,
            "role_id": "admin",
            "role": "admin",
            "display_name": "Test User",
            "enabled": True,
        }


async def _db_call(action: str, query: str, params: list[Any] | None = None) -> Any:
    c = UdsClient(DB_SOCK, timeout=15.0)
    try:
        return await c.call(action, {"query": query, "params": params or []})
    finally:
        await c.close()


async def _wf_call(class_path: str, principal_id: str, context: dict[str, Any]) -> dict[str, Any]:
    c = UdsClient(WF_SOCK, timeout=20.0)
    try:
        return await c.call("trigger_run", {
            "tag_or_id": class_path,
            "caller": "uds",
            "principal_id": principal_id,
            "sync": True,
            "context": context,
        })
    finally:
        await c.close()


def _unwrap_db_row(res: Any) -> dict[str, Any]:
    rows = res.get("rows") if (isinstance(res, dict) and "rows" in res) else (res.get("data") if isinstance(res, dict) else res)
    if isinstance(rows, dict):
        return rows
    if isinstance(rows, list) and rows:
        return rows[0] if isinstance(rows[0], dict) else {}
    return {}


def _unwrap_wf_res(res: Any) -> dict[str, Any]:
    if not isinstance(res, dict):
        return {}
    if isinstance(res.get("data"), dict):
        return res["data"]
    if isinstance(res.get("result"), dict):
        return res["result"]
    return res


def test_offline_gateway_cookie_expires_html_nocache_and_session_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = os.path.join(tmpdir, "enterprise.html")
            with open(html_path, "w", encoding="utf-8") as f:
                f.write("<!doctype html><html><body>ok</body></html>")

            monkeypatch.setattr(gw, "STATIC_ROOT", tmpdir)

            async def fake_gw_cfg(force_refresh: bool = False) -> dict[str, Any]:
                return {
                    "enable_oidc_auth": True,
                    "oidc_enabled": True,
                    "disable_legacy_schnorr": False,
                    "default_shell": "enterprise",
                    "allowed_origins": ["https://flockv.example"],
                    "break_glass_origins": [],
                }

            async def fake_publish(env: dict[str, Any], timeout_sec: float = 25.0) -> dict[str, Any]:
                if env.get("type") == "oidc_session":
                    return {
                        "status": "ok",
                        "http_status": 200,
                        "auth_mode": "hybrid",
                        "oidc_enabled": True,
                        "disable_legacy_schnorr": False,
                        "authenticated": False,
                        "clear_session_cookie": True,
                        "session_reason": "session_invalid",
                    }
                return {"status": "error", "http_status": 400}

            monkeypatch.setattr(gw, "_load_gateway_config", fake_gw_cfg)
            monkeypatch.setattr(gw, "_publish_and_await_ingress", fake_publish)

            async def cb_handler(req: web.Request) -> web.Response:
                resp = web.Response(status=302, headers={"Location": "/enterprise.html"})
                gw._set_host_cookie(resp, gw.SESSION_COOKIE_NAME, "opaque_tok_123", 28800)
                return resp

            app = web.Application(middlewares=[gw.security_headers_middleware])
            app.router.add_get("/cb", cb_handler)
            app.router.add_get("/auth/oidc/session", gw.handle_oidc_session)
            app.router.add_get("/{path:.*}", gw.handle_static)

            async with test_utils.TestClient(test_utils.TestServer(app)) as cli:
                # 1. _set_host_cookie emits both Max-Age and valid UTC Expires with strict __Host- flags
                r_cb = await cli.get("/cb", allow_redirects=False)
                sc_list = r_cb.headers.getall("Set-Cookie", [])
                assert len(sc_list) == 1
                parsed = http.cookies.SimpleCookie()
                parsed.load(sc_list[0])
                m = parsed[SESSION_COOKIE_NAME]
                assert m["max-age"] == "28800"
                assert m["expires"] and "GMT" in m["expires"]
                exp_dt = parsedate_to_datetime(m["expires"])
                assert exp_dt.year >= 2026
                assert m["path"] == "/"
                assert m["domain"] == ""
                assert m["httponly"] is True
                assert m["secure"] is True
                assert str(m["samesite"]).lower() == "lax"

                # 2. HTML entrypoints emit strict no-store Cache-Control + Pragma
                for route in ("/", "/enterprise.html"):
                    r_html = await cli.get(route)
                    assert r_html.status == 200
                    cc = r_html.headers.get("Cache-Control", "")
                    assert "no-store" in cc and "no-cache" in cc and "must-revalidate" in cc
                    assert r_html.headers.get("Pragma", "") == "no-cache"

                # 3. Terminal invalid session clears __Host-flock_session cleanly
                r_sess = await cli.get("/auth/oidc/session", headers={"Cookie": f"{SESSION_COOKIE_NAME}=dead_tok"})
                assert r_sess.status == 200
                body = await r_sess.json()
                assert body["authenticated"] is False
                assert body["clear_session_cookie"] is True
                sc_sess = r_sess.headers.getall("Set-Cookie", [])
                assert len(sc_sess) == 1
                assert f"{SESSION_COOKIE_NAME}=" in sc_sess[0]
                assert "Max-Age=0" in sc_sess[0]

    asyncio.run(_run())


def test_offline_oidc_session_probe_503_vs_401_and_logging(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    async def _run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            key_path = os.path.join(tmpdir, "oidc_signing_key.der")
            priv_der, _ = get_default_provider().generate_signing_keypair()
            with open(key_path, "wb") as f:
                f.write(priv_der)
            monkeypatch.setenv("FLOCK_OIDC_SIGNING_KEY_FILE", key_path)

            ekv = _FakeEkv()
            drv = _FakeDriver(ekv)
            eng = OidcAuthEngine(drv)

            # 1. Valid session survives mint -> touch_idle -> passive refresh probe
            minted = await eng.mint_session(
                principal_id="principal_operator",
                iss="https://idp.example",
                sub="sub-15c",
                abs_ttl_sec=28800,
                idle_ttl_sec=3600,
            )
            await eng.verify_session(
                minted["cookie_value"],
                expected_csrf=minted["csrf_token"],
                require_csrf=True,
                touch_idle=True,
            )
            probe_ok = await eng.handle_oidc_session({"session_cookie": minted["cookie_value"], "client_ip": "127.0.0.1"})
            assert probe_ok["authenticated"] is True
            assert probe_ok["http_status"] == 200
            assert not probe_ok.get("clear_session_cookie")

            # 2. Terminal 401 returns clear_session_cookie=True and logs ONLY sid_hash[:12] (never raw cookie)
            bad_cookie = "super_secret_raw_cookie_value_1234567890"
            expected_prefix = hashlib.sha384(bad_cookie.encode("utf-8")).hexdigest()[:12]
            caplog.clear()
            with caplog.at_level(logging.INFO, logger="flock.substrate.workflow.oidc_auth"):
                probe_401 = await eng.handle_oidc_session({"session_cookie": bad_cookie, "client_ip": "127.0.0.1"})
            assert probe_401["http_status"] == 200
            assert probe_401["authenticated"] is False
            assert probe_401["clear_session_cookie"] is True
            assert expected_prefix in caplog.text
            assert bad_cookie not in caplog.text

            # 3. Transient 503 returns HTTP 503 WITHOUT clear_session_cookie
            async def boom_503(*args: Any, **kwargs: Any) -> dict[str, Any]:
                raise OidcAuthError("EKV temporarily unavailable", http_status=503, code=1003)

            monkeypatch.setattr(eng, "verify_session", boom_503)
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="flock.substrate.workflow.oidc_auth"):
                probe_503 = await eng.handle_oidc_session({"session_cookie": minted["cookie_value"], "client_ip": "127.0.0.1"})
            assert probe_503["http_status"] == 503
            assert probe_503["status"] == "error"
            assert "clear_session_cookie" not in probe_503
            assert minted["cookie_value"] not in caplog.text

    asyncio.run(_run())


def test_live_save_identity_protects_oidc_role_sync_from_clobber() -> None:
    async def _run() -> None:
        suffix = uuid.uuid4().hex[:10]
        pid = f"ident_oidc_b15c_{suffix}"
        cp = f"identity.user.{pid}"
        iss = "https://idp-b15c.example.test"
        sub = f"sub-b15c-{suffix}"

        try:
            user_data = {
                "type": "user",
                "role": "guest",
                "display_name": "B15C User",
                "oidc": {"iss": iss, "sub": sub},
                "oidc_role_sync": True,
            }
            await _db_call(
                "execute",
                "INSERT INTO public.catalog_nodes ("
                "  class_path, parent_class_path, node_id, kind, domain, tier,"
                "  title, description, owner_principal_id, version_num, enabled,"
                "  is_locked, allowed_surfaces, input_schema, output_schema, data,"
                "  created_at, updated_at"
                ") VALUES ("
                "  $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',"
                "  'B15C User', 'Batch 15C test user', 'principal_operator', 1, true,"
                "  false, ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb, $3::jsonb,"
                "  EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())"
                ");",
                [cp, pid, json.dumps(user_data)],
            )

            # 1. Admin promotes guest -> admin while echoing stale oidc_role_sync=true (explicit=false): MUST auto-pause to false
            res1 = _unwrap_wf_res(await _wf_call("identity.primitive.save_identity", "principal_operator", {
                "target_principal_id": pid,
                "display_name": "B15C User",
                "identity_type": "user",
                "target_role": "admin",
                "metadata": {**user_data, "role": "admin", "oidc_role_sync": True},
            }))
            assert res1.get("status") == "completed", res1
            row1_raw = _unwrap_db_row(await _db_call(
                "query",
                "SELECT data FROM public.catalog_nodes WHERE node_id = $1::text;",
                [pid],
            )).get("data")
            row1 = json.loads(row1_raw) if isinstance(row1_raw, str) else dict(row1_raw)
            assert row1["role"] == "admin"
            assert row1["oidc_role_sync"] is False

            # 2. Next SSO login with unmapped groups (unmapped_role_policy='guest') MUST keep role='admin'
            ekv = _FakeEkv()
            drv = _FakeDriver(ekv)
            drv.users[(iss, sub)] = {"node_id": pid, "title": "B15C User", "enabled": True, "data": dict(row1)}
            eng = OidcAuthEngine(drv)
            cfg = OidcRuntimeConfig(
                auth_mode="hybrid",
                oidc_enabled=True,
                disable_legacy_schnorr=False,
                active_auth_provider="identity.provider.oidc_default",
                session_ttl_sec=28800,
                session_idle_ttl_sec=3600,
                provider_type="oidc",
                cnsa2_strict=True,
                issuer_url=iss,
                client_id="cid",
                client_secret_ref="ref",
                redirect_base_url="https://flockv.example",
                canonical_origin="https://flockv.example",
                scopes="openid profile email",
                groups_claim="groups",
                allowed_hosts=["idp-b15c.example.test"],
                allowed_tenant_ids=[],
                allow_private_network=False,
                role_mapping={},
                unmapped_role_policy="guest",
            )
            bound = await eng.resolve_or_provision_oidc_user({"iss": iss, "sub": sub, "groups": []}, cfg)
            assert bound == {"principal_id": pid, "role": "admin"}
            assert not any("jsonb_set(data, '{role}'" in q for q, _ in drv.exec_log)

            # 3. Invalid non-boolean oidc_role_sync must fail closed [1004]
            try:
                res_bad = _unwrap_wf_res(await _wf_call("identity.primitive.save_identity", "principal_operator", {
                    "target_principal_id": pid,
                    "display_name": "B15C User",
                    "identity_type": "user",
                    "target_role": "admin",
                    "metadata": {"oidc_role_sync": "yes"},
                }))
                assert res_bad.get("status") != "completed"
                assert "1004" in json.dumps(res_bad)
            except Exception as exc:
                assert "1004" in str(exc)

            # 4. Explicit toggle back to true while role unchanged MUST be honored
            res_on = _unwrap_wf_res(await _wf_call("identity.primitive.save_identity", "principal_operator", {
                "target_principal_id": pid,
                "display_name": "B15C User",
                "identity_type": "user",
                "target_role": "admin",
                "metadata": {"oidc_role_sync": True},
            }))
            assert res_on.get("status") == "completed", res_on
            row_on_raw = _unwrap_db_row(await _db_call(
                "query",
                "SELECT data FROM public.catalog_nodes WHERE node_id = $1::text;",
                [pid],
            )).get("data")
            row_on = json.loads(row_on_raw) if isinstance(row_on_raw, str) else dict(row_on_raw)
            assert row_on["oidc_role_sync"] is True

            # 5. Non-admin self-update trying to flip oidc_role_sync must be rejected [1003]
            res_demote = _unwrap_wf_res(await _wf_call("identity.primitive.save_identity", "principal_operator", {
                "target_principal_id": pid,
                "display_name": "B15C User",
                "identity_type": "user",
                "target_role": "member",
                "metadata": {"oidc_role_sync": False},
            }))
            assert res_demote.get("status") == "completed", res_demote
            try:
                res_non_admin = _unwrap_wf_res(await _wf_call("identity.primitive.save_identity", pid, {
                    "target_principal_id": pid,
                    "display_name": "B15C User",
                    "identity_type": "user",
                    "target_role": "member",
                    "metadata": {"oidc_role_sync": True},
                }))
                assert res_non_admin.get("status") != "completed"
                assert "1003" in json.dumps(res_non_admin)
            except Exception as exc:
                assert "1003" in str(exc)
        finally:
            await _db_call("execute", "DELETE FROM public.catalog_nodes WHERE node_id = $1::text;", [pid])

    asyncio.run(_run())
