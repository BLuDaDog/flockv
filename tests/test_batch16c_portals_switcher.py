# SPDX-License-Identifier: Apache-2.0
"""Batch 16C — Core Portals Switcher & Optional Mount Unit/Integration Tests (public Core-14)."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from cli import launcher, release_deploy
from sdk.ipc.client import UdsClient

IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or "/tmp/flockvsbx_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")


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
