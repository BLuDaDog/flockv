# SPDX-License-Identifier: Apache-2.0
"""Batch 16B — Commercial Pack Licensing Client, Two-Key Trust, FLK1 Leases, & Nav Order tests."""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import os
import stat
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from sdk import pack_seal
from sdk.crypto_pqc import CTX_PACK_MANIFEST_V1, SUITE_MLDSA87, get_default_provider
from sdk.exceptions import CapabilityDeniedException, DriverError, InvalidParamsError, SealedPackIntegrityError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

ROOT = Path(__file__).resolve().parent.parent
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or "/tmp/flockvsbx_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")


def _write_in_place(path: Path, raw: bytes) -> None:
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.lseek(fd, 0, os.SEEK_SET)
        written = 0
        while written < len(raw):
            written += os.write(fd, raw[written:])
        os.ftruncate(fd, len(raw))
        os.fsync(fd)
    finally:
        os.close(fd)


def _uds_call(sock: str, action: str, params: dict) -> dict:
    async def _run() -> dict:
        cli = UdsClient(sock, timeout=45.0)
        try:
            return await cli.call(action, params)
        finally:
            await cli.close()

    return asyncio.run(_run())


def _trigger_wf(tag: str, context: dict, *, role: str = "admin", principal_id: str = "principal_operator") -> dict:
    return _uds_call(
        WF_SOCK,
        "trigger_run",
        {
            "tag_or_id": tag,
            "context": context,
            "caller": "uds",
            "principal_id": principal_id,
            "role": role,
            "sync": True,
        },
    )


def _utc(offset_days: float) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0) + datetime.timedelta(days=offset_days)
    return dt.isoformat().replace("+00:00", "Z")


def _make_sample_bundle(dom: str, *, with_report: bool = True) -> dict:
    nodes = [
        {
            "class_path": dom,
            "parent_class_path": "$INSTANCE",
            "node_id": f"dom_{dom}",
            "kind": "domain",
            "domain": dom,
            "tier": "system",
            "title": "Smoke 16B Licensed",
            "description": "Synthetic licensed pack for Batch 16B tests.",
            "owner_principal_id": "principal_operator",
            "enabled": True,
            "is_locked": True,
            "allowed_surfaces": [],
            "input_schema": {},
            "output_schema": {},
            "data": {},
        },
        {
            "class_path": f"{dom}.do_work",
            "parent_class_path": dom,
            "node_id": f"wf_{dom}_do_work",
            "kind": "workflow",
            "domain": dom,
            "tier": "primitive",
            "title": "Operational Work",
            "description": "Operational workflow blocked when license missing or expired.",
            "owner_principal_id": "principal_operator",
            "enabled": True,
            "is_locked": True,
            "allowed_surfaces": ["uds", "http", "edge"],
            "input_schema": {},
            "output_schema": {},
            "data": {
                "tag": "do_work",
                "workflow_id": f"wf_{dom}_do_work",
                "ai_invokable": False,
                "default_role": "admin",
                "event_channel": "",
                "cron_expression": "",
                "steps": [
                    {
                        "id": "ok",
                        "type": "transform",
                        "mapping": {"status": "worked"},
                        "depends_on": [],
                        "output_key": "result",
                    }
                ],
            },
        },
        {
            "class_path": f"{dom}.readonly_ping",
            "parent_class_path": dom,
            "node_id": f"wf_{dom}_readonly_ping",
            "kind": "workflow",
            "domain": dom,
            "tier": "primitive",
            "title": "Read-Only Ping",
            "description": "Read-only exempted workflow.",
            "owner_principal_id": "principal_operator",
            "enabled": True,
            "is_locked": True,
            "allowed_surfaces": ["uds", "http", "edge"],
            "input_schema": {},
            "output_schema": {},
            "data": {
                "tag": "readonly_ping",
                "workflow_id": f"wf_{dom}_readonly_ping",
                "ai_invokable": False,
                "default_role": "admin",
                "event_channel": "",
                "cron_expression": "",
                "steps": [
                    {
                        "id": "ok",
                        "type": "transform",
                        "mapping": {"status": "readonly_ok"},
                        "depends_on": [],
                        "output_key": "result",
                    }
                ],
            },
        },
    ]
    if with_report:
        nodes.extend([
            {
                "class_path": f"{dom}.report_data",
                "parent_class_path": dom,
                "node_id": f"wf_{dom}_report_data",
                "kind": "workflow",
                "domain": dom,
                "tier": "primitive",
                "title": "Report Data",
                "description": "Backing data workflow for report node.",
                "owner_principal_id": "principal_operator",
                "enabled": True,
                "is_locked": True,
                "allowed_surfaces": ["uds", "http", "edge"],
                "input_schema": {},
                "output_schema": {},
                "data": {
                    "tag": "report_data",
                    "workflow_id": f"wf_{dom}_report_data",
                    "ai_invokable": False,
                    "default_role": "admin",
                    "event_channel": "",
                    "cron_expression": "",
                    "steps": [
                        {
                            "id": "ok",
                            "type": "transform",
                            "mapping": {"status": "report_ok"},
                            "depends_on": [],
                            "output_key": "result",
                        }
                    ],
                },
            },
            {
                "class_path": f"{dom}.summary_report",
                "parent_class_path": dom,
                "node_id": f"rep_{dom}_summary",
                "kind": "report",
                "domain": dom,
                "tier": "system",
                "title": "Summary Report",
                "description": "Read-only historical report.",
                "owner_principal_id": "principal_operator",
                "enabled": True,
                "is_locked": True,
                "allowed_surfaces": [],
                "input_schema": {},
                "output_schema": {},
                "data": {"data_workflow": f"{dom}.report_data", "panels": []},
            },
        ])
    return {
        "bundle_version": "2.0",
        "scope_mode": "domains",
        "domains": [dom],
        "include_settings": False,
        "counts": {"nodes": len(nodes), "settings": 0, "modes": 0, "workpools": 0, "engines": 0, "profiles": 0, "seed_skills": 0, "auth_providers": 0},
        "nodes": nodes,
        "settings": [],
        "modes": [],
        "workpools": [],
        "engines": [],
        "profiles": [],
        "seed_skills": [],
        "auth_providers": [],
    }


