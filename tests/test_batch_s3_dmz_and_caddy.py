# SPDX-License-Identifier: Apache-2.0
"""
Batch S3 Adversarial Security, DMZ Isolation, Dynamic Caddy TLS & Pair-Admin Verification Suite.

Covers SEC-03, SEC-17, SEC-20, Dynamic Catalog-Driven Caddy Routing + Live TLS, and `./fos pair-admin`.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import redis

from cli import launcher
from cli.release_deploy import _docker_json_request, _uds_db_exec, _uds_db_query, docker_exec
from sdk import edge_gateway
from substrate.ekv.drivers.ekv_auth import load_env_file, resolve_ekv_connection_kwargs
from substrate.hypervisor.drivers import monitors
from substrate.hypervisor.drivers.docker_driver import DockerDriver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
PORT_OFFSET = int(os.environ.get("FLOCK_PORT_OFFSET") or "10000")
EKV_HOST_URL = f"redis://127.0.0.1:{6379 + PORT_OFFSET}/0"
LEGACY_PG_PW = "flock_" + "secure_pass"


def _live_ipc_dir() -> Path:
    if os.path.isdir("/tmp/flock_ipc"):
        return Path("/tmp/flock_ipc")
    env_dir = os.environ.get("FLOCK_IPC_DIR") or ""
    if env_dir and os.path.isdir(env_dir):
        return Path(env_dir)
    return Path(f"/tmp/{INSTANCE}_ipc")


def _https_sni_exchange(
    sni_host: str,
    raw_http: bytes,
    *,
    connect_host: str = "127.0.0.1",
    connect_port: int | None = None,
    header_counts: dict[str, int] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    port = connect_port if connect_port is not None else (443 + PORT_OFFSET)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw_sock = socket.create_connection((connect_host, port), timeout=10.0)
    tls_sock = ctx.wrap_socket(raw_sock, server_hostname=sni_host)
    try:
        tls_sock.sendall(raw_http)
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = tls_sock.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
        head_raw, rest = bytes(buf).split(b"\r\n\r\n", 1)
        head_lines = head_raw.decode("utf-8", errors="replace").split("\r\n")
        status_code = int(head_lines[0].split()[1])
        headers: dict[str, str] = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                lk = k.strip().lower()
                headers[lk] = v.strip()
                if header_counts is not None:
                    header_counts[lk] = header_counts.get(lk, 0) + 1

        if status_code == 101:
            return status_code, headers, rest

        body = bytearray(rest)
        if headers.get("transfer-encoding", "").lower() == "chunked":
            raw_stream = bytearray(rest)
            decoded = bytearray()
            pos = 0
            while True:
                while b"\r\n" not in raw_stream[pos:]:
                    chunk = tls_sock.recv(65536)
                    if not chunk:
                        break
                    raw_stream.extend(chunk)
                rn = raw_stream.find(b"\r\n", pos)
                if rn == -1:
                    break
                sz = int(raw_stream[pos:rn].decode("ascii", errors="replace").split(";", 1)[0].strip(), 16)
                pos = rn + 2
                if sz == 0:
                    break
                while len(raw_stream) < pos + sz + 2:
                    chunk = tls_sock.recv(65536)
                    if not chunk:
                        break
                    raw_stream.extend(chunk)
                decoded.extend(raw_stream[pos : pos + sz])
                pos += sz + 2
            return status_code, headers, bytes(decoded)

        if "content-length" in headers:
            clen = int(headers["content-length"])
            while len(body) < clen:
                chunk = tls_sock.recv(65536)
                if not chunk:
                    break
                body.extend(chunk)
            return status_code, headers, bytes(body[:clen])

        while True:
            chunk = tls_sock.recv(65536)
            if not chunk:
                break
            body.extend(chunk)
        return status_code, headers, bytes(body)
    finally:
        tls_sock.close()


def test_s3_sec03_infra_bindings_ipc_and_zero_literal_pg_pass() -> None:
    """Verify Tier-0 loopback bindings, zero Tier-0 IPC mounts, rotated PG password, and zero literal legacy passwords."""
    # 1. Tier-0 container inspection: loopback-only PortBindings & zero IPC mounts
    for slug, cport in (("ekv", "6379/tcp"), ("postgres", "5432/tcp")):
        cname = f"{INSTANCE}_{slug}"
        st, info = _docker_json_request("GET", f"/containers/{cname}/json")
        assert st == 200, f"Container '{cname}' missing (HTTP {st})"
        assert info.get("State", {}).get("Running") is True, f"Container '{cname}' is not running"

        pb = info.get("HostConfig", {}).get("PortBindings") or {}
        entries = pb.get(cport) or []
        assert entries, f"{cname} missing PortBindings for {cport}"
        for ent in entries:
            assert ent.get("HostIp") == "127.0.0.1", f"{cname} exposed on non-loopback HostIp: {ent}"

        mounts = [m.get("Destination") for m in (info.get("Mounts") or [])]
        binds = info.get("HostConfig", {}).get("Binds") or []
        for banned in ("/tmp/flock_ipc", "/ipc", f"/tmp/{INSTANCE}_ipc"):
            assert banned not in mounts, f"{cname} must not mount IPC dir {banned}: {mounts}"
            assert not any(f":{banned}" in str(b) for b in binds), f"{cname} binds leaked IPC: {binds}"

    # 2. Postgres rejects legacy literal password and authenticates rotated secret over TCP
    pg_probe_py = f"""
