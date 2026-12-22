#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 9B Verification Suite: Enterprise OIDC/OAuth2 SSO, CNSA 2.0 ML-DSA-87 Sessions & Gateway Security."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import time
from types import SimpleNamespace
from typing import Any
import uuid

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric import ec, rsa
import jwt
import pytest
import redis

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import launcher
from cli import release_deploy
from sdk import crypto_pqc
from sdk import edge_gateway
from sdk.exceptions import CapabilityDeniedException, FlockError, InvalidParamsError, SecurityCapabilityError
from sdk.ipc.client import UdsClient
from substrate.ekv.drivers.ekv_auth import resolve_ekv_connection_kwargs
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.oidc_auth import (
    OidcAuthEngine,
    OidcAuthError,
    OidcRuntimeConfig,
    canonicalize_redirect_origin,
    validate_and_pin_oidc_url,
    validate_issuer_url,
    validate_return_to,
)

INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
PORT_OFFSET = int(os.environ.get("FLOCK_PORT_OFFSET") or "10000")
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or f"/tmp/{INSTANCE}_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")
EKV_HOST_URL = f"redis://127.0.0.1:{6379 + PORT_OFFSET}/0"
PORTAL_HTTP_URL = f"http://127.0.0.1:{8085 + PORT_OFFSET}"
HOUSEHOLD_HTTP_URL = f"http://127.0.0.1:{8090 + PORT_OFFSET}"
LEGISLATION_HTTP_URL = f"http://127.0.0.1:{8095 + PORT_OFFSET}"
NEWS_HTTP_URL = f"http://127.0.0.1:{8096 + PORT_OFFSET}"
SIGNING_KEY_FILE = REPO_ROOT / "secrets" / "oidc_signing_key.der"

if not os.environ.get("FLOCK_EKV_SOVEREIGN_FILE"):
    sov_file = REPO_ROOT / "secrets" / "ekv_sovereign.env"
    if sov_file.is_file():
        os.environ["FLOCK_EKV_SOVEREIGN_FILE"] = str(sov_file)
if not os.environ.get("FLOCK_OIDC_SIGNING_KEY_FILE") and SIGNING_KEY_FILE.is_file():
    os.environ["FLOCK_OIDC_SIGNING_KEY_FILE"] = str(SIGNING_KEY_FILE)


class _MemEkv:
    """In-memory async EKV double supporting get/getdel/set/delete/incr/decr_floor/sadd/srem/smembers/hget/keys."""

    def __init__(self) -> None:
        self.kv: dict[str, tuple[Any, float | None]] = {}
        self.sets: dict[str, set[str]] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    def _evict_if_expired(self, key: str) -> None:
        item = self.kv.get(key)
        if item and item[1] is not None and time.time() >= item[1]:
            self.kv.pop(key, None)

    async def get(self, key: str) -> Any:
        self._evict_if_expired(key)
        item = self.kv.get(key)
        return item[0] if item else None

    async def getdel(self, key: str) -> Any:
        val = await self.get(key)
        self.kv.pop(key, None)
        return val

    async def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool:
        self._evict_if_expired(key)
        if nx and key in self.kv:
            return False
        exp = (time.time() + int(ex)) if ex is not None else None
        self.kv[key] = (value, exp)
        return True

    async def delete(self, key: str) -> int:
        existed = key in self.kv or key in self.sets or key in self.hashes
        self.kv.pop(key, None)
        self.sets.pop(key, None)
        self.hashes.pop(key, None)
        return 1 if existed else 0

    async def expire(self, key: str, ttl: int) -> bool:
        if key in self.kv:
            self.kv[key] = (self.kv[key][0], time.time() + int(ttl))
            return True
        return key in self.sets

    async def incr(self, key: str) -> int:
        self._evict_if_expired(key)
        cur = await self.get(key)
        nxt = int(cur or 0) + 1
        exp = self.kv[key][1] if key in self.kv else None
        self.kv[key] = (str(nxt), exp)
        return nxt

    async def decr_floor(self, key: str, floor: int = 0) -> int:
        self._evict_if_expired(key)
        cur = int((await self.get(key)) or 0)
        nxt = max(floor, cur - 1)
        exp = self.kv[key][1] if key in self.kv else None
        self.kv[key] = (str(nxt), exp)
        return nxt

    async def hget(self, name: str, field: str) -> str | None:
        return self.hashes.get(name, {}).get(field)

    async def hset(self, name: str, field: str, value: str) -> int:
        self.hashes.setdefault(name, {})[field] = value
        return 1

    async def sadd(self, name: str, member: str) -> int:
        self.sets.setdefault(name, set()).add(member)
        return 1

    async def srem(self, name: str, member: str) -> int:
        s = self.sets.get(name)
        if not s or member not in s:
            return 0
        s.discard(member)
        return 1

    async def smembers(self, name: str) -> set[str]:
        return set(self.sets.get(name, set()))

    async def keys(self, pattern: str) -> list[str]:
        prefix = pattern.rstrip("*")
        all_keys = set(self.kv.keys()) | set(self.sets.keys()) | set(self.hashes.keys())
        return sorted(k for k in all_keys if k.startswith(prefix))


class _DummyBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, channel: str, data: str) -> None:
        self.events.append((channel, json.loads(data)))


class _FakeDriver:
    def __init__(self) -> None:
        self.state = _MemEkv()
        self.bus = _DummyBus()
        self.settings: dict[str, Any] = {
            "identity.auth_mode": "oidc",
            "identity.active_auth_provider": "identity.provider.oidc_default",
            "identity.session_ttl_sec": 3600,
            "identity.session_idle_ttl_sec": 900,
        }
        self.provider: dict[str, Any] = {
            "class_path": "identity.provider.oidc_default",
            "enabled": True,
            "data": {
                "provider_type": "oidc",
                "cnsa2_strict": True,
                "issuer_url": "https://idp.enterprise.example/tenant-1",
                "client_id": "flock-portal",
                "client_secret_ref": "OIDC_TEST_SECRET",
                "redirect_base_url": "https://portal.enterprise.example",
                "scopes": "openid profile email groups",
                "groups_claim": "groups",
                "allowed_hosts": ["idp.enterprise.example"],
                "allowed_tenant_ids": ["tenant-1"],
                "allow_private_network": False,
                "role_mapping": {"Flock-Admins": "admin", "Flock-Users": "member"},
                "unmapped_role_policy": "deny",
            },
        }
        self.users: dict[str, dict[str, Any]] = {
            "principal_operator": {
                "node_id": "principal_operator",
                "class_path": "identity.user.principal_operator",
                "title": "Operator",
                "enabled": True,
                "data": {"role": "admin", "display_name": "Operator"},
            }
        }
        self.audit_rows: list[tuple[str, list[Any]]] = []

    async def _query_database(self, sql: str, params: list[Any]) -> dict[str, Any] | None:
        if "identity.auth_mode" in sql and "identity.session_ttl_sec" in sql:
            return {
                "auth_mode": self.settings["identity.auth_mode"],
                "active_auth_provider": self.settings["identity.active_auth_provider"],
                "session_ttl_sec": self.settings["identity.session_ttl_sec"],
                "session_idle_ttl_sec": self.settings["identity.session_idle_ttl_sec"],
            }
        if "identity.session_idle_ttl_sec" in sql:
            return {"idle_ttl_sec": self.settings["identity.session_idle_ttl_sec"]}
        if "redirect_base_url" in sql and "kind = 'entity' AND enabled = true" in sql:
            cp = params[0]
            if self.provider and self.provider.get("class_path") == cp and self.provider.get("enabled"):
                return {"redirect_base_url": self.provider["data"].get("redirect_base_url", "")}
            return None
        if "WHERE class_path = $1::text AND kind = 'entity'" in sql:
            cp = params[0]
            return self.provider if (self.provider and self.provider.get("class_path") == cp) else None
        if "kind = 'worker'" in sql:
            return {"data": {"port": 8085, "public_host": "flockv.com"}}
        if "data->'oidc'->>'iss'" in sql:
            iss, sub = params[0], params[1]
            for u in self.users.values():
                oidc = (u.get("data") or {}).get("oidc") or {}
                if oidc.get("iss") == iss and oidc.get("sub") == sub:
                    return dict(u)
            return None
        if "WHERE kind = 'role' AND node_id = $1::text" in sql:
            if params[0] in ("admin", "member", "guest"):
                return {"node_id": params[0]}
            return None
        if "FROM public.audit_ledger" in sql:
            return {"entry_hash": ""}
        return None

    async def _execute_database_query(self, sql: str, params: list[Any], *, action: str = "execute") -> list[Any]:
        if "INSERT INTO public.catalog_nodes" in sql:
            cp, pid, display_name, raw_data, _ts = params
            self.users[pid] = {
                "node_id": pid,
                "class_path": cp,
                "title": display_name,
                "enabled": True,
                "data": json.loads(raw_data),
            }
        elif "SET data = jsonb_set(data, '{role}'" in sql:
            pid, role = params
            if pid in self.users:
                self.users[pid]["data"]["role"] = role
        elif "INSERT INTO public.audit_ledger" in sql:
            self.audit_rows.append((sql, list(params)))
        return []

    async def _load_principal_from_db(self, pid: str, **_kw: Any) -> dict[str, Any]:
        u = self.users.get(pid)
        if not u or u.get("enabled") is False:
            raise CapabilityDeniedException(f"Principal '{pid}' disabled or not found.")
        role = str((u.get("data") or {}).get("role") or "member").lower()
        return {
            "principal_id": pid,
            "role": role,
            "role_id": role,
            "display_name": u.get("title") or pid,
            "enabled": bool(u.get("enabled", True)),
            "capabilities": ["*"] if role == "admin" else ["workflow.room.public.*"],
            "require_approval_for": [],
        }


def _gen_idp_keys() -> dict[str, Any]:
    from jwt.algorithms import ECAlgorithm, RSAAlgorithm

    rsa3072 = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    rsa2048 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ec384 = ec.generate_private_key(ec.SECP384R1())
    ec256 = ec.generate_private_key(ec.SECP256R1())

    def _to_jwk(priv_key: Any, kid: str, alg_Cls: Any) -> dict[str, Any]:
        j = json.loads(alg_Cls.to_jwk(priv_key.public_key()))
        j["kid"] = kid
        j["use"] = "sig"
        return j

    jwks = [
        _to_jwk(rsa3072, "k-rsa3072", RSAAlgorithm),
        _to_jwk(rsa2048, "k-rsa2048", RSAAlgorithm),
        _to_jwk(ec384, "k-ec384", ECAlgorithm),
        _to_jwk(ec256, "k-ec256", ECAlgorithm),
    ]
    return {
        "rsa3072": rsa3072,
        "rsa2048": rsa2048,
        "ec384": ec384,
        "ec256": ec256,
        "jwks": jwks,
    }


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


# ═════════════════════════════════════════════════════════════════════════════
# 1. OFFLINE UNIT SUITE (IDP KEYS, JOSE/CNSA2, SSRF, PKCE/CSRF/GETDEL, GATEWAY)
# ═════════════════════════════════════════════════════════════════════════════


