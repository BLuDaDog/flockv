# SPDX-License-Identifier: Apache-2.0
"""Batch 13A regression tests: installed packs & trust inspection, HTTPS registry fetch, host CLI in-place trust updates."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import cli.release_deploy as rd
from sdk import pack_seal
from sdk.crypto_pqc import get_default_provider
from sdk.exceptions import CapabilityDeniedException, InvalidParamsError, SealedPackIntegrityError, SecurityCapabilityError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.public_web_fetch import fetch_public_json_https

REPO_ROOT = Path(__file__).resolve().parent.parent


def _db_q(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    ipc_dir = rd._resolve_live_ipc_dir(os.environ.get("FLOCK_IPC_DIR", "/tmp/flock_ipc"))
    return asyncio.run(rd._uds_db_query(ipc_dir, sql, params))


def _trigger_wf(
    tag: str,
    context: dict[str, Any],
    *,
    principal_id: str = "principal_operator",
    caller: str = "uds",
) -> dict[str, Any]:
    ipc_dir = rd._resolve_live_ipc_dir(os.environ.get("FLOCK_IPC_DIR", "/tmp/flock_ipc"))

    async def _run() -> dict[str, Any]:
        wf = UdsClient(os.path.join(ipc_dir, "workflow.sock"), timeout=60.0)
        try:
            res = await wf.call(
                "trigger_run",
                {
                    "tag_or_id": tag,
                    "context": context,
                    "caller": caller,
                    "principal_id": principal_id,
                    "sync": True,
                },
            )
        finally:
            await wf.close()
        if res.get("status") != "ok":
            raise RuntimeError(f"Workflow {tag} UDS call failed: {res}")
        data = res.get("data", res)
        if data.get("status") != "completed":
            raise RuntimeError(f"Workflow {tag} failed: {data.get('error') or data}")
        return data.get("output", {}).get("result")

    return asyncio.run(_run())


import contextlib


@contextlib.contextmanager
def _airgap_registry_url():
    """Temporarily set system.pack_registry_url to '' and restore live sandbox value in finally."""
    rows = _db_q("SELECT data->>'value' AS val FROM public.catalog_nodes WHERE class_path = 'system.pack_registry_url';")
    prev_val = str(rows[0]["val"] or "") if rows else ""
    if prev_val != "":
        _trigger_wf("system.settings.set", {"class_path": "system.pack_registry_url", "value": ""})
    try:
        yield prev_val
    finally:
        if prev_val != "":
            _trigger_wf("system.settings.set", {"class_path": "system.pack_registry_url", "value": prev_val})


def test_b13a_setting_workflows_ro_mounts_and_rbac() -> None:
    # 0. Default sandbox community pack registry URL matches release_deploy constant
    live_rows = _db_q("SELECT data->>'value' AS val FROM public.catalog_nodes WHERE class_path = 'system.pack_registry_url';")
    assert len(live_rows) == 1
    assert live_rows[0]["val"] == rd.DEFAULT_PACK_REGISTRY_URL

    # 1. Setting contract: empty allowed, unlocked (tested under air-gap isolation so live demo URL is preserved)
    with _airgap_registry_url():
        s_rows = _db_q(
            "SELECT is_locked, enabled, data, public.fn_setting_value_error(data) AS err "
            "FROM public.catalog_nodes WHERE class_path = 'system.pack_registry_url';"
        )
        assert len(s_rows) == 1
        sr = s_rows[0]
        s_data = sr["data"] if isinstance(sr["data"], dict) else json.loads(sr["data"])
        assert sr["is_locked"] is False and sr["enabled"] is True
        assert s_data["value_type"] == "string"
        assert s_data["allow_empty"] is True
        assert s_data["value"] == ""
        assert sr["err"] == ""

    # 2. 3 locked T1 workflows exist with zero | default(...)
    wf_cps = [
        "system.package.list_installed",
        "system.package.registry_index",
        "system.package.registry_fetch",
    ]
    w_rows = _db_q(
        "SELECT class_path, tier, is_locked, enabled, data FROM public.catalog_nodes "
        "WHERE class_path = ANY($1::text[]) ORDER BY class_path;",
        [wf_cps],
    )
    assert [r["class_path"] for r in w_rows] == sorted(wf_cps)
    for r in w_rows:
        assert r["tier"] == "primitive"
        assert r["is_locked"] is True
        assert r["enabled"] is True
        raw = json.dumps(r["data"])
        assert "| default(" not in raw and "|default(" not in raw

    # 3. pack_publishers.json stays strictly :ro in workflow & database manifests
    wf_man = json.loads((REPO_ROOT / "substrate/workflow/manifest.json").read_text(encoding="utf-8"))
    db_man = json.loads((REPO_ROOT / "substrate/database/manifest.json").read_text(encoding="utf-8"))
    wf_mounts = [m for m in wf_man.get("runtime", {}).get("mounts", []) if m.get("target") == "/run/secrets/pack_publishers.json"]
    db_mounts = [m for m in db_man.get("runtime", {}).get("mounts", []) if m.get("target") == "/run/secrets/pack_publishers.json"]
    assert wf_mounts and wf_mounts[0].get("mode") == "ro"
    assert db_mounts and db_mounts[0].get("mode") == "ro"

    # 4. Non-admin callers (guest & member over edge surface) are rejected [1003]/[2000] on all 3 workflows
    for non_admin_pid in ("ident_edge_3f9fada1", "ident_edge_82fb8096"):
        for cp, ctx in (
            ("system.package.list_installed", {}),
            ("system.package.registry_index", {}),
            ("system.package.registry_fetch", {"pack_id": "demo.pack"}),
        ):
            with pytest.raises(Exception) as exc_info:
                _trigger_wf(cp, ctx, principal_id=non_admin_pid, caller="edge")
            err_s = str(exc_info.value)
            assert any(tok in err_s for tok in ("1003", "2000", "Forbidden", "not allowed", "denied")), err_s


def test_b13a_list_installed_inventory_and_trust_store() -> None:
    with _airgap_registry_url():
        out = _trigger_wf("system.package.list_installed", {})
        assert out["core_version"] == pack_seal.FLOCK_CORE_VERSION
        assert isinstance(out["sealed_packs"], list)
        assert out["sealed_packs"] == []
        assert out["registry_url"] == ""

    doms = {d["domain"] for d in out["unsealed_domains"]}
    # Core-14 and cleaned test_scope must never appear in unsealed non-Core domains
    for core_dom in rd.CORE_DOMAINS:
        assert core_dom not in doms
    assert "test_scope" not in doms
    assert {"gameserver", "household", "news", "legislation"}.issubset(doms)

    ts = out["trust_store"]
    assert ts["read_only_enforced"] is True
    assert isinstance(ts["publishers"], list)
    assert len(ts["trust_sha256"]) == 64
    for pub in ts["publishers"]:
        assert "publisher_id" in pub and "key_id" in pub
        assert pub["status"] in ("active", "revoked", "expired", "invalid")
        assert "public_key_spki_b64" not in pub


def test_b13a_registry_airgap_and_ssrf_sha256_unit() -> None:
    # Live air-gap short-circuit when system.pack_registry_url == ""
    with _airgap_registry_url():
        idx_out = _trigger_wf("system.package.registry_index", {})
        assert idx_out["configured"] is False
        assert idx_out["packs"] == []
        assert idx_out["core_version"] == pack_seal.FLOCK_CORE_VERSION

        # Reject empty pack_id / unconfigured URL on registry_fetch
        with pytest.raises(Exception) as exc_info:
            _trigger_wf("system.package.registry_fetch", {"pack_id": "demo.pack"})
        assert "1004" in str(exc_info.value) or "not configured" in str(exc_info.value)

    # SSRF checks on fetch_public_json_https (scheme, port, non-global IP)
    for bad_url in (
        "http://example.com/index.json",
        "https://example.com:8443/index.json",
        "https://127.0.0.1/index.json",
        "https://192.0.2.1/index.json",
        "https://localhost/index.json",
    ):
        with pytest.raises(SecurityCapabilityError) as sec_exc:
            asyncio.run(
                fetch_public_json_https(
                    url=bad_url,
                    max_bytes=65536,
                    max_redirects=2,
                    timeout_sec=5.0,
                    user_agent="FlockV-Test/0.13.0",
                )
            )
        assert "2000" in str(sec_exc.value)

    # Mocked aiohttp session verifying oversize fail-closed, sha256 mismatch [1005], and valid server-resolved fetch
    class _FakeContent:
        def __init__(self, raw: bytes) -> None:
            self._raw = raw

        async def iter_chunked(self, size: int):
            for i in range(0, len(self._raw), size):
                yield self._raw[i : i + size]

    class _FakeResp:
        def __init__(self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
            self.status = status
            self.headers = {"Content-Type": content_type}
            self.content = _FakeContent(body)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeSession:
        def __init__(self, routes: dict[str, _FakeResp], *args, **kwargs) -> None:
            self._routes = routes

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def get(self, url: str, **kwargs):
            return self._routes[url]

    bundle_obj = {
        "bundle_version": "2.0",
        "scope_mode": "domains",
        "domains": ["demo"],
        "include_settings": False,
        "nodes": [{"class_path": "demo", "kind": "domain", "domain": "demo"}],
        "settings": [],
    }
    bundle_bytes = json.dumps(bundle_obj).encode("utf-8")
    bundle_sha = hashlib.sha256(bundle_bytes).hexdigest()

    index_obj = {
        "schema_version": "1.0",
        "packs": [
            {
                "pack_id": "demo.sample",
                "title": "Demo Sample",
                "version": "1.0.0",
                "pack_seq": 1,
                "tier": "community",
                "sealed": False,
                "publisher_id": "flockv-community",
                "description": "Sample community pack",
                "bundle_url": "https://packs.example.com/demo.flock.json",
                "sha256": bundle_sha,
                "requires_core_min": "0.13.0",
                "docs_url": "https://docs.example.com/demo",
            }
        ],
    }
    index_bytes = json.dumps(index_obj).encode("utf-8")
    routes = {
        "https://packs.example.com/index.json": _FakeResp(200, index_bytes),
        "https://packs.example.com/demo.flock.json": _FakeResp(200, bundle_bytes),
    }

    with (
        patch("substrate.workflow.drivers.public_web_fetch.resolve_and_pin_public_ips", return_value=[(2, 1, "93.184.216.34")]),
        patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", side_effect=lambda *a, **kw: _FakeSession(routes, *a, **kw)),
    ):
        # Wrong max_bytes against padded response fails closed [1004]
        big_routes = {"https://packs.example.com/big.json": _FakeResp(200, b"{" + b" " * 2048 + b"}")}
        with patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", side_effect=lambda *a, **kw: _FakeSession(big_routes, *a, **kw)):
            with pytest.raises(InvalidParamsError) as big_exc:
                asyncio.run(
                    fetch_public_json_https(
                        url="https://packs.example.com/big.json",
                        max_bytes=1024,
                        max_redirects=1,
                        timeout_sec=5.0,
                        user_agent="FlockV-Test/0.13.0",
                    )
                )
            assert "1004" in str(big_exc.value)

        # SHA-256 mismatch fails closed [1005]
        with pytest.raises(SealedPackIntegrityError) as sha_exc:
            asyncio.run(
                fetch_public_json_https(
                    url="https://packs.example.com/demo.flock.json",
                    max_bytes=65536,
                    max_redirects=1,
                    timeout_sec=5.0,
                    user_agent="FlockV-Test/0.13.0",
                    expected_sha256="0" * 64,
                )
            )
        assert "1005" in str(sha_exc.value)

        # DagEngineDriver.fetch_pack_registry server-resolves pack_id cleanly & rejects unknown pack_id
        drv = DagEngineDriver.__new__(DagEngineDriver)
        res_idx = asyncio.run(
            drv.fetch_pack_registry(
                mode="index",
                registry_url="https://packs.example.com/index.json",
                _t1_authorized=True,
                _caller_principal={"principal_id": "principal_operator", "role_id": "admin"},
            )
        )
        assert res_idx["configured"] is True and len(res_idx["packs"]) == 1

        res_bnd = asyncio.run(
            drv.fetch_pack_registry(
                mode="bundle",
                registry_url="https://packs.example.com/index.json",
                pack_id="demo.sample",
                _t1_authorized=True,
                _caller_principal={"principal_id": "principal_operator", "role_id": "admin"},
            )
        )
        assert res_bnd["verified"] is True
        assert res_bnd["sha256"] == bundle_sha
        assert res_bnd["bundle"]["bundle_version"] == "2.0"

        with pytest.raises(InvalidParamsError):
            asyncio.run(
                drv.fetch_pack_registry(
                    mode="bundle",
                    registry_url="https://packs.example.com/index.json",
                    pack_id="nonexistent.pack",
                    _t1_authorized=True,
                    _caller_principal={"principal_id": "principal_operator", "role_id": "admin"},
                )
            )

        with pytest.raises(CapabilityDeniedException):
            asyncio.run(
                drv.fetch_pack_registry(
                    mode="index",
                    registry_url="https://packs.example.com/index.json",
                    _t1_authorized=False,
                    _caller_principal={"principal_id": "principal_operator", "role_id": "admin"},
                )
            )


def test_b13a_cli_pack_trust_in_place_inode(tmp_path: Path) -> None:
    prov = get_default_provider()
    _, pub_der = prov.generate_signing_keypair()
    pub_file = tmp_path / "pub.spki.der"
    pub_file.write_bytes(pub_der)

    trust_file = tmp_path / "pack_publishers.json"
    trust_file.write_text(json.dumps({"publishers": []}) + "\n", encoding="utf-8")
    os.chmod(trust_file, 0o600)
    orig_inode = os.stat(trust_file).st_ino

    # Reject core-domain prefix [1003]
    with pytest.raises(CapabilityDeniedException):
        pack_seal.cli_main([
            "trust", "add",
            "--publisher-id", "acme",
            "--key-id", "k1",
            "--pub-file", str(pub_file),
            "--prefix", "system.",
            "--not-after", "2099-01-01T00:00:00Z",
            "--trust-file", str(trust_file),
        ])

    # Add valid publisher and verify inode preserved + mode 0600
    pack_seal.cli_main([
        "trust", "add",
        "--publisher-id", "acme",
        "--key-id", "k1",
        "--pub-file", str(pub_file),
        "--prefix", "acme.",
        "--not-after", "2099-01-01T00:00:00Z",
        "--trust-file", str(trust_file),
    ])
    st_after_add = os.stat(trust_file)
    assert st_after_add.st_ino == orig_inode
    assert stat.S_IMODE(st_after_add.st_mode) == 0o600

    # Duplicate rejected [1004]
    with pytest.raises(InvalidParamsError):
        pack_seal.cli_main([
            "trust", "add",
            "--publisher-id", "acme",
            "--key-id", "k1",
            "--pub-file", str(pub_file),
            "--prefix", "acme.",
            "--not-after", "2099-01-01T00:00:00Z",
            "--trust-file", str(trust_file),
        ])

    info = pack_seal.inspect_publisher_trust_store(trust_file)
    assert info["publisher_count"] == 1 and info["active_count"] == 1
    assert info["publishers"][0]["status"] == "active"
    assert ":" in info["publishers"][0]["spki_fingerprint"]

    # Revoke preserves inode and marks key revoked
    pack_seal.cli_main([
        "trust", "revoke",
        "--publisher-id", "acme",
        "--key-id", "k1",
        "--trust-file", str(trust_file),
    ])
    assert os.stat(trust_file).st_ino == orig_inode
    info2 = pack_seal.inspect_publisher_trust_store(trust_file)
    assert info2["active_count"] == 0
    assert info2["publishers"][0]["status"] == "revoked"