def test_pinned_publishers_empty_and_two_key_split(tmp_path: Path):
    pinned_path = ROOT / "sdk" / "pinned_publishers.json"
    assert pinned_path.is_file()
    raw_pinned = pinned_path.read_text(encoding="utf-8")
    pinned_json = json.loads(raw_pinned)
    assert isinstance(pinned_json.get("publishers"), list)
    for forbidden in ("private_key", "PRIVATE KEY", "nsec"):
        assert forbidden not in raw_pinned, f"Forbidden secret marker {forbidden!r} in pinned_publishers.json"
    for entry in pinned_json["publishers"]:
        assert isinstance(entry, dict)
        assert isinstance(entry.get("publisher_id"), str) and entry["publisher_id"].strip()
        assert isinstance(entry.get("key_id"), str) and entry["key_id"].strip()
        assert entry.get("suite") == SUITE_MLDSA87
        assert entry.get("key_usage") in ("pack_seal", "license_lease")
        spki_b64 = entry.get("public_key_spki_b64")
        assert isinstance(spki_b64, str) and spki_b64.strip()
        assert len(base64.b64decode(spki_b64, validate=True)) > 0
        prefixes = entry.get("allowed_prefixes")
        assert isinstance(prefixes, list) and len(prefixes) > 0 and all(isinstance(p, str) and p.strip() for p in prefixes)
        assert isinstance(entry.get("not_after"), str) and entry["not_after"].strip()
        assert isinstance(entry.get("revoked"), bool)

    prov = get_default_provider()
    seal_priv, seal_pub = prov.generate_signing_keypair()
    lic_priv, lic_pub = prov.generate_signing_keypair()
    inst_id = "flk_inst_0123456789abcdef01234567"

    trust_path = tmp_path / "pack_publishers.json"
    trust_data = {
        "publishers": [
            {
                "publisher_id": "acme",
                "key_id": "legacy-seal",
                "suite": SUITE_MLDSA87,
                # No key_usage -> defaults strictly to pack_seal
                "public_key_spki_b64": base64.b64encode(seal_pub).decode("ascii"),
                "allowed_prefixes": ["acme."],
                "not_after": _utc(365),
                "revoked": False,
            },
            {
                "publisher_id": "acme",
                "key_id": "lic-1",
                "suite": SUITE_MLDSA87,
                "key_usage": "license_lease",
                "public_key_spki_b64": base64.b64encode(lic_pub).decode("ascii"),
                "allowed_prefixes": ["acme."],
                "not_after": _utc(365),
                "revoked": False,
            },
        ]
    }
    trust_path.write_text(json.dumps(trust_data, indent=2), encoding="utf-8")

    # 1. license_lease key MUST fail manifest sealing verification
    bundle_bad_key = pack_seal.seal_bundle(
        _make_sample_bundle("acme", with_report=False),
        pack_id="acme",
        publisher_id="acme",
        key_id="lic-1",
        pack_version="1.0.0",
        pack_seq=1,
        private_key_pkcs8_der=lic_priv,
    )
    with pytest.raises(CapabilityDeniedException, match="license_lease"):
        pack_seal.verify_sealed_bundle(bundle_bad_key, trust_file_path=trust_path, use_cache=False)

    # 2. pack_seal key (including missing key_usage) MUST fail license lease verification
    bad_lease = pack_seal.mint_license_lease(
        license_id="lic_bad1",
        pack_id="acme",
        publisher_id="acme",
        key_id="legacy-seal",
        instance_id=inst_id,
        customer="Bad Corp",
        tier="enterprise",
        expires_at=_utc(30),
        lease_valid_until=_utc(30),
        grace_days=14,
        private_key_pkcs8_der=seal_priv,
    )["lease_token"]
    with pytest.raises(CapabilityDeniedException, match="pack_seal"):
        pack_seal.verify_license_lease(
            bad_lease,
            expected_pack_id="acme",
            expected_publisher_id="acme",
            expected_instance_id=inst_id,
            trust_file_path=trust_path,
        )

    # 3. Context separation: signing payload under CTX_PACK_MANIFEST_V1 fails verify_license_lease
    good_res = pack_seal.mint_license_lease(
        license_id="lic_good1",
        pack_id="acme",
        publisher_id="acme",
        key_id="lic-1",
        instance_id=inst_id,
        customer="Acme Corp",
        tier="enterprise",
        expires_at=_utc(30),
        lease_valid_until=_utc(15),
        grace_days=14,
        seats=25,
        features=["audit", "sso"],
        private_key_pkcs8_der=lic_priv,
    )
    canon = pack_seal.jcs_canonicalize(good_res["payload"]).encode("utf-8")
    wrong_ctx_sig = prov.sign_mldsa87(lic_priv, canon, context=CTX_PACK_MANIFEST_V1)
    wrong_ctx_tok = f"FLK1.{pack_seal._b64url_encode(canon)}.{pack_seal._b64url_encode(wrong_ctx_sig)}"
    with pytest.raises(SealedPackIntegrityError, match="Invalid ML-DSA-87 signature"):
        pack_seal.verify_license_lease(wrong_ctx_tok, trust_file_path=trust_path)

    # 4. Entitlement state transitions: active -> grace_amber -> grace_red -> expired
    ver = pack_seal.verify_license_lease(
        good_res["lease_token"],
        expected_pack_id="acme",
        expected_publisher_id="acme",
        expected_instance_id=inst_id,
        trust_file_path=trust_path,
    )
    assert ver["entitlement"]["state"] == "active"
    lvu_dt = pack_seal._parse_utc_iso(good_res["payload"]["lease_valid_until"], field_name="lease_valid_until")
    assert pack_seal.evaluate_lease_entitlement(ver["payload"], now_utc=lvu_dt + datetime.timedelta(days=2))["state"] == "grace_amber"
    assert pack_seal.evaluate_lease_entitlement(ver["payload"], now_utc=lvu_dt + datetime.timedelta(days=10))["state"] == "grace_red"
    assert pack_seal.evaluate_lease_entitlement(ver["payload"], now_utc=lvu_dt + datetime.timedelta(days=15))["state"] == "expired"

    # 5. Binding mismatch rejected
    with pytest.raises(CapabilityDeniedException, match="instance_id"):
        pack_seal.verify_license_lease(
            good_res["lease_token"],
            expected_instance_id="flk_inst_ffffffffffffffffffffffff",
            trust_file_path=trust_path,
        )

    # 6. Pinned merge + local revocation override + explicit trust_file_path isolation
    fake_pinned = tmp_path / "pinned.json"
    fake_pinned.write_text(
        json.dumps({"publishers": [trust_data["publishers"][1]]}),
        encoding="utf-8",
    )
    empty_local = tmp_path / "local_empty.json"
    empty_local.write_text('{"publishers": []}', encoding="utf-8")
    with patch.object(pack_seal, "PINNED_PUBLISHERS_PATH", fake_pinned):
        with patch.object(pack_seal, "resolve_pack_publishers_path", return_value=empty_local):
            insp = pack_seal.inspect_publisher_trust_store()
            assert insp["pinned_count"] == 1
            assert insp["publishers"][0]["source"] == "pinned"
            # Explicit trust_file_path stays isolated (include_pinned=False)
            insp_iso = pack_seal.inspect_publisher_trust_store(trust_file_path=empty_local)
            assert insp_iso["publisher_count"] == 0
            # Local revocation overrides pinned key
            revoked_entry = dict(trust_data["publishers"][1])
            revoked_entry["revoked"] = True
            empty_local.write_text(json.dumps({"publishers": [revoked_entry]}), encoding="utf-8")
            insp_rev = pack_seal.inspect_publisher_trust_store()
            assert insp_rev["publishers"][0]["status"] == "revoked"
            assert insp_rev["publishers"][0]["source"] == "local_override"

    # 7. AES-256-GCM license_key encryption with pack_id AAD binding
    master = os.urandom(64)
    enc = pack_seal.encrypt_license_key("KEY-SECRET-123", pack_id="acme", master_key_bytes=master)
    assert enc.startswith("gcm1:")
    assert "KEY-SECRET-123" not in enc
    assert pack_seal.decrypt_license_key(enc, pack_id="acme", master_key_bytes=master) == "KEY-SECRET-123"
    with pytest.raises(SealedPackIntegrityError):
        pack_seal.decrypt_license_key(enc, pack_id="other_pack", master_key_bytes=master)


