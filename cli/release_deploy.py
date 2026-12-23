#!/usr/bin/env python3
"""
FlockV OS - Flatcar-Native Release & Deployment Pipeline (`./fos release` & `./fos deploy`).

Runs inside `flock-core-python:latest` via `./fos` (zero host python3, zero external psql/pg_dump/docker CLI needed).
Uses AF_UNIX HTTP over `/var/run/docker.sock` and UDS IPC (`workflow.sock` / `database.sock`).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import gzip
import http.client
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CONTAINER_ROOT = Path("/flockvos") if Path("/flockvos").exists() else Path(__file__).resolve().parent.parent
if str(CONTAINER_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTAINER_ROOT))

from sdk.ipc.client import UdsClient

DOCKER_SOCK = "/var/run/docker.sock"

EXCLUDED_INIT_TABLES = [
    "public.workflow_runs",
    "public.messages",
    "public.audit_ledger",
    "public.data_records",
    "public.data_edges",
    "public.catalog_revisions",
    "public.artifacts",
    "public.workflow_approvals",
    "public.chat_sync_messages",
    "public.pubkey_authorizations",
    "public.room_favorites",
    "public.room_memberships",
    "public.room_membership_bootstrap",
    "public.mode_migration_state",
    "public.scheduled_tasks",
    "public.legislation_members",
    "public.legislation_bill_sponsorships",
    "public.legislation_roll_calls",
    "public.legislation_member_votes",
    "public.legislation_agency_outlays",
    "public.legislation_campaign_finance",
    "public.legislation_lobbying_filings",
    "public.legislation_lobbying_contributions",
    "public.legislation_salary_schedule",
    "public.token_usage_ledger",
    "public.pack_installs",
    "public.pack_ui_assets",
    "public.pack_licenses",
]

CORE_DOMAINS: tuple[str, ...] = (
    "cognition",
    "database",
    "docs",
    "ekv",
    "http",
    "hypervisor",
    "identity",
    "inference",
    "room",
    "sdlc",
    "system",
    "tracker",
    "web",
    "workflow",
)

TOGGLE_SETTINGS = [
    "legislation.pipeline_enabled",
    "legislation.fec_enabled",
    "legislation.lda_enabled",
    "news.pipeline_enabled",
    "legislation.alert_enabled",
    "news.digest_enabled",
    "system.mode_auto_enabled",
    "cognition.token_quota_enabled",
]

RESET_JSON_SETTINGS: dict[str, Any] = {
    "system.mode_override": {
        "mode": None,
        "expires_at": None,
        "set_by": None,
        "updated_at": None,
    },
}

PORTABLE_PROFILE_SETTINGS = [
    "legislation.cognitive_profile",
    "legislation.digest_profile",
    "news.cognitive_profile",
    "room.orchestrator_workpool",
    "sdlc.architect_profile",
    "sdlc.developer_profile",
    "sdlc.pm_profile",
    "sdlc.tester_profile",
    "tracker.triage_model_profile",
    "web.digest_profile",
]

DEFAULT_PACK_REGISTRY_URL = "https://raw.githubusercontent.com/BLuDaDog/flockv-community-packs/main/index.json"

PORTABLE_STRING_SETTINGS: dict[str, str] = {
    "room.default_room": "sanctuary",
    "gameserver.engines_host_dir": "${FLOCK_HOST_ROOT}/data/gameserver",
    "identity.auth_mode": "schnorr",
    "identity.active_auth_provider": "identity.provider.oidc_default",
    "system.pack_registry_url": DEFAULT_PACK_REGISTRY_URL,
}

KEPT_USERS = {
    "identity.user.principal_operator",
    "identity.user.operator",
}

KEPT_ROOMS = {
    "room.sanctuary.sanctuary",
}

PROTECTED_INFRA_SLUGS = {"postgres", "ekv", "engine0", "engine1", "embed0"}

WORKER_LAUNCH_MAP: dict[str, tuple[str, dict[str, Any]]] = {
    "http.portal": ("http.gateway.launch", {"worker_class_path": "http.portal"}),
    "household.gateway": ("http.gateway.launch", {"worker_class_path": "household.gateway"}),
    "legislation.portal": ("legislation.portal.launch", {}),
    "news.portal": ("news.portal.launch", {}),
    "web.searxng": ("web.searxng.launch", {"force": True}),
    "http.caddy": ("http.caddy.launch", {}),
}


# ── Docker Engine AF_UNIX HTTP Helpers ──────────────────────────────────────

def _read_http_response(sock: socket.socket) -> tuple[int, dict[str, str], bytes]:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(65536)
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
            headers[k.strip().lower()] = v.strip()

    body = bytearray(rest)
    if headers.get("transfer-encoding", "").lower() == "chunked":
        raw_stream = bytearray(rest)
        decoded = bytearray()
        pos = 0
        while True:
            while True:
                rn = raw_stream.find(b"\r\n", pos)
                if rn != -1:
                    break
                chunk = sock.recv(65536)
                if not chunk:
                    raise RuntimeError("Unexpected EOF reading chunked Docker response")
                raw_stream.extend(chunk)
            size_hex = raw_stream[pos:rn].decode("ascii", errors="replace").split(";", 1)[0].strip()
            sz = int(size_hex, 16)
            pos = rn + 2
            if sz == 0:
                while len(raw_stream) < pos + 2:
                    c = sock.recv(4096)
                    if not c:
                        break
                    raw_stream.extend(c)
                break
            while len(raw_stream) < pos + sz + 2:
                c = sock.recv(65536)
                if not c:
                    raise RuntimeError("Unexpected EOF inside Docker chunk payload")
                raw_stream.extend(c)
            decoded.extend(raw_stream[pos : pos + sz])
            pos += sz + 2
        return status_code, headers, bytes(decoded)

    if "content-length" in headers:
        target_len = int(headers["content-length"])
        while len(body) < target_len:
            c = sock.recv(65536)
            if not c:
                break
            body.extend(c)
        return status_code, headers, bytes(body[:target_len])

    while True:
        c = sock.recv(65536)
        if not c:
            break
        body.extend(c)
    return status_code, headers, bytes(body)


def _docker_json_request(method: str, path: str, body_obj: dict[str, Any] | None = None) -> tuple[int, Any]:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(60.0)
    sock.connect(DOCKER_SOCK)
    try:
        payload = json.dumps(body_obj).encode("utf-8") if body_obj is not None else b""
        hdrs = f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
        if body_obj is not None:
            hdrs += f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
        hdrs += "\r\n"
        sock.sendall(hdrs.encode("utf-8") + payload)
        status, _, raw = _read_http_response(sock)
        if not raw:
            return status, None
        try:
            return status, json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            return status, raw.decode("utf-8", errors="replace")
    finally:
        sock.close()


def _demux_docker_frames(payload: bytes) -> tuple[bytes, bytes]:
    stdout_b = bytearray()
    stderr_b = bytearray()
    pos = 0
    total = len(payload)
    while pos + 8 <= total:
        stype = payload[pos]
        if stype not in (1, 2):
            stdout_b.extend(payload[pos:])
            break
        frame_len = int.from_bytes(payload[pos + 4 : pos + 8], "big")
        pos += 8
        if pos + frame_len > total:
            raise RuntimeError(f"Truncated Docker multiplexed frame ({frame_len} > {total - pos})")
        chunk = payload[pos : pos + frame_len]
        if stype == 1:
            stdout_b.extend(chunk)
        else:
            stderr_b.extend(chunk)
        pos += frame_len
    return bytes(stdout_b), bytes(stderr_b)


def docker_exec(container: str, cmd: list[str], stdin_bytes: bytes | None = None, timeout: float = 300.0) -> bytes:
    """Execute a command inside a container over Docker Engine API with optional stdin streaming."""
    st, created = _docker_json_request(
        "POST",
        f"/containers/{container}/exec",
        {
            "AttachStdin": stdin_bytes is not None,
            "AttachStdout": True,
            "AttachStderr": True,
            "Tty": False,
            "Cmd": cmd,
        },
    )
    if st not in (200, 201) or not isinstance(created, dict) or not created.get("Id"):
        raise RuntimeError(f"Failed creating exec in {container} (HTTP {st}): {created}")
    eid = created["Id"]

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(DOCKER_SOCK)
    try:
        start_body = json.dumps({"Detach": False, "Tty": False}).encode("utf-8")
        req = (
            f"POST /exec/{eid}/start HTTP/1.1\r\n"
            f"Host: localhost\r\n"
            f"Content-Type: application/json\r\n"
            f"Connection: Upgrade\r\n"
            f"Upgrade: tcp\r\n"
            f"Content-Length: {len(start_body)}\r\n\r\n"
        ).encode("utf-8") + start_body
        sock.sendall(req)

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            c = sock.recv(4096)
            if not c:
                raise RuntimeError(f"EOF waiting for /exec/{eid}/start headers")
            buf.extend(c)
        head_raw, rest = bytes(buf).split(b"\r\n\r\n", 1)
        head_lines = head_raw.decode("utf-8", errors="replace").split("\r\n")
        start_status = int(head_lines[0].split()[1])
        headers = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        if stdin_bytes is not None:
            view = memoryview(stdin_bytes)
            for off in range(0, len(view), 65536):
                sock.sendall(view[off : off + 65536])
            sock.shutdown(socket.SHUT_WR)

        if start_status == 200 and headers.get("transfer-encoding", "").lower() == "chunked":
            raw_stream = bytearray(rest)
            decoded = bytearray()
            pos = 0
            while True:
                while True:
                    rn = raw_stream.find(b"\r\n", pos)
                    if rn != -1:
                        break
                    c = sock.recv(65536)
                    if not c:
                        break
                    raw_stream.extend(c)
                if rn == -1:
                    break
                sz = int(raw_stream[pos:rn].decode("ascii", errors="replace").split(";", 1)[0].strip(), 16)
                pos = rn + 2
                if sz == 0:
                    break
                while len(raw_stream) < pos + sz + 2:
                    c = sock.recv(65536)
                    if not c:
                        break
                    raw_stream.extend(c)
                decoded.extend(raw_stream[pos : pos + sz])
                pos += sz + 2
            payload = bytes(decoded)
        else:
            out = bytearray(rest)
            while True:
                c = sock.recv(65536)
                if not c:
                    break
                out.extend(c)
            payload = bytes(out)
    finally:
        sock.close()

    stdout_b, stderr_b = _demux_docker_frames(payload)

    ist, info = _docker_json_request("GET", f"/exec/{eid}/json")
    if ist != 200 or not isinstance(info, dict):
        raise RuntimeError(f"Failed inspecting exec {eid} status (HTTP {ist}): {info}")
    exit_code = info.get("ExitCode")
    if exit_code != 0:
        err_txt = stderr_b.decode("utf-8", errors="replace").strip()
        out_txt = stdout_b.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"Container '{container}' command {cmd} exited {exit_code}.\nSTDERR:\n{err_txt}\nSTDOUT:\n{out_txt[:1000]}"
        )
    return stdout_b


def docker_container_running(name: str) -> bool:
    st, info = _docker_json_request("GET", f"/containers/{name}/json")
    return st == 200 and isinstance(info, dict) and bool(info.get("State", {}).get("Running"))


def docker_restart_container(name: str) -> None:
    st, info = _docker_json_request("POST", f"/containers/{name}/restart?t=10", None)
    if st not in (200, 204):
        raise RuntimeError(f"Failed restarting {name} (HTTP {st}): {info}")


def docker_network_ensure(name: str) -> None:
    st, _ = _docker_json_request("GET", f"/networks/{name}")
    if st == 200:
        return
    cst, cres = _docker_json_request("POST", "/networks/create", {"Name": name, "Driver": "bridge"})
    if cst not in (200, 201, 409):
        raise RuntimeError(f"Failed creating Docker network '{name}' (HTTP {cst}): {cres}")


def docker_network_connect(net_name: str, container_name: str, aliases: tuple[str, ...] = ()) -> None:
    st, info = _docker_json_request("GET", f"/containers/{container_name}/json")
    if st == 200 and isinstance(info, dict):
        nets = (info.get("NetworkSettings") or {}).get("Networks") or {}
        if net_name in nets:
            return
    body: dict[str, Any] = {"Container": container_name}
    if aliases:
        body["EndpointConfig"] = {"Aliases": list(aliases)}
    cst, cres = _docker_json_request("POST", f"/networks/{net_name}/connect", body)
    if cst not in (200, 204, 409):
        raise RuntimeError(f"Failed connecting '{container_name}' to network '{net_name}' (HTTP {cst}): {cres}")


def docker_image_pull(image: str) -> None:
    if "@" in image:
        repo, tag = image, ""
    elif ":" in image.rsplit("/", 1)[-1]:
        repo, tag = image.rsplit(":", 1)
    else:
        repo, tag = image, "latest"
    params: dict[str, str] = {"fromImage": repo}
    if tag:
        params["tag"] = tag
    q = urllib.parse.urlencode(params)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(180.0)
    sock.connect(DOCKER_SOCK)
    try:
        sock.sendall(f"POST /images/create?{q} HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("utf-8"))
        st, _, raw = _read_http_response(sock)
        if st not in (200, 201):
            raise RuntimeError(f"Failed pulling image '{image}' (HTTP {st}): {raw.decode('utf-8', 'replace')}")
    finally:
        sock.close()


def _require_env_value(explicit: str | None, env_name: str) -> str:
    raw = explicit if explicit is not None else os.environ.get(env_name)
    val = str(raw or "").strip()
    if not val:
        raise RuntimeError(f"Required configuration variable '{env_name}' is unset or empty.")
    return val


def _expand_manifest_value(
    val: str,
    *,
    instance: str,
    host_root: str,
    ipc_dir: str,
    gameserver_dir: str,
    hf_cache_dir: str,
) -> str:
    s = (
        val.replace("${FLOCK_INSTANCE}", instance)
        .replace("${INSTANCE}", instance)
        .replace("${FLOCK_HOST_ROOT}", host_root)
        .replace("${ROOT}", host_root)
        .replace("${FLOCK_IPC_DIR}", ipc_dir)
        .replace("${IPC_DIR}", ipc_dir)
        .replace("${FLOCK_GAMESERVER_DIR}", gameserver_dir)
        .replace("${FLOCK_HF_CACHE_DIR}", hf_cache_dir)
    )
    if re.search(r"\$\{[A-Za-z0-9_]+\}", s):
        raise RuntimeError(f"Unresolved environment placeholder in manifest value: {s!r}")
    return s


def _expand_mount_source_deploy(
    mount: dict[str, Any],
    *,
    instance: str,
    host_root: str,
    ipc_dir: str,
    gameserver_dir: str,
    hf_cache_dir: str,
) -> str:
    """Resolve a manifest mount source during deploy/S3 checks, honoring optional fallback_source."""
    raw_src = str(mount.get("source") or "")
    exp = _expand_manifest_value(
        raw_src,
        instance=instance,
        host_root=host_root,
        ipc_dir=ipc_dir,
        gameserver_dir=gameserver_dir,
        hf_cache_dir=hf_cache_dir,
    ).strip()
    if not exp and mount.get("fallback_source"):
        exp = _expand_manifest_value(
            str(mount["fallback_source"]),
            instance=instance,
            host_root=host_root,
            ipc_dir=ipc_dir,
            gameserver_dir=gameserver_dir,
            hf_cache_dir=hf_cache_dir,
        ).strip()
    return exp


def _optional_mount_file_exists_deploy(mount: dict[str, Any], expanded_host_src: str) -> bool:
    """Return True iff an optional mount's regular file source exists on disk (never a directory)."""
    raw_src = str(mount.get("source") or "")
    if raw_src.startswith("${ROOT}/"):
        check_path = CONTAINER_ROOT / raw_src[len("${ROOT}/"):]
        return check_path.is_file()
    return bool(expanded_host_src) and os.path.isfile(expanded_host_src)


