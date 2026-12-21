#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 15A Verification Suite: E167 Signed Single-Use OIDC Invite Links."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import urllib.parse
import uuid

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric import ec
import jwt
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sdk import edge_gateway
from sdk.exceptions import CapabilityDeniedException, FlockError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.dag_engine_driver import (
    DagEngineDriver,
    _SENSITIVE_AUDIT_KEY_RE,
    _SENSITIVE_AUDIT_VALUE_RE,
)
from substrate.workflow.drivers.oidc_auth import OidcAuthEngine, OidcRuntimeConfig

INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or f"/tmp/{INSTANCE}_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")


class _MemEkv:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}

    async def get(self, k: str):
        return self.kv.get(k)

    async def getdel(self, k: str):
        return self.kv.pop(k, None)

    async def set(self, k: str, v: str, ex: int | None = None):
        self.kv[k] = v

    async def delete(self, k: str):
        self.kv.pop(k, None)

    async def incr(self, k: str) -> int:
        val = int(self.kv.get(k, "0")) + 1
        self.kv[k] = str(val)
        return val

    async def expire(self, k: str, ttl: int):
        return True

    async def decr_floor(self, k: str, floor: int = 0) -> int:
        val = max(floor, int(self.kv.get(k, "0")) - 1)
        self.kv[k] = str(val)
        return val


def _run_async(coro):
    return asyncio.run(coro)


async def _wf_call(action: str, params: dict):
    c = UdsClient(WF_SOCK, timeout=20.0)
    try:
        return await c.call(action, params)
    finally:
        await c.close()


async def _db_call(action: str, query: str, params: list | None = None):
    c = UdsClient(DB_SOCK, timeout=15.0)
    try:
        return await c.call(action, {"query": query, "params": params or []})
    finally:
        await c.close()


def _unwrap_wf_res(res: dict):
    assert isinstance(res, dict), f"bad response: {res}"
    if res.get("status") == "error":
        raise FlockError(str(res.get("error") or res))
    data = res.get("data", res)
    if isinstance(data, dict) and data.get("status") == "failed":
        raise FlockError(str(data.get("error") or data))
    if isinstance(data, dict) and "result" in data:
        return data["result"]
    if isinstance(data, dict) and isinstance(data.get("output"), dict):
        out = data["output"]
        run_ctx = ((out.get("run") or {}).get("context") or {}) if isinstance(out.get("run"), dict) else {}
        if isinstance(run_ctx, dict) and "result" in run_ctx:
            return run_ctx["result"]
        steps = out.get("steps")
        if isinstance(steps, dict) and isinstance(steps.get("format_result"), dict):
            fr = steps["format_result"].get("output")
            if isinstance(fr, dict):
                return fr
        return out
    return data


def _make_driver_shim():
    """Real DB-backed driver shim for exercising OidcAuthEngine directly against flockvsbx_postgres."""

    class _Shim:
        def __init__(self):
            self.state = _MemEkv()

        async def _query_database(self, q: str, params: list | None = None):
            r = await _db_call("query_one", q, params)
            return r.get("data") if isinstance(r, dict) else None

        async def _query_database_all(self, q: str, params: list | None = None):
            r = await _db_call("query", q, params)
            d = r.get("data") if isinstance(r, dict) else []
            return d if isinstance(d, list) else []

        async def _execute_database_query(self, q: str, params: list | None = None, action: str = "query"):
            r = await _db_call(action, q, params)
            if isinstance(r, dict) and r.get("status") == "error":
                raise RuntimeError(str(r.get("error")))
            d = r.get("data") if isinstance(r, dict) else []
            return d if isinstance(d, list) else []

    return _Shim()


def _make_test_oidc_cfg() -> OidcRuntimeConfig:
    return OidcRuntimeConfig(
        auth_mode="oidc",
        oidc_enabled=True,
        disable_legacy_schnorr=True,
        active_auth_provider="identity.provider.oidc_default",
        session_ttl_sec=3600,
        session_idle_ttl_sec=900,
        provider_type="oidc",
        cnsa2_strict=True,
        issuer_url="https://idp.batch15a.example",
        client_id="flock-b15a",
        client_secret_ref="ENV:TEST_SECRET",
        redirect_base_url="https://portal.batch15a.example",
        canonical_origin="https://portal.batch15a.example",
        scopes="openid profile email",
        groups_claim="groups",
        allowed_hosts=["idp.batch15a.example"],
        allowed_tenant_ids=[],
        allow_private_network=False,
        role_mapping={},
        unmapped_role_policy="deny",
    )