def test_offline_cnsa2_jwt_and_jwks_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = _gen_idp_keys()
    drv = _FakeDriver()
    eng = OidcAuthEngine(drv)
    monkeypatch.setenv("FLOCK_SECRET_OIDC_TEST_SECRET", "super-secret-value")

    def _sync_break_glass(ttl_val: str, principal: str = "principal_operator") -> str:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            launcher.cmd_auth(["break-glass", "--principal", principal, "--ttl", ttl_val])
        return buf.getvalue()

    async def _run() -> None:
        cfg_strict = await eng.load_auth_runtime_config()
        assert cfg_strict.cnsa2_strict is True

        async def _fake_get_jwks(_cfg: OidcRuntimeConfig, _uri: str, *, force_refetch: bool = False):
            return keys["jwks"]

        monkeypatch.setattr(eng, "_get_jwks", _fake_get_jwks)
        now = int(time.time())
        base_claims = {
            "iss": cfg_strict.issuer_url,
            "sub": "user-42",
            "aud": cfg_strict.client_id,
            "iat": now,
            "nbf": now - 5,
            "exp": now + 600,
            "nonce": "nonce-xyz",
            "tid": "tenant-1",
            "groups": ["Flock-Users"],
        }

        # Valid RS384 (RSA-3072) & ES384 (P-384) pass strict CNSA 2.0
        tok_rs384 = jwt.encode(base_claims, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})
        out1 = await eng.verify_id_token(tok_rs384, cfg=cfg_strict, expected_nonce="nonce-xyz", jwks_uri="https://idp.enterprise.example/jwks")
        assert out1["sub"] == "user-42"

        tok_es384 = jwt.encode(base_claims, keys["ec384"], algorithm="ES384", headers={"kid": "k-ec384"})
        out2 = await eng.verify_id_token(tok_es384, cfg=cfg_strict, expected_nonce="nonce-xyz", jwks_uri="https://idp.enterprise.example/jwks")
        assert out2["sub"] == "user-42"

        # Rejected algorithms & key sizes under cnsa2_strict=True
        for bad_name, tok in [
            ("RS256_strict", jwt.encode(base_claims, keys["rsa3072"], algorithm="RS256", headers={"kid": "k-rsa3072"})),
            ("ES256_strict", jwt.encode(base_claims, keys["ec256"], algorithm="ES256", headers={"kid": "k-ec256"})),
            ("RSA2048_strict", jwt.encode(base_claims, keys["rsa2048"], algorithm="RS384", headers={"kid": "k-rsa2048"})),
            ("alg_none", jwt.encode(base_claims, None, algorithm="none", headers={"kid": "k-rsa3072"})),
            ("HS256", jwt.encode(base_claims, "hmac-secret-key-at-least-32-bytes-long", algorithm="HS256", headers={"kid": "k-rsa3072"})),
            ("crit_hdr", jwt.encode(base_claims, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072", "crit": ["exp"]})),
            ("missing_kid", jwt.encode(base_claims, keys["rsa3072"], algorithm="RS384")),
            ("wrong_aud", jwt.encode({**base_claims, "aud": "wrong-app"}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})),
            ("multi_aud_wrong_azp", jwt.encode({**base_claims, "aud": [cfg_strict.client_id, "other"], "azp": "other"}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})),
            ("expired", jwt.encode({**base_claims, "exp": now - 120}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})),
            ("future_iat", jwt.encode({**base_claims, "iat": now + 300}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})),
            ("wrong_nonce", jwt.encode({**base_claims, "nonce": "evil-nonce"}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})),
            ("wrong_tid", jwt.encode({**base_claims, "tid": "evil-tenant"}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})),
        ]:
            with pytest.raises(OidcAuthError, match=r"\[1003\]"), pytest.MonkeyPatch.context():
                await eng.verify_id_token(tok, cfg=cfg_strict, expected_nonce="nonce-xyz", jwks_uri="https://idp.enterprise.example/jwks")
            assert bad_name

        # cnsa2_strict=False permits RS256 (RSA-2048) & ES256, but still rejects none/HS256
        drv.provider["data"]["cnsa2_strict"] = False
        cfg_compat = await eng.load_auth_runtime_config()
        tok_rs256 = jwt.encode(base_claims, keys["rsa2048"], algorithm="RS256", headers={"kid": "k-rsa2048"})
        tok_es256 = jwt.encode(base_claims, keys["ec256"], algorithm="ES256", headers={"kid": "k-ec256"})
        assert (await eng.verify_id_token(tok_rs256, cfg=cfg_compat, expected_nonce="nonce-xyz", jwks_uri="https://idp.enterprise.example/jwks"))["sub"] == "user-42"
        assert (await eng.verify_id_token(tok_es256, cfg=cfg_compat, expected_nonce="nonce-xyz", jwks_uri="https://idp.enterprise.example/jwks"))["sub"] == "user-42"
        for alg_tok in (
            jwt.encode(base_claims, None, algorithm="none", headers={"kid": "k-rsa2048"}),
            jwt.encode(base_claims, "hmac-secret-key-at-least-32-bytes-long", algorithm="HS256", headers={"kid": "k-rsa2048"}),
        ):
            with pytest.raises(OidcAuthError):
                await eng.verify_id_token(alg_tok, cfg=cfg_compat, expected_nonce="nonce-xyz", jwks_uri="https://idp.enterprise.example/jwks")

        # Entra overage fail-closed
        with pytest.raises(OidcAuthError, match="overage"):
            eng._resolve_role_from_claims({"_claim_names": {"groups": "src1"}}, cfg_strict)
        with pytest.raises(OidcAuthError, match="overage"):
            eng._resolve_role_from_claims({"hasgroups": True}, cfg_strict)

    asyncio.run(_run())