import asyncio, asyncpg
from substrate.database.drivers.postgres_driver import PostgresDriver

async def main():
    bad_err = ""
    try:
        conn = await asyncpg.connect(host={f"{INSTANCE}_postgres"!r}, port=5432, user="flock", database="flock", password={LEGACY_PG_PW!r})
        await conn.close()
        raise AssertionError("Legacy password unexpectedly succeeded!")
    except asyncpg.InvalidPasswordError as exc:
        bad_err = type(exc).__name__
    good = await asyncpg.connect(PostgresDriver().dsn)
    val = await good.fetchval("SELECT 1")
    await good.close()
    print(f"{{bad_err}}|{{val}}")

asyncio.run(main())
"""
    pg_out = docker_exec(f"{INSTANCE}_database", ["python3", "-c", pg_probe_py], timeout=30.0).decode("utf-8", "replace").strip()
    assert pg_out == "InvalidPasswordError|1", f"Unexpected Postgres auth probe output: {pg_out!r}"

    # 3. Repo scan: zero literal legacy PG password in runtime/test source trees
    offenders: list[str] = []
    for root_name in ("substrate", "cli", "sdk", "tests"):
        base = REPO_ROOT / root_name
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix not in (".py", ".js", ".json", ".sh", ".env", ".yml", ".yaml"):
                continue
            rel = str(p.relative_to(REPO_ROOT))
            if rel.startswith("substrate/database/schema/") or rel == "substrate/database/release_bundle.json":
                continue
            if LEGACY_PG_PW in p.read_text(encoding="utf-8", errors="ignore"):
                offenders.append(rel)
    assert offenders == [], f"Found literal legacy password in files: {offenders}"


def test_s3_sec03_ekv_acl_isolation_and_authoritative_worker_ingress() -> None:
    """Verify Redis default-off, legacy ACL removal, per-worker gw_<slug> + gw_<slug>_ws ACLs, and engine worker pinning."""
    # 1. Unauthenticated PING must fail (default off)
    unauth = redis.from_url(EKV_HOST_URL, decode_responses=True)
    with pytest.raises(redis.exceptions.AuthenticationError):
        unauth.ping()
    unauth.close()

    # 2. Legacy shared gateway users must be rejected
    for legacy_user in ("edge_ingress_drop", "http_ingress_drop", "ingress_drop"):
        lr = redis.Redis(host="127.0.0.1", port=6379 + PORT_OFFSET, db=0, username=legacy_user, password="wrong", decode_responses=True)
        with pytest.raises((redis.exceptions.AuthenticationError, redis.exceptions.ResponseError)):
            lr.ping()
        lr.close()

    # 3. Sovereign credentials succeed
    sov_url, sov_kwargs = resolve_ekv_connection_kwargs(EKV_HOST_URL)
    sov = redis.from_url(sov_url, **sov_kwargs, decode_responses=True)
    try:
        assert sov.ping() is True
    finally:
        sov.close()

    # 4. Per-worker gw_rooms ACL isolation
    gw_vals = load_env_file(str(REPO_ROOT / "secrets" / "gateways" / "gw_rooms.env"))
    assert gw_vals.get("FLOCK_GW_EKV_USER") == "gw_rooms"
    gw_r = redis.Redis(
        host="127.0.0.1",
        port=6379 + PORT_OFFSET,
        db=0,
        username=gw_vals["FLOCK_GW_EKV_USER"],
        password=gw_vals["FLOCK_GW_EKV_PASS"],
        decode_responses=True,
    )
    gw_ps = gw_r.pubsub()
    try:
        assert gw_r.ping() is True
        assert isinstance(gw_r.publish("edge:ingress:rooms", "{}"), int)
        gw_ps.subscribe("edge:egress:rooms:test_s3_req1")
        msg = gw_ps.get_message(timeout=1.0)
        assert msg and msg.get("type") == "subscribe"

        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            gw_r.get("system:any_key")
        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            gw_r.set("edge:any_key", "1")
        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            gw_r.publish("edge:ingress:news", "{}")
        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            gw_r.execute_command("SUBSCRIBE", "edge:egress:news:test_s3_req1")
        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            gw_r.execute_command("PSUBSCRIBE", "edge:egress:news:*")
    finally:
        gw_ps.close()
        gw_r.close()

    # 5. Per-worker read-only gw_rooms_ws ACL isolation
    assert gw_vals.get("FLOCK_GW_WS_USER") == "gw_rooms_ws"
    ws_r = redis.Redis(
        host="127.0.0.1",
        port=6379 + PORT_OFFSET,
        db=0,
        username=gw_vals["FLOCK_GW_WS_USER"],
        password=gw_vals["FLOCK_GW_WS_PASS"],
        decode_responses=True,
    )
    ws_ps = ws_r.pubsub()
    try:
        assert ws_r.ping() is True
        ws_ps.subscribe("room:s3_test:stream")
        wmsg = ws_ps.get_message(timeout=1.0)
        assert wmsg and wmsg.get("type") == "subscribe"

        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            ws_r.publish("room:s3_test:stream", "{}")
        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            ws_r.publish("edge:ingress:rooms", "{}")
        with pytest.raises((redis.exceptions.NoPermissionError, redis.exceptions.ResponseError), match=r"(?i)noperm|no permissions"):
            ws_r.get("system:any_key")
    finally:
        ws_ps.close()
        ws_r.close()

    # 6. Authoritative worker derivation ignores spoofed worker_class_path in envelope
    async def _run_engine_worker_pin_check() -> None:
        engine = DagEngineDriver(db_socket_path="/tmp/mock_s3_db.sock", state_url=EKV_HOST_URL)
        engine.state = SimpleNamespace(hget=AsyncMock(return_value=None))
        published: list[tuple[str, str]] = []

        class _MockBus:
            async def publish(self, chan: str, msg: str) -> None:
                published.append((chan, msg))

        engine.bus = _MockBus()
        engine._workers_by_channel_key[("edge", "news")] = "news.portal"
        engine._query_database = AsyncMock(
            return_value={"data": {"allowed_class_paths": ["news.*"]}}
        )
        engine._authenticate_edge_schnorr = AsyncMock(
            return_value={
                "principal_id": "ident_guest",
                "role_id": "guest",
                "capabilities": ["*"],
                "require_approval_for": [],
            }
        )
        engine._resolve_dag = AsyncMock(
            return_value={
                "class_path": "household.task.list",
                "domain": "household",
                "allowed_surfaces": ["edge"],
                "steps": [],
            }
        )
        try:
            await engine._handle_edge_ingress(
                "edge:ingress:news",
                {
                    "request_id": "req_forged_wcp",
                    "worker_class_path": "http.portal",
                    "class_path": "household.task.list",
                    "target": "household.task.list",
                    "context": {},
                },
            )
            assert len(published) == 1
            chan, raw_msg = published[0]
            assert chan == "edge:egress:news:req_forged_wcp"
            out = json.loads(raw_msg)
            assert out["http_status"] == 403
            assert "news.portal" in out.get("error", "")
        finally:
            await engine.close()

    asyncio.run(_run_engine_worker_pin_check())


def test_s3_sec03_sec20_container_network_and_secret_isolation() -> None:
    """Verify sovereign vs DMZ vs egress container networks, secret mounts, and live TCP isolation."""
    # Sovereign containers (except workflow with egress_net) must be solely on flockvsbx_net
    # and must never mount outbound.env or credentials.env
    for slug in ("database", "identity", "inference", "hypervisor", "workflow"):
        cname = f"{INSTANCE}_{slug}"
        st, info = _docker_json_request("GET", f"/containers/{cname}/json")
        assert st == 200 and info.get("State", {}).get("Running") is True
        nets = set((info.get("NetworkSettings", {}).get("Networks") or {}).keys())
        expected_nets = {f"{INSTANCE}_net", f"{INSTANCE}_egress_net"} if slug == "workflow" else {f"{INSTANCE}_net"}
        assert nets == expected_nets, f"{cname} unexpected networks: {nets} vs {expected_nets}"

        mount_srcs = [str(m.get("Source") or "") for m in (info.get("Mounts") or [])]
        assert not any(s.endswith("/credentials.env") for s in mount_srcs), f"{cname} mounted credentials.env: {mount_srcs}"
        if slug != "workflow":
            assert not any(s.endswith("/outbound.env") for s in mount_srcs), f"{cname} mounted outbound.env: {mount_srcs}"

    # WAN gateways strictly on dmz_net, loopback-only HostIp, zero TLS keys, zero credentials/postgres/sovereign/outbound
    for slug, site_slug in (("wan_portal", "rooms"), ("wan_legislation", "legislation"), ("wan_news", "news")):
        cname = f"{INSTANCE}_{slug}"
        st, info = _docker_json_request("GET", f"/containers/{cname}/json")
        assert st == 200 and info.get("State", {}).get("Running") is True
        nets = set((info.get("NetworkSettings", {}).get("Networks") or {}).keys())
        assert nets == {f"{INSTANCE}_dmz_net"}, f"{cname} unexpected networks: {nets}"

        pb = info.get("HostConfig", {}).get("PortBindings") or {}
        for _, entries in pb.items():
            for ent in entries or []:
                assert ent.get("HostIp") == "127.0.0.1", f"{cname} WAN gateway port exposed non-loopback: {pb}"

        mounts = info.get("Mounts") or []
        mount_srcs = [str(m.get("Source") or "") for m in mounts]
        mount_dsts = [str(m.get("Destination") or "") for m in mounts]
        assert "/run/tls" not in mount_dsts
        for forbidden_tail in ("credentials.env", "outbound.env", "postgres.env", "postgres_runtime.env", "pack_ipc_token.env", "ekv_sovereign.env", "node_nsec"):
            assert not any(forbidden_tail in s for s in mount_srcs), f"{cname} leaked secret {forbidden_tail}: {mount_srcs}"
        assert any(s.endswith(f"/secrets/gateways/gw_{site_slug}.env") for s in mount_srcs)
        assert any(s.endswith("/secrets/inbound.env") for s in mount_srcs)
        assert all(not m.get("RW") for m in mounts), f"{cname} must mount everything :ro: {mounts}"

    # Live network probes inside wan_news & web_searxng
    tcp_probe_template = (
        "import socket, sys\n"
        "host, port = sys.argv[1], int(sys.argv[2])\n"
        "s = socket.socket()\n"
        "s.settimeout(1.5)\n"
        "try:\n"
        "    s.connect((host, port))\n"
        "    print('REACHABLE')\n"
        "except Exception as e:\n"
        "    print('BLOCKED:' + type(e).__name__)\n"
        "finally:\n"
        "    s.close()\n"
    )
    out_news_pg = docker_exec(
        f"{INSTANCE}_wan_news", ["python3", "-c", tcp_probe_template, f"{INSTANCE}_postgres", "5432"], timeout=10.0
    ).decode("utf-8", "replace").strip()
    assert out_news_pg.startswith("BLOCKED:"), f"wan_news unexpectedly reached postgres: {out_news_pg}"

    out_sx_pg = docker_exec(
        f"{INSTANCE}_web_searxng", ["python3", "-c", tcp_probe_template, f"{INSTANCE}_postgres", "5432"], timeout=10.0
    ).decode("utf-8", "replace").strip()
    assert out_sx_pg.startswith("BLOCKED:"), f"web_searxng unexpectedly reached postgres: {out_sx_pg}"

    out_sx_ekv = docker_exec(
        f"{INSTANCE}_web_searxng", ["python3", "-c", tcp_probe_template, f"{INSTANCE}_ekv", "6379"], timeout=10.0
    ).decode("utf-8", "replace").strip()
    assert out_sx_ekv.startswith("BLOCKED:"), f"web_searxng unexpectedly reached ekv: {out_sx_ekv}"


def test_s3_sec17_sec20_shell_uds_hmac_replay_telemetry_and_monitor_jails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify shell hardening, 0660 UDS sockets, HMAC + replay rejection, telemetry lockout, and monitor path jail."""
    # 1. fos syntax & zero eval / chmod 777
    sh_chk = subprocess.run(["sh", "-n", str(REPO_ROOT / "fos")], capture_output=True, text=True)
    assert sh_chk.returncode == 0, sh_chk.stderr
    fos_src = (REPO_ROOT / "fos").read_text(encoding="utf-8")
    assert not re.search(r"(^|\s)eval(\s|$)", fos_src, flags=re.MULTILINE)
    assert "chmod 777" not in fos_src

    # 2. All UDS sockets in live IPC dir have mode 0660
    ipc_dir = _live_ipc_dir()
    socks = list(ipc_dir.glob("*.sock"))
    assert len(socks) >= 5, f"Expected live UDS sockets in {ipc_dir}, found {socks}"
    for sp in socks:
        mode = stat.S_IMODE(sp.stat().st_mode)
        assert mode == 0o660, f"Socket {sp} mode is {oct(mode)}, expected 0o660"

    # 3. HMAC endpoint_auth_proof verification + EKV replay nonce rejection
    inbound_file = tmp_path / "inbound.env"
    inbound_file.write_text("FLOCK_INBOUND_SECRET_S3_HOOK_SECRET=top-secret-hmac-val\n", encoding="utf-8")
    monkeypatch.setenv("FLOCK_INBOUND_SECRETS_FILE", str(inbound_file))

    class _ReplayState:
        def __init__(self) -> None:
            self._seen: set[str] = set()

        async def hget(self, *args: Any, **kwargs: Any) -> Any:
            return None

        async def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool:
            if nx and key in self._seen:
                return False
            self._seen.add(key)
            return True

    async def _run_hmac_replay() -> None:
        engine = DagEngineDriver(db_socket_path="/tmp/mock_s3_hmac_db.sock", state_url=EKV_HOST_URL)
        engine.state = _ReplayState()
        published: list[dict[str, Any]] = []

        class _MockBus:
            async def publish(self, chan: str, msg: str) -> None:
                published.append(json.loads(msg))

        engine.bus = _MockBus()
        engine._workers_by_channel_key[("http", "household")] = "household.gateway"
        engine._query_database = AsyncMock(
            return_value={
                "class_path": "household.webhook.test",
                "parent_class_path": "household.gateway",
                "node_id": "ep_s3_hmac",
                "owner_principal_id": "principal_operator",
                "allowed_surfaces": ["http"],
                "is_locked": True,
                "data": {
                    "direction": "inbound",
                    "http_method": "POST",
                    "route_path": "/api/s3/hook",
                    "auth_mode": "header_secret",
                    "header_name": "X-Hook-Secret",
                    "secret_env_key": "S3_HOOK_SECRET",
                    "target_workflow": "household.ping",
                    "run_as_principal": "principal_operator",
                },
            }
        )
        engine._load_principal_from_db = AsyncMock(
            return_value={
                "principal_id": "principal_operator",
                "role_id": "admin",
                "capabilities": ["*"],
                "require_approval_for": [],
            }
        )
        engine._resolve_dag = AsyncMock(
            return_value={
                "class_path": "household.ping",
                "domain": "household",
                "allowed_surfaces": ["http"],
                "steps": [],
            }
        )
        engine._worker_allows_class_path = AsyncMock(return_value=True)
        engine.trigger_run = AsyncMock(return_value={"status": "completed", "output": {"result": {"ok": True}}})
        try:
            # Missing proof -> 401
            await engine._handle_edge_ingress(
                "http:ingress:household",
                {
                    "request_id": "req_no_proof",
                    "endpoint_class_path": "household.webhook.test",
                    "endpoint_dispatch": True,
                    "http_method": "POST",
                    "route_path": "/api/s3/hook",
                    "client_ip": "127.0.0.1",
                },
            )
            assert published[-1]["http_status"] == 401

            # Valid proof -> 200 first time, 401 on immediate replay
            ts = int(time.time())
            req_id = "req_valid_once"
            proof_msg = f"{req_id}:household.gateway:household.webhook.test:{ts}".encode("utf-8")
            proof = hmac.new(b"top-secret-hmac-val", proof_msg, hashlib.sha256).hexdigest()
            env_payload = {
                "request_id": req_id,
                "endpoint_class_path": "household.webhook.test",
                "endpoint_dispatch": True,
                "http_method": "POST",
                "route_path": "/api/s3/hook",
                "client_ip": "127.0.0.1",
                "endpoint_auth_proof": proof,
                "endpoint_auth_ts": ts,
            }
            await engine._handle_edge_ingress("http:ingress:household", dict(env_payload))
            assert published[-1]["http_status"] == 200

            await engine._handle_edge_ingress("http:ingress:household", dict(env_payload))
            assert published[-1]["http_status"] == 401
            assert "replay" in published[-1].get("error", "").lower()
        finally:
            await engine.close()

    asyncio.run(_run_hmac_replay())

    # 4. Telemetry rejects arbitrary path kwargs
    hv = DockerDriver(state_url=EKV_HOST_URL)
    with pytest.raises(TypeError):
        asyncio.run(hv.get_host_telemetry(stat_path="/etc/passwd"))  # type: ignore[call-arg]

    # 5. Monitor path jail
    with pytest.raises(PermissionError, match=r"2000"):
        monitors.resolve_readable_monitor_path("/data/backups/dump.sql")
    with pytest.raises(PermissionError, match=r"2000"):
        monitors.resolve_readable_monitor_path("/tmp/other_secret.log")

    tmp_work = Path("/tmp/flock_workspaces") / f"s3_mon_ok_{os.getpid()}"
    tmp_work.mkdir(parents=True, exist_ok=True)
    ok_log = tmp_work / "ok.log"
    ok_log.write_text("ok\n", encoding="utf-8")
    try:
        resolved = monitors.resolve_readable_monitor_path(str(ok_log))
        assert resolved == os.path.realpath(str(ok_log))
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