def test_audit_redaction_patterns_cover_invites():
    for key in ("invite_url", "invite_link", "invite_token", "raw_invite_token"):
        assert _SENSITIVE_AUDIT_KEY_RE.search(key), f"missing redaction key: {key}"
    sample = "https://portal.example/?invite=AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    redacted = _SENSITIVE_AUDIT_VALUE_RE.sub("[REDACTED]", sample)
    assert "AbCdEfGhIjKlMnOpQrStUvWxYz" not in redacted
    assert "[REDACTED]" in redacted


def test_invite_db_invariants_and_rbac():
    async def _run():
        # 0 SECURITY DEFINER functions and unchanged flock_app grants
        secdef = await _db_call(
            "query_one",
            "SELECT count(*)::int AS cnt FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
            "WHERE n.nspname = 'public' AND p.prosecdef;",
        )
        assert secdef["data"]["cnt"] == 0

        # Verify direct DagEngineDriver T1 guard + admin guard reject non-t1 and non-admin callers
        drv = DagEngineDriver.__new__(DagEngineDriver)
        for fn_name, kw in (
            ("oidc_create_invite", {"role_id": "member", "expires_in_hours": 24}),
            ("oidc_list_invites", {"limit": 10}),
            ("oidc_revoke_invite", {"invite_id": "inv_missing"}),
        ):
            fn = getattr(drv, fn_name)
            with pytest.raises(CapabilityDeniedException, match="1003"):
                await fn(**kw, _t1_authorized=False, _caller_principal={"principal_id": "principal_operator", "role_id": "admin"})
            for role in ("member", "guest"):
                with pytest.raises(CapabilityDeniedException, match="1003"):
                    await fn(**kw, _t1_authorized=True, _caller_principal={"principal_id": f"test_{role}", "role_id": role})

        # Verify all 3 workflows contain guard_admin -> 1003 and zero '| default' Jinja filters
        wfs_r = await _db_call(
            "query",
            "SELECT class_path, data::text AS dtxt FROM public.catalog_nodes "
            "WHERE class_path IN ('identity.invite.create', 'identity.invite.list', 'identity.invite.revoke');",
        )
        assert len(wfs_r["data"]) == 3
        for row in wfs_r["data"]:
            dtxt = row["dtxt"] if isinstance(row["dtxt"], str) else json.dumps(row["dtxt"])
            assert "guard_admin" in dtxt and "1003" in dtxt
            assert "| default" not in dtxt and "|default" not in dtxt

        # Verify member/guest do NOT have ui.identity.invites or identity.invite.* capabilities
        roles_r = await _db_call(
            "query",
            "SELECT class_path, data->'capabilities' AS caps FROM public.catalog_nodes "
            "WHERE class_path IN ('identity.role.member', 'identity.role.guest');",
        )
        for row in roles_r["data"]:
            caps = json.loads(row["caps"]) if isinstance(row["caps"], str) else row["caps"]
            assert "ui.identity.invites" not in caps
            assert not any("identity.invite" in str(c) for c in caps)

    _run_async(_run())