def test_license_cli_mint_verify_inspect_list(tmp_path: Path, capsys):
    prov = get_default_provider()
    lic_priv, lic_pub = prov.generate_signing_keypair()
    key_path = tmp_path / "lic_priv.der"
    pub_path = tmp_path / "lic_pub.der"
    key_path.write_bytes(lic_priv)
    pub_path.write_bytes(lic_pub)
    trust_path = tmp_path / "trust.json"
    ledger_path = tmp_path / "issued_licenses.jsonl"
    out_tok = tmp_path / "customer.flk"
    inst_id = "flk_inst_1234567890abcdef12345678"

    pack_seal.cli_main([
        "trust", "add",
        "--publisher-id", "acme",
        "--key-id", "lic-cli",
        "--pub-file", str(pub_path),
        "--prefix", "acme.",
        "--not-after", _utc(365),
        "--key-usage", "license_lease",
        "--trust-file", str(trust_path),
    ])
    capsys.readouterr()

    pack_seal.license_cli_main([
        "mint",
        "--license-id", "lic_cli_01",
        "--pack-id", "acme",
        "--publisher-id", "acme",
        "--key-id", "lic-cli",
        "--instance-id", inst_id,
        "--customer", "Contoso",
        "--tier", "enterprise",
        "--expires-days", "20",
        "--lease-days", "15",
        "--grace-days", "14",
        "--key", str(key_path),
        "--ledger", str(ledger_path),
        "--out", str(out_tok),
    ])
    tok = capsys.readouterr().out.strip()
    assert tok.startswith("FLK1.")
    assert stat.S_IMODE(ledger_path.stat().st_mode) == 0o600

    pack_seal.license_cli_main([
        "verify", "--lease", f"@{out_tok}", "--pack-id", "acme",
        "--instance-id", inst_id, "--trust-file", str(trust_path), "--json",
    ])
    ver_out = json.loads(capsys.readouterr().out)
    assert ver_out["entitlement"]["state"] == "active"

    pack_seal.license_cli_main(["inspect", "--lease", str(out_tok), "--json"])
    ins_out = json.loads(capsys.readouterr().out)
    assert ins_out["payload"]["customer"] == "Contoso"

    pack_seal.license_cli_main(["list", "--ledger", str(ledger_path), "--expiring", "30d", "--customer", "contoso", "--json"])
    ls_out = json.loads(capsys.readouterr().out)
    assert ls_out["count"] == 1
    assert ls_out["licenses"][0]["license_id"] == "lic_cli_01"


