# SPDX-License-Identifier: Apache-2.0
"""Batch 16C — Core Portals Switcher & Optional Mount Unit/Integration Tests (public Core-14)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import aiohttp
import pytest
import redis

from cli import launcher, release_deploy
from substrate.ekv.drivers.ekv_auth import resolve_ekv_connection_kwargs
from sdk.ipc.client import UdsClient

REPO_ROOT = Path(__file__).resolve().parent.parent
PORT_OFFSET = int(os.environ.get("FLOCK_PORT_OFFSET") or "10000")
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or "/tmp/flockvsbx_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
PORTAL_HTTP_URL = f"http://127.0.0.1:{8085 + PORT_OFFSET}"
EKV_HOST_URL = f"redis://127.0.0.1:{6379 + PORT_OFFSET}/0"
SIGNING_KEY_FILE = REPO_ROOT / "secrets" / "oidc_signing_key.der"

if not os.environ.get("FLOCK_EKV_SOVEREIGN_FILE"):
    _sov_file = REPO_ROOT / "secrets" / "ekv_sovereign.env"
    if _sov_file.is_file():
        os.environ["FLOCK_EKV_SOVEREIGN_FILE"] = str(_sov_file)
if not os.environ.get("FLOCK_OIDC_SIGNING_KEY_FILE") and SIGNING_KEY_FILE.is_file():
    os.environ["FLOCK_OIDC_SIGNING_KEY_FILE"] = str(SIGNING_KEY_FILE)


def _trigger_bootstrap() -> dict:
    async def _run() -> dict:
        cli = UdsClient(WF_SOCK, timeout=20.0)
        try:
            return await cli.call(
                "trigger_run",
                {
                    "tag_or_id": "system.public.bootstrap_workspace",
                    "context": {},
                    "caller": "uds",
                    "principal_id": "principal_operator",
                    "role": "admin",
                    "sync": True,
                },
            )
        finally:
            await cli.close()

    return asyncio.run(_run())


def test_optional_mount_helpers_never_create_dir_for_absent_file(tmp_path: Path):
    absent = tmp_path / "secrets" / "license_lease.priv.der"
    mount = {
        "source": "${ROOT}/secrets/license_lease.priv.der",
        "target": "/run/secrets/license_lease.priv.der",
        "mode": "ro",
        "optional": True,
    }
    with patch.object(launcher, "_resolve_runtime_root", return_value=tmp_path):
        assert launcher._optional_mount_file_exists(mount, str(absent)) is False
        assert not absent.exists()

    with patch.object(release_deploy, "CONTAINER_ROOT", tmp_path):
        assert release_deploy._optional_mount_file_exists_deploy(mount, str(absent)) is False
        assert not absent.exists()

        # Directory must NOT count as a regular file
        absent.mkdir(parents=True)
        assert release_deploy._optional_mount_file_exists_deploy(mount, str(absent)) is False
        absent.rmdir()

        # Regular file DOES qualify
        absent.write_bytes(b"dummy")
        assert release_deploy._optional_mount_file_exists_deploy(mount, str(absent)) is True


@pytest.mark.skipif(not os.path.exists(WF_SOCK), reason="sandbox workflow.sock not present")
def test_bootstrap_workspace_worker_portals_and_zero_core_distributor():
    res = _trigger_bootstrap()
    assert res["status"] == "ok"
    data = res["data"]
    assert data["status"] == "completed", data
    out = data["output"]["result"]
    portals = out.get("worker_portals")
    assert isinstance(portals, list)
    cps = {str(p.get("class_path") or "") for p in portals if isinstance(p, dict)}
    assert "http.portal" not in cps
    for expected in ("household.gateway", "legislation.portal", "news.portal"):
        assert expected in cps, f"Missing enabled worker portal {expected} in {cps}"

    # Verify zero distributor nodes exist in Core release_bundle.json & live DB
    dist_cnt = subprocess.check_output(
        ["docker", "exec", "flockvsbx_postgres", "psql", "-U", "flock", "-d", "flock", "-At", "-c",
         "SELECT count(*) FROM public.catalog_nodes WHERE domain='distributor' OR class_path LIKE 'distributor.%';"],
        text=True,
    ).strip()
    assert dist_cnt == "0"


@pytest.mark.skipif(
    not os.path.exists(WF_SOCK) or not SIGNING_KEY_FILE.is_file(),
    reason="sandbox workflow.sock or oidc_signing_key.der not present",
)
def test_live_edge_http_bootstrap_workspace_returns_200():
    def _mint_break_glass() -> tuple[str, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            launcher.cmd_auth(["break-glass", "--principal", "principal_operator", "--ttl", "120"])
        cookie_val = ""
        csrf_tok = ""
        for line in buf.getvalue().splitlines():
            if "Cookie Value:" in line:
                cookie_val = line.split(":", 1)[1].strip()
            elif "CSRF Token" in line and ":" in line:
                csrf_tok = line.split(":", 1)[1].strip()
        assert cookie_val and csrf_tok, "Failed to parse break-glass session output"
        return cookie_val, csrf_tok

    async def _run() -> None:
        ekv_url, ekv_kw = resolve_ekv_connection_kwargs(EKV_HOST_URL)
        r_cli = redis.from_url(ekv_url, **ekv_kw, decode_responses=True)
        sid_hash = ""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15.0)) as http:
                try:
                    async with http.get(f"{PORTAL_HTTP_URL}/auth/oidc/session") as probe:
                        assert probe.status == 200
                except aiohttp.ClientError as exc:
                    pytest.skip(f"Portal gateway unreachable at {PORTAL_HTTP_URL}: {exc}")

                cookie_val, csrf_tok = await asyncio.to_thread(_mint_break_glass)
                sid_hash = hashlib.sha384(cookie_val.encode("utf-8")).hexdigest()

                hdrs = {
                    "Content-Type": "application/json",
                    "Origin": PORTAL_HTTP_URL,
                    "X-Flock-CSRF": csrf_tok,
                    "Cookie": f"__Host-flock_session={cookie_val}",
                }
                async with http.post(
                    f"{PORTAL_HTTP_URL}/api/edge/system/public/bootstrap_workspace",
                    headers=hdrs,
                    json={},
                ) as resp:
                    text = await resp.text()
                    assert resp.status == 200, f"Expected HTTP 200, got {resp.status}: {text}"
                    body = await resp.json()

                assert body.get("status") == "ok", body
                res_obj = body.get("result") or {}
                if isinstance(res_obj, dict) and isinstance(res_obj.get("result"), dict):
                    res_obj = res_obj["result"]
                ui_modules = res_obj.get("ui_modules")
                worker_portals = res_obj.get("worker_portals")
                assert isinstance(ui_modules, list) and len(ui_modules) > 0, f"ui_modules empty: {res_obj.keys()}"
                assert isinstance(worker_portals, list) and len(worker_portals) > 0, f"worker_portals empty: {res_obj.keys()}"
                cps = {str(p.get("class_path") or "") for p in worker_portals if isinstance(p, dict)}
                assert "http.portal" not in cps
        finally:
            if sid_hash:
                r_cli.delete(f"auth:session:{sid_hash}")
                r_cli.srem("auth:user_sessions:principal_operator", sid_hash)
            r_cli.close()

    asyncio.run(_run())
