# SPDX-License-Identifier: Apache-2.0
"""
Batch S2 Security & Catalog Hardening Verification Suite.

Covers SEC-05, SEC-07, SEC-08, SEC-09, SEC-12 (skills), SEC-13, SEC-14 (workflows),
SEC-15, SEC-21, SEC-22, and Polish #1 / #3.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from sdk import edge_gateway
from sdk.crypto.bech32 import bech32_decode, bech32_encode, convertbits
from sdk.crypto.schnorr import schnorr_sign
from sdk.exceptions import CapabilityDeniedException, DriverError
from substrate.database.drivers.postgres_driver import PostgresDriver
from substrate.ekv.drivers.ekv_auth import resolve_ekv_connection_kwargs
from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
from substrate.hypervisor.drivers.docker_driver import DockerDriver
from substrate.identity.drivers.secp256k1_driver import Secp256k1Driver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REDIS_URL = os.environ.get("FLOCK_STATE_URL") or "redis://flockvsbx_ekv:6379/0"


def _get_dsn() -> str:
    return os.environ.get("FLOCK_DATABASE_URL") or PostgresDriver().dsn
TEST_PRIV_HEX = "eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c"


def _hex_to_npub(pub_hex: str) -> str:
    conv = convertbits(list(bytes.fromhex(pub_hex)), 8, 5, pad=True)
    return bech32_encode("npub", conv)


def _sign_nip98(priv_hex: str, target: str, req_body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    pub_hex = Secp256k1Driver(private_key_hex=priv_hex).get_public_key()
    npub = _hex_to_npub(pub_hex)
    content_str = json.dumps(req_body)
    payload_hash = hashlib.sha256(content_str.encode("utf-8")).hexdigest()
    created_at = int(time.time())
    tags = [["target", target], ["payload", payload_hash]]
    serialized = json.dumps([0, pub_hex, created_at, 27235, tags, content_str], separators=(",", ":"), ensure_ascii=False)
    ev_id = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    sig_hex = schnorr_sign(bytes.fromhex(ev_id), bytes.fromhex(priv_hex)).hex()
    return npub, {
        "id": ev_id,
        "pubkey": pub_hex,
        "created_at": created_at,
        "kind": 27235,
        "tags": tags,
        "content": content_str,
        "sig": sig_hex,
    }


@pytest.mark.asyncio
async def test_sec05_tier_immutability_background_principal_and_pg_trigger():
    assert DagEngineDriver._resolve_workflow_tier(None, "foo.bar") == "composite"
    assert DagEngineDriver._resolve_workflow_tier({}, "room.primitive.read") == "composite"
    assert DagEngineDriver._resolve_workflow_tier({"tier": "primitive"}, "identity.user.alice.flow") == "composite"
    assert DagEngineDriver._resolve_workflow_tier({"tier": "primitive"}, "room.primitive.read") == "primitive"

    assert DagEngineDriver._resolve_background_principal("identity.user.ident_alice.job", "ident_alice") == "ident_alice"
    assert DagEngineDriver._resolve_background_principal("identity.user.ident_alice.job", "") == "ident_alice"
    assert DagEngineDriver._resolve_background_principal("identity.user.ident_alice.job", "ident_bob") is None
    assert DagEngineDriver._resolve_background_principal("identity.user", "ident_alice") is None
    assert DagEngineDriver._resolve_background_principal("news.pipeline.sync", "system") == "system"

    conn = await asyncpg.connect(_get_dsn())
    try:
        tr = conn.transaction()
        await tr.start()
        try:
            with pytest.raises(asyncpg.PostgresError, match="class_path"):
                await conn.execute(
                    """
                    INSERT INTO public.catalog_nodes (
                        node_id, kind, domain, class_path, parent_class_path, tier, title, description,
                        owner_principal_id, version_num, enabled, is_locked, allowed_surfaces,
                        input_schema, output_schema, data
                    )
                    VALUES (
                        $1, 'workflow', 'system', 'System.BadCase', 'system', 'composite', 'BadCase', '',
                        'system', 1, true, false, ARRAY['uds'], '{}'::jsonb, '{}'::jsonb, '{"tier":"composite","steps":[]}'::jsonb
                    )
                    """,
                    f"wf_bad_{uuid.uuid4().hex[:8]}",
                )
        finally:
            await tr.rollback()

        tr2 = conn.transaction()
        await tr2.start()
        try:
            nid = f"wf_user_trig_{uuid.uuid4().hex[:8]}"
            row = await conn.fetchrow(
                """
                INSERT INTO public.catalog_nodes (
                    node_id, kind, domain, class_path, parent_class_path, tier, title, description,
                    owner_principal_id, version_num, enabled, is_locked, allowed_surfaces,
                    input_schema, output_schema, data
                )
                VALUES (
                    $1, 'workflow', 'identity', 'identity.user.ident_trig.temp_flow', 'identity.user', 'primitive', 'TempFlow', '',
                    'ident_trig', 1, true, false, ARRAY['edge', 'cron', 'boot', 'bus'],
                    '{}'::jsonb, '{}'::jsonb,
                    '{"tier":"primitive","cron_expression":"* * * * *","event_channel":"x:y","steps":[]}'::jsonb
                )
                RETURNING allowed_surfaces, data;
                """,
                nid,
            )
            data = json.loads(row["data"]) if isinstance(row["data"], str) else row["data"]
            assert data.get("tier") == "composite"
            assert "cron_expression" not in data
            assert "event_channel" not in data
            assert set(row["allowed_surfaces"]) == {"edge"}
        finally:
            await tr2.rollback()
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_sec07_gateway_csp_csrf_static_and_unlocked_run_as(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOCK_EDGE_STATIC_DIR", str(tmp_path))
    monkeypatch.setenv("FLOCK_EDGE_SITE", "<script>site</script>")
    monkeypatch.setattr(edge_gateway, "STATIC_ROOT", str(tmp_path))
    monkeypatch.setattr(edge_gateway, "SITE_SLUG", "<script>site</script>")

    (tmp_path / "index.html.bak").write_text("secret", encoding="utf-8")
    (tmp_path / "dump.sql").write_text("secret", encoding="utf-8")
    (tmp_path / "state.db").write_text("secret", encoding="utf-8")
    (tmp_path / "app.old").write_text("secret", encoding="utf-8")
    (tmp_path / "evil.py").write_text("secret", encoding="utf-8")
    (tmp_path / "<b>app").mkdir()

    async def ok_handler(_req: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    app = web.Application(middlewares=[edge_gateway.security_headers_middleware])
    app.router.add_get("/ok", ok_handler)
    app.router.add_post("/api/edge/room/public/list", ok_handler)
    app.router.add_get("/{path:.*}", edge_gateway.handle_static)

    async with TestClient(TestServer(app)) as client:
        # Proxied HTTP hops (even from a trusted proxy IP) rely on Caddy for HSTS to avoid duplicate headers
        resp_untrusted = await client.get("/ok", headers={"X-Forwarded-Proto": "https"})
        assert resp_untrusted.status == 200
        assert "Strict-Transport-Security" not in resp_untrusted.headers

        monkeypatch.setattr(edge_gateway, "TRUSTED_PROXY_IPS", frozenset({"127.0.0.1"}))
        resp = await client.get("/ok", headers={"X-Forwarded-Proto": "https"})
        assert resp.status == 200
        csp = resp.headers["Content-Security-Policy"]
        assert "script-src 'self'" in csp
        script_directive = next(p.strip() for p in csp.split(";") if p.strip().startswith("script-src"))
        assert "'unsafe-inline'" not in script_directive
        assert "'unsafe-eval'" not in script_directive
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "DENY"
        assert resp.headers["Referrer-Policy"] == "no-referrer"
        assert resp.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=(), payment=()"
        assert "Strict-Transport-Security" not in resp.headers
        assert "Access-Control-Allow-Origin" not in resp.headers

        # Direct TLS sockets (request.secure=True, e.g. household.gateway) emit Strict-Transport-Security
        direct_tls_resp = web.Response(text="ok")
        edge_gateway._apply_security_headers(direct_tls_resp, SimpleNamespace(secure=True, remote="127.0.0.1", headers={}))
        assert direct_tls_resp.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"

        bad_origin = await client.post(
            "/api/edge/room/public/list",
            headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
            data=b"{}",
        )
        assert bad_origin.status == 403

        bad_ctype = await client.post(
            "/api/edge/room/public/list",
            headers={"Content-Type": "text/plain"},
            data=b"{}",
        )
        assert bad_ctype.status == 415

        same_origin = await client.post(
            "/api/edge/room/public/list",
            headers={"Origin": f"http://{client.host}:{client.port}", "Content-Type": "application/json"},
            data=b"{}",
        )
        assert same_origin.status == 200

        for blocked_name in ("index.html.bak", "dump.sql", "state.db", "app.old", "evil.py"):
            s_resp = await client.get(f"/{blocked_name}")
            assert s_resp.status == 403, f"Expected 403 for {blocked_name}, got {s_resp.status}"

        apps_resp = await client.get("/")
        assert apps_resp.status == 200
        apps_body = await apps_resp.text()
        assert "&lt;script&gt;site&lt;/script&gt;" in apps_body
        assert "&lt;b&gt;app" in apps_body
        assert "<script>site</script>" not in apps_body

    # Engine _handle_edge_ingress must reject unlocked endpoint carrying run_as_principal
    engine = DagEngineDriver(db_socket_path="/tmp/mock_db.sock")
    engine.state = SimpleNamespace(hget=AsyncMock(return_value=None))
    published: list[tuple[str, str]] = []

    class _MockBus:
        async def publish(self, chan: str, msg: str) -> None:
            published.append((chan, msg))

    engine.bus = _MockBus()
    engine._workers_by_channel_key[("edge", "rooms")] = "http"
    engine._query_database = AsyncMock(
        return_value={
            "class_path": "http.test.unlocked_run_as",
            "parent_class_path": "http",
            "node_id": "ep_test_unlocked",
            "owner_principal_id": "ident_user_a",
            "allowed_surfaces": ["edge"],
            "is_locked": False,
            "data": {
                "direction": "inbound",
                "http_method": "GET",
                "route_path": "/test-unlocked",
                "auth_mode": "public",
                "target_workflow": "room.public.list",
                "run_as_principal": "system",
            },
        }
    )
    try:
        await engine._handle_edge_ingress(
            "edge:ingress:rooms",
            {
                "request_id": "req_unlocked_1",
                "endpoint_class_path": "http.test.unlocked_run_as",
                "endpoint_dispatch": True,
                "http_method": "GET",
                "route_path": "/test-unlocked",
                "client_ip": "127.0.0.1",
            },
        )
        assert len(published) == 1
        out = json.loads(published[0][1])
        assert out["http_status"] == 403
        assert "is_locked = true" in out["error"]
    finally:
        await engine.close()


@pytest.mark.asyncio
async def test_sec08_docker_driver_bind_allowlist_and_net_profile(monkeypatch, tmp_path):
    host_root = str(tmp_path / "flockvsbx")
    gs_dir = str(tmp_path / "shared_gameserver")
    hf_dir = str(tmp_path / "hf_cache")
    ipc_dir = str(tmp_path / "flockvsbx_ipc")
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_HOST_ROOT", host_root)
    monkeypatch.setenv("FLOCK_IPC_DIR", ipc_dir)
    monkeypatch.setenv("FLOCK_GAMESERVER_DIR", gs_dir)
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", hf_dir)
    monkeypatch.setenv("FLOCK_PORT_OFFSET", "0")

    driver = DockerDriver()
    created_bodies: list[dict[str, Any]] = []

    async def fake_http(method: str, path: str, body: dict[str, Any] | None = None, query_params: Any = None):
        if path.startswith("/containers/") and path.endswith("/json"):
            return 404, {"message": "not found"}
        if path == "/containers/create":
            created_bodies.append(body or {})
            return 201, {"Id": "cid_ok_123"}
        if "/start" in path:
            return 204, {}
        return 200, {}

    driver._http_request = fake_http  # type: ignore[method-assign]
    try:
        forbidden_trusted_mounts = [
            "/",
            "/etc",
            "/etc/passwd:ro",
            "/proc",
            "/sys",
            "/var/run/docker.sock",
            "/tmp/flock_ipc",
            "/tmp/flockvsbx_ipc",
            f"{ipc_dir}:rw",
            f"{host_root}/secrets/outbound.env:ro",
            f"{host_root}/secrets/node_nsec:ro",
            f"{host_root}/secrets/credentials.env:ro",
            f"{host_root}/data/household:ro",
            f"{host_root}/data/rooms/../secrets/credentials.env",
        ]
        for bad_src in forbidden_trusted_mounts:
            parts = bad_src.split(":")
            mnt = {"source": parts[0], "target": "/bad", "mode": parts[1] if len(parts) > 1 else "rw"}
            with pytest.raises(Exception, match=r"1003|1004"):
                await driver.spawn_container(
                    image="alpine:latest",
                    name="bad_mount",
                    mounts=[mnt],
                    _trusted_locked_spec=True,
                )

        with pytest.raises(DriverError, match="container:"):
            await driver.spawn_container(
                image="alpine:latest",
                name="bad_net_ns",
                net_profile="container:flockvsbx_postgres",
                _trusted_locked_spec=True,
            )

        with pytest.raises(DriverError, match="net_profile='host'"):
            await driver.spawn_container(
                image="alpine:latest",
                name="bad_untrusted_host",
                net_profile="host",
                _trusted_locked_spec=False,
            )

        with pytest.raises(DriverError, match="data/rooms"):
            await driver.spawn_container(
                image="alpine:latest",
                name="bad_untrusted_mnt",
                mounts=[{"source": f"{host_root}/domains/portal/www", "target": "/static", "mode": "ro"}],
                _trusted_locked_spec=False,
            )

        # Untrusted caller CAN mount data/rooms/*
        cid_room = await driver.spawn_container(
            image="alpine:latest",
            name="ok_room",
            mounts=[{"source": "${ROOT}/data/rooms/room_a", "target": "/save", "mode": "rw"}],
            _trusted_locked_spec=False,
        )
        assert cid_room == "cid_ok_123"
        assert f"{os.path.realpath(host_root)}/data/rooms/room_a:/save:rw" in created_bodies[-1]["HostConfig"]["Binds"]

        # Trusted locked spec allows per-worker gw_<slug>.env:ro, inbound.env:ro, domains/sdk/household:ro, gameserver/hf/rooms, net_profile=host
        cid_gw = await driver.spawn_container(
            image="flock-core-python:latest",
            name="ok_gw",
            net_profile="host",
            mounts=[
                {"source": "${ROOT}/secrets/gateways/gw_rooms.env", "target": "/run/secrets/gw.env", "mode": "ro"},
                {"source": "${ROOT}/secrets/inbound.env", "target": "/run/secrets/inbound.env", "mode": "ro"},
                {"source": "${ROOT}/domains/portal/www", "target": "/app/static", "mode": "ro"},
                {"source": "${ROOT}/sdk/web", "target": "/app/flock-sdk", "mode": "ro"},
                {"source": "${ROOT}/domains/household/www", "target": "/app/static", "mode": "ro"},
                {"source": "${FLOCK_GAMESERVER_DIR}/games/7dtd-ul", "target": "/server", "mode": "rw"},
                {"source": "${FLOCK_HF_CACHE_DIR}/hub", "target": "/root/.cache/huggingface/hub", "mode": "ro"},
            ],
            _trusted_locked_spec=True,
        )
        assert cid_gw == "cid_ok_123"
        gw_binds = created_bodies[-1]["HostConfig"]["Binds"]
        assert f"{os.path.realpath(gs_dir)}/games/7dtd-ul:/server:rw" in gw_binds
        assert f"{os.path.realpath(hf_dir)}/hub:/root/.cache/huggingface/hub:ro" in gw_binds
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_sec09_fs_path_and_live_s2_catalog_policies():
    engine = DagEngineDriver(db_socket_path="/tmp/mock_db.sock")
    engine.writable_paths = ["/data/rooms"]
    try:
        assert engine._validate_fs_path("/data/rooms/test.txt", mode="read").startswith("/data/rooms")
        with pytest.raises(PermissionError):
            engine._validate_fs_path("/data_evil/secret.txt", mode="read")
        with pytest.raises(PermissionError):
            engine._validate_fs_path("/tmp2/secret.txt", mode="read")
        with pytest.raises(PermissionError):
            engine._validate_fs_path("/data/rooms_evil/secret.txt", mode="write")
    finally:
        await engine.close()

    conn = await asyncpg.connect(_get_dsn())
    try:
        rows = await conn.fetch(
            """
            SELECT class_path, is_locked, COALESCE(data->>'tier', '') AS tier,
                   COALESCE(data->>'default_role', '') AS dr,
                   data::text AS raw_data, data
            FROM public.catalog_nodes
            WHERE class_path IN (
                'gameserver.instance.launch', 'gameserver.instance.configure',
                'gameserver.instance.status', 'gameserver.instance.stop',
                'gameserver.instance.exec', 'gameserver.instance.telemetry',
                'gameserver.engine.7dtd_ul', 'substrate.inference',
                'system.graph.save', 'system.graph.delete', 'system.graph.get', 'system.graph.query',
                'workflow.studio.save', 'workflow.studio.list', 'workflow.studio.list_runs',
                'workflow.studio.list_approvals', 'workflow.studio.get_revision', 'workflow.studio.list_revisions',
                'system.logs.query', 'system.diagnostics.cadence_eval',
                'cognition.skill.save', 'cognition.skill.delete',
                'room.skill.attach', 'room.skill.detach', 'room.skill.toggle',
                'room.orchestration.turn', 'room.artifact.get_image', 'room.artifact.save_to_personal',
                'room.artifact.upload_image', 'room.artifact.save',
                'identity.public.create_pairing_code', 'identity.public.claim_pairing_code',
                'identity.primitive.save_identity',
                'news.analyze.cluster_one', 'news.digest.dispatch_one', 'news.pipeline.sync'
            );
            """
        )
        by_cp = {r["class_path"]: r for r in rows}

        # Gameserver room membership / mod guards & explicit default_role (SEC-21)
        for cp in ("gameserver.instance.launch", "gameserver.instance.configure", "gameserver.instance.stop", "gameserver.instance.exec"):
            assert by_cp[cp]["is_locked"] is True
            assert by_cp[cp]["dr"] == "member"
            assert "validate_gs_access" in by_cp[cp]["raw_data"]
            assert "guard_gs_rbac" in by_cp[cp]["raw_data"]
        for cp in ("gameserver.instance.status", "gameserver.instance.telemetry"):
            assert by_cp[cp]["is_locked"] is True
            assert by_cp[cp]["dr"] == "member"
            assert "validate_gs_access" in by_cp[cp]["raw_data"]
            assert "guard_gs_rbac" in by_cp[cp]["raw_data"]
        for portable_cp in ("gameserver.instance.launch", "gameserver.engine.7dtd_ul", "substrate.inference"):
            assert "/home/flock" not in by_cp[portable_cp]["raw_data"], f"{portable_cp} still contains hardcoded /home/flock"

        # system.graph.* & system.logs.query & workflow.studio.* (SEC-14, SEC-15, SEC-22)
        assert by_cp["system.graph.save"]["is_locked"] is True
        assert by_cp["system.graph.save"]["dr"] == "admin"
        assert by_cp["system.graph.delete"]["is_locked"] is True
        assert by_cp["system.graph.delete"]["dr"] == "admin"
        assert by_cp["system.graph.get"]["is_locked"] is True
        assert "kind NOT IN ('endpoint', 'worker')" in by_cp["system.graph.get"]["raw_data"]
        assert "kind NOT IN ('endpoint', 'worker')" in by_cp["system.graph.query"]["raw_data"]
        assert by_cp["system.logs.query"]["dr"] == "admin"

        assert "identity.user." in by_cp["workflow.studio.save"]["raw_data"]
        assert "check_root_domain" in by_cp["workflow.studio.save"]["raw_data"]
        assert "guard_steps_payload" in by_cp["workflow.studio.save"]["raw_data"]
        assert by_cp["workflow.studio.list_approvals"]["is_locked"] is True
        assert "requester_principal" in by_cp["workflow.studio.list_approvals"]["raw_data"]
        assert "triggered_by_principal" in by_cp["workflow.studio.list_runs"]["raw_data"]
        assert "OR r.tag = (SELECT tag FROM target_wf)" not in by_cp["workflow.studio.list_runs"]["raw_data"], "Polish #1: must drop OR r.tag = (SELECT tag FROM target_wf)"
        assert "identity.user.%" in by_cp["workflow.studio.get_revision"]["raw_data"]
        assert "identity.user.%" in by_cp["workflow.studio.list_revisions"]["raw_data"]

        # Cognition / Skill / Orchestration / Diagnostics (SEC-12, SEC-14, SEC-22)
        assert "check_skill_policy" in by_cp["cognition.skill.save"]["raw_data"]
        assert "is_locked = false" in by_cp["cognition.skill.save"]["raw_data"]
        assert "check_skill_delete_auth" in by_cp["cognition.skill.delete"]["raw_data"]
        for cp in ("room.skill.attach", "room.skill.detach", "room.skill.toggle"):
            assert by_cp[cp]["is_locked"] is True
            assert "check_room_skill_rbac" in by_cp[cp]["raw_data"]
        assert '"require_tag": "command"' in by_cp["room.orchestration.turn"]["raw_data"] or "require_tag" in by_cp["room.orchestration.turn"]["raw_data"]
        assert "disable_intra_domain_delegation" in by_cp["room.orchestration.turn"]["raw_data"]
        assert by_cp["system.diagnostics.cadence_eval"]["dr"] == "admin"
        assert "guard_admin" in by_cp["system.diagnostics.cadence_eval"]["raw_data"]

        # Artifacts (SEC-13, SEC-21, SEC-22)
        assert "deny_img_access" in by_cp["room.artifact.get_image"]["raw_data"]
        assert "deny_save_personal" in by_cp["room.artifact.save_to_personal"]["raw_data"]
        assert by_cp["room.artifact.upload_image"]["is_locked"] is True
        assert "validate_artifact_media" in by_cp["room.artifact.save"]["raw_data"]
        assert "fail_permission" in by_cp["room.artifact.save"]["raw_data"]

        # Identity pairing & save_identity (SEC-13, Q2 Option A)
        assert "23456789ABCDEFGHJKLMNPQRSTUVWXYZ" in by_cp["identity.public.create_pairing_code"]["raw_data"]
        assert "getdel" in by_cp["identity.public.claim_pairing_code"]["raw_data"]
        assert "replace('-', '')" in by_cp["identity.public.claim_pairing_code"]["raw_data"]
        assert "check_identity_save_policy" in by_cp["identity.primitive.save_identity"]["raw_data"]

        # News Polish #3
        assert by_cp["news.pipeline.sync"]["is_locked"] is True
        sync_data = json.loads(by_cp["news.pipeline.sync"]["data"]) if isinstance(by_cp["news.pipeline.sync"]["data"], str) else by_cp["news.pipeline.sync"]["data"]
        assert "housekeeping" in (sync_data.get("tags") or [])
        assert '"limit": 24' in by_cp["news.analyze.cluster_one"]["raw_data"]
        assert "85" in by_cp["news.analyze.cluster_one"]["raw_data"]
        assert "**Hype Stripped:**" in by_cp["news.digest.dispatch_one"]["raw_data"]
        assert "**Hype Index:**" not in by_cp["news.digest.dispatch_one"]["raw_data"]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_sec13_sec15_bech32_edge_ids_ekv_getdel_and_deletions():
    pub_hex = Secp256k1Driver(private_key_hex=TEST_PRIV_HEX).get_public_key()
    valid_npub = _hex_to_npub(pub_hex)
    hrp, payload = bech32_decode(valid_npub)
    assert hrp == "npub" and len(payload) == 32

    mixed = valid_npub[:6].upper() + valid_npub[6:]
    assert bech32_decode(mixed) == (None, None)
    assert bech32_decode("npub1" + "q" * 90) == (None, None)

    # Static step tag & intra-domain delegation lock guards
    engine = DagEngineDriver(db_socket_path="/tmp/mock_db.sock")
    try:
        member = {
            "principal_id": "ident_m1",
            "role_id": "member",
            "capabilities": ["workflow.news.public.*", "workflow.system.internal"],
        }
        with pytest.raises(CapabilityDeniedException, match="required tag"):
            engine._authorize_workflow_trigger(
                member,
                {"class_path": "news.public.read", "domain": "news", "tier": "composite", "tags": ["digest"]},
                _require_tag="cognition",
            )
        with pytest.raises(CapabilityDeniedException, match="internal-only workflow"):
            engine._authorize_workflow_trigger(
                member,
                {"class_path": "system.internal", "domain": "system", "tier": "primitive", "allowed_surfaces": ["uds"]},
                _disable_intra_domain_delegation=True,
            )

        # 128-bit ident_edge_<32hex> minting when no legacy PG user matches npub
        class _State:
            def __init__(self) -> None:
                self.h: dict[str, dict[str, str]] = {"auth:platform_to_user": {}}
                self.kv: dict[str, str] = {}

            async def hget(self, k: str, f: str):
                return self.h.get(k, {}).get(f)

            async def hset(self, k: str, f: str, v: str):
                self.h.setdefault(k, {})[f] = v

            async def get(self, k: str):
                return self.kv.get(k)

            async def set(self, k: str, v: str, *, ex: int | None = None, nx: bool = False) -> bool:
                if nx and k in self.kv:
                    return False
                self.kv[k] = v
                return True

            async def incr(self, k: str) -> int:
                val = int(self.kv.get(k, "0")) + 1
                self.kv[k] = str(val)
                return val

            async def expire(self, _k: str, _s: int) -> bool:
                return True

        state = _State()
        engine.state = state
        engine._query_database = AsyncMock(
            side_effect=lambda q, *a, **kw: {"auth_mode": "schnorr"} if "identity.auth_mode" in str(q) else None
        )
        minted_pids: list[str] = []

        async def fake_trigger(tag_or_id: str, **kwargs):
            if tag_or_id == "identity.primitive.register_edge_guest":
                pid = kwargs["context"]["principal_id"]
                minted_pids.append(pid)
                state.h["auth:platform_to_user"][kwargs["context"]["npub"]] = pid
            return {"status": "completed"}

        engine.trigger_run = AsyncMock(side_effect=fake_trigger)  # type: ignore[method-assign]
        engine._load_principal_from_db = AsyncMock(
            side_effect=lambda pid, **kw: {"principal_id": pid, "role_id": "guest", "capabilities": ["workflow.room.public.list"]}
        )
        npub, ev = _sign_nip98(TEST_PRIV_HEX, "room.public.list", {})
        replies: list[dict[str, Any]] = []

        async def reply(msg: dict[str, Any]) -> None:
            replies.append(msg)

        prin = await engine._authenticate_edge_schnorr(
            {"npub": npub, "nostr_event": ev},
            {},
            ["room.public.list"],
            "edge",
            "198.51.100.7",
            "req_mint_128",
            reply,
        )
        assert prin is not None
        assert len(minted_pids) == 1
        assert minted_pids[0].startswith("ident_edge_") and len(minted_pids[0]) == len("ident_edge_") + 32
    finally:
        await engine.close()

    # Live RedisStateDriver.getdel atomic once-only read & delete
    ekv = RedisStateDriver(url=REDIS_URL)
    test_key = f"system:test:getdel:{uuid.uuid4().hex}"
    try:
        assert await ekv.set(test_key, "pin_secret_val", ex=60) is True
        assert await ekv.getdel(test_key) == "pin_secret_val"
        assert await ekv.getdel(test_key) is None
    finally:
        await ekv.del_key(test_key)
        await ekv.close()

    assert not os.path.exists(os.path.join(REPO_ROOT, "domains", "portal", "www", "index.html.bak"))
    assert not os.path.exists(os.path.join(REPO_ROOT, "data", "household", "_gateway.py"))
    assert not os.path.exists(os.path.join(REPO_ROOT, "domains", "household", "www", "_gateway.py"))