@pytest.mark.skipif(not os.path.exists(WF_SOCK), reason="sandbox workflow.sock not present")
def test_live_pack_licensing_e2e_and_nav_order():
    trust_path = ROOT / "secrets" / "pack_publishers.json"
    inst_path = ROOT / "secrets" / "instance_id"
    assert inst_path.is_file()
    host_inst_id = inst_path.read_text(encoding="utf-8").strip()
    assert pack_seal._INSTANCE_ID_RE.fullmatch(host_inst_id)

    orig_trust_bytes = trust_path.read_bytes()
    orig_inode = trust_path.stat().st_ino
    dom = "smoke16b_lic"
    prov = get_default_provider()
    seal_priv, seal_pub = prov.generate_signing_keypair()
    lic_priv, lic_pub = prov.generate_signing_keypair()

    try:
        # 1. Verify status returns live instance_id, refresh is air-gap noop, non-admin denied
        st_res = _trigger_wf("system.license.status", {})
        st_out = st_res["data"]["output"]["result"]
        assert st_out["instance_id"] == host_inst_id

        rf_res = _trigger_wf("system.license.refresh", {})
        rf_out = rf_res["data"]["output"]["result"]
        assert rf_out["status"] == "noop"
        assert rf_out["network_calls"] == 0

        with pytest.raises(CapabilityDeniedException, match="1003"):
            _trigger_wf("system.license.status", {}, role="member", principal_id="ident_edge_82fb8096")

        # 2. Trust synthetic publisher keys in-place (preserving :ro bind mount inode)
        cur_trust = json.loads(orig_trust_bytes.decode("utf-8"))
        cur_trust["publishers"].extend([
            {
                "publisher_id": "pub_smoke16b",
                "key_id": "seal-1",
                "suite": SUITE_MLDSA87,
                "key_usage": "pack_seal",
                "public_key_spki_b64": base64.b64encode(seal_pub).decode("ascii"),
                "allowed_prefixes": [f"{dom}."],
                "not_after": _utc(365),
                "revoked": False,
            },
            {
                "publisher_id": "pub_smoke16b",
                "key_id": "lic-1",
                "suite": SUITE_MLDSA87,
                "key_usage": "license_lease",
                "public_key_spki_b64": base64.b64encode(lic_pub).decode("ascii"),
                "allowed_prefixes": [f"{dom}."],
                "not_after": _utc(365),
                "revoked": False,
            },
        ])
        _write_in_place(trust_path, (json.dumps(cur_trust, indent=2) + "\n").encode("utf-8"))
        assert trust_path.stat().st_ino == orig_inode

        # 3. Seal & install smoke16b_lic requiring license with read_only_workflows & report
        sealed = pack_seal.seal_bundle(
            _make_sample_bundle(dom, with_report=True),
            pack_id=dom,
            publisher_id="pub_smoke16b",
            key_id="seal-1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=seal_priv,
            requires_license=True,
            license_server_url="https://lic.example.com/v1/lease",
            read_only_workflows=[f"{dom}.readonly_ping"],
        )
        imp_res = _trigger_wf("system.package.import_bundle", {"bundle": sealed, "import_mode": "merge", "dry_run": False})
        assert imp_res["data"]["status"] == "completed", imp_res

        # 4. Missing license: operational fails [1003], read_only_workflows & report data_workflow succeed!
        try:
            op_miss = _trigger_wf(f"{dom}.do_work", {})
            assert op_miss["data"]["status"] == "failed" or op_miss.get("status") == "error"
            assert "1003" in str(op_miss)
        except CapabilityDeniedException as exc:
            assert "1003" in str(exc)

        ro_miss = _trigger_wf(f"{dom}.readonly_ping", {})
        assert ro_miss["data"]["status"] == "completed", ro_miss
        rep_miss = _trigger_wf(f"{dom}.report_data", {})
        assert rep_miss["data"]["status"] == "completed", rep_miss

        # 5. Offline activate active lease -> operational succeeds
        active_tok = pack_seal.mint_license_lease(
            license_id="lic_16b_active",
            pack_id=dom,
            publisher_id="pub_smoke16b",
            key_id="lic-1",
            instance_id=host_inst_id,
            customer="Sandbox Co",
            tier="pro",
            expires_at=_utc(30),
            lease_valid_until=_utc(30),
            grace_days=14,
            private_key_pkcs8_der=lic_priv,
        )["lease_token"]
        act_res = _trigger_wf("system.license.activate", {"pack_id": dom, "mode": "offline", "lease_token": active_tok})
        assert act_res["data"]["status"] == "completed", act_res
        assert act_res["data"]["output"]["result"]["state"] == "active"

        op_ok = _trigger_wf(f"{dom}.do_work", {})
        assert op_ok["data"]["status"] == "completed", op_ok

        # 6. Verify grace_amber (issued 3d ago, valid 1d -> 2d into 14d grace -> 12d left) & grace_red (10d into grace -> 4d left)
        amber_tok = pack_seal.mint_license_lease(
            license_id="lic_16b_amber",
            pack_id=dom,
            publisher_id="pub_smoke16b",
            key_id="lic-1",
            instance_id=host_inst_id,
            customer="Sandbox Co",
            tier="pro",
            issued_at=_utc(-5),
            expires_at=_utc(20),
            lease_valid_until=_utc(-2),
            grace_days=14,
            private_key_pkcs8_der=lic_priv,
        )["lease_token"]
        amber_res = _trigger_wf("system.license.activate", {"pack_id": dom, "mode": "offline", "lease_token": amber_tok})
        assert amber_res["data"]["output"]["result"]["state"] == "grace_amber"
        assert _trigger_wf(f"{dom}.do_work", {})["data"]["status"] == "completed"

        red_tok = pack_seal.mint_license_lease(
            license_id="lic_16b_red",
            pack_id=dom,
            publisher_id="pub_smoke16b",
            key_id="lic-1",
            instance_id=host_inst_id,
            customer="Sandbox Co",
            tier="pro",
            issued_at=_utc(-15),
            expires_at=_utc(20),
            lease_valid_until=_utc(-10),
            grace_days=14,
            private_key_pkcs8_der=lic_priv,
        )["lease_token"]
        red_res = _trigger_wf("system.license.activate", {"pack_id": dom, "mode": "offline", "lease_token": red_tok})
        assert red_res["data"]["output"]["result"]["state"] == "grace_red"
        assert _trigger_wf(f"{dom}.do_work", {})["data"]["status"] == "completed"

        # 7. Expired lease rejected by activate AND blocks operational via driver enforcement
        exp_tok = pack_seal.mint_license_lease(
            license_id="lic_16b_exp",
            pack_id=dom,
            publisher_id="pub_smoke16b",
            key_id="lic-1",
            instance_id=host_inst_id,
            customer="Sandbox Co",
            tier="pro",
            issued_at=_utc(-30),
            expires_at=_utc(-20),
            lease_valid_until=_utc(-20),
            grace_days=14,
            private_key_pkcs8_der=lic_priv,
        )["lease_token"]
        try:
            exp_act = _trigger_wf("system.license.activate", {"pack_id": dom, "mode": "offline", "lease_token": exp_tok})
            assert exp_act["data"]["status"] == "failed"
            assert "1003" in str(exp_act["data"].get("error", ""))
        except CapabilityDeniedException as exc:
            assert "1003" in str(exc)

        # 8. In-process DagEngineDriver test: expired lease enforcement + online activate/refresh retention + SSRF guard
        async def _inproc() -> None:
            drv = DagEngineDriver(db_socket_path=DB_SOCK, state_url="redis://127.0.0.1:6379/0")
            # SSRF guard
            for bad_url in ("http://lic.example.com/v1", "https://127.0.0.1/v1", "https://169.254.169.254/v1"):
                with pytest.raises(Exception, match="2000|non-global|https"):
                    await drv._post_license_server(bad_url, {"pack_id": dom})

            # Online activate via mocked HTTPS fetcher
            calls = []
            async def _fake_ok(url, payload, _timeout):
                calls.append((url, payload))
                return {"lease_token": active_tok}

            drv._license_http_fetcher = _fake_ok
            admin_p = {"principal_id": "principal_operator", "role_id": "admin"}
            on_res = await drv.license_activate(
                pack_id=dom,
                mode="online",
                license_key="SECRET-ONLINE-KEY-XYZ",
                _t1_authorized=True,
                _caller_principal=admin_p,
            )
            assert on_res["status"] == "activated"
            assert len(calls) == 1
            rows = await drv._query_database_rows(
                "SELECT license_key_enc FROM public.pack_licenses WHERE pack_id = $1::text;", [dom]
            )
            assert rows[0]["license_key_enc"].startswith("gcm1:")
            assert "SECRET-ONLINE-KEY-XYZ" not in rows[0]["license_key_enc"]

            # Transient refresh failure preserves existing lease & records last_refresh_error
            async def _fake_down(_url, _payload, _timeout):
                raise RuntimeError("simulated outage")

            drv._license_http_fetcher = _fake_down
            fail_rf = await drv.license_refresh(pack_id=dom, _t1_authorized=True, _caller_principal=admin_p)
            assert fail_rf["failed"] == 1
            assert fail_rf["results"][0]["preserved_existing_lease"] is True
            rows2 = await drv._query_database_rows(
                "SELECT lease_token, last_refresh_error FROM public.pack_licenses WHERE pack_id = $1::text;", [dom]
            )
            assert rows2[0]["lease_token"] == active_tok
            assert "simulated outage" in rows2[0]["last_refresh_error"]

            # Recovery refresh succeeds and clears last_refresh_error
            drv._license_http_fetcher = _fake_ok
            ok_rf = await drv.license_refresh(pack_id=dom, _t1_authorized=True, _caller_principal=admin_p)
            assert ok_rf["refreshed"] == 1
            rows3 = await drv._query_database_rows(
                "SELECT last_refresh_error FROM public.pack_licenses WHERE pack_id = $1::text;", [dom]
            )
            assert rows3[0]["last_refresh_error"] == ""

            # Simulate expired lease stored directly -> blocks operational, allows report & read_only_workflows
            await drv._execute_database_rows(
                "UPDATE public.pack_licenses SET lease_token = $2::text WHERE pack_id = $1::text RETURNING pack_id;",
                [dom, exp_tok],
            )
            drv._invalidate_license_cache(dom)
            seal_ctx = await drv._verify_runtime_pack_seal(f"{dom}.do_work", actor_pid="principal_operator")
            with pytest.raises(CapabilityDeniedException, match="expired"):
                await drv._enforce_pack_license(seal_ctx, f"{dom}.do_work")
            await drv._enforce_pack_license(seal_ctx, f"{dom}.readonly_ping")
            await drv._enforce_pack_license(seal_ctx, f"{dom}.report_data")

        asyncio.run(_inproc())

        # 9. Audit ledger must not contain plaintext license_key
        aud_chk = subprocess.check_output(
            ["docker", "exec", "flockvsbx_postgres", "psql", "-U", "flock", "-d", "flock", "-At", "-c",
             "SELECT count(*) FROM public.audit_ledger WHERE resource = 'smoke16b_lic' AND payload::text LIKE '%SECRET-ONLINE-KEY-XYZ%';"],
            text=True,
        ).strip()
        assert aud_chk == "0"

        # 10. Uninstall cleans pack_licenses atomically
        un_res = _trigger_wf("system.package.uninstall_pack", {"pack_id": dom})
        assert un_res["data"]["status"] == "completed", un_res
        un_out = un_res["data"]["output"]["result"]
        assert int(un_out.get("deleted_license_count") or 0) == 1

        # 11. Verify sidebar nav order & Pack Manager rename in Postgres
        nav_raw = subprocess.check_output(
            ["docker", "exec", "flockvsbx_postgres", "psql", "-U", "flock", "-d", "flock", "-At", "-c",
             "SELECT data->'nav'->>'section' || '|' || (data->'nav'->>'page_order') || '|' || (data->'nav'->>'page_label') "
             "FROM public.catalog_nodes WHERE kind='ui_module' AND data->'nav'->>'role'='primary' "
             "AND (data->'nav'->>'section' IN ('knowledge','automation') OR class_path='ui.system.package_manager') "
             "ORDER BY data->'nav'->>'section', (data->'nav'->>'page_order')::int;"],
            text=True,
        ).strip().splitlines()
        assert "administration|20|Pack Manager" in nav_raw
        assert [x.split("|")[2] for x in nav_raw if x.startswith("knowledge|")] == [
            "Catalog Browser", "Data Explorer", "Reports"
        ]
        assert [x.split("|")[2] for x in nav_raw if x.startswith("automation|")] == [
            "Workflow Studio", "Run History", "SDLC Studio", "Approvals"
        ]
    finally:
        try:
            _trigger_wf("system.package.uninstall_pack", {"pack_id": dom})
        except Exception:
            pass
        subprocess.run(
            ["docker", "exec", "flockvsbx_postgres", "psql", "-U", "flock", "-d", "flock", "-c",
             f"DELETE FROM public.pack_licenses WHERE pack_id = '{dom}';"],
            capture_output=True,
        )
        _write_in_place(trust_path, orig_trust_bytes)
        pack_seal.clear_manifest_verify_cache()