def test_s3_dynamic_caddy_routing_validation_and_live_https() -> None:
    """Verify dynamic Caddyfile, fail-closed [1004] validation on bad/dup host or missing ACME email, and live :10443 TLS/WS/XFF."""
    # 1. Inspect rendered Caddyfile
    caddyfile_path = REPO_ROOT / "data" / "caddy" / "Caddyfile"
    assert caddyfile_path.is_file(), f"Missing rendered Caddyfile at {caddyfile_path}"
    cf = caddyfile_path.read_text(encoding="utf-8")
    for expected in (
        f"flockv.com:{PORT_OFFSET + 443}",
        f"gov.flockv.com:{PORT_OFFSET + 443}",
        f"news.flockv.com:{PORT_OFFSET + 443}",
        "tls internal",
        "Strict-Transport-Security",
        f"reverse_proxy {INSTANCE}_wan_portal:8085",
        f"reverse_proxy {INSTANCE}_wan_legislation:8095",
        f"reverse_proxy {INSTANCE}_wan_news:8096",
    ):
        assert expected in cf, f"Missing '{expected}' in rendered Caddyfile"

    # 2. Verify http.caddy.launch resolve_caddy_spec SQL fails closed [1004] on bad host, duplicate host, and prod missing ACME email (inside rolled-back PG tx)
    sql_val_py = """
import asyncio, asyncpg, json
from substrate.database.drivers.postgres_driver import PostgresDriver

async def main():
    conn = await asyncpg.connect(PostgresDriver().dsn)
    try:
        row = await conn.fetchrow("SELECT data->'steps'->0->'params'->>'query' AS q FROM public.catalog_nodes WHERE class_path = 'http.caddy.launch';")
        q = row["q"]

        # Case A: invalid public_host
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute(
                \"\"\"UPDATE public.catalog_nodes SET data = jsonb_set(data, '{public_host}', '"bad host; {}"'::jsonb) WHERE class_path = 'news.portal';\"\"\"
            )
            res_a = await conn.fetchrow(q, "principal_operator", "admin", "uds", "", "false")
            assert res_a["error_code"] == 1004 and "Invalid WAN worker" in res_a["error_msg"], dict(res_a)
        finally:
            await tx.rollback()

        # Case B: duplicate public_host
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute(
                \"\"\"UPDATE public.catalog_nodes SET data = jsonb_set(data, '{public_host}', '"flockv.com"'::jsonb) WHERE class_path = 'news.portal';\"\"\"
            )
            res_b = await conn.fetchrow(q, "principal_operator", "admin", "uds", "", "false")
            assert res_b["error_code"] == 1004 and "Duplicate public_host" in res_b["error_msg"], dict(res_b)
        finally:
            await tx.rollback()

        # Case C: port_offset = 0 with empty ACME email
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("UPDATE public.catalog_nodes SET data = jsonb_set(data, '{port_offset}', '0'::jsonb) WHERE kind = 'instance';")
            res_c = await conn.fetchrow(q, "principal_operator", "admin", "uds", "", "false")
            assert res_c["error_code"] == 1004 and "ACME email" in res_c["error_msg"], dict(res_c)
        finally:
            await tx.rollback()

        print("SQL_VALIDATION_OK")
    finally:
        await conn.close()

asyncio.run(main())
"""
    sql_out = docker_exec(f"{INSTANCE}_database", ["python3", "-c", sql_val_py], timeout=30.0).decode("utf-8", "replace").strip()
    assert sql_out.endswith("SQL_VALIDATION_OK"), f"Caddy SQL validation check failed: {sql_out!r}"

    # 3. Live TLS HTTPS responses via Caddy :10443 for all 3 hosts (single HSTS header — never duplicated)
    https_port = 443 + PORT_OFFSET
    for host in ("flockv.com", "gov.flockv.com", "news.flockv.com"):
        hdr_counts: dict[str, int] = {}
        req = (
            f"GET / HTTP/1.1\r\n"
            f"Host: {host}:{https_port}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        code, hdrs, body = _https_sni_exchange(host, req, connect_port=https_port, header_counts=hdr_counts)
        assert code == 200, f"Live Caddy TLS failed for {host}: HTTP {code}"
        assert hdr_counts.get("strict-transport-security") == 1, f"Expected single HSTS for {host}, got counts={hdr_counts}"
        csp = hdrs.get("content-security-policy", "")
        assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp.split("style-src")[0], f"Bad CSP for {host}: {csp}"
        assert len(body) > 100

    # 3b. Direct TLS on lan_household :18443 (/apps/credits/) emits 200, strict CSP, and single HSTS
    hh_tls_port = 8443 + PORT_OFFSET
    hh_counts: dict[str, int] = {}
    hh_req = (
        f"GET /apps/credits/ HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{hh_tls_port}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    hh_code, hh_hdrs, hh_body = _https_sni_exchange("localhost", hh_req, connect_port=hh_tls_port, header_counts=hh_counts)
    assert hh_code == 200, f"Live household direct TLS failed: HTTP {hh_code}"
    assert hh_counts.get("strict-transport-security") == 1, f"Expected single HSTS on household :18443, got {hh_counts}"
    hh_csp = hh_hdrs.get("content-security-policy", "")
    assert "script-src 'self'" in hh_csp and "'unsafe-inline'" not in hh_csp.split("style-src")[0]
    assert b"Credits" in hh_body or len(hh_body) > 100

    # 4. Live WebSocket upgrade through Caddy (/ws) & Origin enforcement
    ws_req = (
        f"GET /ws HTTP/1.1\r\n"
        f"Host: flockv.com:{https_port}\r\n"
        f"Origin: https://flockv.com:{https_port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")
    ws_code, _, _ = _https_sni_exchange("flockv.com", ws_req, connect_port=https_port)
    assert ws_code == 101, f"Expected WS 101 through Caddy, got {ws_code}"

    bad_ws_req = (
        f"GET /ws HTTP/1.1\r\n"
        f"Host: flockv.com:{https_port}\r\n"
        f"Origin: https://evil.example\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")
    bad_ws_code, _, _ = _https_sni_exchange("flockv.com", bad_ws_req, connect_port=https_port)
    assert bad_ws_code == 403, f"Expected 403 on cross-origin WS through Caddy, got {bad_ws_code}"

    # 5. _extract_client_ip rejects untrusted spoofed X-Forwarded-For & trusts configured proxy chain
    class _FakeReq:
        def __init__(self, remote: str, xff: str) -> None:
            self.remote = remote
            self.headers = {"X-Forwarded-For": xff} if xff else {}
            self.transport = None

    assert edge_gateway._extract_client_ip(_FakeReq("198.51.100.77", "9.9.9.9")) == "198.51.100.77"
    orig_proxies = edge_gateway.TRUSTED_PROXY_IPS
    try:
        edge_gateway.TRUSTED_PROXY_IPS = frozenset({"172.30.0.5"})
        assert edge_gateway._extract_client_ip(_FakeReq("172.30.0.5", "9.9.9.9, 198.51.100.42")) == "198.51.100.42"
    finally:
        edge_gateway.TRUSTED_PROXY_IPS = orig_proxies


def test_s3_live_pair_admin_end_to_end_and_clean_teardown() -> None:
    """Exercise full live create_pairing_code -> ./fos pair-admin claim -> operator check -> clean teardown."""
    # Generate ephemeral secp256k1 identity + signed NIP-98 payloads inside workflow container (has coincurve)
    sign_py = """
import hashlib, json, secrets, time
from sdk.crypto.bech32 import bech32_encode, convertbits
from sdk.crypto.schnorr import schnorr_sign
from substrate.identity.drivers.secp256k1_driver import Secp256k1Driver

priv_hex = secrets.token_hex(32)
pub_hex = Secp256k1Driver(private_key_hex=priv_hex).get_public_key()
npub = bech32_encode("npub", convertbits(list(bytes.fromhex(pub_hex)), 8, 5, pad=True))

def sign_for(target):
    content_str = json.dumps({})
    payload_hash = hashlib.sha256(content_str.encode("utf-8")).hexdigest()
    created_at = int(time.time())
    tags = [["target", target], ["payload", payload_hash]]
    serialized = json.dumps([0, pub_hex, created_at, 27235, tags, content_str], separators=(",", ":"), ensure_ascii=False)
    ev_id = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    sig_hex = schnorr_sign(bytes.fromhex(ev_id), bytes.fromhex(priv_hex)).hex()
    return {
        "npub": npub,
        "sig": sig_hex,
        "timestamp": created_at,
        "nostr_event": {
            "id": ev_id,
            "pubkey": pub_hex,
            "created_at": created_at,
            "kind": 27235,
            "tags": tags,
            "content": content_str,
            "sig": sig_hex,
        },
    }

print(json.dumps({
    "npub": npub,
    "create": sign_for("identity.public.create_pairing_code"),
    "resolve": sign_for("identity.public.resolve"),
}))
"""
    signed_bundle = json.loads(
        docker_exec(f"{INSTANCE}_workflow", ["python3", "-c", sign_py], timeout=20.0).decode("utf-8")
    )
    device_npub = signed_bundle["npub"]
    https_port = 443 + PORT_OFFSET
    probe_dir = str(_live_ipc_dir())
    ekv_url, ekv_kw = resolve_ekv_connection_kwargs(EKV_HOST_URL)
    ekv = redis.from_url(ekv_url, **ekv_kw, decode_responses=True)
    for rl_k in ekv.scan_iter(match="auth:reg_limit:*"):
        ekv.delete(rl_k)

    try:
        # 1. Guest device requests 80-bit Base32 pairing code over Caddy -> wan_portal -> workflow
        create_body = json.dumps(signed_bundle["create"]).encode("utf-8")
        create_req = (
            f"POST /api/edge/identity.public.create_pairing_code HTTP/1.1\r\n"
            f"Host: flockv.com:{https_port}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(create_body)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + create_body
        st1, _, resp1_raw = _https_sni_exchange("flockv.com", create_req, connect_port=https_port)
        assert st1 == 200, f"create_pairing_code HTTP {st1}: {resp1_raw!r}"
        resp1 = json.loads(resp1_raw.decode("utf-8"))
        pin = ((resp1.get("result") or {}).get("pin") or ((resp1.get("output") or {}).get("result") or {}).get("pin") or resp1.get("pin") or "")
        assert re.fullmatch(r"[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}(?:-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}){3}", pin), f"Bad PIN: {resp1}"

        # 2. Operator approves PIN via CLI handler (`./fos pair-admin <PIN>`)
        launcher.cmd_pair_admin([pin])

        # 3. Verify PostgreSQL principal_operator npubs + EKV auth:platform_to_user binding
        op_rows = asyncio.run(
            _uds_db_query(
                probe_dir,
                "SELECT jsonb_exists(COALESCE(data->'npubs', '[]'::jsonb), $1::text) AS bound FROM public.catalog_nodes WHERE node_id = 'principal_operator' AND kind IN ('identity', 'user');",
                [device_npub],
            )
        )
        assert op_rows and op_rows[0]["bound"] is True, f"Synthetic npub not bound in PostgreSQL: {op_rows}"
        assert ekv.hget("auth:platform_to_user", device_npub) == "principal_operator"
    finally:
        # 4. Unconditional teardown: strip synthetic npub from principal_operator, delete guest row, delete EKV hash + RL keys
        asyncio.run(
            _uds_db_exec(
                probe_dir,
                """
                UPDATE public.catalog_nodes
                SET data = data || jsonb_build_object(
                        'npubs',
                        COALESCE((SELECT jsonb_agg(e) FROM jsonb_array_elements_text(COALESCE(data->'npubs', '[]'::jsonb)) e WHERE e <> $1::text), '[]'::jsonb)
                    ),
                    updated_at = EXTRACT(EPOCH FROM clock_timestamp())
                WHERE node_id = 'principal_operator' AND kind IN ('identity', 'user');
                """,
                [device_npub],
            )
        )
        asyncio.run(
            _uds_db_exec(
                probe_dir,
                "DELETE FROM public.catalog_nodes WHERE kind IN ('identity', 'user') AND node_id <> 'principal_operator' AND (data->>'npub' = $1::text OR jsonb_exists(COALESCE(data->'npubs', '[]'::jsonb), $1::text));",
                [device_npub],
            )
        )
        ekv.hdel("auth:platform_to_user", device_npub)
        for pat in ("identity:pairing_pin:*", "auth:reg_limit:*"):
            for rl_k in ekv.scan_iter(match=pat):
                ekv.delete(rl_k)
        ekv.close()

    # Verify zero residue in PostgreSQL & EKV
    leftover = asyncio.run(
        _uds_db_query(
            probe_dir,
            "SELECT node_id FROM public.catalog_nodes WHERE kind IN ('identity', 'user') AND (data->>'npub' = $1::text OR jsonb_exists(COALESCE(data->'npubs', '[]'::jsonb), $1::text));",
            [device_npub],
        )
    )
    assert leftover == [], f"Leftover synthetic identity residue after pair-admin test teardown: {leftover}"