def _container_needs_s3_recreate(
    info: dict[str, Any],
    m: dict[str, Any],
    ipc_dir: str,
    *,
    instance: str | None = None,
    host_root: str | None = None,
    gameserver_dir: str | None = None,
    hf_cache_dir: str | None = None,
    expected_image_id: str | None = None,
) -> bool:
    slug = m["_slug"]
    runtime = m.get("runtime", {})
    is_uds = "command" not in runtime
    if expected_image_id:
        running_image_id = str(info.get("Image") or "").strip()
        if running_image_id != expected_image_id:
            return True
    hcfg = info.get("HostConfig") or {}
    binds = hcfg.get("Binds")
    if not isinstance(binds, list):
        return True

    if slug in ("postgres", "ekv"):
        for b in binds:
            b_s = str(b)
            if ":/ipc:" in b_s or ":/tmp/flock_ipc:" in b_s or f":{ipc_dir}:" in b_s:
                return True
        pb = hcfg.get("PortBindings") or {}
        if isinstance(pb, dict) and pb:
            for entries in pb.values():
                for ent in entries or []:
                    if isinstance(ent, dict) and str(ent.get("HostIp") or "").strip() != "127.0.0.1":
                        return True
    elif is_uds:
        for b in binds:
            b_s = str(b)
            if b_s.endswith(":/flockvos:ro") or b_s.endswith(":/flockvos:rw"):
                return True

    existing_targets_to_src: dict[str, str] = {}
    for b in binds:
        parts = str(b).split(":", 2)
        if len(parts) >= 2 and parts[1]:
            existing_targets_to_src[parts[1]] = parts[0]

    eff_instance = _require_env_value(instance, "FLOCK_INSTANCE") if is_uds else (instance or "")
    eff_host_root = _require_env_value(host_root, "FLOCK_HOST_ROOT") if is_uds else (host_root or "")
    eff_gs_dir = (gameserver_dir if gameserver_dir is not None else os.environ.get("FLOCK_GAMESERVER_DIR", "")).strip()
    eff_hf_dir = _require_env_value(hf_cache_dir, "FLOCK_HF_CACHE_DIR") if is_uds else (hf_cache_dir or "")

    expected_optional_present: set[str] = set()
    for mount in runtime.get("mounts", []):
        tgt = str(mount.get("target") or "")
        if not tgt:
            continue
        if mount.get("optional") is True:
            exp_src = (
                _expand_mount_source_deploy(
                    mount,
                    instance=eff_instance,
                    host_root=eff_host_root,
                    ipc_dir=ipc_dir,
                    gameserver_dir=eff_gs_dir,
                    hf_cache_dir=eff_hf_dir,
                )
                if is_uds
                else ""
            )
            exists_now = _optional_mount_file_exists_deploy(mount, exp_src)
            if not exists_now:
                if tgt in existing_targets_to_src:
                    return True
                continue
            expected_optional_present.add(tgt)
            if tgt not in existing_targets_to_src:
                return True
            if is_uds and os.path.normpath(existing_targets_to_src[tgt]) != os.path.normpath(exp_src):
                return True
            continue
        if tgt not in existing_targets_to_src:
            return True
        if is_uds:
            exp_src = _expand_mount_source_deploy(
                mount,
                instance=eff_instance,
                host_root=eff_host_root,
                ipc_dir=ipc_dir,
                gameserver_dir=eff_gs_dir,
                hf_cache_dir=eff_hf_dir,
            )
            if os.path.normpath(existing_targets_to_src[tgt]) != os.path.normpath(exp_src):
                return True

    if is_uds:
        env_items = (info.get("Config") or {}).get("Env")
        if isinstance(env_items, list):
            existing_env: dict[str, str] = {}
            for item in env_items:
                if isinstance(item, str) and "=" in item:
                    ek, ev = item.split("=", 1)
                    existing_env[ek] = ev
            for ek, ev in (runtime.get("environment") or {}).items():
                exp_ev = _expand_manifest_value(
                    str(ev),
                    instance=eff_instance,
                    host_root=eff_host_root,
                    ipc_dir=ipc_dir,
                    gameserver_dir=eff_gs_dir,
                    hf_cache_dir=eff_hf_dir,
                )
                if existing_env.get(ek) != exp_ev:
                    return True
            expected_secret_targets = {
                str(mnt.get("target") or "")
                for mnt in runtime.get("mounts", [])
                if str(mnt.get("target") or "").startswith("/run/secrets/")
                and (mnt.get("optional") is not True or str(mnt.get("target") or "") in expected_optional_present)
            }
            for cur_tgt in existing_targets_to_src:
                if cur_tgt.startswith("/run/secrets/") and cur_tgt not in expected_secret_targets:
                    return True
            if slug == "database" and "FLOCK_POSTGRES_ENV_FILE" in existing_env:
                return True

    return False