def test_license_server_bounded_chunked_body_reader() -> None:
    """v0.15.5: multi-chunk ~7 KB ML-DSA-87 FLK1 gateway envelope reassembles cleanly; >64 KiB fails closed."""
    prov = get_default_provider()
    lic_priv, _ = prov.generate_signing_keypair()
    lease_tok = pack_seal.mint_license_lease(
        license_id="lic_chunked_test",
        pack_id="triage",
        publisher_id="pub_triage",
        key_id="lic-1",
        instance_id="flk_inst_0123456789abcdef01234567",
        customer="Chunked TLS Test Corp",
        tier="enterprise",
        expires_at=_utc(365),
        lease_valid_until=_utc(7),
        grace_days=14,
        private_key_pkcs8_der=lic_priv,
    )["lease_token"]

    envelope = {
        "status": "ok",
        "http_status": 200,
        "run_id": "run_chunked_test",
        "result": {
            "license_id": "lic_chunked_test",
            "pack_id": "triage",
            "lease_token": lease_tok,
        },
    }
    payload_bytes = json.dumps(envelope).encode("utf-8")
    assert len(payload_bytes) > 6000, f"Expected >6000-byte ML-DSA-87 envelope, got {len(payload_bytes)}"

    class _ChunkedStream:
        def __init__(self, data: bytes, max_chunk: int = 512) -> None:
            self._data = data
            self._pos = 0
            self._max_chunk = max_chunk

        async def read(self, n: int = -1) -> bytes:
            if self._pos >= len(self._data):
                return b""
            limit = self._max_chunk if n < 0 else min(self._max_chunk, n)
            chunk = self._data[self._pos : self._pos + limit]
            self._pos += len(chunk)
            return chunk

    async def _run() -> None:
        raw = await DagEngineDriver._read_bounded_http_body(
            _ChunkedStream(payload_bytes, max_chunk=512),
            max_bytes=65536,
            chunk_size=8192,
        )
        assert raw == payload_bytes
        parsed = json.loads(raw.decode("utf-8"))
        assert DagEngineDriver._extract_lease_token_from_response(parsed) == lease_tok

        # Exact cap boundary succeeds
        exact = await DagEngineDriver._read_bounded_http_body(
            _ChunkedStream(b"y" * 65536, max_chunk=512),
            max_bytes=65536,
            chunk_size=8192,
        )
        assert len(exact) == 65536

        # Oversized stream (> 65536 bytes) fails closed
        with pytest.raises(DriverError, match="1004|exceeded"):
            await DagEngineDriver._read_bounded_http_body(
                _ChunkedStream(b"x" * 65537, max_chunk=512),
                max_bytes=65536,
                chunk_size=8192,
            )

    asyncio.run(_run())