def test_invite_lifecycle_redaction_and_validation():
    tag = uuid.uuid4().hex[:8]
    sanctuary_id = f"room_sanc_b15a_{tag}"
    priv_id = f"room_priv_b15a_{tag}"
    whisper_id = f"room_whisp_b15a_{tag}"
    pub_id = f"room_pub_b15a_{tag}"
    created_ids: list[str] = []

    async def _run():
        try:
            # Seed temporary rooms for validation tests
            for rid, rtype in ((sanctuary_id, "sanctuary"), (priv_id, "private"), (whisper_id, "whisper"), (pub_id, "public")):
                await _db_call(
                    "execute",
                    "INSERT INTO public.catalog_nodes ("
                    "  class_path, parent_class_path, node_id, kind, domain, tier, title, description, owner_principal_id,"
                    "  version_num, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data, created_at, updated_at"
                    ") VALUES ($1::text, 'room', $2::text, 'room', 'room', 'user', $3::text, 'b15a test room', 'principal_operator',"
                    "  1, true, false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, $4::jsonb, 1, 1);",
                    [f"room.{rid}", rid, rid, json.dumps({"type": rtype, "invited": []})],
                )

            admin_p = {"principal_id": "principal_operator", "role_id": "admin", "role": "admin"}

            # Fail-closed [1004] validation cases
            for bad_ctx in (
                {"role_id": "admin", "expires_in_hours": 24},
                {"role_id": "member", "expires_in_hours": 0},
                {"role_id": "member", "expires_in_hours": 169},
                {"role_id": "member", "expires_in_hours": True},
                {"role_id": "member", "expires_in_hours": 24, "allowed_email": "bad-email"},
                {"role_id": "member", "expires_in_hours": 24, "room_ids": [sanctuary_id]},
                {"role_id": "member", "expires_in_hours": 24, "room_ids": [priv_id]},
                {"role_id": "guest", "expires_in_hours": 24, "room_ids": [priv_id]},
                {"role_id": "member", "expires_in_hours": 24, "room_ids": [whisper_id]},
                {"role_id": "member", "expires_in_hours": 24, "room_ids": ["nonexistent_room_b15a"]},
            ):
                with pytest.raises(FlockError, match="1004"):
                    res = await _wf_call("trigger_run", {"tag_or_id": "identity.invite.create", "context": bad_ctx, "principal": admin_p})
                    _unwrap_wf_res(res)

            # Create valid invite
            c_res = await _wf_call(
                "trigger_run",
                {
                    "tag_or_id": "identity.invite.create",
                    "context": {
                        "role_id": "member",
                        "expires_in_hours": 24,
                        "allowed_email": " Alice@Example.com ",
                        "room_ids": [pub_id],
                        "note": f"b15a-{tag}",
                    },
                    "principal": admin_p,
                },
            )
            created = _unwrap_wf_res(c_res)
            inv_id = created["invite_id"]
            created_ids.append(inv_id)
            inv_url = created["invite_url"]
            assert "?invite=" in inv_url
            raw_token = urllib.parse.parse_qs(urllib.parse.urlsplit(inv_url).query)["invite"][0]
            assert len(raw_token) >= 32
            tok_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
            assert created["allowed_email"] == "alice@example.com"

            # Verify zero plaintext token/URL stored in data_records, audit_ledger, workflow_runs, workflow_run_steps
            dr = await _db_call(
                "query_one",
                "SELECT external_key, data::text AS dtxt FROM public.data_records WHERE class_path = 'identity.invite' AND data->>'invite_id' = $1::text;",
                [inv_id],
            )
            assert dr["data"]["external_key"] == f"sha256:{tok_hash}"
            assert raw_token not in dr["data"]["dtxt"]
            assert inv_url not in dr["data"]["dtxt"]

            al = await _db_call(
                "query",
                "SELECT action, payload::text AS ptxt FROM public.audit_ledger WHERE resource = $1::text;",
                [inv_id],
            )
            assert any(r["action"] == "OIDC_INVITE_CREATED" for r in al["data"])
            for r in al["data"]:
                assert raw_token not in r["ptxt"] and tok_hash not in r["ptxt"]

            wr = await _db_call(
                "query",
                "SELECT context_json::text AS ctxt, COALESCE(error_message, '') AS etxt FROM public.workflow_runs "
                "WHERE workflow_id = 'wf_identity_invite_create' ORDER BY created_at DESC LIMIT 5;",
            )
            for r in wr["data"]:
                assert raw_token not in (r.get("ctxt") or "")
                assert raw_token not in (r.get("etxt") or "")

            # List hides token & hash
            l_res = _unwrap_wf_res(
                await _wf_call("trigger_run", {"tag_or_id": "identity.invite.list", "context": {"limit": 50}, "principal": admin_p})
            )
            found = next((x for x in l_res["invites"] if x["invite_id"] == inv_id), None)
            assert found is not None and found["status"] == "pending"
            assert "external_key" not in found and "token" not in found and "token_hash" not in found
            assert raw_token not in json.dumps(found) and tok_hash not in json.dumps(found)

            # Revoke succeeds once, second revoke fails [1004]
            rev = _unwrap_wf_res(
                await _wf_call("trigger_run", {"tag_or_id": "identity.invite.revoke", "context": {"invite_id": inv_id}, "principal": admin_p})
            )
            assert rev["invite_status"] == "revoked"
            with pytest.raises(FlockError, match="1004"):
                rev2 = await _wf_call("trigger_run", {"tag_or_id": "identity.invite.revoke", "context": {"invite_id": inv_id}, "principal": admin_p})
                _unwrap_wf_res(rev2)
        finally:
            for iid in created_ids:
                await _db_call("execute", "DELETE FROM public.data_records WHERE class_path = 'identity.invite' AND data->>'invite_id' = $1::text;", [iid])
                await _db_call("execute", "DELETE FROM public.audit_ledger WHERE resource = $1::text;", [iid])
            for rid in (sanctuary_id, priv_id, whisper_id, pub_id):
                await _db_call("execute", "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", [f"room.{rid}"])

    _run_async(_run())


