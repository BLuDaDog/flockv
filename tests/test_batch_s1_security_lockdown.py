# SPDX-License-Identifier: Apache-2.0
"""
Batch S1 Security Lockdown Verification Suite.

Covers SEC-01, SEC-02, SEC-04, SEC-06, SEC-10, SEC-11, SEC-12 (engine),
SEC-14 (engine/driver), SEC-16, and SEC-19 with deterministic unit/integration tests.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest
from aiohttp.test_utils import make_mocked_request

import cli.launcher as launcher_mod
from sdk import edge_gateway
from sdk.crypto.bech32 import bech32_encode, convertbits
from sdk.crypto.schnorr import schnorr_sign, schnorr_verify
from sdk.exceptions import CapabilityDeniedException, DriverError, SecurityCapabilityError
from substrate.database.drivers.postgres_driver import PostgresDriver
from substrate.identity.drivers.secp256k1_driver import Secp256k1Driver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.http_client import (
    EndpointContractError,
    _expand_secret_tokens,
    build_and_validate_outbound_url,
    execute_outbound_http_request,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TEST_PRIV_HEX = "eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c"
WEAK_D1_HEX = "0" * 63 + "1"


def _hex_to_npub(pub_hex: str) -> str:
    conv = convertbits(list(bytes.fromhex(pub_hex)), 8, 5, pad=True)
    return bech32_encode("npub", conv)


def _sign_nip98_request(priv_hex: str, target: str, req_body: dict[str, Any], *, kind: int = 27235) -> tuple[str, dict[str, Any]]:
    pub_hex = Secp256k1Driver(private_key_hex=priv_hex).get_public_key()
    npub = _hex_to_npub(pub_hex)
    content_str = json.dumps(req_body)
    payload_hash = hashlib.sha256(content_str.encode("utf-8")).hexdigest()
    created_at = int(time.time())
    tags = [["target", target], ["payload", payload_hash]]
    serialized = json.dumps([0, pub_hex, created_at, kind, tags, content_str], separators=(",", ":"), ensure_ascii=False)
    ev_id = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    sig_hex = schnorr_sign(bytes.fromhex(ev_id), bytes.fromhex(priv_hex)).hex()
    return npub, {
        "id": ev_id,
        "pubkey": pub_hex,
        "created_at": created_at,
        "kind": kind,
        "tags": tags,
        "content": content_str,
        "sig": sig_hex,
    }


def test_sec01_sandboxed_jinja_blocks_ssti_and_preserves_safe_templates():
    engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")

    class _Box:
        _secret = "nope"

    ssti_payloads = [
        "{{ cycler.__init__.__globals__.os.popen('id').read() }}",
        "{{ ''.__class__.__mro__[1].__subclasses__() }}",
        "{{ namespace.__init__.__globals__ }}",
        "{{ {'a': 1}['__class__'] }}",
        "{{ box._secret }}",
    ]
    ctx = {"box": _Box(), "steps": {"fetch": {"output": {"count": 3}}}, "flag": True}
    for payload in ssti_payloads:
        with pytest.raises(Exception):
            engine._interpolate_string(payload, ctx)
        with pytest.raises(SecurityCapabilityError):
            engine._evaluate_condition(payload, ctx)

    assert engine._interpolate_string("Count={{ steps.fetch.output.count }}", ctx) == "Count=3"
    assert (
        engine._interpolate_string(
            "{% set a = [] %}{% set _ = a.append(1) %}{% set d = {} %}{% set _ = d.update({'k': 2}) %}{{ a|length }}-{{ d.k }}",
            ctx,
        )
        == "1-2"
    )
    assert engine._evaluate_condition("{{ steps.fetch.output.count > 1 }}", ctx) is True
    assert engine._evaluate_condition("${flag}", ctx) is True


@pytest.mark.asyncio
async def test_sec02_ws_hub_room_acl_origin_xff_and_rate_lru(monkeypatch):
    class _FakeWs:
        def __init__(self) -> None:
            self.closed = False
            self.sent: list[str] = []

        async def send_str(self, msg: str) -> None:
            self.sent.append(msg)

    hub = edge_gateway._WsHub()
    ws_guest = _FakeWs()
    ws_member = _FakeWs()
    ws_admin = _FakeWs()
    sess_guest = edge_gateway._WsSession(ws=ws_guest, principal_id="ident_guest", role_id="guest", allowed_room_ids={"room_pub"}, client_ip="1.1.1.1")
    sess_member = edge_gateway._WsSession(ws=ws_member, principal_id="ident_m1", role_id="member", allowed_room_ids={"room_pub", "room_priv_a"}, client_ip="1.1.1.2")
    sess_admin = edge_gateway._WsSession(ws=ws_admin, principal_id="principal_operator", role_id="admin", allowed_room_ids={"room_pub", "room_priv_b"}, client_ip="1.1.1.3")
    for sess in (sess_guest, sess_member, sess_admin):
        hub.activate_session(sess)

    # Room events must only reach sessions explicitly authorized for that room_id
    await hub.dispatch_message("room:room_priv_a:stream", json.dumps({"type": "ROOM_MESSAGE", "room_id": "room_priv_a", "content": "secret A"}))
    assert len(ws_guest.sent) == 0
    assert len(ws_member.sent) == 1
    assert len(ws_admin.sent) == 0

    # Room events published on portal:events:broadcast are suppressed from WS broadcast; approval events go ONLY to admins
    await hub.dispatch_message("portal:events:broadcast", json.dumps({"type": "ROOM_MESSAGE", "room_id": "room_priv_b"}))
    await hub.dispatch_message("portal:events:broadcast", json.dumps({"type": "workflow:approval:pending", "approval_id": "appr_1"}))
    assert len(ws_guest.sent) == 0
    assert len(ws_member.sent) == 1
    assert len(ws_admin.sent) == 1 and "workflow:approval:pending" in ws_admin.sent[0]

    # Cross-origin /ws upgrade must be rejected with 403 before WebSocket upgrade
    evil_ws_req = make_mocked_request("GET", "/ws", headers={"Origin": "https://evil.example", "Host": "portal.flock.test"})
    resp_evil = await edge_gateway.handle_ws(evil_ws_req)
    assert resp_evil.status == 403

    # Non-WS gateways omit /ws route so /ws falls through to 404 static handler
    from aiohttp import web as _web
    monkeypatch.setattr(edge_gateway, "_load_worker_endpoints", AsyncMock(return_value=[]))
    ws_disabled_req = make_mocked_request("GET", "/ws", match_info={"path": "ws"}, headers={"Host": "leg.flock.test"})
    with pytest.raises(_web.HTTPNotFound):
        await edge_gateway.handle_inbound_or_static(ws_disabled_req)

    # Origin normalization: default ports (:80 / :443) stripped; mismatched port or evil origin rejected
    assert edge_gateway._is_origin_allowed(SimpleNamespace(headers={"Origin": "https://portal.flock.test", "Host": "portal.flock.test:443"})) is True
    assert edge_gateway._is_origin_allowed(SimpleNamespace(headers={"Origin": "http://portal.flock.test:80", "Host": "portal.flock.test"})) is True
    assert edge_gateway._is_origin_allowed(SimpleNamespace(headers={"Origin": "https://portal.flock.test:18485", "Host": "portal.flock.test:18485"})) is True
    assert edge_gateway._is_origin_allowed(SimpleNamespace(headers={"Origin": "https://evil.example", "Host": "portal.flock.test"})) is False
    assert edge_gateway._is_origin_allowed(SimpleNamespace(headers={"Origin": "https://portal.flock.test:8485", "Host": "portal.flock.test"})) is False

    # Client IP resolution: spoofed XFF from untrusted peer ignored; right-to-left walk from trusted proxy works
    trusted = frozenset({"10.0.0.0/8", "172.17.0.0/16"})
    spoof_req = SimpleNamespace(remote="203.0.113.99", headers={"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"})
    assert edge_gateway._extract_client_ip(spoof_req, trusted_entries=trusted) == "203.0.113.99"
    proxied_req = SimpleNamespace(remote="172.17.0.5", headers={"X-Forwarded-For": "9.9.9.9, 198.51.100.77, 10.1.2.3"})
    assert edge_gateway._extract_client_ip(proxied_req, trusted_entries=trusted) == "198.51.100.77"

    # Rate bucket LRU eviction
    monkeypatch.setattr(edge_gateway, "MAX_RATE_BUCKETS", 3)
    monkeypatch.setattr(edge_gateway, "_ip_write_buckets", edge_gateway._ip_write_buckets.__class__())
    for i in range(6):
        edge_gateway._check_rate_limit(f"198.51.100.{i}", is_read=False)
    assert len(edge_gateway._ip_write_buckets) == 3
    assert "198.51.100.0" not in edge_gateway._ip_write_buckets
    assert "198.51.100.5" in edge_gateway._ip_write_buckets


def test_sec04_fail_closed_node_key_and_secret_file(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOCK_NODE_NSEC", raising=False)
    monkeypatch.delenv("FLOCK_NODE_NSEC_PATH", raising=False)
    with pytest.raises(DriverError):
        Secp256k1Driver(node_nsec_path=str(tmp_path / "does_not_exist"))
    with pytest.raises(DriverError):
        Secp256k1Driver(private_key_hex=WEAK_D1_HEX)

    monkeypatch.setattr(launcher_mod, "__file__", str(tmp_path / "cli" / "launcher.py"))
    monkeypatch.setattr(launcher_mod, "HOST_ROOT", tmp_path)
    generated_path = launcher_mod._ensure_node_nsec_secret()
    first_val = generated_path.read_text(encoding="utf-8").strip()
    assert len(first_val) == 64
    assert first_val != WEAK_D1_HEX
    mode = stat.S_IMODE(generated_path.stat().st_mode)
    assert mode == 0o600
    assert launcher_mod._ensure_node_nsec_secret().read_text(encoding="utf-8").strip() == first_val


@pytest.mark.asyncio
async def test_sec06_postgres_readonly_query_and_execute_returning_classification():
    seen_readonly_flags: list[Any] = []

    class _TxCtx:
        def __init__(self, readonly: bool = False) -> None:
            seen_readonly_flags.append(readonly)

        async def __aenter__(self) -> "_TxCtx":
            return self

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            return False

    class _FakePreparedStmt:
        def __init__(self, conn: "_FakeConn", sql: str) -> None:
            self._conn = conn
            self._sql = sql

        def get_parameters(self) -> list[Any]:
            return []

        async def fetch(self, *params: Any) -> list[dict[str, Any]]:
            return await self._conn.fetch(self._sql, *params)

        def get_statusmsg(self) -> str:
            return "SELECT 1"

    class _FakeConn:
        def transaction(self, readonly: bool = False) -> _TxCtx:
            return _TxCtx(readonly=readonly)

        async def prepare(self, sql: str) -> _FakePreparedStmt:
            return _FakePreparedStmt(self, sql)

        async def fetch(self, sql: str, *params: Any) -> list[dict[str, Any]]:
            if "information_schema.tables" in sql:
                return [{"table_name": "catalog_nodes"}]
            if "GROUP BY kind" in sql:
                return [{"kind": "workflow", "node_count": 1}]
            if "information_schema.columns" in sql:
                return [{"column_name": "node_id", "data_type": "text", "is_nullable": "NO", "column_default": None}]
            return [{"ok": 1}]

        async def fetchrow(self, sql: str, *params: Any) -> dict[str, Any]:
            return {"ok": 1}

    class _AcquireCtx:
        def __init__(self, conn: _FakeConn) -> None:
            self._conn = conn

        async def __aenter__(self) -> _FakeConn:
            return self._conn

        async def __aexit__(self, exc_type, exc, tb) -> bool:
            return False

    pg = PostgresDriver(dsn="postgresql://unused")
    pg._pool = SimpleNamespace(acquire=lambda: _AcquireCtx(_FakeConn()))

    assert await pg.query("SELECT 1;") == [{"ok": 1}]
    assert await pg.query_one("SELECT 1;") == {"ok": 1}
    assert seen_readonly_flags == [True, True]

    ret_rows = await pg.execute_returning("INSERT INTO t VALUES (1) RETURNING id;")
    assert ret_rows == [{"ok": 1}]
    assert seen_readonly_flags == [True, True, False]

    intro_full = await pg.introspect()
    assert "execute_returning" in intro_full["actions"]
    target_intro = await pg.introspect(target="catalog_nodes")
    assert "sample" not in target_intro

    # Direct tool calls must block member/agent capabilities on execute_returning without HITL approval
    engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    assert engine._check_caps_for_action(["state:write:room:*", "state:read:*", "workflow.*"], "database", "execute_returning", workflow_domain="room", is_direct_tool_call=True, require_approval_for=[]) is False
    assert engine._check_caps_for_action(["state:write:room:*"], "database", "execute_returning", workflow_domain="room", is_direct_tool_call=False) is True


@pytest.mark.asyncio
async def test_sec10_nip98_payload_binding_replay_ban_and_relay_freshness():
    priv_b = bytes.fromhex(TEST_PRIV_HEX)
    pub_b = bytes.fromhex(Secp256k1Driver(private_key_hex=TEST_PRIV_HEX).get_public_key())
    digest = hashlib.sha256(b"canonical-order-test").digest()
    sig = schnorr_sign(digest, priv_b)
    assert schnorr_verify(pub_b, digest, sig) is True
    assert schnorr_verify(digest, pub_b, sig) is False  # No 32B arg-swap heuristic

    engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    npub, valid_ev = _sign_nip98_request(TEST_PRIV_HEX, "room.public.list", {"room_id": "room_pub"})
    ok, sig_hex = engine._verify_edge_schnorr_auth_with_sig(npub, "room.public.list", {"npub": npub, "nostr_event": valid_ev}, {"room_id": "room_pub"})
    assert ok is True and sig_hex == valid_ev["sig"]

    # Reject body tampering, missing payload tag, wrong kind, and Mode-2 digestless signature
    assert engine._verify_edge_schnorr_auth(npub, "room.public.list", {"npub": npub, "nostr_event": valid_ev}, {"room_id": "room_evil"}) is False
    _, bad_kind_ev = _sign_nip98_request(TEST_PRIV_HEX, "room.public.list", {"room_id": "room_pub"}, kind=1)
    assert engine._verify_edge_schnorr_auth(npub, "room.public.list", {"npub": npub, "nostr_event": bad_kind_ev}, {"room_id": "room_pub"}) is False
    no_digest_payload = {"npub": npub, "sig": valid_ev["sig"], "timestamp": int(time.time())}
    assert engine._verify_edge_schnorr_auth(npub, "room.public.list", no_digest_payload, {"room_id": "room_pub"}) is False

    # Replay protection + canonical ban check + fail-closed EKV
    class _FakeEkvState:
        def __init__(self) -> None:
            self.kv: dict[str, Any] = {}
            self.hashes: dict[str, dict[str, Any]] = {"auth:platform_to_user": {npub: "ident_test_s10"}}
            self.fail_set = False

        async def hget(self, key: str, field: str) -> Any:
            return self.hashes.get(key, {}).get(field)

        async def set(self, key: str, value: Any, *, ex: int | None = None, nx: bool = False) -> bool:
            if self.fail_set:
                raise RuntimeError("EKV down")
            if nx and key in self.kv:
                return False
            self.kv[key] = (value, ex)
            return True

    ekv = _FakeEkvState()
    engine.state = ekv
    engine._query_database = AsyncMock(return_value={"auth_mode": "schnorr"})
    engine._load_principal_from_db = AsyncMock(
        return_value={"principal_id": "ident_test_s10", "role_id": "guest", "capabilities": ["workflow.room.public.list"]}
    )
    replies: list[dict[str, Any]] = []

    async def _reply(msg: dict[str, Any]) -> None:
        replies.append(msg)

    res1 = await engine._authenticate_edge_schnorr(
        {"npub": npub, "nostr_event": valid_ev},
        {"room_id": "room_pub"},
        ["room.public.list"],
        "edge",
        "198.51.100.1",
        "req_1",
        _reply,
    )
    assert res1 is not None and res1["principal_id"] == "ident_test_s10"

    # Exact replay must fail closed with 401
    replies.clear()
    res2 = await engine._authenticate_edge_schnorr(
        {"npub": npub, "nostr_event": valid_ev},
        {"room_id": "room_pub"},
        ["room.public.list"],
        "edge",
        "198.51.100.1",
        "req_2",
        _reply,
    )
    assert res2 is None and replies and replies[-1]["http_status"] == 401

    # Banned hex pubkey blocks npub presentation
    _, ev_fresh = _sign_nip98_request(TEST_PRIV_HEX, "room.public.list", {"room_id": "room_pub"})
    ekv.hashes["security:banned_npubs"] = {ev_fresh["pubkey"]: "1"}
    replies.clear()
    res3 = await engine._authenticate_edge_schnorr(
        {"npub": npub, "nostr_event": ev_fresh},
        {"room_id": "room_pub"},
        ["room.public.list"],
        "edge",
        "198.51.100.1",
        "req_3",
        _reply,
    )
    assert res3 is None and replies and replies[-1]["http_status"] == 403

    # Fail-closed if EKV set() fails
    ekv.hashes.clear()
    ekv.fail_set = True
    replies.clear()
    res4 = await engine._authenticate_edge_schnorr(
        {"npub": npub, "nostr_event": ev_fresh},
        {"room_id": "room_pub"},
        ["room.public.list"],
        "edge",
        "198.51.100.1",
        "req_4",
        _reply,
    )
    assert res4 is None and replies and replies[-1]["http_status"] == 403


@pytest.mark.asyncio
async def test_sec11_ssrf_paths_ports_userinfo_inline_endpoint_and_basic_scrub(monkeypatch):
    # Forbidden internal/metadata IPs blocked when allow_internal_network is False
    for bad_host in ("127.0.0.1", "169.254.169.254", "10.0.0.1"):
        ep = {"direction": "outbound", "http_method": "GET", "base_url": f"http://{bad_host}/test", "allowed_hosts": [bad_host], "auth_type": "none"}
        with pytest.raises((DriverError, SecurityCapabilityError)):
            await execute_outbound_http_request(ep, allow_internal_network=False)

    # Path traversal / backslash / query-split / fragment / userinfo / unpinned non-80/443 port blocked
    ep_pub = {"direction": "outbound", "http_method": "GET", "base_url": "https://api.example.com/v1", "allowed_hosts": ["api.example.com"], "auth_type": "none"}
    for bad_path in ("../admin", "/%2e%2e/etc/passwd", "/a\\b", "/a?evil=1", "/a#frag"):
        with pytest.raises((DriverError, SecurityCapabilityError)):
            await execute_outbound_http_request(ep_pub, path=bad_path)
    with pytest.raises((DriverError, SecurityCapabilityError)):
        await execute_outbound_http_request({**ep_pub, "base_url": "https://user@api.example.com/v1"})
    with pytest.raises((DriverError, SecurityCapabilityError)):
        await execute_outbound_http_request({**ep_pub, "base_url": "https://api.example.com:8443/v1"})

    # Basic auth scrubbing
    monkeypatch.setenv("FLOCK_SECRET_TEST_BASIC_CRED", "alice:s3cr3tpass!")
    raw_b64 = base64.b64encode(b"alice:s3cr3tpass!").decode("ascii")
    expanded = _expand_secret_tokens(["alice:s3cr3tpass!", raw_b64])
    assert raw_b64 in expanded and "alice:s3cr3tpass!" in expanded
    from substrate.workflow.drivers.http_client import _scrub_secret_str
    scrubbed = _scrub_secret_str(f"Authorization: Basic {raw_b64}", ["alice:s3cr3tpass!", raw_b64])
    assert raw_b64 not in scrubbed and "***REDACTED***" in scrubbed

    # Repeated array query_params (doseq=True style) + strict blocking of '?' in path, nested objects, and control chars
    built_url, built_host = build_and_validate_outbound_url(
        "https://www.federalregister.gov/api/v1",
        path="/documents.json",
        query_params={
            "per_page": 5,
            "conditions[type][]": ["RULE", "PRORULE"],
            "fields[]": ["document_number", "title"],
            "omit": None,
        },
        allowed_hosts=["www.federalregister.gov"],
    )
    assert built_host == "www.federalregister.gov"
    assert built_url == (
        "https://www.federalregister.gov/api/v1/documents.json?"
        "per_page=5&conditions%5Btype%5D%5B%5D=RULE&conditions%5Btype%5D%5B%5D=PRORULE"
        "&fields%5B%5D=document_number&fields%5B%5D=title"
    )
    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "https://www.federalregister.gov/api/v1",
            path="/documents.json?per_page=5",
            allowed_hosts=["www.federalregister.gov"],
        )
    for bad_qp in (
        {"a": {"nested": 1}},
        {"a": [["nested"]]},
        ["not_a_dict"],
    ):
        with pytest.raises(EndpointContractError):
            build_and_validate_outbound_url(
                "https://www.federalregister.gov/api/v1",
                path="/documents.json",
                query_params=bad_qp,  # type: ignore[arg-type]
                allowed_hosts=["www.federalregister.gov"],
            )
    for bad_ctrl_qp in (
        {"a\r\n": "1"},
        {"a": ["ok", "bad\nval"]},
        {"a": "bad\x00val"},
    ):
        with pytest.raises(SecurityCapabilityError):
            build_and_validate_outbound_url(
                "https://www.federalregister.gov/api/v1",
                path="/documents.json",
                query_params=bad_ctrl_qp,
                allowed_hosts=["www.federalregister.gov"],
            )

    # http_request rejects inline endpoint_data
    engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    with pytest.raises(Exception):
        await engine.http_request(endpoint_data={"base_url": "http://127.0.0.1:8080"})


@pytest.mark.asyncio
async def test_sec12_workflow_dispatch_ai_invokable_and_approval_namespace():
    engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")

    # Wildcard workflow.* must NOT grant workflow mutations; only scoped T1 delegation ops
    for dangerous_action in ("save_workflow", "delete_workflow", "resume_run", "run", "execute"):
        assert engine._check_caps_for_action(["workflow.*"], "workflow", dangerous_action, is_direct_tool_call=False) is False
    assert engine._check_caps_for_action(["workflow.*"], "workflow", "trigger_run", is_direct_tool_call=False) is True

    # ai_invokable=false workflows must be excluded by SQL filter and never dispatched
    seen_queries: list[str] = []

    class _FakeDbUds:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def call(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            if action == "query" and isinstance(params, dict):
                seen_queries.append(str(params.get("query") or ""))
            return {"status": "ok", "data": []}

        async def close(self) -> None:
            return None

    from unittest.mock import patch as _patch
    with (
        _patch("substrate.workflow.drivers.dag_engine_driver.UdsClient", _FakeDbUds),
        _patch("os.path.exists", return_value=True),
        _patch.object(engine, "trigger_run", new=AsyncMock()) as mock_trig,
    ):
        tool_res = await engine._execute_substrate_tool(
            "system.private.secret",
            {},
            principal_info={"principal_id": "ident_robin", "role_id": "agent", "capabilities": ["workflow.*"], "require_approval_for": []},
            run_id="run_t1",
            step_id="execute_tool",
        )
        assert "error" in tool_res and "not found or disabled" in tool_res["error"]
        assert any("ai_invokable" in q for q in seen_queries)
        mock_trig.assert_not_awaited()

    # resume_run enforces admin role and isolated approval_resolution namespace
    dag = {
        "workflow_id": "wf_s1_gate",
        "allowed_surfaces": ["uds"],
        "steps": [
            {"id": "gate", "type": "approval_gate", "action": "deploy.prod", "params": {"required_role": "admin"}},
            {"id": "done", "type": "transform", "template": "OK:{{ run.context.approval_resolution.approver_id }}", "output_key": "out"},
        ],
    }
    engine._query_database = AsyncMock(return_value=None)
    engine._persist_run_transition = AsyncMock(return_value=None)
    engine._resolve_dag = AsyncMock(return_value=dag)
    trig = await engine.trigger_run("wf_s1_gate", context={"req": "1"}, caller="uds")
    run_id = trig["run_id"]

    with pytest.raises(CapabilityDeniedException):
        await engine.resume_run(
            run_id,
            payload={"decision": "approved"},
            _approver_principal={"principal_id": "ident_m1", "role_id": "member", "capabilities": ["*"]},
            sync=True,
        )

    # Mismatched param_hash on active run gate fails closed
    engine._active_runs[run_id]["context"]["suspended_tool"] = {"name": "hypervisor.start_container", "args": {"container_id_or_name": "c1"}}
    with pytest.raises(CapabilityDeniedException):
        await engine.resume_run(
            run_id,
            payload={"decision": "approved", "param_hash": "wrong_hash_xyz"},
            _approver_principal={"principal_id": "principal_operator", "role_id": "admin", "capabilities": ["*"]},
            sync=True,
        )
    engine._active_runs[run_id]["context"].pop("suspended_tool", None)

    res = await engine.resume_run(
        run_id,
        payload={
            "decision": "approved",
            "approval_id": "appr_s1",
            "resolution_notes": "verified",
            "evil_context_override": "pwned",
        },
        _approver_principal={"principal_id": "principal_operator", "role_id": "admin", "capabilities": ["*"]},
        sync=True,
    )
    assert res["status"] == "completed"
    assert res["output"]["out"] == "OK:principal_operator"
    assert "evil_context_override" not in engine._active_runs[run_id]["context"]
    assert engine._active_runs[run_id]["context"]["approval_resolution"]["approver_id"] == "principal_operator"


@pytest.mark.asyncio
async def test_sec14_recursive_audit_redaction_and_worker_allowlist():
    engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    sample = {
        "safe": "hello",
        "nested": {
            "nsec": "should-be-redacted",
            "api_key": "tok-123",
            "authorization": "Bearer eyJabcdef123456",
            "items": ["normal", "Basic dXNlcjpwYXNz"],
            "node_priv": "nsec1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq",
        },
    }
    redacted = engine._sanitize_audit_value(sample)
    serialized = json.dumps(redacted)
    assert "should-be-redacted" not in serialized
    assert "tok-123" not in serialized
    assert "eyJabcdef123456" not in serialized
    assert "dXNlcjpwYXNz" not in serialized
    assert "nsec1qqq" not in serialized
    assert redacted["safe"] == "hello"

    big_blob = "data:image/png;base64," + ("A" * 500)
    untruncated = engine._sanitize_audit_value({"nsec": "nsec1secret999", "blob": big_blob}, truncate=False)
    assert untruncated["nsec"] == "[REDACTED]"
    assert untruncated["blob"] == big_blob

    engine._query_database = AsyncMock(return_value={"data": {"allowed_class_paths": ["legislation.dashboard.*"]}})
    assert await engine._worker_allows_class_path("legislation.portal", "legislation.dashboard.list") is True
    assert await engine._worker_allows_class_path("legislation.portal", "system.settings.set") is False


@pytest.mark.asyncio
async def test_sec16_fail_closed_workflow_loader_no_disk_fallback():
    assert not os.path.exists(os.path.join(REPO_ROOT, "substrate", "workflow", "workflows"))
    engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    engine._query_database = AsyncMock(return_value=None)
    with pytest.raises((DriverError, ValueError)):
        await engine._load_workflow_definition("room_turn")


@pytest.mark.asyncio
async def test_sec19_strict_guest_boundary_against_live_catalog():
    from substrate.database.drivers.postgres_driver import PostgresDriver

    dsn = os.environ.get("FLOCK_DATABASE_URL") or PostgresDriver().dsn
    conn = await asyncpg.connect(dsn)
    try:
        guest_row = await conn.fetchrow("SELECT data FROM public.catalog_nodes WHERE class_path = 'identity.role.guest';")
        guest_data = json.loads(guest_row["data"]) if isinstance(guest_row["data"], str) else guest_row["data"]
        guest_caps = set(guest_data.get("capabilities") or [])

        forbidden_caps = {
            "workflow.household.*",
            "dispatch:workflow:trigger:household.*",
            "state.household.*",
            "workflow.identity.primitive.save_identity",
            "workflow.identity.primitive.list_directory",
            "workflow.room.artifact.get",
            "workflow.room.artifact.get_image",
            "workflow.system.discovery.*",
        }
        assert guest_caps.isdisjoint(forbidden_caps)

        rows = await conn.fetch(
            """
            SELECT class_path, COALESCE(data->>'default_role', '') AS dr
            FROM public.catalog_nodes
            WHERE kind = 'workflow'
              AND (
                class_path IN (
                  'system.public.bootstrap_workspace',
                  'room.public.list',
                  'room.public.history',
                  'room.public.post',
                  'identity.public.create_pairing_code',
                  'identity.public.claim_pairing_code',
                  'identity.primitive.list_directory',
                  'system.discovery.search',
                  'room.artifact.get',
                  'room.artifact.get_image',
                  'workflow.public.resolve_approval'
                )
                OR class_path LIKE 'household.%'
                OR class_path LIKE 'legislation.dashboard.%'
                OR class_path LIKE 'news.dashboard.%'
              );
            """
        )
        dr_map = {r["class_path"]: r["dr"] for r in rows}
        for allowed_guest_wf in (
            "system.public.bootstrap_workspace",
            "room.public.list",
            "room.public.history",
            "room.public.post",
            "identity.public.create_pairing_code",
        ):
            assert dr_map[allowed_guest_wf] == "guest", f"{allowed_guest_wf} must have default_role=guest"

        for blocked_guest_wf in (
            "identity.public.claim_pairing_code",
            "identity.primitive.list_directory",
            "system.discovery.search",
            "room.artifact.get",
            "room.artifact.get_image",
        ):
            assert dr_map[blocked_guest_wf] == "member", f"{blocked_guest_wf} must remain member"

        assert dr_map["workflow.public.resolve_approval"] == "admin"
        for cp, dr in dr_map.items():
            if cp.startswith("household."):
                assert dr != "guest", f"{cp} must not be guest-accessible"
            elif cp.startswith(("legislation.dashboard.", "news.dashboard.")):
                assert dr == "guest", f"{cp} must be guest-accessible"

        # Exercise engine trigger authorization as guest
        engine = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
        guest_principal = {"principal_id": "ident_guest", "role_id": "guest", "capabilities": list(guest_caps)}
        for cp in ("system.public.bootstrap_workspace", "room.public.list", "room.public.history", "room.public.post"):
            engine._authorize_workflow_trigger(
                principal=guest_principal,
                dag_def={"class_path": cp, "default_role": "guest", "domain": cp.split(".")[0], "tier": "public"},
                target_hint=cp,
            )
        for cp, dom in (
            ("identity.public.claim_pairing_code", "identity"),
            ("identity.primitive.list_directory", "identity"),
            ("system.discovery.search", "system"),
            ("room.artifact.get", "room"),
            ("household.list_chores", "household"),
        ):
            with pytest.raises(CapabilityDeniedException):
                engine._authorize_workflow_trigger(
                    principal=guest_principal,
                    dag_def={"class_path": cp, "default_role": dr_map.get(cp, "member"), "domain": dom, "tier": "primitive"},
                    target_hint=cp,
                )
    finally:
        await conn.close()