def test_offline_ssrf_issuer_return_to_and_pkce_csrf_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = _gen_idp_keys()
    drv = _FakeDriver()
    eng = OidcAuthEngine(drv)
    monkeypatch.setenv("FLOCK_SECRET_OIDC_TEST_SECRET", "super-secret-value")

    # 1. Issuer & return_to validation
    for bad_iss in (
        "https://login.microsoftonline.com/common/v2.0",
        "https://login.microsoftonline.com/organizations/v2.0",
        "https://login.microsoftonline.com/consumers/v2.0",
        "http://idp.enterprise.example/tenant-1",
        "https://user:pass@idp.enterprise.example/tenant-1",
    ):
        with pytest.raises(OidcAuthError):
            validate_issuer_url(bad_iss)

    assert validate_return_to("/") == "/"
    assert validate_return_to("/apps/credits?tab=1") == "/apps/credits?tab=1"
    for bad_ret in ("//evil.com", "/%2f/evil.com", "/\\evil.com", "https://evil.com"):
        with pytest.raises(OidcAuthError):
            validate_return_to(bad_ret)

    assert canonicalize_redirect_origin("https://portal.enterprise.example:443/") == "https://portal.enterprise.example"
    with pytest.raises(InvalidParamsError):
        canonicalize_redirect_origin("http://portal.enterprise.example")

    # 2. SSRF URL & pinned IP checks + redirect ban
    for bad_url in (
        "http://idp.enterprise.example/jwks",
        "https://127.0.0.1/jwks",
        "https://evil.other.example/jwks",
        "https://idp.local/jwks",
    ):
        with pytest.raises(SecurityCapabilityError):
            validate_and_pin_oidc_url(bad_url, allowed_hosts=["idp.enterprise.example"], allow_private_network=False)

    def _fake_addr_private(_host: str, port: int, **_kw: Any):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.168.10.50", port))]

    with monkeypatch.context() as mp:
        mp.setattr(socket, "getaddrinfo", _fake_addr_private)
        with pytest.raises(SecurityCapabilityError, match="forbidden IP"):
            validate_and_pin_oidc_url("https://idp.enterprise.example/jwks", allowed_hosts=["idp.enterprise.example"], allow_private_network=False)
        _p, h, p_num, pinned = validate_and_pin_oidc_url(
            "https://idp.enterprise.example/jwks", allowed_hosts=["idp.enterprise.example"], allow_private_network=True
        )
        assert h == "idp.enterprise.example" and p_num == 443 and pinned[0][2] == "192.168.10.50"

    def _fake_addr_meta(_host: str, port: int, **_kw: Any):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("169.254.169.254", port))]

    with monkeypatch.context() as mp:
        mp.setattr(socket, "getaddrinfo", _fake_addr_meta)
        with pytest.raises(SecurityCapabilityError, match="forbidden IP"):
            validate_and_pin_oidc_url("https://idp.enterprise.example/jwks", allowed_hosts=["idp.enterprise.example"], allow_private_network=True)

    # 3. PKCE + single-use GETDEL + login-CSRF + break-glass resilience when provider broken
    def _sync_break_glass(ttl_val: str, principal: str = "principal_operator") -> str:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            launcher.cmd_auth(["break-glass", "--principal", principal, "--ttl", ttl_val])
        return buf.getvalue()

    async def _run() -> None:
        cfg = await eng.load_auth_runtime_config()

        async def _fake_disc(_cfg: OidcRuntimeConfig, *, force: bool = False):
            return {
                "issuer": cfg.issuer_url,
                "authorization_endpoint": "https://idp.enterprise.example/oauth2/authorize",
                "token_endpoint": "https://idp.enterprise.example/oauth2/token",
                "jwks_uri": "https://idp.enterprise.example/oauth2/jwks",
                "end_session_endpoint": "https://idp.enterprise.example/oauth2/logout",
            }

        exchanged: list[dict[str, str]] = []

        async def _fake_ssrf(url: str, *, cfg: OidcRuntimeConfig, method: str = "GET", form_data: dict[str, str] | None = None):
            if url.endswith("/oauth2/token"):
                exchanged.append(dict(form_data or {}))
                # Pull nonce from EKV/state indirectly by encoding id_token after verifying code_verifier
                return {"id_token": tok_holder["tok"]}
            return {"keys": keys["jwks"]}

        monkeypatch.setattr(eng, "get_discovery_metadata", _fake_disc)
        monkeypatch.setattr(eng, "_ssrf_fetch_json", _fake_ssrf)
        tok_holder: dict[str, str] = {}

        login_res = await eng.handle_oidc_login({"return_to": "/apps/credits", "client_ip": "198.51.100.10"})
        assert login_res["http_status"] == 302
        tx_cookie = login_res["set_tx_cookie"]
        loc_q = dict(
            part.split("=", 1)
            for part in login_res["location"].split("?", 1)[1].split("&")
        )
        import urllib.parse
        state_tok = urllib.parse.unquote(loc_q["state"])
        nonce = urllib.parse.unquote(loc_q["nonce"])
        code_challenge = urllib.parse.unquote(loc_q["code_challenge"])
        assert loc_q["code_challenge_method"] == "S256"

        now = int(time.time())
        tok_holder["tok"] = jwt.encode(
            {
                "iss": cfg.issuer_url,
                "sub": "sub-999",
                "aud": cfg.client_id,
                "iat": now,
                "nbf": now - 5,
                "exp": now + 600,
                "nonce": nonce,
                "tid": "tenant-1",
                "groups": ["Flock-Admins"],
                "preferred_username": "alice",
            },
            keys["ec384"],
            algorithm="ES384",
            headers={"kid": "k-ec384"},
        )

        # Login-CSRF mismatch consumes state cleanly and rejects 403
        bad_csrf_res = await eng.handle_oidc_callback(
            {"query_params": {"state": state_tok, "code": "code1"}, "tx_cookie": "wrong-tx", "client_ip": "198.51.100.10"}
        )
        assert bad_csrf_res["http_status"] == 403 and bad_csrf_res["clear_tx_cookie"] is True

        # Replaying same state fails 400 (GETDEL already deleted it)
        replay_res = await eng.handle_oidc_callback(
            {"query_params": {"state": state_tok, "code": "code1"}, "tx_cookie": tx_cookie, "client_ip": "198.51.100.10"}
        )
        assert replay_res["http_status"] == 400

        # Valid end-to-end callback mints __Host-flock_session cookie + PKCE code_verifier matches S256
        login2 = await eng.handle_oidc_login({"return_to": "/apps/credits", "client_ip": "198.51.100.10"})
        tx2 = login2["set_tx_cookie"]
        loc2 = dict(p.split("=", 1) for p in login2["location"].split("?", 1)[1].split("&"))
        st2 = urllib.parse.unquote(loc2["state"])
        n2 = urllib.parse.unquote(loc2["nonce"])
        ch2 = urllib.parse.unquote(loc2["code_challenge"])
        tok_holder["tok"] = jwt.encode(
            {
                "iss": cfg.issuer_url,
                "sub": "sub-999",
                "aud": cfg.client_id,
                "iat": now,
                "nbf": now - 5,
                "exp": now + 600,
                "nonce": n2,
                "tid": "tenant-1",
                "groups": ["Flock-Admins"],
                "preferred_username": "alice",
            },
            keys["ec384"],
            algorithm="ES384",
            headers={"kid": "k-ec384"},
        )
        cb_ok = await eng.handle_oidc_callback(
            {"query_params": {"state": st2, "code": "code2"}, "tx_cookie": tx2, "client_ip": "198.51.100.10"}
        )
        assert cb_ok["http_status"] == 302
        assert cb_ok["location"] == "/apps/credits"
        assert cb_ok["set_session_cookie"]
        assert exchanged and exchanged[-1]["code_verifier"]
        import base64
        expected_ch = base64.urlsafe_b64encode(hashlib.sha256(exchanged[-1]["code_verifier"].encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        assert expected_ch == ch2

        # Break-glass resilience when identity.provider.oidc_default is incomplete/disabled
        drv.settings["identity.auth_mode"] = "schnorr"
        drv.provider["enabled"] = False
        drv.provider["data"]["client_id"] = ""
        gw_cfg = await eng.compute_gateway_auth_config("http.portal", enable_oidc_auth=True)
        assert gw_cfg["oidc_enabled"] is False
        assert gw_cfg["allowed_origins"] == []

        bg = await eng.mint_break_glass_session(principal_id="principal_operator", ttl_sec=120)
        sess_probe = await eng.handle_oidc_session({"session_cookie": bg["cookie_value"], "client_ip": "127.0.0.1"})
        assert sess_probe["authenticated"] is True and sess_probe["principal_id"] == "principal_operator"
        logout_res = await eng.handle_oidc_logout(
            {"session_cookie": bg["cookie_value"], "csrf_token": bg["csrf_token"], "client_ip": "127.0.0.1"}
        )
        assert logout_res["http_status"] == 200 and logout_res["clear_session_cookie"] is True

    asyncio.run(_run())


def test_offline_gateway_cookie_stripping_and_ws_revocation(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Verify _dispatch_inbound_endpoint ignores ambient cookies on public / header_secret routes
    published_envelopes: list[dict[str, Any]] = []

    async def _fake_pub(env: dict[str, Any], timeout_sec: float = 25.0):
        published_envelopes.append(dict(env))
        return {"status": "ok", "http_status": 200, "result": {"ok": True}}

    async def _fake_load_ep(force_refresh: bool = False):
        return [
            {
                "class_path": "legislation.endpoint.public_list",
                "node_id": "public_list",
                "data": {
                    "direction": "inbound",
                    "http_method": "GET",
                    "route_path": "/api/public/list",
                    "auth_mode": "public",
                    "target_workflow": "legislation.dashboard.list",
                },
            }
        ]

    monkeypatch.setattr(edge_gateway, "_publish_and_await_ingress", _fake_pub)
    monkeypatch.setattr(edge_gateway, "_load_worker_endpoints", _fake_load_ep)
    monkeypatch.setattr(edge_gateway, "is_class_path_allowed", lambda _cp: True)

    def _sync_break_glass(ttl_val: str, principal: str = "principal_operator") -> str:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            launcher.cmd_auth(["break-glass", "--principal", principal, "--ttl", ttl_val])
        return buf.getvalue()

    async def _run() -> None:
        fake_req = SimpleNamespace(
            method="GET",
            path="/api/public/list",
            remote="127.0.0.1",
            can_read_body=False,
            query={},
            headers={"X-Flock-Principal": "principal_operator", "X-Flock-CSRF": "csrf_abc"},
            cookies={"__Host-flock_session": "ambient-cookie-val"},
        )
        ep_row = (await _fake_load_ep())[0]
        resp = await edge_gateway._dispatch_inbound_endpoint(fake_req, ep_row, {}, is_cache_miss_probe=False)
        assert resp.status == 200
        env = published_envelopes[-1]
        assert "principal_id" not in env
        assert "session_cookie" not in env
        assert "csrf_token" not in env

        # 2. _WsHub immediate close on SESSION_REVOKED (code=4001)
        hub = edge_gateway._WsHub()
        sent: list[tuple[str, str]] = []
        closed: list[tuple[str, int]] = []

        class _FakeWs:
            def __init__(self, tag: str) -> None:
                self.tag = tag
                self.closed = False

            async def send_str(self, data: str) -> None:
                sent.append((self.tag, data))

            async def close(self, *, code: int = 1000, message: bytes = b"") -> None:
                self.closed = True
                closed.append((self.tag, code))

        s_target = edge_gateway._WsSession(ws=_FakeWs("target"), principal_id="ident_alice", role_id="member", sid_hash="hash_1")
        s_other_tab = edge_gateway._WsSession(ws=_FakeWs("other_tab"), principal_id="ident_alice", role_id="member", sid_hash="hash_2")
        hub.sessions.add(s_target)
        hub.sessions.add(s_other_tab)

        await hub.dispatch_message(
            "portal:events:broadcast",
            json.dumps({"type": "SESSION_REVOKED", "principal_id": "ident_alice", "sid_hashes": ["hash_1"]}),
        )
        assert ("target", 4001) in closed
        assert all(tag != "other_tab" for tag, _ in closed)
        assert any(tag == "target" and "session_revoked" in data for tag, data in sent)

    asyncio.run(_run())


def test_offline_origin_validator_and_crypto_pqc_static_guard() -> None:
    # Allowed origins enforce strict canonical equality without trusting Host header
    req_spoof = SimpleNamespace(
        headers={"Origin": "https://evil.example", "Host": "evil.example"}
    )
    assert edge_gateway._is_origin_allowed(req_spoof, ["https://portal.flockv.com"], require_explicit_allowlist=True) is False
    req_good = SimpleNamespace(
        headers={"Origin": "https://portal.flockv.com:443", "Host": "localhost:18085"}
    )
    assert edge_gateway._is_origin_allowed(req_good, ["https://portal.flockv.com"], require_explicit_allowlist=True) is True
    assert edge_gateway._is_origin_allowed(req_good, [], require_explicit_allowlist=True) is False
    # Break-glass / homelab coexistence with empty explicit allowlist uses Host header
    req_local = SimpleNamespace(headers={"Origin": "http://127.0.0.1:18085", "Host": "127.0.0.1:18085"})
    assert edge_gateway._is_origin_allowed(req_local, [], require_explicit_allowlist=False) is True

    # Ensure sdk/crypto_pqc.py keeps strict rc == 1 guards
    pqc_src = (REPO_ROOT / "sdk" / "crypto_pqc.py").read_text(encoding="utf-8")
    assert "def derive_signing_public_spki" in pqc_src
    assert "if rc:" not in pqc_src and "if not rc:" not in pqc_src


# ═════════════════════════════════════════════════════════════════════════════
# 2. LIVE SANDBOX SUITE (DB, SEC-13, EKV SESSIONS, GATEWAY HTTP, WS, BREAK-GLASS)
# ═════════════════════════════════════════════════════════════════════════════


def test_live_schema_settings_bundle_and_sec13() -> None:
    def _sync_break_glass(ttl_val: str, principal: str = "principal_operator") -> str:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            launcher.cmd_auth(["break-glass", "--principal", principal, "--ttl", ttl_val])
        return buf.getvalue()

    async def _run() -> None:
        rows = await _db_query(
            """
            SELECT class_path, is_locked, data->>'value' AS val,
                   public.fn_setting_value_error(data) AS err,
                   public.fn_is_managed_catalog_node(class_path, kind, tier, parent_class_path) AS managed,
                   public.fn_is_managed_setting_node(class_path, kind) AS managed_setting,
                   public.fn_is_seed_auth_provider_node(class_path, kind) AS seed_ap
            FROM public.catalog_nodes
            WHERE class_path IN (
                'identity.auth_mode',
                'identity.active_auth_provider',
                'identity.session_ttl_sec',
                'identity.session_idle_ttl_sec',
                'identity.provider',
                'identity.provider.oidc_default',
                'identity.oidc.link_user',
                'identity.oidc.unlink_user',
                'identity.oidc.revoke_sessions'
            )
            ORDER BY class_path;
            """
        )
        by_cp = {r["class_path"]: r for r in rows}
        assert len(by_cp) == 9
        for s_cp in ("identity.auth_mode", "identity.active_auth_provider", "identity.session_ttl_sec", "identity.session_idle_ttl_sec"):
            assert by_cp[s_cp]["is_locked"] is False
            assert by_cp[s_cp]["err"] == ""
            assert by_cp[s_cp]["managed"] is False
            assert by_cp[s_cp]["managed_setting"] is True

        assert by_cp["identity.provider"]["is_locked"] is True
        assert by_cp["identity.provider.oidc_default"]["is_locked"] is False
        assert by_cp["identity.provider.oidc_default"]["managed"] is False
        assert by_cp["identity.provider.oidc_default"]["seed_ap"] is True
        for wf_cp in ("identity.oidc.link_user", "identity.oidc.unlink_user", "identity.oidc.revoke_sessions"):
            assert by_cp[wf_cp]["is_locked"] is True

        idx_rows = await _db_query(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexname = 'idx_catalog_nodes_oidc_iss_sub';"
        )
        assert len(idx_rows) == 1

        # Test SEC-13: non-admin cannot mutate metadata.oidc or metadata.oidc_role_sync
        test_pid = f"ident_test_sec13_{uuid.uuid4().hex[:8]}"
        test_cp = f"identity.user.{test_pid}"
        try:
            await _db_exec(
                """
                INSERT INTO public.catalog_nodes (
                    class_path, parent_class_path, node_id, kind, domain, tier,
                    title, description, owner_principal_id, version_num, enabled, is_locked,
                    allowed_surfaces, input_schema, output_schema, data
                ) VALUES (
                    $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',
                    'Test User', 'Batch 9B test user', 'principal_operator', 1, true, false,
                    ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb,
                    '{"role":"member","type":"user","oidc":{"iss":"https://idp.example","sub":"sub1"}}'::jsonb
                );
                """,
                [test_cp, test_pid],
            )
            try:
                tamper_res = await _trigger_wf(
                    "identity.primitive.save_identity",
                    {
                        "target_principal_id": test_pid,
                        "display_name": "Test User",
                        "identity_type": "user",
                        "target_role": "member",
                        "metadata": {"oidc": {"iss": "https://evil.idp", "sub": "admin"}, "oidc_role_sync": False},
                    },
                    principal_id=test_pid,
                    role_id="member",
                )
                assert tamper_res.get("status") == "error" or (tamper_res.get("data") or {}).get("status") == "failed"
            except FlockError as exc:
                assert "1003" in str(exc)

            # Unique (iss, sub) partial index collision check
            dup_pid = f"ident_test_dup_{uuid.uuid4().hex[:8]}"
            with pytest.raises((FlockError, AssertionError)):
                await _db_exec(
                    """
                    INSERT INTO public.catalog_nodes (
                        class_path, parent_class_path, node_id, kind, domain, tier,
                        title, description, owner_principal_id, version_num, enabled, is_locked,
                        allowed_surfaces, input_schema, output_schema, data
                    ) VALUES (
                        $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',
                        'Dup User', 'Dup test', 'principal_operator', 1, true, false,
                        ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb,
                        '{"role":"member","type":"user","oidc":{"iss":"https://idp.example","sub":"sub1"}}'::jsonb
                    );
                    """,
                    [f"identity.user.{dup_pid}", dup_pid],
                )
        finally:
            await _db_exec("DELETE FROM public.catalog_nodes WHERE node_id = $1::text;", [test_pid])

    asyncio.run(_run())


def test_live_gateway_endpoints_break_glass_ws_and_auth_mode() -> None:
    """
    Live end-to-end verification across:
      - Multi-worker /auth/oidc/session gating (200 on http.portal, 404 on household/legislation/news)
      - `./fos auth break-glass` CLI + audit_ledger + ML-DSA-87 session + Portal API call
      - Passive GET /auth/oidc/session never advancing idle_exp
      - Dual-credential HTTP 400 + X-Flock-Principal spoofing ignored + strict Origin 403
      - EKV session tamper rejection
      - Live WS mode="session" + immediate 4001 close on revoke_principal_sessions
      - Auth-mode OIDC blocking Schnorr (403) and clean restoration to 'schnorr'
    """

    def _sync_break_glass(ttl_val: str, principal: str = "principal_operator") -> str:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            launcher.cmd_auth(["break-glass", "--principal", principal, "--ttl", ttl_val])
        return buf.getvalue()

    async def _run() -> None:
        ekv_url, ekv_kw = resolve_ekv_connection_kwargs(EKV_HOST_URL)
        r_cli = redis.from_url(ekv_url, **ekv_kw, decode_responses=True)
        revoked_hashes: list[str] = []
        _reg_keys = r_cli.keys("auth:reg_limit:*")
        if _reg_keys:
            r_cli.delete(*_reg_keys)

        try:
            async with aiohttp.ClientSession() as http:
                # 1. Worker opt-in gating across 4 live gateways
                async with http.get(f"{PORTAL_HTTP_URL}/auth/oidc/session") as resp:
                    assert resp.status == 200
                    assert "no-store" in (resp.headers.get("Cache-Control") or "").lower()
                    body = await resp.json()
                    assert body["authenticated"] is False and body["auth_mode"] == "schnorr"

                for disabled_url in (HOUSEHOLD_HTTP_URL, LEGISLATION_HTTP_URL, NEWS_HTTP_URL):
                    try:
                        async with http.get(f"{disabled_url}/auth/oidc/session") as resp:
                            assert resp.status == 404, f"Expected 404 on {disabled_url}/auth/oidc/session, got {resp.status}"
                    except aiohttp.ClientError:
                        pass

                # 2. Break-glass TTL > 900 rejected
                with pytest.raises(SystemExit):
                    launcher.cmd_auth(["break-glass", "--ttl", "901"])

                # 3. Mint real break-glass session via CLI helper (verify audit_ledger + output format)
                cli_out = await asyncio.to_thread(_sync_break_glass, "120")
                assert "__Host-flock_session" in cli_out
                assert "?token=" not in cli_out and "?sid=" not in cli_out

                cookie_val = ""
                csrf_tok = ""
                for line in cli_out.splitlines():
                    if "Cookie Value:" in line:
                        cookie_val = line.split(":", 1)[1].strip()
                    elif "CSRF Token" in line and ":" in line:
                        csrf_tok = line.split(":", 1)[1].strip()
                assert cookie_val and csrf_tok
                sid_hash = hashlib.sha384(cookie_val.encode("utf-8")).hexdigest()
                revoked_hashes.append(sid_hash)

                aud_rows = await _db_query(
                    "SELECT action, resource, payload->>'ttl_sec' AS ttl FROM public.audit_ledger "
                    "WHERE action = 'BREAK_GLASS_SESSION_MINTED' ORDER BY timestamp DESC LIMIT 1;"
                )
                assert aud_rows and aud_rows[0]["resource"] == "principal_operator" and aud_rows[0]["ttl"] == "120"

                # 4. Passive GET /auth/oidc/session returns ML-DSA-87 details and NEVER advances idle_exp
                hdrs_cookie = {"Cookie": f"__Host-flock_session={cookie_val}"}
                async with http.get(f"{PORTAL_HTTP_URL}/auth/oidc/session", headers=hdrs_cookie) as s1:
                    assert s1.status == 200
                    s1_data = await s1.json()
                    assert s1_data["authenticated"] is True
                    assert s1_data["suite"] == "cnsa2-mldsa87-sha512"
                    assert s1_data["idle_exp"] <= s1_data["exp"]
                    idle_1 = s1_data["idle_exp"]

                await asyncio.sleep(1.1)
                async with http.get(f"{PORTAL_HTTP_URL}/auth/oidc/session", headers=hdrs_cookie) as s2:
                    s2_data = await s2.json()
                    assert s2_data["idle_exp"] == idle_1, "Passive session probe must NOT advance idle_exp"

                # 5. Live authenticated POST /api/edge/system/crypto/inventory using session + CSRF + Origin
                api_hdrs = {
                    "Content-Type": "application/json",
                    "Origin": PORTAL_HTTP_URL,
                    "X-Flock-CSRF": csrf_tok,
                    "Cookie": f"__Host-flock_session={cookie_val}",
                }
                async with http.post(f"{PORTAL_HTTP_URL}/api/edge/system/crypto/inventory", headers=api_hdrs, json={}) as inv_resp:
                    assert inv_resp.status == 200
                    inv_body = await inv_resp.json()
                    assert inv_body["status"] == "ok"
                    inv_res = inv_body["result"]["result"] if "result" in (inv_body.get("result") or {}) else inv_body["result"]
                    assert "oidc_sso" in inv_res.get("surfaces", {})

                # 6. Dual-credential (cookie + npub/nostr_event) -> 400
                async with http.post(
                    f"{PORTAL_HTTP_URL}/api/edge/system/crypto/inventory",
                    headers={**api_hdrs, "X-Flock-Npub": "npub1000000000000000000000000000000000000000000000000000000"},
                    json={"nostr_event": {"sig": "00"}},
                ) as dual_resp:
                    assert dual_resp.status == 400

                # 7. Cross-origin / missing-Origin on cookie-bearing POST -> 403
                async with http.post(
                    f"{PORTAL_HTTP_URL}/api/edge/system/crypto/inventory",
                    headers={"Content-Type": "application/json", "X-Flock-CSRF": csrf_tok, "Cookie": f"__Host-flock_session={cookie_val}"},
                    json={},
                ) as no_orig_resp:
                    assert no_orig_resp.status == 403

                # 8. Unauthenticated X-Flock-Principal spoofing -> 401
                async with http.post(
                    f"{PORTAL_HTTP_URL}/api/edge/system/crypto/inventory",
                    headers={"Content-Type": "application/json", "X-Flock-Principal": "principal_operator"},
                    json={},
                ) as spoof_resp:
                    assert spoof_resp.status == 401

                # 9. WebSocket mode="session" + immediate 4001 close upon revoke_sessions
                ws_url = f"{PORTAL_HTTP_URL}/ws"
                async with http.ws_connect(
                    ws_url,
                    headers={"Origin": PORTAL_HTTP_URL, "Cookie": f"__Host-flock_session={cookie_val}"},
                ) as ws:
                    await ws.send_json({"type": "auth", "mode": "session", "csrf_token": csrf_tok})
                    first = await ws.receive_json(timeout=5.0)
                    assert first["type"] == "auth_ok" and first["principal_id"] == "principal_operator"

                    # Trigger logout on a second short-lived session OR revoke principal sessions
                    wf_cli = UdsClient(WF_SOCK, timeout=15.0)
                    try:
                        await wf_cli.call("revoke_principal_sessions", {"principal_id": "principal_operator", "_t1_authorized": True, "_caller_principal": {"principal_id": "system", "role_id": "admin"}})
                    finally:
                        await wf_cli.close()

                    rev_frame = await ws.receive(timeout=5.0)
                    if rev_frame.type == aiohttp.WSMsgType.TEXT:
                        parsed_rev = json.loads(rev_frame.data)
                        assert parsed_rev["type"] == "session_revoked"
                        close_frame = await ws.receive(timeout=5.0)
                        assert close_frame.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
                    else:
                        assert rev_frame.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)

                # 10. Mint second break-glass, verify EKV ML-DSA-87 signature tampering fails 401, and logout clears cookies cleanly
                cli_out2 = await asyncio.to_thread(_sync_break_glass, "120")
                cookie2 = next(l.split(":", 1)[1].strip() for l in cli_out2.splitlines() if "Cookie Value:" in l)
                csrf2 = next(l.split(":", 1)[1].strip() for l in cli_out2.splitlines() if "CSRF Token" in l and ":" in l)
                sh2 = hashlib.sha384(cookie2.encode("utf-8")).hexdigest()
                revoked_hashes.append(sh2)

                # Wrong CSRF on logout -> 403
                async with http.post(
                    f"{PORTAL_HTTP_URL}/auth/oidc/logout",
                    headers={"Origin": PORTAL_HTTP_URL, "Content-Type": "application/json", "X-Flock-CSRF": "wrong", "Cookie": f"__Host-flock_session={cookie2}"},
                    json={},
                ) as bad_lo:
                    assert bad_lo.status == 403

                # Good logout -> 200 + strict __Host- cookie expiration header (zero Domain=)
                async with http.post(
                    f"{PORTAL_HTTP_URL}/auth/oidc/logout",
                    headers={"Origin": PORTAL_HTTP_URL, "Content-Type": "application/json", "X-Flock-CSRF": csrf2, "Cookie": f"__Host-flock_session={cookie2}"},
                    json={},
                ) as ok_lo:
                    assert ok_lo.status == 200
                    set_cookies = ok_lo.headers.getall("Set-Cookie", [])
                    assert any("__Host-flock_session=" in sc and "HttpOnly" in sc and "Secure" in sc and "SameSite=Lax" in sc and "Path=/" in sc and "Domain=" not in sc for sc in set_cookies)

                # Tampered ML-DSA-87 EKV envelope -> 401
                cli_out3 = await asyncio.to_thread(_sync_break_glass, "120")
                cookie3 = next(l.split(":", 1)[1].strip() for l in cli_out3.splitlines() if "Cookie Value:" in l)
                csrf3 = next(l.split(":", 1)[1].strip() for l in cli_out3.splitlines() if "CSRF Token" in l and ":" in l)
                sh3 = hashlib.sha384(cookie3.encode("utf-8")).hexdigest()
                revoked_hashes.append(sh3)

                raw_ekv = json.loads(r_cli.get(f"auth:session:{sh3}"))
                sig_b64 = raw_ekv["signed_token"]["sig_b64"]
                tampered_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
                raw_ekv["signed_token"]["sig_b64"] = tampered_sig
                r_cli.set(f"auth:session:{sh3}", json.dumps(raw_ekv), ex=120)

                async with http.post(
                    f"{PORTAL_HTTP_URL}/api/edge/system/crypto/inventory",
                    headers={"Origin": PORTAL_HTTP_URL, "Content-Type": "application/json", "X-Flock-CSRF": csrf3, "Cookie": f"__Host-flock_session={cookie3}"},
                    json={},
                ) as tamp_resp:
                    assert tamp_resp.status == 401

                # 11. Homelab Schnorr coexistence (no Origin header) passes, then switching to 'oidc' blocks Schnorr (403) + SEC-13 npub block
                from sdk.crypto.schnorr import Schnorr
                sk_hex, pk_hex = Schnorr.generate_keypair()
                canon_res = DagEngineDriver._canonicalize_pubkey(pk_hex)
                assert canon_res is not None
                _, canon_npub = canon_res
                ev_content = json.dumps({})
                ev_created = int(time.time())
                ev_hash = hashlib.sha256(ev_content.encode("utf-8")).hexdigest()
                ev_tags = [["target", "room.public.list"], ["payload", ev_hash]]
                ev_ser = json.dumps([0, pk_hex, ev_created, 27235, ev_tags, ev_content], separators=(",", ":"))
                ev_id = hashlib.sha256(ev_ser.encode("utf-8")).digest()
                ev_sig = Schnorr.sign(sk_hex, ev_id)
                schnorr_hdrs = {"Content-Type": "application/json", "X-Flock-Npub": pk_hex}
                schnorr_body = {
                    "npub": pk_hex,
                    "nostr_event": {
                        "id": ev_id.hex(),
                        "pubkey": pk_hex,
                        "created_at": ev_created,
                        "kind": 27235,
                        "tags": ev_tags,
                        "content": ev_content,
                        "sig": ev_sig,
                    },
                }
                # Look up guest pid created during Schnorr probe so we can clean up afterwards
                async with http.post(f"{PORTAL_HTTP_URL}/api/edge/room/public/list", headers=schnorr_hdrs, json=schnorr_body) as s_ok:
                    assert s_ok.status == 200
                guest_pid = f"ident_edge_{hashlib.sha256(canon_npub.encode('utf-8')).hexdigest()[:32]}"
                oidc_sec13_pid = f"ident_test_oidc_npub_{uuid.uuid4().hex[:8]}"

                try:
                    await _db_exec(
                        """
                        INSERT INTO public.catalog_nodes (
                            class_path, parent_class_path, node_id, kind, domain, tier,
                            title, description, owner_principal_id, version_num, enabled, is_locked,
                            allowed_surfaces, input_schema, output_schema, data
                        ) VALUES (
                            $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',
                            'OIDC Npub Block Test', 'Batch 9B test', 'principal_operator', 1, true, false,
                            ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb,
                            '{"role":"member","type":"user","oidc":{"iss":"https://idp.example","sub":"npub-block-sub"}}'::jsonb
                        );
                        """,
                        [f"identity.user.{oidc_sec13_pid}", oidc_sec13_pid],
                    )
                    res_mode = await _trigger_wf(
                        "system.settings.set",
                        {"class_path": "identity.auth_mode", "value": "oidc"},
                    )
                    assert (res_mode.get("data") or {}).get("status") == "completed"

                    # Adding npub to OIDC-bound user must fail [1003] when auth_mode='oidc'
                    try:
                        npub_fail = await _trigger_wf(
                            "identity.primitive.save_identity",
                            {
                                "target_principal_id": oidc_sec13_pid,
                                "display_name": "OIDC Npub Block Test",
                                "identity_type": "user",
                                "target_role": "member",
                                "npub": pk_hex,
                            },
                        )
                        assert npub_fail.get("status") == "error" or (npub_fail.get("data") or {}).get("status") == "failed"
                    except FlockError as exc:
                        assert "1003" in str(exc)

                    async with http.post(
                        f"{PORTAL_HTTP_URL}/api/edge/room/public/list",
                        headers=schnorr_hdrs,
                        json=schnorr_body,
                    ) as oidc_only_resp:
                        assert oidc_only_resp.status == 403
                finally:
                    await _trigger_wf(
                        "system.settings.set",
                        {"class_path": "identity.auth_mode", "value": "schnorr"},
                    )
                    await asyncio.sleep(1.2)
                    await _db_exec("DELETE FROM public.catalog_nodes WHERE node_id IN ($1::text, $2::text);", [guest_pid, oidc_sec13_pid])
                    await _db_exec("DELETE FROM public.room_memberships WHERE principal_id IN ($1::text, $2::text);", [guest_pid, oidc_sec13_pid])
                    r_cli.hdel("auth:platform_to_user", canon_npub, pk_hex)
        finally:
            for sh in revoked_hashes:
                r_cli.delete(f"auth:session:{sh}")
            r_cli.delete("auth:principal_sessions:principal_operator")
            _reg_keys = r_cli.keys("auth:reg_limit:*")
            if _reg_keys:
                r_cli.delete(*_reg_keys)
            r_cli.close()

    asyncio.run(_run())


# ═════════════════════════════════════════════════════════════════════════════
# 3. BATCH 9B REMEDIATION REGRESSION SUITE (FINDINGS #1 – #10)
# ═════════════════════════════════════════════════════════════════════════════


def test_offline_findings_1_to_4_gateway_origin_cache_and_schnorr_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = _gen_idp_keys()
    drv = _FakeDriver()
    eng = OidcAuthEngine(drv)
    monkeypatch.setenv("FLOCK_SECRET_OIDC_TEST_SECRET", "super-secret-value")

    async def _run() -> None:
        # Finding #1: compute_gateway_auth_config must NOT leak http.portal's redirect_base_url or
        # disable_legacy_schnorr onto enable_oidc_auth=False workers (gov/news/household).
        drv.settings["identity.auth_mode"] = "oidc"
        non_oidc_cfg = await eng.compute_gateway_auth_config("legislation.portal", enable_oidc_auth=False)
        assert non_oidc_cfg["enable_oidc_auth"] is False
        assert non_oidc_cfg["oidc_enabled"] is False
        assert non_oidc_cfg["disable_legacy_schnorr"] is False
        assert non_oidc_cfg["allowed_origins"] == []
        assert non_oidc_cfg["break_glass_origins"] == []

        portal_cfg = await eng.compute_gateway_auth_config("http.portal", enable_oidc_auth=True)
        assert portal_cfg["enable_oidc_auth"] is True
        assert portal_cfg["oidc_enabled"] is True
        assert portal_cfg["allowed_origins"] == ["https://portal.enterprise.example"]

        # Verify security_headers_middleware allows legislation.portal same-Host POSTs even when OIDC portal is active
        from aiohttp.test_utils import TestClient, TestServer

        monkeypatch.setattr(edge_gateway, "_gateway_config_cache", dict(non_oidc_cfg))
        monkeypatch.setattr(edge_gateway, "_gateway_config_loaded", True)
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache_ts", time.time() + 300.0)

        async def _ok(_req: web.Request) -> web.Response:
            return web.json_response({"status": "ok"})

        app_leg = web.Application(middlewares=[edge_gateway.security_headers_middleware])
        app_leg.router.add_post("/api/public/legislation.dashboard.list", _ok)
        async with TestClient(TestServer(app_leg)) as cli:
            r_gov = await cli.post(
                "/api/public/legislation.dashboard.list",
                headers={"Origin": "https://gov.flockv.com", "Host": "gov.flockv.com", "Content-Type": "application/json"},
                data=b"{}",
            )
            assert r_gov.status == 200
            r_evil = await cli.post(
                "/api/public/legislation.dashboard.list",
                headers={"Origin": "https://evil.example", "Host": "gov.flockv.com", "Content-Type": "application/json"},
                data=b"{}",
            )
            assert r_evil.status == 403

        # Finding #3: EKV failure / missing config MUST NOT cache `{}`; cookies & logout fail closed (403),
        # and /auth/oidc/session probe returns 503 (never 404).
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache", {})
        monkeypatch.setattr(edge_gateway, "_gateway_config_loaded", False)
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache_ts", 0.0)

        async def _fail_redis() -> Any:
            raise ConnectionError("EKV unreachable")

        monkeypatch.setattr(edge_gateway, "get_redis", _fail_redis)
        unavail_cfg = await edge_gateway._load_gateway_config(force_refresh=True)
        assert unavail_cfg.get("_config_unavailable") is True
        assert edge_gateway._gateway_config_loaded is False
        assert edge_gateway._gateway_config_cache == {}

        req_probe = SimpleNamespace()
        denied_resp = await edge_gateway._require_oidc_enabled_on_worker()
        assert denied_resp is not None and denied_resp.status == 503

        app_fail = web.Application(middlewares=[edge_gateway.security_headers_middleware])
        app_fail.router.add_post("/api/edge/room/public/list", _ok)
        app_fail.router.add_post("/auth/oidc/logout", _ok)
        async with TestClient(TestServer(app_fail)) as cli_fail:
            same_host = f"http://{cli_fail.host}:{cli_fail.port}"
            cli_fail.session.cookie_jar.clear()
            r_cookie_fail = await cli_fail.post(
                "/api/edge/room/public/list",
                headers={
                    "Origin": same_host,
                    "Host": f"{cli_fail.host}:{cli_fail.port}",
                    "Cookie": "__Host-flock_session=s_abc",
                    "Content-Type": "application/json",
                },
                data=b"{}",
            )
            assert r_cookie_fail.status == 403
            r_logout_fail = await cli_fail.post(
                "/auth/oidc/logout",
                headers={
                    "Origin": same_host,
                    "Host": f"{cli_fail.host}:{cli_fail.port}",
                    "Content-Type": "application/json",
                },
                data=b"{}",
            )
            assert r_logout_fail.status == 403

        # Non-OIDC worker must reject session cookie (403) in both handle_edge_api and DagEngineDriver
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache", dict(non_oidc_cfg))
        monkeypatch.setattr(edge_gateway, "_gateway_config_loaded", True)
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache_ts", time.time() + 300.0)
        monkeypatch.setattr(edge_gateway, "is_class_path_allowed", lambda _cp: True)
        app_non_oidc = web.Application()
        app_non_oidc.router.add_post("/api/edge/{class_path:.+}", edge_gateway.handle_edge_api)
        async with TestClient(TestServer(app_non_oidc)) as cli_no:
            r_no_sess = await cli_no.post(
                "/api/edge/room/public/list",
                headers={"Cookie": "__Host-flock_session=s_abc", "Content-Type": "application/json"},
                data=b"{}",
            )
            assert r_no_sess.status == 403

        # Finding #2 & #3 & #4 in DagEngineDriver
        from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

        driver = DagEngineDriver(db_socket_path="/tmp/mock_db_b9b.sock")
        driver.state = _MemEkv()
        driver.oidc_auth = eng
        replies: list[dict[str, Any]] = []

        async def _reply(msg: dict[str, Any]) -> None:
            replies.append(msg)

        async def _raise_db(*_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("DB unreachable")

        try:
            driver._query_database = _raise_db  # type: ignore[method-assign]
            res_err = await driver._authenticate_edge_schnorr(
                {"npub": "npub1000000000000000000000000000000000000000000000000000000"},
                {},
                ["room.public.list"],
                "edge",
                "127.0.0.1",
                "req_db_err",
                _reply,
            )
            assert res_err is None and replies[-1]["http_status"] == 503

            async def _ret_none(*_a: Any, **_kw: Any) -> Any:
                return None

            driver._query_database = _ret_none  # type: ignore[method-assign]
            res_none = await driver._authenticate_edge_schnorr(
                {"npub": "npub1000000000000000000000000000000000000000000000000000000"},
                {},
                ["room.public.list"],
                "edge",
                "127.0.0.1",
                "req_db_none",
                _reply,
            )
            assert res_none is None and replies[-1]["http_status"] == 503

            # allow_session_auth=False rejects session cookie cleanly
            sess_denied = await driver._authenticate_ingress_caller(
                {"session_cookie": "tok_123", "csrf_token": "csrf_123"},
                {},
                ["room.public.list"],
                "http",
                "127.0.0.1",
                "req_sess_no",
                _reply,
                allow_session_auth=False,
            )
            assert sess_denied is None and replies[-1]["http_status"] == 403

            # Finding #4: business npub & signature inside OIDC request body accepted cleanly in both gateway & driver
            pub_envelopes: list[dict[str, Any]] = []

            async def _fake_pub(env: dict[str, Any], timeout_sec: float = 25.0):
                pub_envelopes.append(dict(env))
                return {"status": "ok", "http_status": 200, "result": {"saved": True}}

            monkeypatch.setattr(edge_gateway, "_publish_and_await_ingress", _fake_pub)
            monkeypatch.setattr(edge_gateway, "_gateway_config_cache", dict(portal_cfg))
            monkeypatch.setattr(edge_gateway, "_gateway_config_loaded", True)
            monkeypatch.setattr(edge_gateway, "_gateway_config_cache_ts", time.time() + 300.0)

            app_oidc = web.Application()
            app_oidc.router.add_post("/api/edge/{class_path:.+}", edge_gateway.handle_edge_api)
            async with TestClient(TestServer(app_oidc)) as cli_o:
                r_biz = await cli_o.post(
                    "/api/edge/identity/primitive/save_identity",
                    headers={
                        "Cookie": "__Host-flock_session=s_admin",
                        "X-Flock-CSRF": "csrf_admin",
                        "Content-Type": "application/json",
                    },
                    json={"target_principal_id": "u1", "npub": "npub1business", "signature": "business-sig"},
                )
                assert r_biz.status == 200
                env_biz = pub_envelopes[-1]
                assert env_biz["npub"] == "" and env_biz["sig"] == ""
                assert env_biz["context"]["npub"] == "npub1business"
                assert env_biz["context"]["signature"] == "business-sig"

                # Explicit Schnorr header alongside session cookie still rejected 400
                r_dual_hdr = await cli_o.post(
                    "/api/edge/identity/primitive/save_identity",
                    headers={
                        "Cookie": "__Host-flock_session=s_admin",
                        "X-Flock-CSRF": "csrf_admin",
                        "X-Flock-Npub": "npub1hdr",
                        "Content-Type": "application/json",
                    },
                    json={},
                )
                assert r_dual_hdr.status == 400

                # Explicit legacy sig + timestamp body envelope alongside session cookie rejected 400
                r_dual_pair = await cli_o.post(
                    "/api/edge/room/public/list",
                    headers={
                        "Cookie": "__Host-flock_session=s_admin",
                        "X-Flock-CSRF": "csrf_admin",
                        "Content-Type": "application/json",
                    },
                    json={"sig": "deadbeef", "timestamp": 1700000000},
                )
                assert r_dual_pair.status == 400

            # Verify DagEngineDriver._authenticate_ingress_caller allows session + business npub/signature
            async def _fake_verify_sess(*_a: Any, **_kw: Any) -> dict[str, Any]:
                return {"principal_id": "principal_operator", "role_id": "admin"}

            driver.oidc_auth = SimpleNamespace(verify_session=_fake_verify_sess)  # type: ignore[assignment]
            ok_prin = await driver._authenticate_ingress_caller(
                {"session_cookie": "s_admin", "csrf_token": "c_admin", "npub": "", "sig": "", "timestamp": ""},
                {"npub": "npub1business", "signature": "business-sig"},
                ["identity.primitive.save_identity"],
                "http",
                "127.0.0.1",
                "req_biz_ok",
                _reply,
                allow_session_auth=True,
            )
            assert ok_prin is not None and ok_prin["principal_id"] == "principal_operator"

            bad_dual = await driver._authenticate_ingress_caller(
                {"session_cookie": "s_admin", "csrf_token": "c_admin"},
                {"sig": "deadbeef", "timestamp": 1700000000},
                ["room.public.list"],
                "http",
                "127.0.0.1",
                "req_dual_pair",
                _reply,
                allow_session_auth=True,
            )
            assert bad_dual is None and replies[-1]["http_status"] == 400
        finally:
            await driver.close()

    asyncio.run(_run())


def test_offline_findings_5_6_7_id_token_role_sync_and_return_to(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = _gen_idp_keys()
    drv = _FakeDriver()
    eng = OidcAuthEngine(drv)
    monkeypatch.setenv("FLOCK_SECRET_OIDC_TEST_SECRET", "super-secret-value")

    async def _run() -> None:
        cfg = await eng.load_auth_runtime_config()
        jwk_rsa3072 = dict(next(k for k in keys["jwks"] if k["kid"] == "k-rsa3072"))
        active_jwks: list[dict[str, Any]] = [jwk_rsa3072]

        async def _fake_jwks(_cfg: OidcRuntimeConfig, _uri: str, *, force_refetch: bool = False):
            return active_jwks

        monkeypatch.setattr(eng, "_get_jwks", _fake_jwks)
        now = int(time.time())
        base = {
            "iss": cfg.issuer_url,
            "sub": "u-567",
            "aud": cfg.client_id,
            "iat": now,
            "nbf": now - 5,
            "exp": now + 600,
            "nonce": "nonce-567",
            "tid": "tenant-1",
            "groups": ["Flock-Users"],
        }

        # Finding #5a: Forbidden JOSE headers rejected
        for hdr_key, hdr_val in [
            ("jku", "https://evil.example/jwks.json"),
            ("x5u", "https://evil.example/cert.pem"),
            ("jwk", jwk_rsa3072),
            ("x5c", ["AAAA"]),
        ]:
            tok = jwt.encode(base, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072", hdr_key: hdr_val})
            with pytest.raises(OidcAuthError, match=r"forbidden JOSE header"):
                await eng.verify_id_token(tok, cfg=cfg, expected_nonce="nonce-567", jwks_uri="https://idp.enterprise.example/jwks")

        # Finding #5b: JWK alg conflict rejected
        active_jwks[0] = {**jwk_rsa3072, "alg": "RS512"}
        tok_ok_hdr = jwt.encode(base, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})
        with pytest.raises(OidcAuthError, match=r"mismatches JWT header"):
            await eng.verify_id_token(tok_ok_hdr, cfg=cfg, expected_nonce="nonce-567", jwks_uri="https://idp.enterprise.example/jwks")

        # Finding #5c: JWK key_ops without 'verify' rejected
        active_jwks[0] = {**jwk_rsa3072, "key_ops": ["encrypt"]}
        with pytest.raises(OidcAuthError, match=r"key_ops"):
            await eng.verify_id_token(tok_ok_hdr, cfg=cfg, expected_nonce="nonce-567", jwks_uri="https://idp.enterprise.example/jwks")
        active_jwks[0] = jwk_rsa3072

        # Finding #5d: Single-aud token with wrong azp rejected; matching azp passes
        tok_bad_azp = jwt.encode({**base, "azp": "rogue-client"}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})
        with pytest.raises(OidcAuthError, match=r"azp"):
            await eng.verify_id_token(tok_bad_azp, cfg=cfg, expected_nonce="nonce-567", jwks_uri="https://idp.enterprise.example/jwks")
        tok_good_azp = jwt.encode({**base, "azp": cfg.client_id}, keys["rsa3072"], algorithm="RS384", headers={"kid": "k-rsa3072"})
        assert (await eng.verify_id_token(tok_good_azp, cfg=cfg, expected_nonce="nonce-567", jwks_uri="https://idp.enterprise.example/jwks"))["sub"] == "u-567"

        # Finding #6: principal_operator and oidc_role_sync=False login cleanly under unmapped_role_policy='deny'
        drv.users["principal_operator"]["data"]["oidc"] = {"iss": cfg.issuer_url, "sub": "op-sub"}
        drv.users["ident_oidc_pinned"] = {
            "node_id": "ident_oidc_pinned",
            "class_path": "identity.user.ident_oidc_pinned",
            "title": "Pinned",
            "enabled": True,
            "data": {"role": "member", "oidc_role_sync": False, "oidc": {"iss": cfg.issuer_url, "sub": "pinned-sub"}},
        }
        assert cfg.unmapped_role_policy == "deny"
        op_bound = await eng.resolve_or_provision_oidc_user(
            {"iss": cfg.issuer_url, "sub": "op-sub", "tid": "tenant-1", "groups": []},
            cfg,
        )
        assert op_bound == {"principal_id": "principal_operator", "role": "admin"}

        pinned_bound = await eng.resolve_or_provision_oidc_user(
            {"iss": cfg.issuer_url, "sub": "pinned-sub", "tid": "tenant-1", "groups": ["Flock-Admins"]},
            cfg,
        )
        assert pinned_bound == {"principal_id": "ident_oidc_pinned", "role": "member"}

        # Finding #7: return_to preserves %26/%2F without double-decode, rejects %252f and DEL (\x7f),
        # and callback validates stored return_to BEFORE mint_session()
        preserved = validate_return_to("/apps/credits?q=a%26b&next=%2Froom")
        assert preserved == "/apps/credits?q=a%26b&next=%2Froom"
        for bad_ret in ("/%252f/evil.com", "/\x7fevil", "/%7fevil", "/%257fevil"):
            with pytest.raises(OidcAuthError):
                validate_return_to(bad_ret)

        tampered_state = "state_tampered_ret"
        st_hash = hashlib.sha384(tampered_state.encode("utf-8")).hexdigest()
        tx_cook = "tx_cook_secret"
        await drv.state.set(
            f"auth:oidc_tx:{st_hash}",
            json.dumps({
                "tx_binding_hash": hashlib.sha384(tx_cook.encode("utf-8")).hexdigest(),
                "nonce": "n",
                "code_verifier": "v",
                "return_to": "//evil.com",
                "client_ip": "127.0.0.1",
            }),
            ex=120,
        )
        cb_bad_ret = await eng.handle_oidc_callback(
            {"query_params": {"state": tampered_state, "code": "c1"}, "tx_cookie": tx_cook}
        )
        assert cb_bad_ret["http_status"] == 400
        assert await drv.state.keys("auth:session:*") == []

    asyncio.run(_run())


def test_offline_findings_8_and_9_revocation_ws_guards_and_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    drv = _FakeDriver()
    eng = OidcAuthEngine(drv)

    async def _run() -> None:
        cfg = await eng.load_auth_runtime_config()

        # Finding #8a: Role demotion on OIDC login revokes existing sessions immediately
        drv.users["ident_oidc_demote"] = {
            "node_id": "ident_oidc_demote",
            "class_path": "identity.user.ident_oidc_demote",
            "title": "Demote User",
            "enabled": True,
            "data": {
                "role": "admin",
                "oidc_role_sync": True,
                "oidc": {"iss": cfg.issuer_url, "sub": "demote-sub"},
            },
        }
        prior = await eng.mint_session(
            principal_id="ident_oidc_demote",
            iss=cfg.issuer_url,
            sub="demote-sub",
            abs_ttl_sec=600,
            idle_ttl_sec=300,
        )
        assert await drv.state.get(f"auth:session:{prior['sid_hash']}") is not None
        demoted = await eng.resolve_or_provision_oidc_user(
            {"iss": cfg.issuer_url, "sub": "demote-sub", "tid": "tenant-1", "groups": ["Flock-Users"]},
            cfg,
        )
        assert demoted == {"principal_id": "ident_oidc_demote", "role": "member"}
        assert await drv.state.get(f"auth:session:{prior['sid_hash']}") is None
        assert any(
            evt.get("type") == "SESSION_REVOKED" and evt.get("principal_id") == "ident_oidc_demote"
            for _ch, evt in drv.bus.events
        )

        # Finding #8b: revoke_all_sessions(revoke_schnorr=True) closes live Schnorr & OIDC WS with 4001
        drv.bus.events.clear()
        await eng.revoke_all_sessions(revoke_schnorr=True)
        rev_all_evts = [evt for _ch, evt in drv.bus.events if evt.get("type") == "SESSION_REVOKED"]
        assert rev_all_evts and rev_all_evts[-1]["revoke_all"] is True and rev_all_evts[-1]["revoke_schnorr"] is True

        hub = edge_gateway._WsHub()
        closed_ws: list[tuple[str, int]] = []

        class _FakeHubWs:
            def __init__(self, tag: str) -> None:
                self.tag = tag
                self.closed = False

            async def send_str(self, _d: str) -> None:
                pass

            async def close(self, *, code: int = 1000, message: bytes = b"") -> None:
                self.closed = True
                closed_ws.append((self.tag, code))

        hub.sessions.add(edge_gateway._WsSession(ws=_FakeHubWs("schnorr_ws"), principal_id="ident_s", role_id="member", sid_hash=""))
        hub.sessions.add(edge_gateway._WsSession(ws=_FakeHubWs("oidc_ws"), principal_id="ident_o", role_id="member", sid_hash="hash_o"))
        await hub.dispatch_message("portal:events:broadcast", json.dumps(rev_all_evts[-1]))
        assert ("schnorr_ws", 4001) in closed_ws and ("oidc_ws", 4001) in closed_ws

        # Finding #8c: DagEngineDriver trigger_run revokes sessions on system.class.save / system.class.delete
        from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

        d_hook = DagEngineDriver(db_socket_path="/tmp/mock_db_hook.sock")
        revoked_pids_hook: list[str] = []

        async def _fake_revoke_pid(pid: str) -> int:
            revoked_pids_hook.append(pid)
            return 1

        d_hook.oidc_auth = SimpleNamespace(revoke_principal_sessions=_fake_revoke_pid)  # type: ignore[assignment]
        try:
            async def _fake_resolve_dag(target: str, **_kw: Any) -> dict[str, Any]:
                return {
                    "class_path": target,
                    "workflow_id": f"wf_{target.replace('.', '_')}",
                    "allowed_surfaces": ["http", "uds"],
                    "steps": [{"id": "done", "type": "transform", "mapping": {"ok": True}, "output_key": "result"}],
                }

            async def _fake_qdb(sql: str, params: list[Any] | None = None) -> dict[str, Any] | None:
                if "class_path, node_id, kind" in sql or "SELECT node_id" in sql:
                    return {"class_path": "identity.user.ident_alice", "node_id": "ident_alice", "kind": "user"}
                return None

            d_hook._resolve_dag = _fake_resolve_dag  # type: ignore[method-assign]
            d_hook._query_database = _fake_qdb  # type: ignore[method-assign]
            d_hook._persist_run_transition = lambda *_a, **_kw: asyncio.sleep(0)  # type: ignore[method-assign]
            d_hook._sync_http_endpoints = lambda: asyncio.sleep(0)  # type: ignore[method-assign]

            async def _fake_exec_steps(run_id: str) -> None:
                d_hook._active_runs[run_id]["status"] = "completed"

            d_hook._execute_steps = _fake_exec_steps  # type: ignore[method-assign]
            await d_hook.trigger_run(
                tag_or_id="system.class.save",
                context={"class_path": "identity.user.ident_alice", "enabled": False},
                _principal={"principal_id": "principal_operator", "role_id": "admin"},
                sync=True,
            )
            await d_hook.trigger_run(
                tag_or_id="system.class.delete",
                context={"class_path": "identity.user.ident_alice"},
                _principal={"principal_id": "principal_operator", "role_id": "admin"},
                sync=True,
            )
            assert revoked_pids_hook == ["ident_alice", "ident_alice"]
        finally:
            await d_hook.close()

        # Finding #9a & #9b: handle_ws rejects cookie + Schnorr (4000) and ws_resync identity mismatch (4001)
        from aiohttp.test_utils import TestClient, TestServer

        portal_ws_cfg = {
            "enable_oidc_auth": True,
            "oidc_enabled": True,
            "disable_legacy_schnorr": False,
            "allowed_origins": ["https://portal.enterprise.example"],
            "break_glass_origins": [],
        }
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache", dict(portal_ws_cfg))
        monkeypatch.setattr(edge_gateway, "_gateway_config_loaded", True)
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache_ts", time.time() + 300.0)
        monkeypatch.setattr(edge_gateway, "ENABLE_WS", True)

        async def _ws_ing(env: dict[str, Any], timeout_sec: float = 5.0):
            if env.get("type") == "ws_auth":
                return {
                    "status": "ok",
                    "principal_id": "ident_alice",
                    "role_id": "member",
                    "sid_hash": "hash_alice",
                    "allowed_room_ids": ["r1"],
                }
            return {
                "status": "ok",
                "principal_id": "ident_mallory",
                "role_id": "admin",
                "sid_hash": "hash_mallory",
                "allowed_room_ids": ["r1"],
            }

        monkeypatch.setattr(edge_gateway, "_publish_and_await_ingress", _ws_ing)
        app_ws = web.Application()
        app_ws.router.add_get("/ws", edge_gateway.handle_ws)
        async with TestClient(TestServer(app_ws)) as cli_ws:
            async with cli_ws.ws_connect(
                "/ws",
                headers={"Origin": "https://portal.enterprise.example", "Cookie": "__Host-flock_session=s_alice"},
            ) as ws1:
                await ws1.send_json({"type": "auth", "npub": "npub1evil", "nostr_event": {"sig": "00"}})
                err_f = await ws1.receive_json(timeout=3.0)
                assert err_f["type"] == "auth_error"
                close_f = await ws1.receive(timeout=3.0)
                assert close_f.type == aiohttp.WSMsgType.CLOSE and ws1.close_code == 4000

            async with cli_ws.ws_connect(
                "/ws",
                headers={"Origin": "https://portal.enterprise.example", "Cookie": "__Host-flock_session=s_alice"},
            ) as ws2:
                await ws2.send_json({"type": "auth", "mode": "session", "csrf_token": "c1"})
                ok_f = await ws2.receive_json(timeout=3.0)
                assert ok_f["type"] == "auth_ok"
                await ws2.send_json({"type": "resync", "mode": "session", "csrf_token": "c1"})
                rev_f = await ws2.receive_json(timeout=3.0)
                assert rev_f["type"] == "session_revoked"
                close_f2 = await ws2.receive(timeout=3.0)
                assert close_f2.type == aiohttp.WSMsgType.CLOSE and ws2.close_code == 4001

        # Finding #9c: cache-miss probe with ambient cookie + body npub is NOT prematurely 400-blocked
        probe_envs: list[dict[str, Any]] = []

        async def _probe_pub(env: dict[str, Any], timeout_sec: float = 25.0):
            probe_envs.append(dict(env))
            return {"status": "ok", "http_status": 200, "result": {"ok": True}}

        monkeypatch.setattr(edge_gateway, "_publish_and_await_ingress", _probe_pub)
        async def _probe_read() -> bytes:
            return b'{"npub": "npub1biz"}'

        fake_probe_req = SimpleNamespace(
            method="POST",
            path="/api/uncached/route",
            remote="127.0.0.1",
            can_read_body=True,
            content_type="application/json",
            read=_probe_read,
            query={},
            headers={"X-Flock-CSRF": "c1"},
            cookies={"__Host-flock_session": "s_alice"},
        )
        probe_resp = await edge_gateway._dispatch_inbound_endpoint(fake_probe_req, None, {}, is_cache_miss_probe=True)
        assert probe_resp.status == 200
        assert probe_envs[-1]["endpoint_dispatch"] is True
        assert probe_envs[-1]["session_cookie"] == "s_alice"
        assert probe_envs[-1]["npub"] == ""

    asyncio.run(_run())


def test_live_remediation_guards() -> None:
    """
    Live end-to-end verification of Batch 9B remediation findings:
      - #4: Break-glass/OIDC admin POST saving business `npub` succeeds (200, zero false 400).
      - #8b: Live Schnorr WebSocket drops with close code 4001 when `identity.auth_mode` -> `oidc`.
      - #10: `save_identity` in `oidc` mode rejects `authorized_pubkeys` and new OIDC+npub inserts [1003],
             while allowing updates when `data.oidc` is JSON null.
      - #8c: `system.class.save` / `system.class.delete` on `identity.user.<pid>` revokes sessions.
    """

    def _sync_break_glass(ttl_val: str, principal: str = "principal_operator") -> str:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            launcher.cmd_auth(["break-glass", "--principal", principal, "--ttl", ttl_val])
        return buf.getvalue()

    async def _run() -> None:
        ekv_url, ekv_kw = resolve_ekv_connection_kwargs(EKV_HOST_URL)
        r_cli = redis.from_url(ekv_url, **ekv_kw, decode_responses=True)
        revoked_hashes: list[str] = []
        created_pids: list[str] = []
        _reg_keys = r_cli.keys("auth:reg_limit:*")
        if _reg_keys:
            r_cli.delete(*_reg_keys)

        from sdk.crypto.schnorr import Schnorr
        sk_hex, pk_hex = Schnorr.generate_keypair()
        canon_res = DagEngineDriver._canonicalize_pubkey(pk_hex)
        assert canon_res is not None
        _, canon_npub = canon_res
        guest_pid = f"ident_edge_{hashlib.sha256(canon_npub.encode('utf-8')).hexdigest()[:32]}"

        try:
            async with aiohttp.ClientSession() as http:
                cli_out = await asyncio.to_thread(_sync_break_glass, "120")
                cookie_val = next(l.split(":", 1)[1].strip() for l in cli_out.splitlines() if "Cookie Value:" in l)
                csrf_tok = next(l.split(":", 1)[1].strip() for l in cli_out.splitlines() if "CSRF Token" in l and ":" in l)
                sid_hash = hashlib.sha384(cookie_val.encode("utf-8")).hexdigest()
                revoked_hashes.append(sid_hash)

                api_hdrs = {
                    "Content-Type": "application/json",
                    "Origin": PORTAL_HTTP_URL,
                    "X-Flock-CSRF": csrf_tok,
                    "Cookie": f"__Host-flock_session={cookie_val}",
                }

                # #4: Break-glass admin creating non-OIDC user with business npub via HTTP succeeds (200)
                null_oidc_pid = f"ident_test_nulloidc_{uuid.uuid4().hex[:8]}"
                oidc_existing_pid = f"ident_test_oidcex_{uuid.uuid4().hex[:8]}"
                oidc_new_npub_pid = f"ident_test_oidcnew_{uuid.uuid4().hex[:8]}"
                class_rev_pid = f"ident_test_clsrev_{uuid.uuid4().hex[:8]}"
                created_pids.extend([null_oidc_pid, oidc_existing_pid, oidc_new_npub_pid, class_rev_pid, guest_pid])

                async with http.post(
                    f"{PORTAL_HTTP_URL}/api/edge/identity/primitive/save_identity",
                    headers=api_hdrs,
                    json={
                        "target_principal_id": null_oidc_pid,
                        "display_name": "Null OIDC User",
                        "identity_type": "user",
                        "target_role": "member",
                        "metadata": {"oidc": None, "npub": pk_hex},
                    },
                ) as biz_resp:
                    assert biz_resp.status == 200
                    biz_body = await biz_resp.json()
                    assert biz_body.get("status") == "ok"

                # Connect live Schnorr WS BEFORE switching auth_mode -> oidc (#8b)
                ws_ev_content = "{}"
                ws_ev_created = int(time.time())
                ws_ev_hash = hashlib.sha256(ws_ev_content.encode("utf-8")).hexdigest()
                ws_ev_tags = [["target", "ws.connect"], ["payload", ws_ev_hash]]
                ws_ev_ser = json.dumps([0, pk_hex, ws_ev_created, 27235, ws_ev_tags, ws_ev_content], separators=(",", ":"))
                ws_ev_id = hashlib.sha256(ws_ev_ser.encode("utf-8")).digest()
                ws_ev_sig = Schnorr.sign(sk_hex, ws_ev_id)

                await _db_exec(
                    """
                    INSERT INTO public.catalog_nodes (
                        class_path, parent_class_path, node_id, kind, domain, tier,
                        title, description, owner_principal_id, version_num, enabled, is_locked,
                        allowed_surfaces, input_schema, output_schema, data
                    ) VALUES (
                        $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',
                        'OIDC Existing User', 'Batch 9B test', 'principal_operator', 1, true, false,
                        ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb,
                        '{"role":"member","type":"user","oidc":{"iss":"https://idp.example","sub":"ex-sub-10"}}'::jsonb
                    ), (
                        $3::text, 'identity.user', $4::text, 'user', 'identity', 'user',
                        'Class Revoke User', 'Batch 9B test', 'principal_operator', 1, true, false,
                        ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb,
                        '{"role":"admin","type":"user"}'::jsonb
                    );
                    """,
                    [f"identity.user.{oidc_existing_pid}", oidc_existing_pid, f"identity.user.{class_rev_pid}", class_rev_pid],
                )

                ws_url = f"{PORTAL_HTTP_URL}/ws"
                async with http.ws_connect(ws_url, headers={"Origin": PORTAL_HTTP_URL}) as schnorr_ws:
                    await schnorr_ws.send_json({
                        "type": "auth",
                        "npub": pk_hex,
                        "nostr_event": {
                            "id": ws_ev_id.hex(),
                            "pubkey": pk_hex,
                            "created_at": ws_ev_created,
                            "kind": 27235,
                            "tags": ws_ev_tags,
                            "content": ws_ev_content,
                            "sig": ws_ev_sig,
                        },
                    })
                    auth_ok = await schnorr_ws.receive_json(timeout=5.0)
                    assert auth_ok["type"] == "auth_ok"

                    try:
                        # Switch auth_mode -> oidc and assert live Schnorr WS closes (#8b)
                        mode_res = await _trigger_wf(
                            "system.settings.set",
                            {"class_path": "identity.auth_mode", "value": "oidc"},
                        )
                        assert (mode_res.get("data") or {}).get("status") == "completed"

                        msg1 = await schnorr_ws.receive(timeout=5.0)
                        if msg1.type == aiohttp.WSMsgType.TEXT:
                            assert json.loads(msg1.data)["type"] == "session_revoked"
                            msg2 = await schnorr_ws.receive(timeout=5.0)
                            assert msg2.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
                        else:
                            assert msg1.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)

                        # #10a: adding authorized_pubkeys to OIDC user in oidc mode must fail [1003]
                        try:
                            r_ap = await _trigger_wf(
                                "identity.primitive.save_identity",
                                {
                                    "target_principal_id": oidc_existing_pid,
                                    "display_name": "OIDC Existing User",
                                    "identity_type": "user",
                                    "target_role": "member",
                                    "metadata": {"authorized_pubkeys": [pk_hex]},
                                },
                            )
                            assert r_ap.get("status") == "error" or (r_ap.get("data") or {}).get("status") == "failed"
                        except FlockError as exc:
                            assert "1003" in str(exc)

                        # #10b: inserting brand-new user with metadata.oidc + npub in oidc mode must fail [1003]
                        _, pk_new = Schnorr.generate_keypair()
                        try:
                            r_ins = await _trigger_wf(
                                "identity.primitive.save_identity",
                                {
                                    "target_principal_id": oidc_new_npub_pid,
                                    "display_name": "OIDC New + Npub",
                                    "identity_type": "user",
                                    "target_role": "member",
                                    "npub": pk_new,
                                    "metadata": {"oidc": {"iss": "https://idp.example", "sub": "new-sub-10"}},
                                },
                            )
                            assert r_ins.get("status") == "error" or (r_ins.get("data") or {}).get("status") == "failed"
                        except FlockError as exc:
                            assert "1003" in str(exc)

                        # #10c: editing non-OIDC user whose data.oidc is JSON null with npub in oidc mode succeeds
                        _, pk_null = Schnorr.generate_keypair()
                        r_null_ok = await _trigger_wf(
                            "identity.primitive.save_identity",
                            {
                                "target_principal_id": null_oidc_pid,
                                "display_name": "Null OIDC Updated",
                                "identity_type": "user",
                                "target_role": "member",
                                "metadata": {"oidc": None, "npub": pk_null},
                            },
                        )
                        assert (r_null_ok.get("data") or {}).get("status") == "completed"
                    finally:
                        await _trigger_wf(
                            "system.settings.set",
                            {"class_path": "identity.auth_mode", "value": "schnorr"},
                        )

                # #8c live check: mint break-glass session for class_rev_pid, then edit & delete via system.class.save/delete
                cli_cls = await asyncio.to_thread(_sync_break_glass, "60", class_rev_pid)
                cls_cookie = next(l.split(":", 1)[1].strip() for l in cli_cls.splitlines() if "Cookie Value:" in l)
                cls_sh = hashlib.sha384(cls_cookie.encode("utf-8")).hexdigest()
                revoked_hashes.append(cls_sh)
                assert r_cli.get(f"auth:session:{cls_sh}") is not None

                cls_save_res = await _trigger_wf(
                    "system.class.save",
                    {
                        "class_path": f"identity.user.{class_rev_pid}",
                        "parent_class_path": "identity.user",
                        "node_id": class_rev_pid,
                        "kind": "user",
                        "domain": "identity",
                        "enabled": False,
                        "is_locked": False,
                    },
                )
                assert (cls_save_res.get("data") or {}).get("status") == "completed"
                assert r_cli.get(f"auth:session:{cls_sh}") is None

                # Re-enable, mint fresh break-glass session, then delete via system.class.delete -> revokes immediately
                await _trigger_wf(
                    "system.class.save",
                    {
                        "class_path": f"identity.user.{class_rev_pid}",
                        "parent_class_path": "identity.user",
                        "node_id": class_rev_pid,
                        "kind": "user",
                        "domain": "identity",
                        "enabled": True,
                        "is_locked": False,
                    },
                )
                cli_del = await asyncio.to_thread(_sync_break_glass, "60", class_rev_pid)
                del_cookie = next(l.split(":", 1)[1].strip() for l in cli_del.splitlines() if "Cookie Value:" in l)
                del_sh = hashlib.sha384(del_cookie.encode("utf-8")).hexdigest()
                revoked_hashes.append(del_sh)
                assert r_cli.get(f"auth:session:{del_sh}") is not None

                cls_del_res = await _trigger_wf(
                    "system.class.delete",
                    {"class_path": f"identity.user.{class_rev_pid}"},
                )
                assert (cls_del_res.get("data") or {}).get("status") == "completed"
                assert r_cli.get(f"auth:session:{del_sh}") is None
        finally:
            await asyncio.sleep(0.5)
            await _db_exec("DELETE FROM public.catalog_nodes WHERE node_id = ANY($1::text[]);", [created_pids])
            await _db_exec("DELETE FROM public.room_memberships WHERE principal_id = ANY($1::text[]);", [created_pids])
            for sh in revoked_hashes:
                r_cli.delete(f"auth:session:{sh}")
            for pid in created_pids:
                r_cli.delete(f"auth:principal_sessions:{pid}")
            r_cli.delete("auth:principal_sessions:principal_operator")
            _reg_keys = r_cli.keys("auth:reg_limit:*")
            if _reg_keys:
                r_cli.delete(*_reg_keys)
            r_cli.hdel("auth:platform_to_user", canon_npub, pk_hex)
            r_cli.close()

    asyncio.run(_run())


def test_offline_inbound_s2s_origin_guard_allows_cookieless_originless_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v0.15.4: cookie-less, Origin-less S2S requests reach custom inbound endpoints even with allowed_origins set."""
    from aiohttp.test_utils import TestClient, TestServer

    async def _run() -> None:
        monkeypatch.setattr(
            edge_gateway,
            "_gateway_config_cache",
            {
                "worker_class_path": "http.portal",
                "enable_oidc_auth": True,
                "auth_mode": "hybrid",
                "oidc_enabled": True,
                "disable_legacy_schnorr": False,
                "allowed_origins": ["https://theongoings.com"],
                "break_glass_origins": [],
            },
        )
        monkeypatch.setattr(edge_gateway, "_gateway_config_loaded", True)
        monkeypatch.setattr(edge_gateway, "_gateway_config_cache_ts", time.time() + 300.0)

        async def _ok(_req: web.Request) -> web.Response:
            return web.json_response({"status": "ok"})

        app = web.Application(middlewares=[edge_gateway.security_headers_middleware])
        app.router.add_post("/api/distributor/v1/lease", _ok)
        app.router.add_post("/api/edge/system/public/bootstrap_workspace", _ok)

        async with TestClient(TestServer(app)) as cli:
            # 1. Cookie-less, Origin-less S2S call to custom inbound endpoint -> allowed (200)
            r_s2s = await cli.post(
                "/api/distributor/v1/lease",
                headers={"Content-Type": "application/json"},
                data=b"{}",
            )
            assert r_s2s.status == 200, await r_s2s.text()

            # 2. Evil Origin on custom inbound endpoint -> 403
            r_evil = await cli.post(
                "/api/distributor/v1/lease",
                headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                data=b"{}",
            )
            assert r_evil.status == 403
            assert "Forbidden cross-origin request." in (await r_evil.text())

            # 3. Cookie-bearing request with NO Origin -> 403 (both __Host-flock_session and flock_session)
            for ck in ("__Host-flock_session=s_tok", "flock_session=s_tok"):
                cli.session.cookie_jar.clear()
                r_ck = await cli.post(
                    "/api/distributor/v1/lease",
                    headers={"Content-Type": "application/json", "Cookie": ck},
                    data=b"{}",
                )
                assert r_ck.status == 403, f"Expected 403 for {ck}"
                assert "Forbidden cross-origin request." in (await r_ck.text())

            # 4. Portal RPC /api/edge/* with NO Origin -> 403
            cli.session.cookie_jar.clear()
            r_rpc = await cli.post(
                "/api/edge/system/public/bootstrap_workspace",
                headers={"Content-Type": "application/json"},
                data=b"{}",
            )
            assert r_rpc.status == 403
            assert "Forbidden cross-origin request." in (await r_rpc.text())

            # 5. Allowed Origin on custom inbound endpoint (no cookie) -> 200
            r_allowed = await cli.post(
                "/api/distributor/v1/lease",
                headers={"Content-Type": "application/json", "Origin": "https://theongoings.com"},
                data=b"{}",
            )
            assert r_allowed.status == 200, await r_allowed.text()

    asyncio.run(_run())