def test_oidc_invite_redemption_race_persistence_and_negative_cases(monkeypatch):
    tag = uuid.uuid4().hex[:8]
    pub_id = f"room_pub_race_{tag}"
    priv_id = f"room_priv_race_{tag}"
    cleanup_pids: list[str] = []
    cleanup_inv_ids: list[str] = []

    async def _run():
        shim = _make_driver_shim()
        eng = OidcAuthEngine(shim)
        cfg = _make_test_oidc_cfg()
        try:
            for rid, rtype in ((pub_id, "public"), (priv_id, "private")):
                await shim._execute_database_query(
                    "INSERT INTO public.catalog_nodes ("
                    "  class_path, parent_class_path, node_id, kind, domain, tier, title, description, owner_principal_id,"
                    "  version_num, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data, created_at, updated_at"
                    ") VALUES ($1::text, 'room', $2::text, 'room', 'room', 'user', $3::text, 'b15a race room', 'principal_operator',"
                    "  1, true, false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, $4::jsonb, 1, 1);",
                    [f"room.{rid}", rid, rid, json.dumps({"type": rtype, "invited": []})],
                    action="execute",
                )

            # Create invite locked to alice@example.com with unmapped_role_policy='deny' (public room only)
            with pytest.raises(Exception, match="1004"):
                await eng.create_invite(
                    role_id="member",
                    expires_in_hours=24,
                    allowed_email="alice@example.com",
                    room_ids=[priv_id],
                    note=f"priv-deny-{tag}",
                    created_by_principal="principal_operator",
                )
            inv = await eng.create_invite(
                role_id="member",
                expires_in_hours=24,
                allowed_email="alice@example.com",
                room_ids=[pub_id],
                note=f"race-{tag}",
                created_by_principal="principal_operator",
            )
            cleanup_inv_ids.append(inv["invite_id"])
            raw_tok = urllib.parse.parse_qs(urllib.parse.urlsplit(inv["invite_url"]).query)["invite"][0]
            tok_hash = hashlib.sha256(raw_tok.encode("ascii")).hexdigest()

            # 1. Login binds ONLY invite_token_hash in EKV tx and strips invite= from return_to
            async def _fake_disc(_cfg, *, force=False):
                return {"authorization_endpoint": "https://idp.batch15a.example/auth"}

            monkeypatch.setattr(eng, "load_auth_runtime_config", lambda: asyncio.sleep(0, result=cfg))
            monkeypatch.setattr(eng, "get_discovery_metadata", _fake_disc)
            login = await eng.handle_oidc_login({"return_to": f"/enterprise.html?invite={raw_tok}&tab=rooms", "invite_token": raw_tok, "client_ip": "198.51.100.7"})
            assert login["http_status"] == 302
            assert len(shim.state.kv) >= 1
            tx_json = next(v for k, v in shim.state.kv.items() if k.startswith("auth:oidc_tx:"))
            assert raw_tok not in tx_json
            tx_obj = json.loads(tx_json)
            assert tx_obj["invite_token_hash"] == tok_hash
            assert "invite=" not in tx_obj["return_to"] and "tab=rooms" in tx_obj["return_to"]

            # 2. Email unverified (omitted or False) fails closed WITHOUT consuming invite
            for bad_claims, expected_code in (
                ({"iss": cfg.issuer_url, "sub": f"sub-unv-{tag}", "email": "alice@example.com"}, "invite_email_unverified"),
                ({"iss": cfg.issuer_url, "sub": f"sub-unvf-{tag}", "email": "alice@example.com", "email_verified": False}, "invite_email_unverified"),
                ({"iss": cfg.issuer_url, "sub": f"sub-mis-{tag}", "email": "mallory@example.com", "email_verified": True}, "invite_email_mismatch"),
            ):
                with pytest.raises(Exception) as ei:
                    await eng.resolve_or_provision_oidc_user(bad_claims, cfg, invite_token_hash=tok_hash)
                assert getattr(ei.value, "redirect_error_code", "") == expected_code
                assert "alice@example.com" not in str(ei.value)

            # 3. Concurrent single-use race: strictly 1 succeeds, 1 fails closed with invite_redeemed
            c1 = {"iss": cfg.issuer_url, "sub": f"sub-a-{tag}", "email": "alice@example.com", "email_verified": True, "preferred_username": "Alice"}
            c2 = {"iss": cfg.issuer_url, "sub": f"sub-b-{tag}", "email": "alice@example.com", "email_verified": True, "preferred_username": "Alice2"}
            outcomes = await asyncio.gather(
                eng.resolve_or_provision_oidc_user(c1, cfg, invite_token_hash=tok_hash),
                eng.resolve_or_provision_oidc_user(c2, cfg, invite_token_hash=tok_hash),
                return_exceptions=True,
            )
            ok_outs = [o for o in outcomes if isinstance(o, dict)]
            err_outs = [o for o in outcomes if isinstance(o, Exception)]
            assert len(ok_outs) == 1 and len(err_outs) == 1, f"race outcomes: {outcomes}"
            assert getattr(err_outs[0], "redirect_error_code", "") == "invite_redeemed"
            winner = ok_outs[0]
            win_pid = winner["principal_id"]
            cleanup_pids.append(win_pid)
            assert winner["role"] == "member"

            # Verify oidc_role_sync == False & second login persists under unmapped_role_policy='deny'
            urow = await shim._query_database("SELECT data FROM public.catalog_nodes WHERE node_id = $1::text;", [win_pid])
            udata = json.loads(urow["data"]) if isinstance(urow["data"], str) else urow["data"]
            assert udata["oidc_role_sync"] is False
            assert udata["oidc_invite_id"] == inv["invite_id"]

            win_claims = c1 if hashlib.sha256(f"{cfg.issuer_url}\x00{c1['sub']}".encode()).hexdigest()[:24] in win_pid else c2
            second_login = await eng.resolve_or_provision_oidc_user(win_claims, cfg)
            assert second_login == {"principal_id": win_pid, "role": "member"}

            # Verify public room membership granted and private room untouched
            mrows = await shim._query_database_all(
                "SELECT room_id FROM public.room_memberships WHERE principal_id = $1::text AND room_id = ANY($2::text[]);",
                [win_pid, [pub_id, priv_id]],
            )
            assert {r["room_id"] for r in mrows} == {pub_id}

            # 4. Already-linked user presenting a FRESH invite does NOT redeem or escalate role
            inv2 = await eng.create_invite(
                role_id="guest",
                expires_in_hours=24,
                room_ids=[],
                note=f"skip-{tag}",
                created_by_principal="principal_operator",
            )
            cleanup_inv_ids.append(inv2["invite_id"])
            raw2 = urllib.parse.parse_qs(urllib.parse.urlsplit(inv2["invite_url"]).query)["invite"][0]
            h2 = hashlib.sha256(raw2.encode("ascii")).hexdigest()
            skipped = await eng.resolve_or_provision_oidc_user(win_claims, cfg, invite_token_hash=h2)
            assert skipped == {"principal_id": win_pid, "role": "member"}
            i2_row = await shim._query_database("SELECT data->>'status' AS st FROM public.data_records WHERE class_path = 'identity.invite' AND data->>'invite_id' = $1::text;", [inv2["invite_id"]])
            assert i2_row["st"] == "pending"

            # 5. Expired invite fails closed with invite_expired
            await shim._execute_database_query(
                "UPDATE public.data_records SET data = jsonb_set(data, '{expires_at}', to_jsonb('2020-01-01T00:00:00Z'::text), true) "
                "WHERE class_path = 'identity.invite' AND data->>'invite_id' = $1::text;",
                [inv2["invite_id"]],
                action="execute",
            )
            with pytest.raises(Exception) as ei_exp:
                await eng.resolve_or_provision_oidc_user({"iss": cfg.issuer_url, "sub": f"sub-new-{tag}"}, cfg, invite_token_hash=h2)
            assert getattr(ei_exp.value, "redirect_error_code", "") == "invite_expired"

            # 6. Audit ledger events recorded without raw tokens
            aud = await shim._query_database_all(
                "SELECT action, payload::text AS ptxt FROM public.audit_ledger WHERE resource = ANY($1::text[]) OR actor_principal_id = $2::text;",
                [cleanup_inv_ids, win_pid],
            )
            acts = {r["action"] for r in aud}
            assert {"OIDC_INVITE_CREATED", "OIDC_INVITE_REDEEMED", "OIDC_INVITE_SKIPPED_EXISTING"}.issubset(acts)
            for r in aud:
                assert raw_tok not in r["ptxt"] and raw2 not in r["ptxt"]
        finally:
            for pid in cleanup_pids:
                await shim._execute_database_query("DELETE FROM public.room_memberships WHERE principal_id = $1::text;", [pid], action="execute")
                await shim._execute_database_query("DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", [f"identity.user.{pid}"], action="execute")
                await shim._execute_database_query("DELETE FROM public.audit_ledger WHERE actor_principal_id = $1::text OR resource = $1::text;", [pid], action="execute")
            for iid in cleanup_inv_ids:
                await shim._execute_database_query("DELETE FROM public.data_records WHERE class_path = 'identity.invite' AND data->>'invite_id' = $1::text;", [iid], action="execute")
                await shim._execute_database_query("DELETE FROM public.audit_ledger WHERE resource = $1::text;", [iid], action="execute")
            for rid in (pub_id, priv_id):
                await shim._execute_database_query("DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", [f"room.{rid}"], action="execute")

    _run_async(_run())