def _sync_pg_password_api(pg_ctr: str, pg_user: str, pg_db: str, pg_pass: str) -> None:
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", pg_user):
        raise RuntimeError(f"Invalid PostgreSQL user: {pg_user!r}")
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", pg_db):
        raise RuntimeError(f"Invalid PostgreSQL db: {pg_db!r}")
    if not re.fullmatch(r"[0-9a-f]{32,128}", pg_pass):
        raise RuntimeError("POSTGRES_PASSWORD must be 32-128 hex chars")
    sql = f"ALTER ROLE \"{pg_user}\" WITH PASSWORD '{pg_pass}';\n".encode("utf-8")
    docker_exec(pg_ctr, ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-U", pg_user, "-d", pg_db], stdin_bytes=sql)


def _sync_pg_roles_and_grants_api(pg_ctr: str, pg_vals: dict[str, str], rt_vals: dict[str, str]) -> None:
    from cli.launcher import build_postgres_roles_and_grants_sql

    sql = build_postgres_roles_and_grants_sql(
        pg_vals["POSTGRES_DB"],
        rt_vals["FLOCK_DB_APP_USER"],
        rt_vals["FLOCK_DB_APP_PASSWORD"],
        rt_vals["FLOCK_DB_PACK_INSTALLER_USER"],
        rt_vals["FLOCK_DB_PACK_INSTALLER_PASSWORD"],
    ).encode("utf-8")
    docker_exec(
        pg_ctr,
        ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-U", pg_vals["POSTGRES_USER"], "-d", pg_vals["POSTGRES_DB"]],
        stdin_bytes=sql,
    )


def _wait_pg_ready_api(pg_ctr: str, pg_user: str, pg_db: str, timeout_sec: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            out = docker_exec(
                pg_ctr,
                ["sh", "-lc", f"pg_isready -U {pg_user} -d {pg_db} >/dev/null 2>&1 && psql -U {pg_user} -d {pg_db} -tAc 'SELECT 1'"],
                timeout=10.0,
            ).decode("utf-8", "replace").strip()
            if out == "1":
                return
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for Postgres {pg_ctr}: {last_err}")


def _wait_ekv_ready_api(ekv_ctr: str, timeout_sec: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            out = docker_exec(
                ekv_ctr,
                [
                    "sh", "-ec",
                    ". /run/secrets/ekv_sovereign.env && REDISCLI_AUTH=\"$FLOCK_EKV_SOVEREIGN_PASS\" "
                    "redis-cli --user \"$FLOCK_EKV_SOVEREIGN_USER\" ping"
                ],
                timeout=10.0,
            ).decode("utf-8", "replace").strip()
            if out == "PONG":
                return
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for EKV {ekv_ctr}: {last_err}")


async def _wait_uds_health_api(slug: str, ipc_dir: str, timeout_sec: float = 45.0) -> None:
    sock_path = os.path.join(ipc_dir, f"{slug}.sock")
    deadline = time.monotonic() + timeout_sec
    last_err = "socket missing"
    while time.monotonic() < deadline:
        if os.path.exists(sock_path):
            client = UdsClient(sock_path, timeout=2.0)
            try:
                res = await client.call("health")
                if isinstance(res, dict) and res.get("status") == "healthy":
                    return
                last_err = f"unhealthy: {res}"
            except Exception as exc:
                last_err = str(exc)
            finally:
                await client.close()
        await asyncio.sleep(0.4)
    raise RuntimeError(f"Timed out waiting for UDS substrate '{slug}' ({sock_path}): {last_err}")


def docker_recreate_from_manifest(
    instance: str,
    host_root: str,
    ipc_dir: str,
    port_offset: int,
    m: dict[str, Any],
    *,
    gameserver_dir: str | None = None,
    hf_cache_dir: str | None = None,
) -> str:
    """Recreates an instance substrate container via Docker Engine AF_UNIX API using S3 manifest specs."""
    slug = m["_slug"]
    cname = f"{instance}_{slug}"
    runtime = m.get("runtime", {})
    image = runtime.get("image", os.environ.get("FLOCK_CORE_IMAGE", "flock-core-python:latest"))
    is_uds = "command" not in runtime
    net_name = f"{instance}_net"

    eff_gs_dir = (gameserver_dir if gameserver_dir is not None else os.environ.get("FLOCK_GAMESERVER_DIR", "")).strip()
    eff_hf_dir = _require_env_value(hf_cache_dir, "FLOCK_HF_CACHE_DIR")

    def _exp(v: str) -> str:
        return _expand_manifest_value(
            v,
            instance=instance,
            host_root=host_root,
            ipc_dir=ipc_dir,
            gameserver_dir=eff_gs_dir,
            hf_cache_dir=eff_hf_dir,
        )

    binds: list[str] = []
    if is_uds:
        _ipc_targets: list[str] = []
        for _dst in (ipc_dir, "/tmp/flock_ipc", "/ipc"):
            _norm = os.path.normpath(_dst)
            if _norm not in _ipc_targets:
                _ipc_targets.append(_norm)
                binds.append(f"{ipc_dir}:{_norm}:rw")
    for mnt in runtime.get("mounts", []):
        src_val = _expand_mount_source_deploy(
            mnt,
            instance=instance,
            host_root=host_root,
            ipc_dir=ipc_dir,
            gameserver_dir=eff_gs_dir,
            hf_cache_dir=eff_hf_dir,
        )
        if mnt.get("optional") is True and not _optional_mount_file_exists_deploy(mnt, src_val):
            continue
        binds.append(f"{src_val}:{mnt['target']}:{mnt.get('mode', 'rw')}")

    env_map: dict[str, str] = {
        "FLOCK_INSTANCE": instance,
        "FLOCK_HOST_ROOT": host_root,
        "FLOCK_IPC_DIR": ipc_dir,
        "FLOCK_PORT_OFFSET": str(port_offset),
    }
    if os.environ.get("FLOCK_INFERENCE_MANAGE_CONTAINERS"):
        env_map["FLOCK_INFERENCE_MANAGE_CONTAINERS"] = os.environ["FLOCK_INFERENCE_MANAGE_CONTAINERS"]
    if slug == "workflow" and os.environ.get("FLOCK_CADDY_ACME_EMAIL", "").strip():
        env_map["FLOCK_CADDY_ACME_EMAIL"] = os.environ["FLOCK_CADDY_ACME_EMAIL"].strip()
    for ek, ev in (runtime.get("environment") or {}).items():
        env_map[ek] = _exp(str(ev))
    env_list: list[str] = [f"{ek}={ev}" for ek, ev in env_map.items()]

    exposed_ports: dict[str, dict[str, str]] = {}
    port_bindings: dict[str, list[dict[str, str]]] = {}
    for pspec in runtime.get("ports", []):
        if isinstance(pspec, str) and ":" in pspec:
            parts = pspec.split(":")
            if len(parts) == 3:
                hip, hp_s, cp_s = parts
            else:
                hip, (hp_s, cp_s) = "", parts[:2]
            c_key = cp_s if "/" in cp_s else f"{cp_s}/tcp"
            bound_h = str(int(hp_s) + port_offset)
            exposed_ports[c_key] = {}
            b: dict[str, str] = {"HostPort": bound_h}
            if hip:
                b["HostIp"] = hip
            port_bindings[c_key] = [b]

    host_config: dict[str, Any] = {
        "Binds": binds,
        "NetworkMode": net_name,
        "PortBindings": port_bindings,
        "RestartPolicy": {"Name": "unless-stopped"},
    }
    payload: dict[str, Any] = {
        "Image": image,
        "Env": env_list,
        "ExposedPorts": exposed_ports,
        "HostConfig": host_config,
        "Labels": {"flock.instance": instance},
    }
    if slug in ("postgres", "ekv"):
        aliases = ["postgres", f"{instance}_postgres"] if slug == "postgres" else ["ekv", f"{instance}_ekv"]
        payload["NetworkingConfig"] = {"EndpointsConfig": {net_name: {"Aliases": aliases}}}

    if "command" in runtime:
        if runtime["command"]:
            payload["Cmd"] = runtime["command"]
    else:
        for code_dir in ("sdk", "substrate", "cli", "domains", "tests"):
            binds.append(f"{host_root}/{code_dir}:/flockvos/{code_dir}:ro")
        payload["WorkingDir"] = "/flockvos"
        env_list.append("PYTHONPATH=/flockvos")
        payload["Cmd"] = ["python3", "-m", "substrate.daemon", slug]

    if is_uds:
        for sock_candidate in (os.path.join(ipc_dir, f"{slug}.sock"), f"/tmp/flock_ipc/{slug}.sock"):
            try:
                os.unlink(sock_candidate)
            except FileNotFoundError:
                pass

    _docker_json_request("DELETE", f"/containers/{cname}?v=1&force=1")
    create_path = f"/containers/create?name={urllib.parse.quote(cname)}"
    cst, cres = _docker_json_request("POST", create_path, body_obj=payload)
    if cst == 404:
        docker_image_pull(image)
        cst, cres = _docker_json_request("POST", create_path, body_obj=payload)
    if cst not in (200, 201) or not isinstance(cres, dict) or not cres.get("Id"):
        raise RuntimeError(f"Failed creating container '{cname}' (HTTP {cst}): {cres}")

    cid = str(cres["Id"])
    sst, sres = _docker_json_request("POST", f"/containers/{cid}/start", None)
    if sst not in (200, 204, 304):
        raise RuntimeError(f"Failed starting container '{cname}' (HTTP {sst}): {sres}")
    return cid


# ── IPC Helpers ─────────────────────────────────────────────────────────────

async def _uds_db_query(ipc_dir: str, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    db = UdsClient(os.path.join(ipc_dir, "database.sock"), timeout=60.0)
    res = await db.call("query", {"query": sql, "params": params or []})
    if res.get("status") != "ok":
        raise RuntimeError(f"DB query failed: {res}")
    return res.get("data") or []


async def _uds_db_exec(ipc_dir: str, sql: str, params: list[Any] | None = None) -> Any:
    db = UdsClient(os.path.join(ipc_dir, "database.sock"), timeout=60.0)
    res = await db.call("execute", {"query": sql, "params": params or []})
    if res.get("status") != "ok":
        raise RuntimeError(f"DB execute failed: {res}")
    return res.get("data")


async def _uds_trigger_wf(ipc_dir: str, class_path: str, context: dict[str, Any], timeout: float = 120.0) -> dict[str, Any]:
    wf = UdsClient(os.path.join(ipc_dir, "workflow.sock"), timeout=timeout)
    res = await wf.call(
        "trigger_run",
        {
            "tag_or_id": class_path,
            "context": context,
            "caller": "uds",
            "principal_id": "principal_operator",
            "sync": True,
        },
    )
    if res.get("status") != "ok":
        raise RuntimeError(f"Workflow {class_path} UDS call failed: {res}")
    data = res.get("data", res)
    if data.get("status") != "completed":
        raise RuntimeError(f"Workflow {class_path} failed: {data.get('error') or data}")
    return data.get("output", {}).get("result")


# ── DDL & init.sql Normalization Helpers ────────────────────────────────────

_PG_ROLE_STUBS_SQL = """DO $flock_roles$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flock_app') THEN
        CREATE ROLE flock_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flock_pack_installer') THEN
        CREATE ROLE flock_pack_installer NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
    END IF;
END $flock_roles$;
"""


def make_schema_ddl_idempotent(raw_ddl: str) -> str:
    """Convert pg_dump --schema-only output into an idempotent SQL script safe for psql ON_ERROR_STOP=1."""
    lines = []
    for line in raw_ddl.splitlines():
        if line.startswith("\\restrict ") or line.startswith("\\unrestrict "):
            continue
        lines.append(line)
    text = _PG_ROLE_STUBS_SQL + "\n" + "\n".join(lines) + "\n"

    text = re.sub(r"(?m)^CREATE VIEW ", "CREATE OR REPLACE VIEW ", text)
    text = re.sub(r"(?m)^CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", text)
    text = re.sub(
        r"(?m)^CREATE OR REPLACE FUNCTION public\.fn_package_import_sealed_pack\(",
        "DROP FUNCTION IF EXISTS public.fn_package_import_sealed_pack(jsonb, jsonb, double precision);\nCREATE OR REPLACE FUNCTION public.fn_package_import_sealed_pack(",
        text,
        count=1,
    )
    text = re.sub(r"(?m)^CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", text)
    text = re.sub(
        r"(?ms)^CREATE TABLE IF NOT EXISTS public\.messages \(.*?\);\n",
        lambda m: (
            m.group(0)
            + "ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS pinned_at double precision;\n"
            + "ALTER TABLE public.messages ADD COLUMN IF NOT EXISTS pinned_by text;\n"
        ),
        text,
        count=1,
    )
    text = re.sub(
        r"(?ms)^CREATE TABLE IF NOT EXISTS public\.catalog_nodes \(.*?\);\n",
        lambda m: (
            m.group(0)
            + "ALTER TABLE public.catalog_nodes ADD COLUMN IF NOT EXISTS pack_seal jsonb;\n"
        ),
        text,
        count=1,
    )
    text = re.sub(r"(?m)^CREATE SEQUENCE ", "CREATE SEQUENCE IF NOT EXISTS ", text)
    text = re.sub(r"(?m)^CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", text)
    text = re.sub(r"(?m)^CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", text)

    def _trig_repl(m: re.Match[str]) -> str:
        tname = m.group(1)
        tbl = m.group(2)
        return f"DROP TRIGGER IF EXISTS {tname} ON {tbl};\n{m.group(0)}"

    text = re.sub(
        r"(?m)^CREATE TRIGGER ([A-Za-z0-9_]+) .*? ON (public\.[A-Za-z0-9_]+) .*?;$",
        _trig_repl,
        text,
    )
    text = re.sub(
        r"(?m)^CREATE POLICY ([A-Za-z0-9_]+) ON (public\.[A-Za-z0-9_]+)\b",
        r"DROP POLICY IF EXISTS \1 ON \2;\nCREATE POLICY \1 ON \2",
        text,
    )

    def _constraint_repl(m: re.Match[str]) -> str:
        stmt = m.group(0).strip()
        return (
            "DO $flock_ddl$ BEGIN\n"
            f"    {stmt}\n"
            "EXCEPTION WHEN duplicate_object OR duplicate_table OR invalid_table_definition THEN NULL;\n"
            "END $flock_ddl$;"
        )

    text = re.sub(
        r"(?ms)^ALTER TABLE ONLY public\.[A-Za-z0-9_]+\s*\n\s+ADD CONSTRAINT\s+[^;]+;",
        _constraint_repl,
        text,
    )
    text = re.sub(
        r"(?m)^ALTER TABLE (?:ONLY )?public\.[A-Za-z0-9_]+ ADD CONSTRAINT [^;]+;",
        _constraint_repl,
        text,
    )
    if "CREATE TABLE IF NOT EXISTS public.catalog_nodes" in text:
        text += (
            "\nDO $flock_ddl$ BEGIN\n"
            "    ALTER TABLE public.catalog_nodes DROP CONSTRAINT IF EXISTS catalog_nodes_kind_check;\n"
            "    ALTER TABLE public.catalog_nodes ADD CONSTRAINT catalog_nodes_kind_check CHECK ((kind = ANY (ARRAY["
            "'instance'::text, 'domain'::text, 'class'::text, 'substrate'::text, 'workflow'::text, "
            "'portal'::text, 'ui_module'::text, 'persona'::text, 'user'::text, 'role'::text, "
            "'cognitive_engine'::text, 'cognitive_profile'::text, 'workpool'::text, 'skill'::text, "
            "'surface'::text, 'room'::text, 'entity'::text, "
            "'context_anchor'::text, 'worker'::text, 'artifact'::text, 'endpoint'::text, 'setting'::text, 'mode'::text, 'report'::text"
            "])));\n"
            "EXCEPTION WHEN duplicate_object THEN NULL;\n"
            "END $flock_ddl$;\n"
        )
    return text


def _should_keep_init_node(
    row_fields: list[str],
    col_idx: dict[str, int],
    excluded_class_paths: Optional[set[str]] = None,
    excluded_domains: Optional[set[str]] = None,
    allowed_domains: Optional[set[str]] = None,
) -> bool:
    cp = row_fields[col_idx["class_path"]]
    parent = row_fields[col_idx["parent_class_path"]]
    kind = row_fields[col_idx["kind"]]
    tier = row_fields[col_idx["tier"]]

    if "pack_seal" in col_idx and row_fields[col_idx["pack_seal"]] != "\\N":
        return False
    if excluded_class_paths and cp in excluded_class_paths:
        return False
    if excluded_domains:
        if "domain" in col_idx and row_fields[col_idx["domain"]] in excluded_domains:
            return False
        if any(cp == d or cp.startswith(d + ".") for d in excluded_domains):
            return False
    if allowed_domains is not None and kind != "instance":
        dom = row_fields[col_idx["domain"]] if "domain" in col_idx else ""
        if dom not in allowed_domains:
            return False

    if kind == "context_anchor":
        return False
    if kind == "cognitive_engine":
        return cp in (
            "cognition.engine.default",
            "cognition.engine.bge_small",
            "system.default.cognitive_engine",
        )
    if kind == "cognitive_profile":
        return cp in (
            "cognition.profile.default",
            "cognition.profile.bge_small",
            "system.default.cognitive_profile",
        )
    if kind == "workpool":
        return cp == "cognition.workpool.default"
    if kind == "user":
        return cp in KEPT_USERS
    if kind == "room":
        return cp in KEPT_ROOMS
    if cp.startswith("identity.user."):
        return False
    if kind == "workflow" and tier == "user":
        return False
    if (
        cp.startswith("room.moderation_state.")
        or cp.startswith("room.skill_chip.")
        or cp == "node"
        or cp == "node.test_node_dynamic"
        or cp.startswith("node.test_")
        or cp == "system.cluster_main"
        or cp.startswith("system.cluster_main.")
    ):
        return False
    if parent != "\\N" and parent.startswith("room.") and parent not in KEPT_ROOMS:
        # e.g. children directly parented by non-kept sandbox rooms
        if kind in ("entity", "class", "context_anchor"):
            return False
    return True


def _pg_copy_unescape(val: str) -> str:
    out: list[str] = []
    i = 0
    n = len(val)
    esc_map = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "\\": "\\"}
    while i < n:
        ch = val[i]
        if ch == "\\" and i + 1 < n:
            nxt = val[i + 1]
            if nxt in esc_map:
                out.append(esc_map[nxt])
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _pg_copy_escape(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace("\b", "\\b")
        .replace("\f", "\\f")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\v", "\\v")
    )


def _is_leg_preamble_line(line: str) -> bool:
    s = line.lstrip()
    if s.startswith("ALTER TABLE IF EXISTS ONLY public.legislation_"):
        return True
    if s.startswith((
        "DROP INDEX IF EXISTS public.idx_leg_",
        "DROP TABLE IF EXISTS public.legislation_",
        "DROP VIEW IF EXISTS public.legislation_",
        "DROP SEQUENCE IF EXISTS public.legislation_",
    )):
        return True
    if s.startswith("DROP FUNCTION IF EXISTS public.") and "legislation" in s.lower():
        return True
    if s.startswith(("DROP TRIGGER IF EXISTS ", "DROP POLICY IF EXISTS ")) and " ON public.legislation_" in s:
        return True
    return False


def split_legislation_ddl(sql_text: str) -> tuple[str, str]:
    """Split pg_dump DDL into (core_ddl, legislation_ddl) at '--\\n-- Name: ' section boundaries."""
    parts = re.split(r"(?m)^(?=(?:--\n-- Name: ))", sql_text)
    core_parts: list[str] = []
    leg_parts: list[str] = []
    preamble = parts[0] if parts else ""
    if parts:
        core_preamble = "".join(ln for ln in preamble.splitlines(keepends=True) if not _is_leg_preamble_line(ln))
        core_parts.append(core_preamble)
    for sec in parts[1:]:
        hdr_match = re.search(r"^--\n-- Name: ([^\n]+)", sec)
        hdr = hdr_match.group(1) if hdr_match else ""
        is_leg = (
            "legislation" in hdr.lower()
            or hdr.startswith("idx_leg_")
            or "ON public.legislation_" in sec
            or "class_path = 'legislation.assessment'" in sec
        )
        if is_leg:
            leg_parts.append(sec)
        else:
            core_parts.append(sec)
    leg_header = (
        "--\n-- Legislation Pack Schema DDL (idempotent, additive-only)\n"
        "SET statement_timeout = 0;\nSET lock_timeout = 0;\n"
        "SET client_encoding = 'UTF8';\nSET standard_conforming_strings = on;\n"
        "SET search_path = public, pg_catalog;\n\n"
    )
    leg_ddl = (leg_header + "".join(leg_parts)).rstrip() + "\n" if leg_parts else ""
    core_ddl = "".join(core_parts)
    if not core_ddl.endswith("\n"):
        core_ddl += "\n"
    return core_ddl, leg_ddl


def clean_init_sql_text(
    raw_sql: str,
    *,
    excluded_class_paths: Optional[set[str]] = None,
    excluded_domains: Optional[set[str]] = None,
    allowed_domains: Optional[set[str]] = None,
) -> tuple[str, dict[str, int]]:
    """Strip \restrict tokens, guard DROP TRIGGER IF EXISTS, and remove sandbox-only/pack catalog_nodes & catalog_edges rows from pg_dump output."""
    clean_lines: list[str] = [_PG_ROLE_STUBS_SQL.rstrip()]
    for line in raw_sql.splitlines():
        if line.startswith("\\restrict ") or line.startswith("\\unrestrict "):
            continue
        if line.startswith("DROP TRIGGER IF EXISTS ") and " ON " in line and line.endswith(";"):
            clean_lines.extend([
                "DO $flock_drop_trg$ BEGIN",
                f"    {line}",
                "EXCEPTION WHEN undefined_table THEN NULL;",
                "END $flock_drop_trg$;",
            ])
        elif line.startswith("DROP POLICY IF EXISTS ") and " ON " in line and line.endswith(";"):
            clean_lines.extend([
                "DO $flock_drop_pol$ BEGIN",
                f"    {line}",
                "EXCEPTION WHEN undefined_table THEN NULL;",
                "END $flock_drop_pol$;",
            ])
        else:
            clean_lines.append(line)
    text = "\n".join(clean_lines) + "\n"

    dropped_cps: set[str] = set()
    kept_node_cnt = 0

    node_match = re.search(r"^(COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;\n)(.*?)(\n\\\.\n)", text, re.MULTILINE | re.DOTALL)
    if not node_match:
        raise RuntimeError("Exported init.sql missing COPY public.catalog_nodes block")

    cols = [c.strip() for c in node_match.group(2).split(",")]
    col_idx = {c: i for i, c in enumerate(cols)}
    kept_node_lines: list[str] = []
    for row_line in node_match.group(3).splitlines():
        if not row_line:
            continue
        fields = row_line.split("\t")
        if _should_keep_init_node(
            fields,
            col_idx,
            excluded_class_paths=excluded_class_paths,
            excluded_domains=excluded_domains,
            allowed_domains=allowed_domains,
        ):
            cp_val = fields[col_idx["class_path"]]
            if fields[col_idx["kind"]] == "instance" and "data" in col_idx and fields[col_idx["data"]] != "\\N":
                inst_data = json.loads(_pg_copy_unescape(fields[col_idx["data"]]))
                if isinstance(inst_data, dict):
                    inst_data["host_path"] = "${FLOCK_HOST_ROOT}"
                    inst_data["ipc_dir"] = "${FLOCK_IPC_DIR}"
                    fields[col_idx["data"]] = _pg_copy_escape(json.dumps(inst_data))
                    row_line = "\t".join(fields)
            elif cp_val == "identity.user.principal_operator" and "data" in col_idx and fields[col_idx["data"]] != "\\N":
                u_data = json.loads(_pg_copy_unescape(fields[col_idx["data"]]))
                if isinstance(u_data, dict):
                    u_data["npub"] = ""
                    u_data["npubs"] = []
                    u_data["authorized_pubkeys"] = []
                    u_data["pubkey_hex"] = ""
                    u_data.pop("ui_prefs", None)
                    fields[col_idx["data"]] = _pg_copy_escape(json.dumps(u_data))
                    row_line = "\t".join(fields)
            elif cp_val == "identity.system.instance" and "data" in col_idx and fields[col_idx["data"]] != "\\N":
                s_data = json.loads(_pg_copy_unescape(fields[col_idx["data"]]))
                if isinstance(s_data, dict):
                    s_data["npub"] = ""
                    s_data["npubs"] = []
                    s_data["pubkey_hex"] = ""
                    fields[col_idx["data"]] = _pg_copy_escape(json.dumps(s_data))
                    row_line = "\t".join(fields)
            elif cp_val == "http.portal" and fields[col_idx["kind"]] == "worker" and "data" in col_idx and fields[col_idx["data"]] != "\\N":
                p_data = json.loads(_pg_copy_unescape(fields[col_idx["data"]]))
                if isinstance(p_data, dict):
                    p_data["public_host"] = "localhost"
                    p_data["default_shell"] = "enterprise"
                    p_data["default_theme"] = "light"
                    p_data["brand_accent"] = "teal"
                    fields[col_idx["data"]] = _pg_copy_escape(json.dumps(p_data))
                    row_line = "\t".join(fields)
            elif cp_val == "http.caddy" and fields[col_idx["kind"]] == "worker" and "enabled" in col_idx:
                fields[col_idx["enabled"]] = "f"
                row_line = "\t".join(fields)
            kept_node_lines.append(row_line)
            kept_node_cnt += 1
        else:
            dropped_cps.add(fields[col_idx["class_path"]])

    new_node_block = node_match.group(1) + "\n".join(kept_node_lines) + node_match.group(4)
    text = text[: node_match.start()] + new_node_block + text[node_match.end() :]

    edge_match = re.search(r"^(COPY public\.catalog_edges \(([^)]+)\) FROM stdin;\n)(.*?)(\n\\\.\n)", text, re.MULTILINE | re.DOTALL)
    if not edge_match:
        raise RuntimeError("Exported init.sql missing COPY public.catalog_edges block")

    ecols = [c.strip() for c in edge_match.group(2).split(",")]
    src_i = ecols.index("source_class_path")
    tgt_i = ecols.index("target_class_path")
    kept_edge_lines: list[str] = []
    dropped_edge_cnt = 0
    for eline in edge_match.group(3).splitlines():
        if not eline:
            continue
        ef = eline.split("\t")
        if ef[src_i] in dropped_cps or ef[tgt_i] in dropped_cps:
            dropped_edge_cnt += 1
            continue
        kept_edge_lines.append(eline)

    new_edge_block = edge_match.group(1) + "\n".join(kept_edge_lines) + edge_match.group(4)
    text = text[: edge_match.start()] + new_edge_block + text[edge_match.end() :]

    mov_match = re.search(r"^(COPY public\.mode_overrides \(([^)]+)\) FROM stdin;\n)(.*?)(\n\\\.\n)", text, re.MULTILINE | re.DOTALL)
    if mov_match:
        mcols = [c.strip() for c in mov_match.group(2).split(",")]
        mode_i = mcols.index("mode_class_path")
        tgt_i = mcols.index("target_class_path")
        kept_mov_lines: list[str] = []
        for mline in mov_match.group(3).splitlines():
            if not mline:
                continue
            mf = mline.split("\t")
            mtgt = mf[tgt_i]
            if mf[mode_i] in dropped_cps or mtgt in dropped_cps:
                continue
            if excluded_domains and any(mtgt == d or mtgt.startswith(d + ".") for d in excluded_domains):
                continue
            if allowed_domains is not None and mtgt.split(".", 1)[0] not in allowed_domains:
                continue
            kept_mov_lines.append(mline)
        new_mov_block = mov_match.group(1) + "\n".join(kept_mov_lines) + mov_match.group(4)
        text = text[: mov_match.start()] + new_mov_block + text[mov_match.end() :]

    if allowed_domains is not None and "legislation" not in allowed_domains:
        text, _dropped_leg_ddl = split_legislation_ddl(text)

    return text, {
        "nodes_kept": kept_node_cnt,
        "nodes_dropped": len(dropped_cps),
        "edges_kept": len(kept_edge_lines),
        "edges_dropped": dropped_edge_cnt,
    }


def _resolve_live_ipc_dir(cfg_ipc_dir: str) -> str:
    """Resolve active IPC socket dir (host uses FLOCK_IPC_DIR; dev containers mount sockets at /tmp/flock_ipc)."""
    if os.path.exists(os.path.join(cfg_ipc_dir, "workflow.sock")):
        return cfg_ipc_dir
    if os.path.exists("/tmp/flock_ipc/workflow.sock"):
        return "/tmp/flock_ipc"
    return cfg_ipc_dir


def _env_required() -> tuple[str, str, str, int]:
    for var in (
        "FLOCK_INSTANCE",
        "FLOCK_HOST_ROOT",
        "FLOCK_IPC_DIR",
        "FLOCK_PORT_OFFSET",
        "FLOCK_HF_CACHE_DIR",
    ):
        if not os.environ.get(var):
            sys.exit(f"[!] Required configuration variable {var} is unset.")
    instance = os.environ["FLOCK_INSTANCE"]
    host_root = os.environ["FLOCK_HOST_ROOT"]
    ipc_dir = _resolve_live_ipc_dir(os.environ["FLOCK_IPC_DIR"])
    try:
        offset = int(os.environ["FLOCK_PORT_OFFSET"])
    except ValueError as exc:
        raise SystemExit(f"[!] FLOCK_PORT_OFFSET must be integer: {exc}") from exc
    return instance, host_root, ipc_dir, offset


# ── Commands ────────────────────────────────────────────────────────────────

def _resolve_pg_dsn_for_host_tool(instance: str, port_offset: int, pg_vals: dict[str, str]) -> str:
    """Resolve PostgreSQL DSN for subprocess tools (e.g. audit_sql_prepare.py) without hardcoded passwords."""
    user = pg_vals.get("FLOCK_DB_APP_USER") or pg_vals["POSTGRES_USER"]
    db = pg_vals["POSTGRES_DB"]
    pw = pg_vals.get("FLOCK_DB_APP_PASSWORD") or pg_vals["POSTGRES_PASSWORD"]
    host = os.environ.get("FLOCK_DATABASE_HOST", "").strip()
    port = 5432
    if not host:
        cand = f"{instance}_postgres"
        try:
            socket.getaddrinfo(cand, 5432, type=socket.SOCK_STREAM)
            host = cand
            port = 5432
        except OSError:
            host = "127.0.0.1"
            port = 5432 + port_offset
    elif host in ("127.0.0.1", "localhost", "::1"):
        port = 5432 + port_offset
    return (
        f"postgresql://{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(pw, safe='')}"
        f"@{host}:{port}/{urllib.parse.quote(db, safe='')}"
    )


def _apply_s3_pre_sync_infra(instance: str, host_root: str, probe_ipc_dir: str, port_offset: int) -> None:
    """
    Safe Pre-Sync Upgrade Ordering (S3 Tightener #1):
    Provision 0600 secret vaults, ensure 3-network isolation, rotate Postgres password over local Unix socket,
    and recreate any drifted Tier 0-3 sovereign containers BEFORE DDL/bundle UDS sync.
    """
    from cli.launcher import (
        _ensure_node_nsec_secret,
        _group_tier_waves,
        ensure_ekv_sovereign_secret,
        ensure_gateway_secrets,
        ensure_inbound_secret_file,
        ensure_instance_id_secret,
        ensure_oidc_signing_key_secret,
        ensure_pack_ipc_token_secret,
        ensure_pack_publishers_secret,
        ensure_postgres_runtime_secret,
        ensure_postgres_secret,
        load_manifests,
    )

    host_ipc_dir = os.environ.get("FLOCK_IPC_DIR") or probe_ipc_dir
    gameserver_dir = (os.environ.get("FLOCK_GAMESERVER_DIR") or "").strip()
    hf_cache_dir = _require_env_value(None, "FLOCK_HF_CACHE_DIR")
    for d in (
        CONTAINER_ROOT / "data" / "database",
        CONTAINER_ROOT / "data" / "rooms",
        CONTAINER_ROOT / "data" / "gameserver",
        CONTAINER_ROOT / "data" / "caddy" / "data",
        CONTAINER_ROOT / "data" / "caddy" / "config",
        CONTAINER_ROOT / "packs",
    ):
        d.mkdir(parents=True, exist_ok=True)
    _ensure_node_nsec_secret()
    _, pg_vals = ensure_postgres_secret(CONTAINER_ROOT)
    _, rt_vals = ensure_postgres_runtime_secret(CONTAINER_ROOT)
    ensure_pack_ipc_token_secret(CONTAINER_ROOT)
    ensure_oidc_signing_key_secret(CONTAINER_ROOT)
    ensure_instance_id_secret(CONTAINER_ROOT)
    ensure_ekv_sovereign_secret(CONTAINER_ROOT)
    ensure_inbound_secret_file(CONTAINER_ROOT)
    ensure_pack_publishers_secret(CONTAINER_ROOT)
    ensure_gateway_secrets(CONTAINER_ROOT)

    net_name = f"{instance}_net"
    dmz_net = f"{instance}_dmz_net"
    egress_net = f"{instance}_egress_net"
    for n in (net_name, dmz_net, egress_net):
        docker_network_ensure(n)

    pg_ctr = f"{instance}_postgres"
    _wait_pg_ready_api(pg_ctr, pg_vals["POSTGRES_USER"], pg_vals["POSTGRES_DB"])
    _sync_pg_password_api(pg_ctr, pg_vals["POSTGRES_USER"], pg_vals["POSTGRES_DB"], pg_vals["POSTGRES_PASSWORD"])
    _sync_pg_roles_and_grants_api(pg_ctr, pg_vals, rt_vals)

    image_id_cache: dict[str, str | None] = {}

    def _resolve_expected_image_id(m: dict[str, Any]) -> str | None:
        raw_img = str((m.get("runtime") or {}).get("image") or "").strip()
        exp_img = (
            _expand_manifest_value(
                raw_img,
                instance=instance,
                host_root=host_root,
                ipc_dir=host_ipc_dir,
                gameserver_dir=gameserver_dir,
                hf_cache_dir=hf_cache_dir,
            )
            if raw_img
            else os.environ.get("FLOCK_CORE_IMAGE", "").strip()
        )
        if not exp_img:
            return None
        if exp_img not in image_id_cache:
            st_img, img_info = _docker_json_request("GET", f"/images/{urllib.parse.quote(exp_img, safe='')}/json")
            if st_img == 200 and isinstance(img_info, dict) and str(img_info.get("Id") or "").strip():
                image_id_cache[exp_img] = str(img_info["Id"]).strip()
            else:
                image_id_cache[exp_img] = None
        return image_id_cache[exp_img]

    manifests = [m for m in load_manifests() if m.get("autostart", True)]
    for wave in _group_tier_waves(manifests):
        recreated: list[dict[str, Any]] = []
        for m in wave:
            slug = m["_slug"]
            cname = f"{instance}_{slug}"
            st, info = _docker_json_request("GET", f"/containers/{cname}/json")
            exp_img_id = _resolve_expected_image_id(m) if st == 200 and isinstance(info, dict) else None
            needs_recreate = (
                st != 200
                or not isinstance(info, dict)
                or _container_needs_s3_recreate(
                    info,
                    m,
                    host_ipc_dir,
                    instance=instance,
                    host_root=host_root,
                    gameserver_dir=gameserver_dir,
                    hf_cache_dir=hf_cache_dir,
                    expected_image_id=exp_img_id,
                )
            )
            if needs_recreate:
                print(f"  [↻] Upgrading Tier {m.get('tier', 3)} container '{cname}' to S3 spec...")
                if "command" not in m.get("runtime", {}):
                    for p_cand in (os.path.join(probe_ipc_dir, f"{slug}.sock"), os.path.join(host_ipc_dir, f"{slug}.sock")):
                        try:
                            os.unlink(p_cand)
                        except FileNotFoundError:
                            pass
                docker_recreate_from_manifest(
                    instance,
                    host_root,
                    host_ipc_dir,
                    port_offset,
                    m,
                    gameserver_dir=gameserver_dir,
                    hf_cache_dir=hf_cache_dir,
                )
                recreated.append(m)
        for m in recreated:
            slug = m["_slug"]
            cname = f"{instance}_{slug}"
            if slug == "postgres":
                _wait_pg_ready_api(cname, pg_vals["POSTGRES_USER"], pg_vals["POSTGRES_DB"])
                _sync_pg_password_api(cname, pg_vals["POSTGRES_USER"], pg_vals["POSTGRES_DB"], pg_vals["POSTGRES_PASSWORD"])
                _sync_pg_roles_and_grants_api(cname, pg_vals, rt_vals)
            elif slug == "ekv":
                _wait_ekv_ready_api(cname)
                docker_network_connect(dmz_net, cname, aliases=("ekv", f"{instance}_ekv"))
            elif "command" not in m.get("runtime", {}):
                asyncio.run(_wait_uds_health_api(slug, probe_ipc_dir))
                if slug == "workflow":
                    docker_network_connect(egress_net, cname)

    docker_network_connect(dmz_net, f"{instance}_ekv", aliases=("ekv", f"{instance}_ekv"))
    docker_network_connect(egress_net, f"{instance}_workflow")

    # Remove retired legacy {instance}_nostr container and stale nostr.sock (no manifest)
    if not (CONTAINER_ROOT / "substrate" / "nostr" / "manifest.json").is_file():
        legacy_nostr = f"{instance}_nostr"
        st_n, _info_n = _docker_json_request("GET", f"/containers/{legacy_nostr}/json")
        if st_n == 200:
            print(f"  [-] Removing retired legacy container '{legacy_nostr}'...")
            _docker_json_request("DELETE", f"/containers/{legacy_nostr}?force=1")
        for p_cand in (os.path.join(probe_ipc_dir, "nostr.sock"), os.path.join(host_ipc_dir, "nostr.sock")):
            try:
                os.unlink(p_cand)
            except FileNotFoundError:
                pass


def cmd_release(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="fos release")
    parser.parse_args(argv)

    instance, _, ipc_dir, port_offset = _env_required()
    pg_ctr = f"{instance}_postgres"
    wf_ctr = f"{instance}_workflow"
    for ctr in (pg_ctr, wf_ctr):
        if not docker_container_running(ctr):
            sys.exit(f"[!] Required container '{ctr}' is not running.")

    schema_dir = CONTAINER_ROOT / "substrate" / "database" / "schema"
    schema_dir.mkdir(parents=True, exist_ok=True)
    ddl_path = schema_dir / "schema_ddl.sql"
    init_path = schema_dir / "init.sql"
    bundle_path = CONTAINER_ROOT / "substrate" / "database" / "release_bundle.json"

    print(f"[*] Exporting release artifacts from running instance '{instance}'...")

    # 1. Idempotent Core DDL export & verification (exclude optional legislation pack DDL without dropping live tables)
    raw_ddl = docker_exec(pg_ctr, ["pg_dump", "-U", "flock", "-d", "flock", "--schema-only", "--no-owner", "--no-privileges"]).decode("utf-8", errors="replace")
    idem_ddl = make_schema_ddl_idempotent(raw_ddl)
    core_ddl, _leg_ddl = split_legislation_ddl(idem_ddl)
    ddl_path.write_text(core_ddl, encoding="utf-8")
    docker_exec(pg_ctr, ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-U", "flock", "-d", "flock"], stdin_bytes=core_ddl.encode("utf-8"))
    print(f"[+] Wrote & idempotency-verified {ddl_path} ({len(core_ddl):,} bytes)")

    # 2. Deterministic Core-14 release_bundle.json (operational kill switches always exported false)
    core_domain_set = set(CORE_DOMAINS)
    bundle = asyncio.run(
        _uds_trigger_wf(
            ipc_dir,
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": list(CORE_DOMAINS), "include_settings": True},
        )
    )
    if bundle.get("scope_mode") != "domains" or set(bundle.get("domains") or []) != core_domain_set:
        raise RuntimeError(f"Exported bundle scope mismatch: {bundle.get('scope_mode')} {bundle.get('domains')}")
    if "pack_manifest" in bundle or "pack_manifests" in bundle:
        raise RuntimeError("Core release_bundle.json must not contain pack_manifest/pack_manifests")
    for sec in ("nodes", "settings", "modes", "workpools", "engines", "profiles", "seed_skills", "auth_providers"):
        for item in bundle.get(sec) or []:
            if item.get("domain") not in core_domain_set:
                raise RuntimeError(f"Non-Core item leaked into release_bundle.json[{sec}]: {item.get('class_path')} (domain={item.get('domain')})")
            if item.get("pack_seal") is not None:
                raise RuntimeError(f"Sealed pack item leaked into release_bundle.json[{sec}]: {item.get('class_path')}")
    for s_item in bundle.get("settings") or []:
        s_cp = s_item.get("class_path")
        if s_cp in PORTABLE_STRING_SETTINGS and isinstance(s_item.get("data"), dict):
            s_item["data"]["value"] = PORTABLE_STRING_SETTINGS[s_cp]
    reg_entries = [s for s in (bundle.get("settings") or []) if s.get("class_path") == "system.pack_registry_url"]
    if reg_entries and (reg_entries[0].get("data") or {}).get("value") != DEFAULT_PACK_REGISTRY_URL:
        raise RuntimeError(f"release_bundle.json must normalize system.pack_registry_url to {DEFAULT_PACK_REGISTRY_URL!r}")
    bundle_txt = json.dumps(bundle, indent=2, sort_keys=True) + "\n"
    bundle_path.write_text(bundle_txt, encoding="utf-8")
    print(
        f"[+] Wrote {bundle_path} ({bundle['counts']['nodes']} nodes, "
        f"{bundle['counts']['settings']} settings, {bundle['counts'].get('modes', 0)} modes, "
        f"{bundle['counts'].get('workpools', 0)} workpools, "
        f"{bundle['counts'].get('engines', 0)} engines, {bundle['counts'].get('profiles', 0)} profiles, "
        f"{bundle['counts'].get('seed_skills', 0)} seed_skills, "
        f"{bundle['counts'].get('auth_providers', 0)} auth_providers, {len(bundle_txt):,} bytes)"
    )

    # 3. Slim, clean init.sql (preserving live sandbox toggles, mode overrides, & AI-routing settings inside try ... finally)
    guarded_setting_keys = (
        list(TOGGLE_SETTINGS)
        + list(RESET_JSON_SETTINGS.keys())
        + list(PORTABLE_PROFILE_SETTINGS)
        + list(PORTABLE_STRING_SETTINGS.keys())
    )

    async def _export_init_with_toggle_guard() -> str:
        saved = await _uds_db_query(
            ipc_dir,
            "SELECT class_path, data->'value' AS val FROM public.catalog_nodes WHERE kind = 'setting' AND class_path = ANY($1::text[]);",
            [guarded_setting_keys],
        )
        saved_map = {r["class_path"]: json.loads(r["val"]) if isinstance(r["val"], str) else r["val"] for r in saved}
        wp_rows = await _uds_db_query(
            ipc_dir,
            "SELECT enabled, data->'members' AS members FROM public.catalog_nodes WHERE class_path = 'cognition.workpool.default' AND kind = 'workpool' LIMIT 1;",
        )
        saved_wp = None
        if wp_rows:
            raw_m = wp_rows[0]["members"]
            saved_wp = {
                "enabled": bool(wp_rows[0]["enabled"]),
                "members": json.loads(raw_m) if isinstance(raw_m, str) else raw_m,
            }
        ap_rows = await _uds_db_query(
            ipc_dir,
            "SELECT enabled, data FROM public.catalog_nodes WHERE class_path = 'identity.provider.oidc_default' AND kind = 'entity' LIMIT 1;",
        )
        saved_ap = None
        if ap_rows:
            raw_ap = ap_rows[0]["data"]
            saved_ap = {
                "enabled": bool(ap_rows[0]["enabled"]),
                "data": json.loads(raw_ap) if isinstance(raw_ap, str) else raw_ap,
            }
        try:
            for cp in TOGGLE_SETTINGS:
                if cp in saved_map:
                    await _uds_db_exec(
                        ipc_dir,
                        "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', 'false'::jsonb, true) WHERE class_path = $1::text AND kind = 'setting';",
                        [cp],
                    )
            for cp, reset_val in RESET_JSON_SETTINGS.items():
                if cp in saved_map:
                    await _uds_db_exec(
                        ipc_dir,
                        "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $2::jsonb, true) WHERE class_path = $1::text AND kind = 'setting';",
                        [cp, json.dumps(reset_val)],
                    )
            for cp in PORTABLE_PROFILE_SETTINGS:
                if cp in saved_map:
                    await _uds_db_exec(
                        ipc_dir,
                        "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '\"default\"'::jsonb, true) WHERE class_path = $1::text AND kind = 'setting';",
                        [cp],
                    )
            for cp, str_val in PORTABLE_STRING_SETTINGS.items():
                if cp in saved_map:
                    await _uds_db_exec(
                        ipc_dir,
                        "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $2::jsonb, true) WHERE class_path = $1::text AND kind = 'setting';",
                        [cp, json.dumps(str_val)],
                    )
            if saved_wp is not None:
                await _uds_db_exec(
                    ipc_dir,
                    "UPDATE public.catalog_nodes SET enabled = true, data = jsonb_set(data, '{members}', '[\"default\"]'::jsonb, true) WHERE class_path = 'cognition.workpool.default' AND kind = 'workpool';",
                )
            if saved_ap is not None:
                scrubbed_ap = {
                    "provider_type": "oidc",
                    "cnsa2_strict": True,
                    "issuer_url": "",
                    "client_id": "",
                    "client_secret_ref": "",
                    "redirect_base_url": "",
                    "scopes": "openid profile email",
                    "groups_claim": "groups",
                    "allowed_hosts": [],
                    "allowed_tenant_ids": [],
                    "allow_private_network": False,
                    "role_mapping": {},
                    "unmapped_role_policy": "deny",
                }
                await _uds_db_exec(
                    ipc_dir,
                    "UPDATE public.catalog_nodes SET enabled = true, data = $1::jsonb WHERE class_path = 'identity.provider.oidc_default' AND kind = 'entity';",
                    [json.dumps(scrubbed_ap)],
                )
            dump_cmd = ["pg_dump", "-U", "flock", "-d", "flock", "--clean", "--if-exists"]
            for tbl in EXCLUDED_INIT_TABLES:
                dump_cmd.append(f"--exclude-table-data={tbl}")
            return docker_exec(pg_ctr, dump_cmd).decode("utf-8", errors="replace")
        finally:
            for cp, orig_val in saved_map.items():
                await _uds_db_exec(
                    ipc_dir,
                    "UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', $2::jsonb, true) WHERE class_path = $1::text AND kind = 'setting';",
                    [cp, json.dumps(orig_val)],
                )
            if saved_wp is not None:
                await _uds_db_exec(
                    ipc_dir,
                    "UPDATE public.catalog_nodes SET enabled = $1::boolean, data = jsonb_set(data, '{members}', $2::jsonb, true) WHERE class_path = 'cognition.workpool.default' AND kind = 'workpool';",
                    [saved_wp["enabled"], json.dumps(saved_wp["members"])],
                )
            if saved_ap is not None:
                await _uds_db_exec(
                    ipc_dir,
                    "UPDATE public.catalog_nodes SET enabled = $1::boolean, data = $2::jsonb WHERE class_path = 'identity.provider.oidc_default' AND kind = 'entity';",
                    [saved_ap["enabled"], json.dumps(saved_ap["data"])],
                )
            restored = await _uds_db_query(
                ipc_dir,
                "SELECT class_path, data->'value' AS val FROM public.catalog_nodes WHERE kind = 'setting' AND class_path = ANY($1::text[]);",
                [guarded_setting_keys],
            )
            restored_map = {r["class_path"]: json.loads(r["val"]) if isinstance(r["val"], str) else r["val"] for r in restored}
            if restored_map != saved_map:
                raise RuntimeError(f"Failed restoring live settings: expected {saved_map}, got {restored_map}")
            if saved_wp is not None:
                wp_restored = await _uds_db_query(
                    ipc_dir,
                    "SELECT enabled, data->'members' AS members FROM public.catalog_nodes WHERE class_path = 'cognition.workpool.default' AND kind = 'workpool' LIMIT 1;",
                )
                if not wp_restored:
                    raise RuntimeError("Failed restoring cognition.workpool.default after pg_dump")
                rm_val = wp_restored[0]["members"]
                if (
                    bool(wp_restored[0]["enabled"]) != saved_wp["enabled"]
                    or (json.loads(rm_val) if isinstance(rm_val, str) else rm_val) != saved_wp["members"]
                ):
                    raise RuntimeError("Failed restoring cognition.workpool.default members/enabled after pg_dump")
            if saved_ap is not None:
                ap_restored = await _uds_db_query(
                    ipc_dir,
                    "SELECT enabled, data FROM public.catalog_nodes WHERE class_path = 'identity.provider.oidc_default' AND kind = 'entity' LIMIT 1;",
                )
                if not ap_restored:
                    raise RuntimeError("Failed restoring identity.provider.oidc_default after pg_dump")
                rap_val = ap_restored[0]["data"]
                if (
                    bool(ap_restored[0]["enabled"]) != saved_ap["enabled"]
                    or (json.loads(rap_val) if isinstance(rap_val, str) else rap_val) != saved_ap["data"]
                ):
                    raise RuntimeError("Failed restoring identity.provider.oidc_default after pg_dump")

    pack_cp_rows = asyncio.run(
        _uds_db_query(
            ipc_dir,
            "SELECT DISTINCT elem #>> '{}' AS cp "
            "FROM public.pack_installs, jsonb_array_elements(COALESCE(node_list, '[]'::jsonb)) AS elem "
            "WHERE elem #>> '{}' <> '';",
        )
    )
    pack_excluded_cps = {str(r["cp"]).strip() for r in pack_cp_rows if r.get("cp")}
    pack_dom_rows = asyncio.run(
        _uds_db_query(
            ipc_dir,
            "SELECT DISTINCT c.domain AS dom "
            "FROM public.catalog_nodes c "
            "WHERE c.kind = 'domain' "
            "  AND ( "
            "      c.pack_seal IS NOT NULL "
            "      OR EXISTS ( "
            "          SELECT 1 FROM public.pack_installs pi "
            "          WHERE jsonb_exists(COALESCE(pi.node_list, '[]'::jsonb), c.class_path) "
            "      ) "
            "  );",
        )
    )
    pack_excluded_domains = {str(r["dom"]).strip() for r in pack_dom_rows if r.get("dom")}
    raw_init = asyncio.run(_export_init_with_toggle_guard())
    cleaned_init, init_stats = clean_init_sql_text(
        raw_init,
        excluded_class_paths=pack_excluded_cps,
        excluded_domains=pack_excluded_domains,
        allowed_domains=core_domain_set,
    )
    init_path.write_text(cleaned_init, encoding="utf-8")
    print(f"[+] Wrote slim {init_path} ({len(cleaned_init):,} bytes; {init_stats})")

    # 4. Pre-release validation gates: audit_sql_prepare.py + 0-drift dry-run import
    audit_script = CONTAINER_ROOT / "tests" / "audit_sql_prepare.py"
    print("[*] Running SQL prepare audit (tests/audit_sql_prepare.py)...")
    audit_env = dict(os.environ)
    audit_env["FLOCK_INSTANCE"] = instance
    if not audit_env.get("FLOCK_DATABASE_URL"):
        from cli.launcher import ensure_postgres_runtime_secret
        _, rt_vals = ensure_postgres_runtime_secret(CONTAINER_ROOT)
        audit_env["FLOCK_DATABASE_URL"] = _resolve_pg_dsn_for_host_tool(instance, port_offset, rt_vals)
    subprocess.run([sys.executable, str(audit_script)], cwd=str(CONTAINER_ROOT), env=audit_env, check=True)

    dry_res = asyncio.run(
        _uds_trigger_wf(
            ipc_dir,
            "system.package.import_bundle",
            {"bundle": bundle, "import_mode": "sync_scoped", "dry_run": True},
        )
    )
    c = dry_res.get("counts", {})
    if any(
        c.get(k, 0) != 0
        for k in (
            "to_insert",
            "to_update",
            "to_prune",
            "blocked_prunes",
            "to_seed_settings",
            "to_update_setting_metadata",
            "to_seed_modes",
            "to_seed_workpools",
            "to_seed_engines",
            "to_seed_profiles",
            "to_seed_skills",
            "to_seed_auth_providers",
        )
    ):
        raise RuntimeError(f"Pre-release dry-run detected unexpected drift on live instance: {dry_res}")
    print(
        f"[✓] Release validation passed: 0 drift, kept_settings={c.get('to_keep_settings')}, "
        f"kept_modes={c.get('to_keep_modes', 0)}, kept_workpools={c.get('to_keep_workpools', 0)}, "
        f"kept_engines={c.get('to_keep_engines', 0)}, kept_profiles={c.get('to_keep_profiles', 0)}, "
        f"kept_skills={c.get('to_keep_skills', 0)}, kept_auth_providers={c.get('to_keep_auth_providers', 0)}, audit_sql_prepare=OK."
    )
    print("    Next: review `git status` / `git diff substrate/database/release_bundle.json`, then commit & merge to main.")


def _extract_worker_caddy_state(workers: list[dict[str, Any]]) -> dict[str, tuple[bool, str, str, int]]:
    """Extract comparable (enabled, public_host, extends, port) tuples for all worker nodes."""
    out: dict[str, tuple[bool, str, str, int]] = {}
    for w in workers or []:
        if not isinstance(w, dict):
            continue
        cp = str(w.get("class_path") or "").strip()
        if not cp:
            continue
        data = w.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        enabled = bool(w.get("enabled", True))
        phost = str(data.get("public_host") or "").strip().lower()
        extends = str(data.get("extends") or "").strip()
        try:
            port_val = int(data.get("port") or 0)
        except (TypeError, ValueError):
            port_val = 0
        out[cp] = (enabled, phost, extends, port_val)
    return out


def _detect_caddy_hosts_changed(
    pre: dict[str, tuple[bool, str, str, int]],
    post: dict[str, tuple[bool, str, str, int]],
) -> bool:
    """Return True if any Caddy-relevant worker route (WAN public_host, enabled state, or port) changed."""
    for cp in set(pre.keys()) | set(post.keys()):
        b = pre.get(cp)
        a = post.get(cp)
        if a == b:
            continue
        for entry in (b, a):
            if entry is None:
                continue
            _en, phost, extends, _port = entry
            if phost or extends == "http.wan" or cp == "http.caddy":
                return True
    return False


def _merge_dry_run_worker_caddy_state(
    pre_state: dict[str, tuple[bool, str, str, int]],
    bundle_state: dict[str, tuple[bool, str, str, int]],
    to_prune: list[dict[str, Any]],
) -> dict[str, tuple[bool, str, str, int]]:
    """Simulate post-sync worker Caddy state for Core-scoped --dry-run without dropping optional-pack workers."""
    merged = dict(pre_state)
    for cp, b_entry in bundle_state.items():
        b_en, b_host, b_ext, b_port = b_entry
        if cp in merged:
            eff_en = merged[cp][0] if cp == "http.caddy" else b_en
            eff_host = merged[cp][1] if merged[cp][1] else b_host
            merged[cp] = (eff_en, eff_host, b_ext, b_port)
        else:
            merged[cp] = b_entry
    for item in to_prune or []:
        if isinstance(item, dict) and item.get("kind") == "worker":
            merged.pop(item["class_path"], None)
    return merged


def _compute_reload_plan(
    changed_files: list[str],
    touched_workers: set[str],
    instance: str,
    *,
    caddy_hosts_changed: bool = False,
    active_workers: set[str] | None = None,
) -> dict[str, Any]:
    restart_containers: list[str] = []
    launch_workflows: list[dict[str, Any]] = []
    seen_launches: set[tuple[str, str]] = set()

    def _add_launch(wf_cp: str, ctx: dict[str, Any]) -> None:
        key = (wf_cp, json.dumps(ctx, sort_keys=True))
        if key not in seen_launches:
            seen_launches.add(key)
            launch_workflows.append({"workflow": wf_cp, "context": ctx})

    sub_slugs: set[str] = set()
    sdk_core_changed = False
    edge_gateway_changed = False
    caddy_launch_requested = bool(caddy_hosts_changed or ("http.caddy" in touched_workers))
    searxng_launch_requested = bool("web.searxng" in touched_workers)

    for fp in changed_files:
        if fp == "sdk/edge_gateway.py":
            edge_gateway_changed = True
        elif fp.startswith("domains/http/caddy/"):
            caddy_launch_requested = True
        elif fp.startswith("domains/web/searxng/"):
            searxng_launch_requested = True
        elif fp.startswith("sdk/"):
            sdk_core_changed = True
        elif fp.startswith("substrate/"):
            parts = fp.split("/")
            if len(parts) >= 2:
                slug = parts[1]
                if slug not in PROTECTED_INFRA_SLUGS and (CONTAINER_ROOT / "substrate" / slug / "manifest.json").is_file():
                    sub_slugs.add(slug)

    if sdk_core_changed:
        for slug in ("database", "identity", "inference", "hypervisor", "workflow"):
            if docker_container_running(f"{instance}_{slug}"):
                restart_containers.append(f"{instance}_{slug}")
    else:
        for slug in sorted(sub_slugs):
            if slug in PROTECTED_INFRA_SLUGS:
                continue
            cname = f"{instance}_{slug}"
            if docker_container_running(cname):
                restart_containers.append(cname)

    if edge_gateway_changed:
        for wcp in sorted(WORKER_LAUNCH_MAP.keys()):
            if active_workers is not None and wcp not in active_workers:
                continue
            wf_cp, ctx = WORKER_LAUNCH_MAP[wcp]
            if wf_cp not in ("web.searxng.launch", "http.caddy.launch"):
                _add_launch(wf_cp, ctx)
    else:
        for wcp in sorted(touched_workers):
            if wcp == "http.caddy":
                caddy_launch_requested = True
                continue
            if wcp == "web.searxng":
                searxng_launch_requested = True
                continue
            if active_workers is not None and wcp not in active_workers:
                continue
            spec = WORKER_LAUNCH_MAP.get(wcp)
            if spec:
                _add_launch(spec[0], spec[1])

    if searxng_launch_requested:
        _add_launch("web.searxng.launch", {"force": True})

    # Run Caddy relaunch AFTER WAN worker launches so upstream ports & routes exist
    if caddy_launch_requested:
        _add_launch("http.caddy.launch", {})

    return {
        "restart_containers": restart_containers,
        "launch_workflows": launch_workflows,
    }


def _probe_gateway_http(ctr_name: str, host_http_port: int, internal_http_port: int) -> tuple[bool, int | str]:
    """Probe loopback HTTP health, falling back to container-local exec on bridged Flatcar fos."""
    req = urllib.request.Request(f"http://127.0.0.1:{host_http_port}/", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return (200 <= resp.status < 400), resp.status
    except Exception:
        pass
    try:
        py = (
            "import urllib.request; "
            f"r = urllib.request.urlopen('http://127.0.0.1:{internal_http_port}/', timeout=5); "
            "print(r.status)"
        )
        out = docker_exec(ctr_name, ["python3", "-c", py], timeout=15.0).decode("utf-8", errors="replace").strip()
        code = int(out.splitlines()[-1])
        return (200 <= code < 400), code
    except Exception as exc:
        return False, str(exc)


def _probe_caddy_https(
    caddy_ctr: str,
    public_host: str,
    host_tls_port: int,
    internal_tls_port: int,
    dmz_probe_ctr: str = "",
) -> tuple[bool, int | str]:
    """Probe HTTPS route via Caddy with matching TLS SNI and Host header."""
    host_header = public_host if host_tls_port in (80, 443) else f"{public_host}:{host_tls_port}"
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def _sni_request(connect_host: str, connect_port: int) -> int:
        raw_sock = socket.create_connection((connect_host, connect_port), timeout=5.0)
        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=public_host)
        try:
            req = (
                f"GET / HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                f"User-Agent: FlockV-DeploySmoke/1.0\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            tls_sock.sendall(req)
            buf = b""
            while b"\r\n" not in buf:
                chunk = tls_sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
            first = buf.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
            return int(first.split()[1])
        finally:
            tls_sock.close()

    try:
        code = _sni_request("127.0.0.1", host_tls_port)
        return (200 <= code < 400), code
    except Exception:
        pass
    if dmz_probe_ctr:
        try:
            py = (
                "import socket, ssl; "
                "ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE; "
                f"raw = socket.create_connection(({caddy_ctr!r}, {internal_tls_port}), timeout=5.0); "
                f"s = ctx.wrap_socket(raw, server_hostname={public_host!r}); "
                f"s.sendall(b'GET / HTTP/1.1\\r\\nHost: {host_header}\\r\\nConnection: close\\r\\n\\r\\n'); "
                "line = s.recv(4096).split(b'\\r\\n', 1)[0].decode(); s.close(); "
                "print(line.split()[1])"
            )
            out = docker_exec(dmz_probe_ctr, ["python3", "-c", py], timeout=15.0).decode("utf-8", "replace").strip()
            code = int(out.splitlines()[-1])
            return (200 <= code < 400), code
        except Exception:
            pass
    return False, f"SNI HTTPS probe failed for {public_host}:{host_tls_port}"


def _probe_caddy_https_with_retry(
    caddy_ctr: str,
    public_host: str,
    host_tls_port: int,
    internal_tls_port: int,
    dmz_probe_ctr: str = "",
    *,
    max_attempts: int = 6,
    backoff_schedule: tuple[float, ...] = (2.0, 3.0, 4.0, 5.0, 6.0),
) -> tuple[bool, int | str]:
    """Retry transient TLS/ACME startup failures across bounded intervals for new public_host certs."""
    last_err: int | str = ""
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        ok, code_or_err = _probe_caddy_https(
            caddy_ctr,
            public_host,
            host_tls_port,
            internal_tls_port,
            dmz_probe_ctr=dmz_probe_ctr,
        )
        if ok:
            return True, code_or_err
        last_err = code_or_err
        if attempt < attempts - 1:
            wait_s = backoff_schedule[min(attempt, len(backoff_schedule) - 1)] if backoff_schedule else 2.0
            time.sleep(wait_s)
    return False, last_err


def _probe_gateway_https(ctr_name: str, host_tls_port: int, internal_tls_port: int) -> tuple[bool, int | str]:
    """Probe HTTPS health directly on host loopback, falling back to container-local exec on bridged Flatcar fos."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(f"https://127.0.0.1:{host_tls_port}/", method="GET")
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=5) as resp:
            return (200 <= resp.status < 400), resp.status
    except Exception:
        pass
    try:
        py = (
            "import ssl, urllib.request; "
            "c = ssl.create_default_context(); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE; "
            f"r = urllib.request.urlopen('https://127.0.0.1:{internal_tls_port}/', context=c, timeout=5); "
            "print(r.status)"
        )
        out = docker_exec(ctr_name, ["python3", "-c", py], timeout=15.0).decode("utf-8", errors="replace").strip()
        code = int(out.splitlines()[-1])
        return (200 <= code < 400), code
    except Exception as exc:
        return False, str(exc)


def cmd_deploy(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="fos deploy")
    parser.add_argument("--dry-run", action="store_true", help="Compute and print diff & reload plan without mutating DB/containers.")
    parser.add_argument("--no-pull", action="store_true", help="Skip git pull --ff-only.")
    parser.add_argument("--old-sha", default="", help=argparse.SUPPRESS)
    parser.add_argument("--host-pulled", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    instance, host_root, ipc_dir, port_offset = _env_required()
    pg_ctr = f"{instance}_postgres"
    wf_ctr = f"{instance}_workflow"
    for ctr in (pg_ctr, wf_ctr):
        if not docker_container_running(ctr):
            sys.exit(f"[!] Required container '{ctr}' is not running.")

    print(f"[*] FlockV OS Deploy [Instance: {instance}, FLOCK_PORT_OFFSET={port_offset}, dry_run={args.dry_run}]")

    # 1. Timestamped Postgres backup (apply mode only)
    if not args.dry_run:
        backups_dir = CONTAINER_ROOT / "data" / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        backup_path = backups_dir / f"pre_deploy_{ts}.sql.gz"
        print(f"[*] Taking pre-deploy PostgreSQL backup -> {backup_path}...")
        raw_dump = docker_exec(pg_ctr, ["pg_dump", "-U", "flock", "-d", "flock", "--clean", "--if-exists"])
        with gzip.open(backup_path, "wb") as gz:
            gz.write(raw_dump)
        rel_backup = f"data/backups/pre_deploy_{ts}.sql.gz"
        print(f"[+] Backup saved ({backup_path.stat().st_size:,} bytes).")
        print(f"    Restore command: gzip -dc {rel_backup} | docker exec -i {pg_ctr} psql -v ON_ERROR_STOP=1 -U flock -d flock")

    # 2. Git pull (fallback inside container when host lacked git) & changed-file diff
    old_sha = args.old_sha.strip()
    if not args.dry_run and not args.no_pull and not args.host_pulled:
        if shutil.which("git"):
            old_sha = subprocess.check_output(
                ["git", "-c", f"safe.directory={CONTAINER_ROOT}", "rev-parse", "HEAD"],
                cwd=str(CONTAINER_ROOT),
                text=True,
            ).strip()
            subprocess.run(
                ["git", "-c", f"safe.directory={CONTAINER_ROOT}", "pull", "--ff-only"],
                cwd=str(CONTAINER_ROOT),
                check=True,
            )

    changed_files: list[str] = []
    if old_sha and shutil.which("git"):
        new_sha = subprocess.check_output(
            ["git", "-c", f"safe.directory={CONTAINER_ROOT}", "rev-parse", "HEAD"],
            cwd=str(CONTAINER_ROOT),
            text=True,
        ).strip()
        if new_sha != old_sha:
            diff_out = subprocess.check_output(
                ["git", "-c", f"safe.directory={CONTAINER_ROOT}", "diff", "--name-only", f"{old_sha}..{new_sha}"],
                cwd=str(CONTAINER_ROOT),
                text=True,
            )
            changed_files = [l.strip() for l in diff_out.splitlines() if l.strip()]
    print(f"[*] Changed files in pull: {changed_files if changed_files else 'none / local snapshot'}")

    # 2.5 Safe pre-sync infrastructure/secret upgrade (apply mode only, BEFORE workflow.sock sync_scoped)
    if not args.dry_run:
        _apply_s3_pre_sync_infra(instance, host_root, ipc_dir, port_offset)

    # 3. Apply idempotent schema_ddl.sql (apply mode only)
    ddl_path = CONTAINER_ROOT / "substrate" / "database" / "schema" / "schema_ddl.sql"
    if not ddl_path.is_file():
        sys.exit(f"[!] Missing {ddl_path}. Run `./fos release` before committing/deploying.")
    if not args.dry_run:
        ddl_bytes = ddl_path.read_bytes()
        docker_exec(pg_ctr, ["psql", "-v", "ON_ERROR_STOP=1", "-q", "-U", "flock", "-d", "flock"], stdin_bytes=ddl_bytes)
        print(f"[+] Applied idempotent DDL {ddl_path.name} cleanly.")
        mig_raw = docker_exec(
            pg_ctr,
            ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_profiles_to_engines();"],
        ).decode("utf-8", errors="replace").strip()
        if mig_raw:
            print(f"[+] Profile -> Engine migration check: {mig_raw}")
        from cli.launcher import ensure_postgres_runtime_secret, ensure_postgres_secret
        _, pg_vals = ensure_postgres_secret(CONTAINER_ROOT)
        _, rt_vals = ensure_postgres_runtime_secret(CONTAINER_ROOT)
        _sync_pg_roles_and_grants_api(pg_ctr, pg_vals, rt_vals)
        print("[+] Synced PostgreSQL least-privilege roles, grants, and FORCE RLS post-DDL.")

    # Snapshot worker public_host state before sync so any change automatically schedules Caddy relaunch
    pre_worker_rows = asyncio.run(
        _uds_db_query(ipc_dir, "SELECT class_path, enabled, data FROM public.catalog_nodes WHERE kind = 'worker';")
    )
    pre_workers_state = _extract_worker_caddy_state(pre_worker_rows)

    # 4. Sync release_bundle.json via system.package.import_bundle (with one-time v1->v2 bootstrap check)
    bundle_path = CONTAINER_ROOT / "substrate" / "database" / "release_bundle.json"
    if not bundle_path.is_file():
        sys.exit(f"[!] Missing {bundle_path}. Run `./fos release` before committing/deploying.")
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))

    imp_rows = asyncio.run(
        _uds_db_query(
            ipc_dir,
            "SELECT input_schema FROM public.catalog_nodes WHERE class_path = 'system.package.import_bundle' AND kind = 'workflow' LIMIT 1;",
        )
    )
    imp_schema = (imp_rows[0]["input_schema"] if imp_rows else {}) or {}
    if isinstance(imp_schema, str):
        imp_schema = json.loads(imp_schema)
    is_v2_wf = set(imp_schema.get("required") or []) >= {"bundle", "import_mode", "dry_run"}

    if not is_v2_wf:
        fn_exists = asyncio.run(
            _uds_db_query(
                ipc_dir,
                "SELECT 1 FROM pg_proc WHERE proname = 'fn_package_import_bundle' AND pronamespace = 'public'::regnamespace;",
            )
        )
        if not fn_exists:
            print("[!] Target DB has v1 system.package.import_bundle and schema_ddl.sql has not been applied yet (expected in --dry-run on pre-P1 DB).")
            print("    Run without --dry-run to apply schema_ddl.sql and bootstrap v2 sync cleanly.")
            return
        if not args.dry_run:
            print("[*] Bootstrapping v1 -> v2 system.package.import_bundle via fn_package_import_bundle...")
            boot_rows = asyncio.run(
                _uds_db_query(
                    ipc_dir,
                    "SELECT public.fn_package_import_bundle($1::jsonb, 'sync_scoped', false) AS res;",
                    [json.dumps(bundle)],
                )
            )
            res = boot_rows[0]["res"]
            if isinstance(res, str):
                res = json.loads(res)
        else:
            dry_rows = asyncio.run(
                _uds_db_query(
                    ipc_dir,
                    "SELECT public.fn_package_import_bundle($1::jsonb, 'sync_scoped', true) AS res;",
                    [json.dumps(bundle)],
                )
            )
            res = dry_rows[0]["res"]
            if isinstance(res, str):
                res = json.loads(res)
    else:
        res = asyncio.run(
            _uds_trigger_wf(
                ipc_dir,
                "system.package.import_bundle",
                {"bundle": bundle, "import_mode": "sync_scoped", "dry_run": bool(args.dry_run)},
            )
        )

    counts = res.get("counts", {})
    print(f"[+] Bundle sync result ({res.get('status')}): {json.dumps(counts)}")
    for list_key in ("to_insert", "to_update", "to_update_setting_metadata", "to_prune", "blocked_prunes", "inserted", "updated", "updated_setting_metadata", "pruned"):
        vals = res.get(list_key) or []
        if vals:
            preview = [v.get("class_path", v) if isinstance(v, dict) else str(v) for v in vals[:20]]
            suffix = f" (+{len(vals) - 20} more)" if len(vals) > 20 else ""
            print(f"    {list_key}: {', '.join(preview)}{suffix}")
    meta_warnings = res.get("setting_metadata_warnings") or []
    if meta_warnings:
        print(f"[!] Setting metadata warnings ({len(meta_warnings)}): {json.dumps(meta_warnings[:10])}")

    # 4.5 Run one-time migrations AFTER import_bundle seeds default room & holistic starter modes
    if not args.dry_run:
        rm_mig_raw = docker_exec(
            pg_ctr,
            ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_room_memberships();"],
        ).decode("utf-8", errors="replace").strip()
        if rm_mig_raw:
            print(f"[+] Room membership bootstrap check: {rm_mig_raw}")
        mode_mig_raw = docker_exec(
            pg_ctr,
            ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_modes_v2();"],
        ).decode("utf-8", errors="replace").strip()
        if mode_mig_raw:
            print(f"[+] Holistic operating modes migration check: {mode_mig_raw}")
        nostr_mig_raw = docker_exec(
            pg_ctr,
            ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_retire_nostr();"],
        ).decode("utf-8", errors="replace").strip()
        if nostr_mig_raw:
            print(f"[+] Retire nostr migration check: {nostr_mig_raw}")
        gs_exists = docker_exec(
            pg_ctr,
            [
                "psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c",
                "SELECT 1 FROM public.catalog_nodes WHERE class_path = 'gameserver' AND kind = 'domain' LIMIT 1;",
            ],
        ).decode("utf-8", errors="replace").strip()
        if gs_exists == "1":
            gs_mig_raw = docker_exec(
                pg_ctr,
                ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_relocate_7dtd_skill();"],
            ).decode("utf-8", errors="replace").strip()
            if gs_mig_raw:
                print(f"[+] Relocate 7DTD skill migration check: {gs_mig_raw}")
        else:
            print("[+] Gameserver domain not installed; skipping 7DTD skill relocation migration.")
        leg_exists = docker_exec(
            pg_ctr,
            [
                "psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c",
                "SELECT 1 FROM public.catalog_nodes WHERE class_path = 'legislation' AND kind = 'domain' LIMIT 1;",
            ],
        ).decode("utf-8", errors="replace").strip()
        if leg_exists == "1":
            leg_bf_raw = docker_exec(
                pg_ctr,
                ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_legislation_backfill_modes();"],
            ).decode("utf-8", errors="replace").strip()
            if leg_bf_raw:
                print(f"[+] Legislation backfill modes migration check: {leg_bf_raw}")
            leg_b7b_raw = docker_exec(
                pg_ctr,
                ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_legislation_b7b_modes();"],
            ).decode("utf-8", errors="replace").strip()
            if leg_b7b_raw:
                print(f"[+] Legislation Batch 7B modes & salary migration check: {leg_b7b_raw}")
        else:
            print("[+] Legislation domain not installed; skipping legacy legislation mode migrations.")
        web_mig_raw = docker_exec(
            pg_ctr,
            ["psql", "-v", "ON_ERROR_STOP=1", "-t", "-A", "-U", "flock", "-d", "flock", "-c", "SELECT public.fn_migrate_web_search_settings();"],
        ).decode("utf-8", errors="replace").strip()
        if web_mig_raw:
            print(f"[+] Web search settings auto-heal check: {web_mig_raw}")

    # Determine affected workers (including pruned) & detect public_host changes
    touched_workers: set[str] = set()
    for list_key in ("to_insert", "to_update", "to_prune", "inserted", "updated", "pruned"):
        for item in res.get(list_key) or []:
            if isinstance(item, dict) and item.get("kind") == "worker":
                touched_workers.add(item["class_path"])

    if not args.dry_run:
        post_worker_rows = asyncio.run(
            _uds_db_query(ipc_dir, "SELECT class_path, enabled, data FROM public.catalog_nodes WHERE kind = 'worker';")
        )
        post_workers_state = _extract_worker_caddy_state(post_worker_rows)
    else:
        bundle_workers = [n for n in (bundle.get("nodes") or []) if isinstance(n, dict) and n.get("kind") == "worker"]
        post_workers_state = _merge_dry_run_worker_caddy_state(
            pre_workers_state,
            _extract_worker_caddy_state(bundle_workers),
            res.get("to_prune") or [],
        )
    caddy_hosts_changed = _detect_caddy_hosts_changed(pre_workers_state, post_workers_state)
    active_workers = {cp for cp, (en, _h, _e, _p) in post_workers_state.items() if en}

    core_image = os.environ.get("FLOCK_CORE_IMAGE", "").strip()
    if core_image:
        st_ci, ci_info = _docker_json_request("GET", f"/images/{urllib.parse.quote(core_image, safe='')}/json")
        core_image_id = str(ci_info.get("Id") or "").strip() if (st_ci == 200 and isinstance(ci_info, dict)) else ""
        if core_image_id:
            gw_container_candidates = {
                "http.portal": [f"{instance}_wan_portal", f"{instance}_portal", f"{instance}_http_portal"],
                "household.gateway": [f"{instance}_lan_household", f"{instance}_household_gateway"],
                "legislation.portal": [f"{instance}_wan_legislation", f"{instance}_legislation_portal"],
                "news.portal": [f"{instance}_wan_news", f"{instance}_news_portal"],
            }
            for gw_cp, cand_names in gw_container_candidates.items():
                for cname in cand_names:
                    gst, ginfo = _docker_json_request("GET", f"/containers/{cname}/json")
                    if gst == 200 and isinstance(ginfo, dict) and ((ginfo.get("State") or {}).get("Running") is True):
                        if str(ginfo.get("Image") or "").strip() != core_image_id:
                            touched_workers.add(gw_cp)
                        break

    reload_plan = _compute_reload_plan(
        changed_files,
        touched_workers,
        instance,
        caddy_hosts_changed=caddy_hosts_changed,
        active_workers=active_workers,
    )
    print(f"[*] Targeted reload plan: restarts={reload_plan['restart_containers']}, launch_workflows={reload_plan['launch_workflows']}")

    if not args.dry_run:
        # 5. Hydrate identity cache & sync substrate manifests
        asyncio.run(_uds_trigger_wf(ipc_dir, "identity.cache.hydrate", {}))
        asyncio.run(_uds_trigger_wf(ipc_dir, "system.substrate.sync_manifests", {}))
        print("[+] Hydrated identity cache and synced substrate manifests.")

        # 6. Execute targeted container restarts & worker launches
        for cname in reload_plan["restart_containers"]:
            print(f"[*] Restarting {cname}...")
            docker_restart_container(cname)
        if reload_plan["restart_containers"]:
            for cname in reload_plan["restart_containers"]:
                r_slug = cname.replace(f"{instance}_", "", 1)
                asyncio.run(_wait_uds_health_api(r_slug, ipc_dir))
            docker_network_connect(f"{instance}_egress_net", wf_ctr)
        for item in reload_plan["launch_workflows"]:
            lwf = item["workflow"]
            lctx = dict(item["context"])
            if lwf == "http.caddy.launch" and os.environ.get("FLOCK_CADDY_ACME_EMAIL", "").strip() and not lctx.get("acme_email"):
                lctx["acme_email"] = os.environ["FLOCK_CADDY_ACME_EMAIL"].strip()
            print(f"[*] Re-launching worker via {lwf} ({json.dumps({k: v for k, v in lctx.items() if k != 'acme_email'}, sort_keys=True)})...")
            asyncio.run(_uds_trigger_wf(ipc_dir, lwf, lctx))
        if not docker_container_running(f"{instance}_caddy"):
            c_rows = asyncio.run(
                _uds_db_query(ipc_dir, "SELECT 1 FROM public.catalog_nodes WHERE class_path = 'http.caddy' AND enabled = true LIMIT 1;")
            )
            if c_rows:
                c_ctx: dict[str, Any] = {}
                if os.environ.get("FLOCK_CADDY_ACME_EMAIL", "").strip():
                    c_ctx["acme_email"] = os.environ["FLOCK_CADDY_ACME_EMAIL"].strip()
                print("[*] Launching Caddy reverse proxy via http.caddy.launch...")
                asyncio.run(_uds_trigger_wf(ipc_dir, "http.caddy.launch", c_ctx))

    # 7. Post-deploy smoke checks (runs read-only in both dry-run and apply modes)
    print("[*] Running post-deploy smoke checks...")
    inst_rows = asyncio.run(
        _uds_db_query(
            ipc_dir,
            "SELECT class_path, (data->>'port_offset')::int AS port_offset FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;",
        )
    )
    if not inst_rows or inst_rows[0]["port_offset"] != port_offset:
        raise RuntimeError(f"Instance port_offset mismatch: expected {port_offset}, got {inst_rows}")

    workers = asyncio.run(
        _uds_db_query(
            ipc_dir,
            "SELECT class_path, enabled, data FROM public.catalog_nodes WHERE kind = 'worker' AND enabled = true;",
        )
    )
    wan_public_hosts: list[str] = []
    caddy_enabled = False
    caddy_tls_port = 443 + port_offset
    for w in workers:
        wcp = w["class_path"]
        wdata = w["data"] if isinstance(w["data"], dict) else json.loads(w["data"])
        if wcp in ("http.portal", "legislation.portal", "news.portal", "household.gateway"):
            tls_cfg = wdata.get("tls") if isinstance(wdata.get("tls"), dict) else {}
            tls_enabled = bool(tls_cfg.get("enabled")) and int(wdata.get("tls_port") or 0) > 0
            base_http = int(wdata.get("port") or 0)
            base_tls = int(wdata.get("tls_port") or base_http or 0)
            slug_part = wcp.replace(".", "_")
            candidates = [f"{instance}_{slug_part}"]
            if wcp == "http.portal":
                candidates.extend([f"{instance}_wan_portal", f"{instance}_portal"])
            elif wcp == "legislation.portal":
                candidates.append(f"{instance}_wan_legislation")
            elif wcp == "news.portal":
                candidates.append(f"{instance}_wan_news")
            elif wcp == "household.gateway":
                candidates.extend([f"{instance}_lan_household", f"{instance}_household_gateway"])
            running_ctr = next((cn for cn in candidates if docker_container_running(cn)), None)
            if running_ctr is None:
                raise RuntimeError(f"Enabled gateway worker {wcp} has no running container (checked {candidates})")
            if tls_enabled:
                tls_p = base_tls + port_offset
                ok, code_or_err = _probe_gateway_https(running_ctr, tls_p, base_tls)
            else:
                http_p = base_http + port_offset
                ok, code_or_err = _probe_gateway_http(running_ctr, http_p, base_http)
            if not ok:
                raise RuntimeError(f"Smoke probe failed for {wcp} ({running_ctr}): {code_or_err}")
            print(f"    [OK] {wcp} ({running_ctr}) -> HTTP {code_or_err}")
            if str(wdata.get("extends") or "").strip() == "http.wan" and str(wdata.get("public_host") or "").strip():
                wan_public_hosts.append(str(wdata["public_host"]).strip())
        elif wcp == "http.caddy":
            caddy_enabled = True
            rt = wdata.get("runtime") if isinstance(wdata.get("runtime"), dict) else {}
            base_caddy_https = int(rt.get("https_port") or 443)
            caddy_tls_port = base_caddy_https + port_offset
        elif wcp == "web.searxng":
            sx_name = f"{instance}_web_searxng"
            if not docker_container_running(sx_name):
                raise RuntimeError(f"Enabled worker {wcp} container {sx_name} is not running")
            print(f"    [OK] {wcp} container {sx_name} running")

    if caddy_enabled:
        caddy_ctr = f"{instance}_caddy"
        if not docker_container_running(caddy_ctr):
            raise RuntimeError(f"Enabled worker http.caddy container {caddy_ctr} is not running")
        dmz_probe_ctr = next(
            (cn for cn in (f"{instance}_wan_portal", f"{instance}_wan_legislation", f"{instance}_wan_news") if docker_container_running(cn)),
            "",
        )
        for phost in sorted(set(wan_public_hosts)):
            ok, code_or_err = _probe_caddy_https_with_retry(
                caddy_ctr,
                phost,
                caddy_tls_port,
                caddy_tls_port if port_offset > 0 else 443,
                dmz_probe_ctr=dmz_probe_ctr,
            )
            if not ok:
                raise RuntimeError(f"Caddy HTTPS smoke probe failed for {phost}:{caddy_tls_port} ({caddy_ctr}): {code_or_err}")
            print(f"    [OK] http.caddy ({caddy_ctr} https://{phost}:{caddy_tls_port}) -> HTTP {code_or_err}")

    print(f"[✓] Deploy {'dry-run ' if args.dry_run else ''}complete.")