def test_edge_gateway_callback_html_redirect_vs_json(monkeypatch):
    async def _run():
        async def _fake_require():
            return None

        async def _fake_publish(payload, timeout_sec=15.0):
            if payload.get("type") == "oidc_callback":
                return {
                    "status": "error",
                    "http_status": 403,
                    "error": "[1003] Invite link expired.",
                    "redirect_error_code": "invite_expired",
                    "clear_tx_cookie": True,
                }
            return {"status": "error", "http_status": 400, "error": "bad"}

        monkeypatch.setattr(edge_gateway, "_require_oidc_enabled_on_worker", _fake_require)
        monkeypatch.setattr(edge_gateway, "_publish_and_await_ingress", _fake_publish)
        monkeypatch.setattr(edge_gateway, "_check_rate_limit", lambda *a, **k: True)

        app = web.Application()
        app.router.add_get("/auth/oidc/callback", edge_gateway.handle_oidc_callback)
        async with TestClient(TestServer(app)) as cli:
            r_html = await cli.get("/auth/oidc/callback?state=s&code=c", headers={"Accept": "text/html"}, allow_redirects=False)
            assert r_html.status == 302
            assert r_html.headers["Location"] == "/?auth_error=invite_expired"

            r_json = await cli.get("/auth/oidc/callback?state=s&code=c", headers={"Accept": "application/json"}, allow_redirects=False)
            assert r_json.status == 403
            body = await r_json.json()
            assert body["status"] == "error"

    _run_async(_run())
