#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 9A Verification Suite: NSA CNSA 2.0 PQC SDK, Caddy PQ-Hybrid TLS Profiles & Tamper-Evident Commercial Pack Sealing."""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import uuid

import pytest
import redis

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import release_deploy
from sdk import crypto_pqc
from sdk import pack_seal
from sdk.exceptions import (
    CapabilityDeniedException,
    FlockError,
    InvalidParamsError,
    SealedPackIntegrityError,
    TaskExecutionError,
)
from sdk.ipc.client import UdsClient
from substrate.ekv.drivers.ekv_auth import resolve_ekv_connection_kwargs

INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
PORT_OFFSET = int(os.environ.get("FLOCK_PORT_OFFSET") or "10000")
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or f"/tmp/{INSTANCE}_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")
TRUST_PATH = REPO_ROOT / "secrets" / "pack_publishers.json"
EKV_HOST_URL = f"redis://127.0.0.1:{6379 + PORT_OFFSET}/0"

if not os.environ.get("FLOCK_EKV_SOVEREIGN_FILE"):
    sov_file = REPO_ROOT / "secrets" / "ekv_sovereign.env"
    if sov_file.is_file():
        os.environ["FLOCK_EKV_SOVEREIGN_FILE"] = str(sov_file)


async def _db_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cli = UdsClient(DB_SOCK, timeout=15.0)
    try:
        res = await cli.call("query", {"query": sql, "params": params or []})
        return list(res.get("data") or [])
    finally:
        await cli.close()


async def _db_exec(sql: str, params: list[Any] | None = None) -> None:
    cli = UdsClient(DB_SOCK, timeout=15.0)
    try:
        await cli.call("execute", {"query": sql, "params": params or []})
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
        res = await cli.call(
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
                    "display_name": f"Test {role_id}",
                },
                "sync": True,
            },
        )
    finally:
        await cli.close()

    if not isinstance(res, dict) or res.get("status") != "ok":
        raise FlockError(f"Workflow {tag_or_id} IPC failure: {res}")
    data = res.get("data") if isinstance(res.get("data"), dict) else res
    if data.get("status") != "completed":
        err_msg = str(data.get("error") or data)
        if "[1005]" in err_msg:
            raise SealedPackIntegrityError(err_msg)
        if "[1003]" in err_msg or "[2000]" in err_msg:
            raise CapabilityDeniedException(err_msg)
        raise FlockError(err_msg)
    out = data.get("output")
    if isinstance(out, dict) and "result" in out:
        return out["result"]
    return out


def _get_principal_for_role(role: str) -> str:
    rows = _db_q(
        "SELECT node_id FROM public.catalog_nodes "
        "WHERE kind = 'user' AND COALESCE(NULLIF(data->>'role', ''), NULLIF(data->>'role_id', '')) = $1::text "
        "AND class_path <> 'identity.user.b9a_keep' "
        "ORDER BY class_path LIMIT 1;",
        [role],
    )
    if rows and rows[0].get("node_id"):
        return str(rows[0]["node_id"])
    return "principal_operator" if role == "admin" else f"b9a_{role}_fallback"


def _db_q(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    return asyncio.run(_db_query(sql, params))


def _db_x(sql: str, params: list[Any] | None = None) -> None:
    asyncio.run(_db_exec(sql, params))


def _resolve_owner_dsn() -> str:
    import socket as _sock
    import urllib.parse as _urlparse
    from substrate.database.drivers.postgres_driver import PostgresDriver

    env_path = Path("/run/secrets/postgres.env")
    if not env_path.is_file():
        env_path = REPO_ROOT / "secrets" / "postgres.env"
    vals = PostgresDriver._parse_env_file(str(env_path))
    host = os.environ.get("FLOCK_DATABASE_HOST", "").strip()
    port = 5432
    if not host:
        try:
            with _sock.create_connection(("127.0.0.1", 5432 + PORT_OFFSET), timeout=0.5):
                host = "127.0.0.1"
                port = 5432 + PORT_OFFSET
        except OSError:
            host = f"{INSTANCE}_postgres"
            port = 5432
    elif host in ("127.0.0.1", "localhost", "::1"):
        port = 5432 + PORT_OFFSET
    return (
        f"postgresql://{_urlparse.quote(vals['POSTGRES_USER'], safe='')}:{_urlparse.quote(vals['POSTGRES_PASSWORD'], safe='')}"
        f"@{host}:{port}/{_urlparse.quote(vals['POSTGRES_DB'], safe='')}"
    )


async def _owner_db_exec_async(sql: str, params: list[Any] | None = None) -> None:
    import asyncpg as _asyncpg

    conn = await _asyncpg.connect(_resolve_owner_dsn())
    try:
        await conn.execute(sql, *(params or []))
    finally:
        await conn.close()


async def _owner_db_query_async(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    import asyncpg as _asyncpg

    conn = await _asyncpg.connect(_resolve_owner_dsn())
    try:
        rows = await conn.fetch(sql, *(params or []))
        return [dict(r) for r in rows]
    finally:
        await conn.close()


def _owner_db_x(sql: str, params: list[Any] | None = None) -> None:
    asyncio.run(_owner_db_exec_async(sql, params))


def _owner_db_q(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    return asyncio.run(_owner_db_query_async(sql, params))


def _run_wf(
    tag_or_id: str,
    context: dict[str, Any],
    *,
    principal_id: str = "principal_operator",
    role_id: str = "admin",
    caller: str = "http",
) -> dict[str, Any]:
    return asyncio.run(
        _trigger_wf(
            tag_or_id,
            context,
            principal_id=principal_id,
            role_id=role_id,
            caller=caller,
        )
    )


def _write_trust_store(publishers: list[dict[str, Any]]) -> None:
    TRUST_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(TRUST_PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        payload = (json.dumps({"publishers": publishers}, indent=2) + "\n").encode("utf-8")
        os.write(fd, payload)
    finally:
        os.close(fd)
    os.chmod(TRUST_PATH, 0o600)
    pack_seal.clear_manifest_verify_cache()


def _restore_trust_store(original_bytes: bytes) -> None:
    fd = os.open(str(TRUST_PATH), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, original_bytes)
    finally:
        os.close(fd)
    os.chmod(TRUST_PATH, 0o600)
    pack_seal.clear_manifest_verify_cache()


def _mk_wf_node(
    *,
    class_path: str,
    parent_class_path: str,
    node_id: str,
    domain: str,
    tag: str,
    title: str,
    steps: list[dict[str, Any]],
    is_locked: bool = True,
    is_template: bool = False,
) -> dict[str, Any]:
    return {
        "class_path": class_path,
        "parent_class_path": parent_class_path,
        "node_id": node_id,
        "kind": "workflow",
        "domain": domain,
        "tier": "primitive",
        "title": title,
        "description": title,
        "owner_principal_id": "system",
        "enabled": True,
        "is_locked": is_locked,
        "allowed_surfaces": ["uds", "http"],
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": True},
        "output_schema": {"type": "object"},
        "data": {
            "tag": tag,
            "tier": "primitive",
            "default_role": "member",
            "is_template": is_template,
            "tags": [domain, "test"],
            "steps": steps,
            "output_mapping": "{% set res = steps.ret.output %}{{ res | tojson }}",
        },
    }


def _cleanup_synthetic_b9a() -> None:
    _owner_db_x("DELETE FROM public.pack_installs WHERE pack_id LIKE 'b9apack%';")
    _owner_db_x("DELETE FROM public.mode_overrides WHERE target_class_path LIKE 'b9a%';")
    _owner_db_x(
        "DELETE FROM public.catalog_edges "
        "WHERE source_class_path LIKE 'b9a%' OR target_class_path LIKE 'b9a%';"
    )
    _owner_db_x("DELETE FROM public.catalog_revisions WHERE class_path LIKE 'b9a%';")
    _owner_db_x(
        "DELETE FROM public.audit_ledger "
        "WHERE (entry_id LIKE 'aud_pack_tamper_%' OR action = 'PACK_UNINSTALLED') "
        "  AND (payload::text LIKE '%b9apack%' OR resource LIKE 'b9a%');"
    )
    _owner_db_x(
        "DELETE FROM public.workflow_approvals "
        "WHERE action LIKE 'b9a.%' "
        "   OR run_id IN ("
        "     SELECT run_id FROM public.workflow_runs "
        "     WHERE workflow_id LIKE 'wf_b9a%' OR workflow_id LIKE 'b9a%' OR tag LIKE 'b9a%' "
        "        OR COALESCE(context_json->>'class_path', '') LIKE 'b9a%'"
        "   );"
    )
    _owner_db_x(
        "DELETE FROM public.workflow_runs "
        "WHERE workflow_id LIKE 'wf_b9a%' OR workflow_id LIKE 'b9a%' OR tag LIKE 'b9a%' "
        "   OR COALESCE(context_json->>'class_path', '') LIKE 'b9a%';"
    )
    _owner_db_x("DELETE FROM public.catalog_nodes WHERE class_path = 'identity.user.b9a_keep';")
    _owner_db_x("UPDATE public.catalog_nodes SET pack_seal = NULL, is_locked = false WHERE class_path LIKE 'b9a%';")
    # Delete children deepest-first so FK parent_class_path never blocks
    _owner_db_x(
        "DELETE FROM public.catalog_nodes WHERE class_path LIKE 'b9a%' "
        "AND class_path <> 'b9apack' AND class_path <> 'b9aunsealed';"
    )
    _owner_db_x("DELETE FROM public.catalog_nodes WHERE class_path IN ('b9apack', 'b9aunsealed');")


# ---------------------------------------------------------------------------
# 1. PQC SDK Verification (C4, ML-DSA-87, ML-KEM-1024, AES-256-GCM KAT, Tokens)
# ---------------------------------------------------------------------------

def test_c4_static_return_code_guard_and_monkeypatch() -> None:
    src = (REPO_ROOT / "sdk" / "crypto_pqc.py").read_text(encoding="utf-8")
    bad_hits = re.findall(r"\bif\s+(?:not\s+)?rc\b", src)
    assert bad_hits == [], f"C4 violation: bare truthy `rc` check found in sdk/crypto_pqc.py: {bad_hits}"

    prov = crypto_pqc.OpenSSL35PqcProvider()
    priv, pub = prov.generate_signing_keypair()
    msg = b"c4-negative-return-test"
    sig = prov.sign_mldsa87(priv, msg, context=crypto_pqc.CTX_PACK_MANIFEST_V1)
    assert prov.verify_mldsa87(pub, msg, sig, context=crypto_pqc.CTX_PACK_MANIFEST_V1) is True

    # Monkeypatch EVP_DigestVerify to return -1 (fatal OpenSSL internal error) and assert rejection
    orig_fn = prov._lib.EVP_DigestVerify
    try:
        prov._lib.EVP_DigestVerify = lambda *_args: -1
        assert prov.verify_mldsa87(pub, msg, sig, context=crypto_pqc.CTX_PACK_MANIFEST_V1) is False
        with pytest.raises(crypto_pqc.PqcVerificationError):
            prov._verify_mldsa87_strict(pub, msg, sig, context=crypto_pqc.CTX_PACK_MANIFEST_V1)
    finally:
        prov._lib.EVP_DigestVerify = orig_fn


def test_mldsa87_roundtrip_cross_context_openssl_and_thread_stress() -> None:
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    assert len(pub) == crypto_pqc.MLDSA87_SPKI_BYTES == 2614

    msg = b"flockv-cnsa2-mldsa87-manifest-payload"
    sig = prov.sign_mldsa87(priv, msg, context=crypto_pqc.CTX_PACK_MANIFEST_V1)
    assert len(sig) == crypto_pqc.MLDSA87_SIG_BYTES == 4627

    assert prov.verify_mldsa87(pub, msg, sig, context=crypto_pqc.CTX_PACK_MANIFEST_V1) is True
    assert prov.verify_mldsa87(pub, msg + b"!", sig, context=crypto_pqc.CTX_PACK_MANIFEST_V1) is False
    # Context separation across session/license/manifest domains
    assert prov.verify_mldsa87(pub, msg, sig, context=crypto_pqc.CTX_SESSION_V1) is False
    assert prov.verify_mldsa87(pub, msg, sig, context=crypto_pqc.CTX_LICENSE_V1) is False

    # Independent cross-check with OpenSSL 3.5 CLI (`openssl pkeyutl -verify`)
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        pub_der = tdp / "pub.der"
        msg_f = tdp / "msg.bin"
        sig_f = tdp / "sig.bin"
        pub_der.write_bytes(pub)
        msg_f.write_bytes(msg)
        sig_f.write_bytes(sig)
        proc = subprocess.run(
            [
                "openssl", "pkeyutl", "-verify",
                "-pubin", "-keyform", "DER", "-inkey", str(pub_der),
                "-rawin", "-in", str(msg_f),
                "-sigfile", str(sig_f),
                "-pkeyopt", f"context-string:{crypto_pqc.CTX_PACK_MANIFEST_V1.decode('ascii')}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"openssl pkeyutl -verify failed: {proc.stdout} {proc.stderr}"

    # 32-thread concurrent sign & verify stress test
    def _worker(idx: int) -> bool:
        m = f"thread-payload-{idx}-{uuid.uuid4().hex}".encode("utf-8")
        s = prov.sign_mldsa87(priv, m, context=crypto_pqc.CTX_SESSION_V1)
        return prov.verify_mldsa87(pub, m, s, context=crypto_pqc.CTX_SESSION_V1)

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(_worker, range(64)))
    assert all(results)


def test_mlkem1024_envelope_and_nist_aes_gcm_kat() -> None:
    prov = crypto_pqc.get_default_provider()

    # NIST SP 800-38D AES-256-GCM Test Case 14 (12-byte IV, 20-byte AAD, 60-byte PT)
    kat_key = bytes.fromhex("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308")
    kat_iv = bytes.fromhex("cafebabefacedbaddecaf888")
    kat_pt = bytes.fromhex(
        "d9313225f88406e5a55909c5aff5269a"
        "86a7a9531534f7da2e4c303d8a318a72"
        "1c3c0c95956809532fcf0e2449a6b525"
        "b16aedf5aa0de657ba637b39"
    )
    kat_aad = bytes.fromhex("feedfacedeadbeeffeedfacedeadbeefabaddad2")
    exp_ct = bytes.fromhex(
        "522dc1f099567d07f47f37a32a84427d"
        "643a8cdcbfe5c0c97598a2bd2555d1aa"
        "8cb08e48590dbb3da7b08b1056828838"
        "c5f61e6393ba7a0abcc9f662"
    )
    exp_tag = bytes.fromhex("76fc6ece0f4e1768cddf8853bb2d551b")

    ct, tag = prov.aead_encrypt_aes256_gcm(kat_key, kat_iv, kat_pt, aad=kat_aad)
    assert ct == exp_ct
    assert tag == exp_tag
    assert prov.aead_decrypt_aes256_gcm(kat_key, kat_iv, ct, tag, aad=kat_aad) == kat_pt
    with pytest.raises(crypto_pqc.PqcVerificationError):
        prov.aead_decrypt_aes256_gcm(kat_key, kat_iv, ct, bytes([tag[0] ^ 0xFF]) + tag[1:], aad=kat_aad)

    # ML-KEM-1024 + HKDF-SHA-512 + AES-256-GCM envelope
    kem_priv, kem_pub = prov.generate_kem_keypair()
    kem_ct, ss1 = prov.encapsulate_mlkem1024(kem_pub)
    ss2 = prov.decapsulate_mlkem1024(kem_priv, kem_ct)
    assert len(kem_ct) == crypto_pqc.MLKEM1024_CT_BYTES == 1568
    assert len(ss1) == crypto_pqc.MLKEM1024_SS_BYTES == 32
    assert bytes(ss1) == bytes(ss2)

    for sample in (b"cnsa2-hybrid-secret-payload-v1", b""):
        env = crypto_pqc.seal_envelope(sample, kem_pub, key_id="kek-1", purpose="oidc-client-secret")
        assert env["suite"] == crypto_pqc.SUITE_MLKEM1024
        assert crypto_pqc.open_envelope(env, kem_priv, expected_purpose="oidc-client-secret") == sample

        # Purpose binding mismatch
        with pytest.raises(crypto_pqc.PqcVerificationError):
            crypto_pqc.open_envelope(env, kem_priv, expected_purpose="other-purpose")

        # Tamper kem_ct -> implicit rejection + GCM tag failure
        bad_kem = dict(env)
        raw_ct = bytearray(base64.b64decode(bad_kem["kem_ct_b64"]))
        raw_ct[0] ^= 0x55
        bad_kem["kem_ct_b64"] = base64.b64encode(bytes(raw_ct)).decode("ascii")
        with pytest.raises(crypto_pqc.PqcVerificationError):
            crypto_pqc.open_envelope(bad_kem, kem_priv, expected_purpose="oidc-client-secret")

        # Tamper GCM tag
        bad_tag = dict(env)
        raw_tag = bytearray(base64.b64decode(bad_tag["tag_b64"]))
        raw_tag[-1] ^= 0x01
        bad_tag["tag_b64"] = base64.b64encode(bytes(raw_tag)).decode("ascii")
        with pytest.raises(crypto_pqc.PqcVerificationError):
            crypto_pqc.open_envelope(bad_tag, kem_priv, expected_purpose="oidc-client-secret")


def test_signed_json_token_and_expiry_claim() -> None:
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    now = int(time.time())
    tok = crypto_pqc.sign_json_token(
        {"sub": "org-acme", "tier": "enterprise", "exp": now + 3600},
        priv,
        key_id="lic-k1",
        context=crypto_pqc.CTX_LICENSE_V1,
    )
    verified = crypto_pqc.verify_json_token(tok, pub, context=crypto_pqc.CTX_LICENSE_V1)
    assert verified["sub"] == "org-acme"
    assert verified["exp"] > int(time.time())

    with pytest.raises(crypto_pqc.PqcVerificationError):
        crypto_pqc.verify_json_token(tok, pub, context=crypto_pqc.CTX_SESSION_V1)

    expired_tok = crypto_pqc.sign_json_token(
        {"sub": "org-acme", "exp": now - 60},
        priv,
        key_id="lic-k1",
        context=crypto_pqc.CTX_LICENSE_V1,
    )
    parsed_exp = crypto_pqc.verify_json_token(expired_tok, pub, context=crypto_pqc.CTX_LICENSE_V1)
    assert parsed_exp["exp"] < int(time.time())


# ---------------------------------------------------------------------------
# 2. Crypto Inventory & Live Caddy TLS Profiles (compat vs pq_hybrid_strict)
# ---------------------------------------------------------------------------

def test_crypto_inventory_rbac_and_honest_posture() -> None:
    mem_pid = _get_principal_for_role("member")
    guest_pid = _get_principal_for_role("guest")

    with pytest.raises(FlockError) as exc_mem:
        _run_wf("system.crypto.inventory", {}, principal_id=mem_pid, role_id="member")
    assert "1003" in str(exc_mem.value)

    with pytest.raises(FlockError) as exc_guest:
        _run_wf("system.crypto.inventory", {}, principal_id=guest_pid, role_id="guest")
    assert "1003" in str(exc_guest.value)

    inv = _run_wf("system.crypto.inventory", {}, principal_id="principal_operator", role_id="admin")
    assert inv["fips_validated"] is False
    surfaces = inv["surfaces"]
    assert surfaces["session_signing"]["cnsa2_compliant"] is True
    assert surfaces["session_signing"]["fips_validated"] is False
    assert surfaces["pack_sealing"]["cnsa2_compliant"] is True
    assert surfaces["commercial_licenses"]["cnsa2_compliant"] is True
    assert surfaces["hybrid_envelopes"]["cnsa2_compliant"] is True
    assert surfaces["caddy_tls"]["cnsa2_compliant"] is False
    assert surfaces["edge_schnorr"]["cnsa2_compliant"] is False


def test_live_caddy_tls_profiles_compat_and_pq_hybrid_strict() -> None:
    https_port = 443 + PORT_OFFSET
    caddy_ctr = f"{INSTANCE}_caddy"
    orig_row = _db_q(
        "SELECT data->>'value' AS val FROM public.catalog_nodes WHERE class_path = 'http.caddy_tls_profile';"
    )
    orig_profile = orig_row[0]["val"] if orig_row else "compat"
    try:
        # Ensure compat works cleanly
        _db_x(
            "UPDATE public.catalog_nodes "
            "SET data = jsonb_set(data, '{value}', '\"compat\"'::jsonb), "
            "updated_at = EXTRACT(epoch FROM clock_timestamp()) "
            "WHERE class_path = 'http.caddy_tls_profile';"
        )
        res_compat = _run_wf("http.caddy.launch", {"force": False})
        assert res_compat["status"] == "ok"
        assert res_compat["tls_profile"] == "compat"

        p13 = subprocess.run(
            [
                "openssl", "s_client",
                "-connect", f"127.0.0.1:{https_port}",
                "-servername", "flockv.com",
                "-tls1_3",
            ],
            input="",
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert p13.returncode == 0, f"TLS 1.3 compat handshake failed: {p13.stderr}"

        # Switch to pq_hybrid_strict
        _db_x(
            "UPDATE public.catalog_nodes "
            "SET data = jsonb_set(data, '{value}', '\"pq_hybrid_strict\"'::jsonb), "
            "updated_at = EXTRACT(epoch FROM clock_timestamp()) "
            "WHERE class_path = 'http.caddy_tls_profile';"
        )
        res_strict = _run_wf("http.caddy.launch", {"force": False})
        assert res_strict["status"] == "ok"
        assert res_strict["tls_profile"] == "pq_hybrid_strict"

        caddyfile_txt = release_deploy.docker_exec(
            caddy_ctr, ["cat", "/etc/caddy/Caddyfile"]
        ).decode("utf-8", errors="replace")
        assert "protocols tls1.3" in caddyfile_txt
        assert "secp256r1" not in caddyfile_txt

        ps13 = subprocess.run(
            [
                "openssl", "s_client",
                "-connect", f"127.0.0.1:{https_port}",
                "-servername", "flockv.com",
                "-tls1_3",
            ],
            input="",
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert ps13.returncode == 0, f"TLS 1.3 strict handshake failed: {ps13.stderr}"

        ps12 = subprocess.run(
            [
                "openssl", "s_client",
                "-connect", f"127.0.0.1:{https_port}",
                "-servername", "flockv.com",
                "-tls1_2",
            ],
            input="",
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert ps12.returncode != 0, "pq_hybrid_strict must reject TLS 1.2 connections"
    finally:
        _db_x(
            "UPDATE public.catalog_nodes "
            "SET data = jsonb_set(data, '{value}', to_jsonb($1::text)), "
            "updated_at = EXTRACT(epoch FROM clock_timestamp()) "
            "WHERE class_path = 'http.caddy_tls_profile';",
            [orig_profile],
        )
        _run_wf("http.caddy.launch", {"force": False})


# ---------------------------------------------------------------------------
# 3. Sealed Commercial Packs (M1 JCS, C2 Scope, C1 Runtime, M2 Closure, Guards)
# ---------------------------------------------------------------------------

def test_jcs_float_rejection_and_c2_scope_expiry_revocation() -> None:
    # M1 float rejection
    with pytest.raises(InvalidParamsError):
        pack_seal.jcs_canonicalize({"bad_float": 1.25}, allow_floats=False)

    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")

    # C2: cannot seal protected core domains
    for bad_cp, bad_dom in (("system.evil", "system"), ("identity.user.x", "identity")):
        bad_bundle = {
            "nodes": [
                {
                    "class_path": bad_cp,
                    "parent_class_path": bad_dom,
                    "node_id": f"bad_{bad_dom}",
                    "kind": "class",
                    "domain": bad_dom,
                    "tier": "system",
                    "title": "Bad Core Seal",
                    "description": "Should fail",
                    "owner_principal_id": "system",
                    "is_locked": True,
                    "allowed_surfaces": [],
                    "input_schema": {},
                    "output_schema": {},
                    "data": {},
                }
            ]
        }
        with pytest.raises(CapabilityDeniedException) as exc_core:
            pack_seal.seal_bundle(
                bad_bundle,
                pack_id="b9apack.evil",
                publisher_id="b9apub",
                key_id="k1",
                pack_version="1.0.0",
                pack_seq=1,
                private_key_pkcs8_der=priv,
            )
        assert "1003" in str(exc_core.value)

    valid_bundle = {
        "nodes": [
            _mk_wf_node(
                class_path="b9apack.scope_test",
                parent_class_path="b9apack",
                node_id="wf_b9a_scope",
                domain="b9apack",
                tag="scope_test",
                title="Scope Test",
                steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'ok': true} | tojson }}", "output_key": "result"}],
            )
        ]
    }
    sealed = pack_seal.seal_bundle(
        valid_bundle,
        pack_id="b9apack.scope",
        publisher_id="b9apub",
        key_id="k1",
        pack_version="1.0.0",
        pack_seq=1,
        private_key_pkcs8_der=priv,
    )

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        trust_tmp = Path(tf.name)
    try:
        # Prefix mismatch
        trust_tmp.write_text(json.dumps({
            "publishers": [{
                "publisher_id": "b9apub",
                "key_id": "k1",
                "suite": crypto_pqc.SUITE_MLDSA87,
                "revoked": False,
                "not_after": "2099-01-01T00:00:00Z",
                "allowed_prefixes": ["othervendor."],
                "public_key_spki_b64": pub_b64,
            }]
        }))
        with pytest.raises(CapabilityDeniedException):
            pack_seal.verify_sealed_bundle(sealed, trust_file_path=trust_tmp, use_cache=False)

        # Expired key
        trust_tmp.write_text(json.dumps({
            "publishers": [{
                "publisher_id": "b9apub",
                "key_id": "k1",
                "suite": crypto_pqc.SUITE_MLDSA87,
                "revoked": False,
                "not_after": "2020-01-01T00:00:00Z",
                "allowed_prefixes": ["b9apack."],
                "public_key_spki_b64": pub_b64,
            }]
        }))
        with pytest.raises(CapabilityDeniedException):
            pack_seal.verify_sealed_bundle(sealed, trust_file_path=trust_tmp, use_cache=False)

        # Revoked key
        trust_tmp.write_text(json.dumps({
            "publishers": [{
                "publisher_id": "b9apub",
                "key_id": "k1",
                "suite": crypto_pqc.SUITE_MLDSA87,
                "revoked": True,
                "not_after": "2099-01-01T00:00:00Z",
                "allowed_prefixes": ["b9apack."],
                "public_key_spki_b64": pub_b64,
            }]
        }))
        with pytest.raises(CapabilityDeniedException):
            pack_seal.verify_sealed_bundle(sealed, trust_file_path=trust_tmp, use_cache=False)
    finally:
        trust_tmp.unlink(missing_ok=True)


def test_sealed_pack_lifecycle_tamper_closure_downgrade_guards_export_uninstall() -> None:
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else b'{"publishers": []}\n'
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")

    try:
        _cleanup_synthetic_b9a()
        _write_trust_store([
            {
                "publisher_id": "b9apub",
                "key_id": "k1",
                "suite": crypto_pqc.SUITE_MLDSA87,
                "revoked": False,
                "not_after": "2099-01-01T00:00:00Z",
                "allowed_prefixes": ["b9apack."],
                "public_key_spki_b64": pub_b64,
            }
        ])

        # Seed unsealed non-core domain `b9aunsealed` for M2 extension_hooks + unsealed export tests
        unsealed_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["b9aunsealed"],
            "settings": [],
            "nodes": [
                {
                    "class_path": "b9aunsealed",
                    "parent_class_path": None,
                    "node_id": "dom_b9aunsealed",
                    "kind": "domain",
                    "domain": "b9aunsealed",
                    "tier": "system",
                    "title": "B9A Unsealed",
                    "description": "Unsealed hook domain",
                    "owner_principal_id": "system",
                    "enabled": True,
                    "is_locked": False,
                    "allowed_surfaces": [],
                    "input_schema": {},
                    "output_schema": {},
                    "data": {},
                },
                _mk_wf_node(
                    class_path="b9aunsealed.hook",
                    parent_class_path="b9aunsealed",
                    node_id="wf_b9a_hook",
                    domain="b9aunsealed",
                    tag="hook",
                    title="Allowed Extension Hook",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'hook': true} | tojson }}", "output_key": "result"}],
                    is_locked=False,
                ),
                _mk_wf_node(
                    class_path="b9aunsealed.blocked",
                    parent_class_path="b9aunsealed",
                    node_id="wf_b9a_blocked",
                    domain="b9aunsealed",
                    tag="blocked",
                    title="Unlisted Unsealed Target",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'blocked': true} | tojson }}", "output_key": "result"}],
                    is_locked=False,
                ),
            ],
        }
        res_unsealed = _run_wf(
            "system.package.import_bundle",
            {"bundle": unsealed_bundle, "import_mode": "merge", "dry_run": False},
        )
        assert res_unsealed["status"] == "applied"

        domain_node = {
            "class_path": "b9apack",
            "parent_class_path": None,
            "node_id": "dom_b9apack",
            "kind": "domain",
            "domain": "b9apack",
            "tier": "system",
            "title": "B9A Sealed Commercial Domain",
            "description": "Synthetic sealed test pack",
            "owner_principal_id": "system",
            "enabled": True,
            "is_locked": True,
            "allowed_surfaces": [],
            "input_schema": {},
            "output_schema": {},
            "data": {"icon": "🛡️"},
        }
        wf_ping = _mk_wf_node(
            class_path="b9apack.ping",
            parent_class_path="b9apack",
            node_id="wf_b9a_ping",
            domain="b9apack",
            tag="ping",
            title="Sealed Ping",
            steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'pong': 1} | tojson }}", "output_key": "result"}],
            is_template=True,
        )
        wf_call_sibling = _mk_wf_node(
            class_path="b9apack.call_sibling",
            parent_class_path="b9apack",
            node_id="wf_b9a_call_sibling",
            domain="b9apack",
            tag="call_sibling",
            title="Call Sibling",
            steps=[
                {"id": "sub", "type": "workflow_call", "class_path": "b9apack.ping", "context": {}, "output_key": "sub"},
                {"id": "ret", "type": "transform", "mapping": "{{ steps.sub.result | tojson }}", "output_key": "result"},
            ],
        )
        wf_call_ext = _mk_wf_node(
            class_path="b9apack.call_ext",
            parent_class_path="b9apack",
            node_id="wf_b9a_call_ext",
            domain="b9apack",
            tag="call_ext",
            title="Call Extension Hook",
            steps=[
                {"id": "sub", "type": "workflow_call", "class_path": "b9aunsealed.hook", "context": {}, "output_key": "sub"},
                {"id": "ret", "type": "transform", "mapping": "{{ steps.sub.result | tojson }}", "output_key": "result"},
            ],
        )
        wf_call_unsealed = _mk_wf_node(
            class_path="b9apack.call_unsealed",
            parent_class_path="b9apack",
            node_id="wf_b9a_call_unsealed",
            domain="b9apack",
            tag="call_unsealed",
            title="Call Unlisted Unsealed",
            steps=[
                {"id": "sub", "type": "workflow_call", "class_path": "b9aunsealed.blocked", "context": {}, "output_key": "sub"},
                {"id": "ret", "type": "transform", "mapping": "{{ steps.sub.result | tojson }}", "output_key": "result"},
            ],
        )
        wf_call_core = _mk_wf_node(
            class_path="b9apack.call_core",
            parent_class_path="b9apack",
            node_id="wf_b9a_call_core",
            domain="b9apack",
            tag="call_core",
            title="Call Locked Core Workflow",
            steps=[
                {"id": "sub", "type": "workflow_call", "class_path": "system.mode.status", "context": {}, "output_key": "sub"},
                {"id": "ret", "type": "transform", "mapping": "{{ {'core_ok': true} | tojson }}", "output_key": "result"},
            ],
        )
        wf_legacy = _mk_wf_node(
            class_path="b9apack.legacy_op",
            parent_class_path="b9apack",
            node_id="wf_b9a_legacy",
            domain="b9apack",
            tag="legacy_op",
            title="Legacy Op",
            steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'legacy': 1} | tojson }}", "output_key": "result"}],
        )

        raw_v1 = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["b9apack"],
            "settings": [],
            "nodes": [domain_node, wf_ping, wf_call_sibling, wf_call_ext, wf_call_unsealed, wf_call_core, wf_legacy],
        }
        sealed_v1 = pack_seal.seal_bundle(
            raw_v1,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=priv,
            extension_hooks=["b9aunsealed.hook"],
        )

        imp_v1 = _run_wf(
            "system.package.import_bundle",
            {"bundle": sealed_v1, "import_mode": "merge", "dry_run": False},
        )
        assert imp_v1["status"] == "applied"
        assert imp_v1["pack_id"] == "b9apack.core"
        assert imp_v1["pack_seq"] == 1

        # 1. Verify M1 digest match on Postgres read-back
        inst_row = _db_q("SELECT class_path FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;")
        inst_root = inst_row[0]["class_path"]
        db_nodes = _db_q(
            "SELECT class_path, parent_class_path, node_id, kind, domain, tier, title, description, "
            "owner_principal_id, is_locked, allowed_surfaces, input_schema, output_schema, data "
            "FROM public.catalog_nodes WHERE class_path = 'b9apack.ping';"
        )
        assert len(db_nodes) == 1
        db_digest = pack_seal.compute_node_digest(db_nodes[0], instance_root=inst_root)
        assert db_digest == sealed_v1["pack_manifest"]["nodes"]["b9apack.ping"]

        # 2. Normal execution & M2 callee closure (admin invokes; runtime C1/M2 enforcement has no admin bypass)
        assert _run_wf("b9apack.ping", {})["pong"] == 1
        assert _run_wf("b9apack.call_sibling", {})["pong"] == 1
        assert _run_wf("b9apack.call_ext", {})["hook"] is True
        assert _run_wf("b9apack.call_core", {})["core_ok"] is True

        with pytest.raises(FlockError) as exc_m2:
            _run_wf("b9apack.call_unsealed", {})
        assert "1005" in str(exc_m2.value)

        # 3. C1 runtime tamper #1 (data mutation) -> [1005] + audit_ledger + PACK_TAMPERED broadcast
        ekv_url, ekv_kw = resolve_ekv_connection_kwargs(EKV_HOST_URL)
        ekv = redis.from_url(ekv_url, **ekv_kw, decode_responses=True)
        captured_events: list[dict[str, Any]] = []
        sub_ready = threading.Event()
        stop_sub = threading.Event()

        def _sub_loop() -> None:
            ps = ekv.pubsub(ignore_subscribe_messages=True)
            ps.subscribe("portal:events:broadcast")
            sub_ready.set()
            deadline = time.monotonic() + 8.0
            try:
                while not stop_sub.is_set() and time.monotonic() < deadline:
                    msg = ps.get_message(timeout=0.1)
                    if msg and msg.get("data"):
                        try:
                            captured_events.append(json.loads(msg["data"]))
                        except Exception:
                            pass
            finally:
                ps.close()

        t_sub = threading.Thread(target=_sub_loop, daemon=True)
        t_sub.start()
        assert sub_ready.wait(timeout=3.0)
        time.sleep(0.15)
        try:
            # Simulate out-of-band DB-owner compromise to exercise _resolve_dag [1005] detection
            _owner_db_x(
                "UPDATE public.catalog_nodes "
                "SET data = jsonb_set(data, '{description}', '\"tampered-in-db\"'::jsonb) "
                "WHERE class_path = 'b9apack.ping';"
            )
            with pytest.raises(FlockError) as exc_t1:
                _run_wf("b9apack.ping", {})
            assert "1005" in str(exc_t1.value)

            # Poll briefly for pubsub delivery
            t_wait = time.monotonic() + 2.0
            while time.monotonic() < t_wait and not any(e.get("type") == "PACK_TAMPERED" for e in captured_events):
                time.sleep(0.05)
        finally:
            stop_sub.set()
            t_sub.join(timeout=2.0)
            ekv.close()

        tamper_evs = [e for e in captured_events if e.get("type") == "PACK_TAMPERED" and e.get("class_path") == "b9apack.ping"]
        assert tamper_evs, f"Expected PACK_TAMPERED event in portal:events:broadcast, got {captured_events}"
        aud_rows = _db_q(
            "SELECT entry_id, actor_principal_id, payload FROM public.audit_ledger "
            "WHERE entry_id LIKE 'aud_pack_tamper_%' AND payload::text LIKE '%b9apack.ping%' "
            "ORDER BY timestamp DESC LIMIT 1;"
        )
        assert len(aud_rows) == 1

        # 4. C1 runtime tamper #2: stripping pack_seal column on node still tracked by pack_installs
        _owner_db_x("UPDATE public.catalog_nodes SET pack_seal = NULL WHERE class_path = 'b9apack.ping';")
        with pytest.raises(FlockError) as exc_t2:
            _run_wf("b9apack.ping", {})
        assert "1005" in str(exc_t2.value)

        # 5. Atomic upgrade (pack_seq=2) prunes removed `b9apack.legacy_op` and restores clean state
        raw_v2 = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["b9apack"],
            "settings": [],
            "nodes": [domain_node, wf_ping, wf_call_sibling, wf_call_ext, wf_call_core],
        }
        sealed_v2 = pack_seal.seal_bundle(
            raw_v2,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.1.0",
            pack_seq=2,
            private_key_pkcs8_der=priv,
            extension_hooks=["b9aunsealed.hook"],
        )
        imp_v2 = _run_wf(
            "system.package.import_bundle",
            {"bundle": sealed_v2, "import_mode": "merge", "dry_run": False},
        )
        assert imp_v2["status"] == "applied"
        assert imp_v2["pack_seq"] == 2
        assert _db_q("SELECT 1 FROM public.catalog_nodes WHERE class_path = 'b9apack.legacy_op';") == []
        assert _run_wf("b9apack.ping", {})["pong"] == 1

        # Anti-downgrade: pack_seq=1 must fail [1005]
        with pytest.raises(FlockError) as exc_down:
            _run_wf("system.package.import_bundle", {"bundle": sealed_v1, "import_mode": "merge", "dry_run": False})
        assert "1005" in str(exc_down.value)

        # 6. Studio / Class / Edge / Restore / Unsigned Import / ModeOverride [1005] Guards
        for route, payload in [
            (
                "workflow.studio.save",
                {
                    "class_path": "b9apack.ping",
                    "name": "Hack",
                    "tier": "primitive",
                    "steps_json": [{"id": "ret", "type": "transform", "mapping": "{}"}],
                },
            ),
            ("workflow.studio.set_lock", {"class_path": "b9apack.ping", "is_locked": "false"}),
            ("workflow.studio.delete", {"class_path": "b9apack.ping"}),
            ("workflow.studio.rename_branch", {"old_prefix": "b9apack", "new_prefix": "b9aunsealed.moved"}),
            (
                "workflow.studio.clone_template",
                {"source_class_path": "b9apack.ping", "new_class_path": "identity.user.principal_operator.cloned_ping", "new_name": "Cloned"},
            ),
            (
                "system.class.save",
                {
                    "class_path": "b9apack.ping",
                    "parent_class_path": "b9apack",
                    "node_id": "wf_b9a_ping",
                    "kind": "workflow",
                    "domain": "b9apack",
                    "tier": "primitive",
                    "title": "Tamper Class",
                    "description": "Hack",
                    "enabled": True,
                    "allowed_surfaces": ["uds"],
                    "input_schema": {},
                    "output_schema": {},
                    "data": {},
                    "is_locked": False,
                },
            ),
            ("system.class.delete", {"class_path": "b9apack.ping"}),
            (
                "system.class.edge_save",
                {
                    "source_class_path": "b9apack.ping",
                    "target_class_path": "b9apack.call_sibling",
                    "rel_type": "calls_workflow",
                    "edge_type": "semantic",
                    "metadata": {},
                },
            ),
        ]:
            with pytest.raises(FlockError) as exc_g:
                _run_wf(route, payload)
            assert "1005" in str(exc_g.value), f"{route} expected [1005], got {exc_g.value}"

        # Seed a revision and an edge directly so restore_revision and edge_delete hit [1005]
        _db_x(
            "INSERT INTO public.catalog_revisions (class_path, kind, version_num, title, snapshot_json, created_at) "
            "VALUES ('b9apack.ping', 'workflow', 99, 'Synthetic Rev', '{}'::jsonb, 1797000000.0) "
            "ON CONFLICT (class_path, version_num) DO NOTHING;"
        )
        with pytest.raises(FlockError) as exc_rev:
            _run_wf("workflow.studio.restore_revision", {"target_id": "b9apack.ping", "version_num": "99"})
        assert "1005" in str(exc_rev.value)

        _owner_db_x(
            "INSERT INTO public.catalog_edges (source_class_path, target_class_path, rel_type, metadata) "
            "VALUES ('b9apack.ping', 'b9apack.call_sibling', 'calls_workflow', '{}'::jsonb) "
            "ON CONFLICT DO NOTHING;"
        )
        with pytest.raises(FlockError) as exc_ed:
            _run_wf(
                "system.class.edge_delete",
                {
                    "source_class_path": "b9apack.ping",
                    "target_class_path": "b9apack.call_sibling",
                    "rel_type": "calls_workflow",
                    "edge_type": "semantic",
                },
            )
        assert "1005" in str(exc_ed.value)

        # Unsigned import_bundle overwrite blocked [1005]
        unsigned_v2 = copy.deepcopy(raw_v2)
        with pytest.raises(FlockError) as exc_uns:
            _run_wf("system.package.import_bundle", {"bundle": unsigned_v2, "import_mode": "merge", "dry_run": False})
        assert "1005" in str(exc_uns.value)

        # sync_scoped must NEVER prune sealed commercial pack nodes even when omitted from incoming nodes
        sync_dry = _run_wf(
            "system.package.import_bundle",
            {
                "bundle": {
                    "bundle_version": "2.0",
                    "scope_mode": "domains",
                    "domains": ["b9apack"],
                    "settings": [],
                    "nodes": [],
                },
                "import_mode": "sync_scoped",
                "dry_run": True,
            },
        )
        assert sync_dry["to_prune"] == []
        assert sync_dry["counts"]["to_prune"] == 0

        # Mode override rules on sealed workflow/domain: return '' for enabled (or cron_expression on cron surface),
        # return '[1005]...' for non-(enabled, cron_expression) fields or non-workflow sealed nodes
        ok_ov = _db_q(
            "SELECT public.fn_validate_mode_override('b9apack.ping', 'enabled', 'false'::jsonb) AS out;"
        )
        assert ok_ov[0]["out"] == ""
        bad_wf_ov = _db_q(
            "SELECT public.fn_validate_mode_override('b9apack.ping', 'steps', '[]'::jsonb) AS out;"
        )
        assert "[1005]" in bad_wf_ov[0]["out"]
        bad_dom_ov = _db_q(
            "SELECT public.fn_validate_mode_override('b9apack', 'icon', '\"hack\"'::jsonb) AS out;"
        )
        assert "[1005]" in bad_dom_ov[0]["out"]

        # 7. Installed sealed packs are excluded from export_bundle in BOTH full_system and domains scope modes
        exp_sealed = _run_wf(
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": ["b9apack"], "include_settings": False},
        )
        assert "pack_manifests" not in exp_sealed
        assert "pack_manifest" not in exp_sealed
        assert exp_sealed["nodes"] == []

        exp_unsealed = _run_wf(
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": ["b9aunsealed"], "include_settings": False},
        )
        assert "pack_manifests" not in exp_unsealed
        assert len(exp_unsealed["nodes"]) >= 1

        # 8. Uninstall preserves identity.user.* while cleaning pack nodes, edges, and pack_installs
        _db_x(
            "INSERT INTO public.catalog_nodes "
            "(class_path, parent_class_path, node_id, kind, domain, tier, title, description, owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data) "
            "VALUES ('identity.user.b9a_keep', 'identity.user', 'user_b9a_keep', 'user', 'identity', 'system', 'Keep User', '', 'system', true, false, '{}'::text[], '{}'::jsonb, '{}'::jsonb, '{}'::jsonb) "
            "ON CONFLICT (class_path) DO NOTHING;"
        )
        uninst = _run_wf("system.package.uninstall_pack", {"pack_id": "b9apack.core"})
        assert uninst["status"] == "uninstalled"
        assert _db_q("SELECT 1 FROM public.catalog_nodes WHERE class_path LIKE 'b9apack%';") == []
        assert _db_q("SELECT 1 FROM public.pack_installs WHERE pack_id = 'b9apack.core';") == []
        assert len(_db_q("SELECT 1 FROM public.catalog_nodes WHERE class_path = 'identity.user.b9a_keep';")) == 1
    finally:
        _cleanup_synthetic_b9a()
        _restore_trust_store(orig_trust_bytes)


def test_pre9a_schema_ddl_idempotency_and_plpgsql_seal_fn() -> None:
    sample_raw = (
        "CREATE TABLE public.catalog_nodes (\n"
        "    class_path text NOT NULL\n"
        ");\n"
        "CREATE FUNCTION public.fn_is_sealed_node(p_class_path text) RETURNS boolean LANGUAGE plpgsql STABLE AS $$ BEGIN RETURN false; END; $$;\n"
    )
    idem = release_deploy.make_schema_ddl_idempotent(sample_raw)
    assert "CREATE TABLE IF NOT EXISTS public.catalog_nodes (" in idem
    assert "ALTER TABLE public.catalog_nodes ADD COLUMN IF NOT EXISTS pack_seal jsonb;" in idem
    assert idem.index("ALTER TABLE public.catalog_nodes ADD COLUMN IF NOT EXISTS pack_seal jsonb;") < idem.index(
        "CREATE OR REPLACE FUNCTION public.fn_is_sealed_node"
    )

    fn_rows = _db_q(
        "SELECT p.proname, l.lanname, (pg_get_functiondef(p.oid) LIKE '%pack_seal%') AS has_pack_seal "
        "FROM pg_proc p "
        "JOIN pg_language l ON l.oid = p.prolang "
        "JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = 'public' "
        "  AND p.proname IN ('fn_is_sealed_node', 'fn_package_import_bundle', 'fn_package_import_sealed_pack', 'fn_package_uninstall_pack', 'fn_validate_mode_override') "
        "ORDER BY p.proname;"
    )
    by_name = {r["proname"]: r for r in fn_rows}
    assert set(by_name.keys()) == {
        "fn_is_sealed_node",
        "fn_package_import_bundle",
        "fn_package_import_sealed_pack",
        "fn_package_uninstall_pack",
        "fn_validate_mode_override",
    }
    assert by_name["fn_is_sealed_node"]["lanname"] == "plpgsql"
    for name, meta in by_name.items():
        assert meta["has_pack_seal"] is True, f"{name} missing Batch 9A pack_seal logic"


# ---------------------------------------------------------------------------
# 4. Security Audit Remediation Negative Regression Suite (Findings 1-5)
# ---------------------------------------------------------------------------


async def _uds_wf_call(action: str, params: dict[str, Any]) -> dict[str, Any]:
    cli = UdsClient(WF_SOCK, timeout=30.0)
    try:
        return await cli.call(action, params)
    finally:
        await cli.close()


async def _db_query_raw(sql: str, params: list[Any] | None = None) -> dict[str, Any]:
    cli = UdsClient(DB_SOCK, timeout=15.0)
    try:
        return await cli.call("execute_returning", {"query": sql, "params": params or []})
    finally:
        await cli.close()


def _db_q_strict(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    res = asyncio.run(_db_query_raw(sql, params))
    if not isinstance(res, dict) or res.get("status") != "ok":
        raise RuntimeError(str(res))
    return list(res.get("data") or [])


def _mk_b9a_domain(class_path: str = "b9apack", *, parent_class_path: str | None = None) -> dict[str, Any]:
    return {
        "class_path": class_path,
        "parent_class_path": parent_class_path,
        "node_id": f"dom_{class_path.replace('.', '_')}",
        "kind": "domain",
        "domain": class_path.split(".", 1)[0],
        "tier": "system",
        "title": f"Domain {class_path}",
        "description": "Synthetic Batch 9A remediation pack domain",
        "owner_principal_id": "system",
        "enabled": True,
        "is_locked": True,
        "allowed_surfaces": [],
        "input_schema": {},
        "output_schema": {},
        "data": {"icon": "🛡️"},
    }


def _sign_arbitrary_manifest(unsigned_manifest: dict[str, Any], priv_der: bytes) -> dict[str, Any]:
    canon = pack_seal.jcs_canonicalize(unsigned_manifest, allow_floats=False).encode("utf-8")
    digest = pack_seal.compute_manifest_digest(unsigned_manifest)
    sig_bytes = crypto_pqc.get_default_provider().sign_mldsa87(
        priv_der, canon, context=crypto_pqc.CTX_PACK_MANIFEST_V1
    )
    out = dict(unsigned_manifest)
    out["manifest_digest"] = digest
    out["signature_b64"] = base64.b64encode(sig_bytes).decode("ascii")
    return out


def test_remediation_f1_runtime_publisher_scope_and_manifest_db_binding() -> None:
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else b'{"publishers": []}\n'
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    base_trust = [
        {
            "publisher_id": "b9apub",
            "key_id": "k1",
            "suite": crypto_pqc.SUITE_MLDSA87,
            "revoked": False,
            "not_after": "2099-01-01T00:00:00Z",
            "allowed_prefixes": ["b9apack."],
            "public_key_spki_b64": pub_b64,
        }
    ]

    try:
        _cleanup_synthetic_b9a()
        _write_trust_store(base_trust)

        wf_ping = _mk_wf_node(
            class_path="b9apack.ping",
            parent_class_path="b9apack",
            node_id="wf_b9a_ping",
            domain="b9apack",
            tag="ping",
            title="Sealed Ping",
            steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'pong': 1} | tojson }}", "output_key": "result"}],
        )
        raw_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["b9apack"],
            "settings": [],
            "nodes": [_mk_b9a_domain("b9apack"), wf_ping],
        }
        sealed = pack_seal.seal_bundle(
            raw_bundle,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=priv,
        )
        imp = _run_wf("system.package.import_bundle", {"bundle": sealed, "import_mode": "merge", "dry_run": False})
        assert imp["status"] == "applied"
        assert _run_wf("b9apack.ping", {}) == {"pong": 1}

        orig_row = _db_q(
            "SELECT publisher_id, pack_seq, manifest_digest FROM public.pack_installs WHERE pack_id = 'b9apack.core';"
        )[0]

        # 1a. Mismatched pack_installs.manifest_digest fails [1005] + writes tamper audit
        _owner_db_x(
            "UPDATE public.pack_installs "
            "SET manifest_digest = 'ff' || substr(manifest_digest, 3) "
            "WHERE pack_id = 'b9apack.core';"
        )
        with pytest.raises(SealedPackIntegrityError):
            _run_wf("b9apack.ping", {})
        tamper_rows = _db_q(
            "SELECT action FROM public.audit_ledger WHERE action = 'PACK_TAMPERED' AND resource = 'b9apack.ping';"
        )
        assert len(tamper_rows) >= 1

        # Restore digest, then test mismatched pack_seq and mismatched publisher_id
        _owner_db_x(
            "UPDATE public.pack_installs SET manifest_digest = $1::text, pack_seq = 99 WHERE pack_id = 'b9apack.core';",
            [orig_row["manifest_digest"]],
        )
        with pytest.raises(SealedPackIntegrityError):
            _run_wf("b9apack.ping", {})

        _owner_db_x(
            "UPDATE public.pack_installs SET pack_seq = $1::bigint, publisher_id = 'spoofpub' WHERE pack_id = 'b9apack.core';",
            [orig_row["pack_seq"]],
        )
        with pytest.raises(SealedPackIntegrityError):
            _run_wf("b9apack.ping", {})

        _owner_db_x(
            "UPDATE public.pack_installs SET publisher_id = $1::text WHERE pack_id = 'b9apack.core';",
            [orig_row["publisher_id"]],
        )

        # 1b. Shrinking publisher allowed_prefixes in trust store rejects runtime execution [1005]
        shrunk_trust = [dict(base_trust[0], allowed_prefixes=["othervendor."])]
        _write_trust_store(shrunk_trust)
        with pytest.raises(SealedPackIntegrityError):
            _run_wf("b9apack.ping", {})
    finally:
        _cleanup_synthetic_b9a()
        _restore_trust_store(orig_trust_bytes)


def test_remediation_f2_hitl_resume_reverify_and_context_restoration() -> None:
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else b'{"publishers": []}\n'
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    admin_pid = _get_principal_for_role("admin")
    trust_valid = [
        {
            "publisher_id": "b9apub",
            "key_id": "k1",
            "suite": crypto_pqc.SUITE_MLDSA87,
            "revoked": False,
            "not_after": "2099-01-01T00:00:00Z",
            "allowed_prefixes": ["b9apack."],
            "public_key_spki_b64": pub_b64,
        }
    ]

    try:
        _cleanup_synthetic_b9a()
        _write_trust_store(trust_valid)

        unsealed_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["b9aunsealed"],
            "settings": [],
            "nodes": [
                _mk_b9a_domain("b9aunsealed"),
                _mk_wf_node(
                    class_path="b9aunsealed.blocked",
                    parent_class_path="b9aunsealed",
                    node_id="wf_b9a_blocked",
                    domain="b9aunsealed",
                    tag="blocked",
                    title="Unlisted Target",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'blocked': true} | tojson }}", "output_key": "result"}],
                    is_locked=False,
                ),
            ],
        }
        assert _run_wf("system.package.import_bundle", {"bundle": unsealed_bundle, "import_mode": "merge", "dry_run": False})["status"] == "applied"

        wf_appr = _mk_wf_node(
            class_path="b9apack.approval_wf",
            parent_class_path="b9apack",
            node_id="wf_b9a_appr",
            domain="b9apack",
            tag="approval_wf",
            title="Sealed Approval Workflow",
            steps=[
                {"id": "gate", "type": "approval_gate", "action": "b9a.test.approve", "params": {"required_role": "admin"}},
                {"id": "ret", "type": "transform", "mapping": "{{ {'resumed': true} | tojson }}", "output_key": "result"},
            ],
        )
        wf_appr_blocked = _mk_wf_node(
            class_path="b9apack.approval_blocked_callee",
            parent_class_path="b9apack",
            node_id="wf_b9a_appr_blocked",
            domain="b9apack",
            tag="approval_blocked_callee",
            title="Sealed Approval With Unauthorized Callee",
            steps=[
                {"id": "gate", "type": "approval_gate", "action": "b9a.test.approve_callee", "params": {"required_role": "admin"}},
                {"id": "sub", "type": "workflow_call", "class_path": "b9aunsealed.blocked", "context": {}, "output_key": "sub"},
                {"id": "ret", "type": "transform", "mapping": "{{ steps.sub | tojson }}", "output_key": "result"},
            ],
        )
        sealed = pack_seal.seal_bundle(
            {
                "bundle_version": "2.0",
                "scope_mode": "domains",
                "domains": ["b9apack"],
                "settings": [],
                "nodes": [_mk_b9a_domain("b9apack"), wf_appr, wf_appr_blocked],
            },
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=priv,
        )
        assert _run_wf("system.package.import_bundle", {"bundle": sealed, "import_mode": "merge", "dry_run": False})["status"] == "applied"

        # 2a. Pause run in flockvsbx_workflow memory, revoke publisher key, then resume -> MUST fail [1005]
        trig_2a = asyncio.run(_uds_wf_call("trigger_run", {
            "tag_or_id": "b9apack.approval_wf",
            "context": {},
            "caller": "http",
            "principal_id": admin_pid,
            "principal": {"principal_id": admin_pid, "role_id": "admin", "role": "admin", "display_name": "Admin"},
            "sync": True,
        }))
        d_2a = trig_2a.get("data") if isinstance(trig_2a.get("data"), dict) else trig_2a
        assert d_2a["status"] == "awaiting_approval"

        _write_trust_store([dict(trust_valid[0], revoked=True)])
        with pytest.raises(SealedPackIntegrityError, match=r"1005"):
            asyncio.run(_uds_wf_call("resume_run", {
                "run_id": d_2a["run_id"],
                "payload": {"approval_id": d_2a.get("approval_id") or "", "decision": "approved", "approver_id": admin_pid},
                "sync": True,
            }))
        tamper_2a = _db_q(
            "SELECT action FROM public.audit_ledger WHERE action = 'PACK_TAMPERED' AND resource = 'b9apack.approval_wf';"
        )
        assert len(tamper_2a) >= 1

        # 2b. Restore key, pause a second run, uninstall pack while paused -> resume MUST fail [1005]
        _write_trust_store(trust_valid)
        trig_2b = asyncio.run(_uds_wf_call("trigger_run", {
            "tag_or_id": "b9apack.approval_wf",
            "context": {},
            "caller": "http",
            "principal_id": admin_pid,
            "principal": {"principal_id": admin_pid, "role_id": "admin", "role": "admin", "display_name": "Admin"},
            "sync": True,
        }))
        d_2b = trig_2b.get("data") if isinstance(trig_2b.get("data"), dict) else trig_2b
        assert d_2b["status"] == "awaiting_approval"

        assert _run_wf("system.package.uninstall_pack", {"pack_id": "b9apack.core"})["status"] == "uninstalled"
        with pytest.raises(SealedPackIntegrityError, match=r"1005"):
            asyncio.run(_uds_wf_call("resume_run", {
                "run_id": d_2b["run_id"],
                "payload": {"approval_id": d_2b.get("approval_id") or "", "decision": "approved", "approver_id": admin_pid},
                "sync": True,
            }))

        # 2c. Reload paused run from Postgres into fresh DagEngineDriver (empty _active_runs) -> restores sealed_pack_ctx & blocks unauthorized callee [1003]
        assert _run_wf("system.package.import_bundle", {"bundle": sealed, "import_mode": "merge", "dry_run": False})["status"] == "applied"
        trig_2c = asyncio.run(_uds_wf_call("trigger_run", {
            "tag_or_id": "b9apack.approval_blocked_callee",
            "context": {},
            "caller": "http",
            "principal_id": admin_pid,
            "principal": {"principal_id": admin_pid, "role_id": "admin", "role": "admin", "display_name": "Admin"},
            "sync": True,
        }))
        d_2c = trig_2c.get("data") if isinstance(trig_2c.get("data"), dict) else trig_2c
        assert d_2c["status"] == "awaiting_approval"

        persisted_ctx = _db_q(
            "SELECT context_json->'sealed_pack_ctx'->>'pack_id' AS pid FROM public.workflow_runs WHERE run_id = $1::text;",
            [d_2c["run_id"]],
        )
        assert persisted_ctx and persisted_ctx[0]["pid"] == "b9apack.core"

        from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
        fresh_engine = DagEngineDriver(
            db_socket_path=DB_SOCK,
            inference_socket_path=os.path.join(IPC_DIR, "inference.sock"),
            hypervisor_socket_path=os.path.join(IPC_DIR, "hypervisor.sock"),
            state_url=EKV_HOST_URL,
        )
        assert fresh_engine._active_runs == {}
        res_2c: dict[str, Any] | None = None
        try:
            res_2c = asyncio.run(fresh_engine.resume_run(
                d_2c["run_id"],
                payload={"approval_id": d_2c.get("approval_id") or "", "decision": "approved", "approver_id": admin_pid},
                sync=True,
                _approver_principal={"principal_id": admin_pid, "role_id": "admin", "capabilities": ["*"]},
            ))
        except (CapabilityDeniedException, SealedPackIntegrityError, TaskExecutionError) as exc_callee:
            assert "1005" in str(exc_callee) or "1003" in str(exc_callee)
            assert "extension_hooks" in str(exc_callee)
            status_after = asyncio.run(fresh_engine.get_run_status(d_2c["run_id"]))
            assert (status_after.get("sealed_pack_ctx") or {}).get("pack_id") == "b9apack.core"
        else:
            assert res_2c is not None
            assert res_2c.get("status") != "completed"
            status_after = asyncio.run(fresh_engine.get_run_status(d_2c["run_id"]))
            assert "1005" in str(status_after.get("error") or res_2c.get("error") or "") or "1003" in str(
                status_after.get("error") or res_2c.get("error") or ""
            )
            assert (status_after.get("sealed_pack_ctx") or {}).get("pack_id") == "b9apack.core"
    finally:
        _cleanup_synthetic_b9a()
        _restore_trust_store(orig_trust_bytes)


def test_remediation_f3_publisher_scope_domain_and_parent_class_path() -> None:
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else b'{"publishers": []}\n'
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    pub_entry = {
        "publisher_id": "b9apub",
        "key_id": "k1",
        "suite": crypto_pqc.SUITE_MLDSA87,
        "revoked": False,
        "not_after": "2099-01-01T00:00:00Z",
        "allowed_prefixes": ["b9apack."],
        "public_key_spki_b64": pub_b64,
    }

    try:
        _cleanup_synthetic_b9a()
        _write_trust_store([pub_entry])

        # Valid domain with explicit instance_root passes enforce_publisher_scope
        pack_seal.enforce_publisher_scope(
            pub_entry,
            [_mk_b9a_domain("b9apack", parent_class_path="flockvsbx")],
            instance_root="flockvsbx",
        )
        # Domain with wrong parent fails [1003]
        with pytest.raises(CapabilityDeniedException):
            pack_seal.enforce_publisher_scope(
                pub_entry,
                [_mk_b9a_domain("b9apack", parent_class_path="other_root")],
                instance_root="flockvsbx",
            )

        bad_cases = [
            # (a) Spoofed domain field
            [
                _mk_b9a_domain("b9apack"),
                _mk_wf_node(
                    class_path="b9apack.bad_dom",
                    parent_class_path="b9apack",
                    node_id="wf_b9a_bad_dom",
                    domain="system",
                    tag="bad_dom",
                    title="Spoofed Domain",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{}", "output_key": "result"}],
                ),
            ],
            # (b1) Non-domain node claiming parent system
            [
                _mk_b9a_domain("b9apack"),
                _mk_wf_node(
                    class_path="b9apack.bad_p_sys",
                    parent_class_path="system",
                    node_id="wf_b9a_bad_psys",
                    domain="b9apack",
                    tag="bad_psys",
                    title="System Parent",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{}", "output_key": "result"}],
                ),
            ],
            # (b2) Non-domain node claiming parent $INSTANCE
            [
                _mk_b9a_domain("b9apack"),
                _mk_wf_node(
                    class_path="b9apack.bad_p_inst",
                    parent_class_path="$INSTANCE",
                    node_id="wf_b9a_bad_pinst",
                    domain="b9apack",
                    tag="bad_pinst",
                    title="Instance Parent",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{}", "output_key": "result"}],
                ),
            ],
            # (b3) Non-domain node with empty parent
            [
                _mk_b9a_domain("b9apack"),
                _mk_wf_node(
                    class_path="b9apack.bad_p_empty",
                    parent_class_path="",
                    node_id="wf_b9a_bad_pempty",
                    domain="b9apack",
                    tag="bad_pempty",
                    title="Empty Parent",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{}", "output_key": "result"}],
                ),
            ],
            # (c) Domain node claiming parent_class_path="system"
            [
                _mk_b9a_domain("b9apack", parent_class_path="system"),
            ],
            # (d) kind='instance' spoofing
            [
                {
                    "class_path": "b9apack",
                    "parent_class_path": None,
                    "node_id": "inst_b9a_spoof",
                    "kind": "instance",
                    "domain": "b9apack",
                    "tier": "system",
                    "title": "Spoof Instance",
                    "description": "Bad",
                    "owner_principal_id": "system",
                    "enabled": True,
                    "is_locked": True,
                    "allowed_surfaces": [],
                    "input_schema": {},
                    "output_schema": {},
                    "data": {},
                }
            ],
        ]

        for idx, nodes in enumerate(bad_cases):
            sealed_bad = pack_seal.seal_bundle(
                {"bundle_version": "2.0", "scope_mode": "domains", "domains": ["b9apack"], "settings": [], "nodes": nodes},
                pack_id="b9apack.core",
                publisher_id="b9apub",
                key_id="k1",
                pack_version="1.0.0",
                pack_seq=1,
                private_key_pkcs8_der=priv,
            )
            with pytest.raises(CapabilityDeniedException, match=r"1003"):
                pack_seal.verify_sealed_bundle(sealed_bad, instance_root="flockvsbx", use_cache=False)

        # Direct SQL fn_package_import_sealed_pack defense-in-depth checks
        fake_manifest = {
            "manifest_version": pack_seal.MANIFEST_VERSION,
            "suite": crypto_pqc.SUITE_MLDSA87,
            "pack_id": "b9apack.core",
            "publisher_id": "b9apub",
            "key_id": "k1",
            "pack_version": "1.0.0",
            "pack_seq": 1,
            "manifest_digest": "ab" * 64,
            "signature_b64": "AQ==",
        }
        for sql_bad_node in (
            {
                "class_path": "b9apack.sql_spoof_dom",
                "parent_class_path": "b9apack",
                "node_id": "wf_sql_spoof_dom",
                "kind": "workflow",
                "domain": "system",
                "tier": "primitive",
                "title": "Spoof",
                "description": "",
                "owner_principal_id": "system",
                "enabled": True,
                "is_locked": True,
                "allowed_surfaces": ["uds"],
                "input_schema": {},
                "output_schema": {},
                "data": {},
                "pack_seal": {"pack_id": "b9apack.core", "publisher_id": "b9apub", "manifest_digest": "ab" * 64},
            },
            {
                "class_path": "b9apack.sql_spoof_parent",
                "parent_class_path": "$INSTANCE",
                "node_id": "wf_sql_spoof_par",
                "kind": "workflow",
                "domain": "b9apack",
                "tier": "primitive",
                "title": "Spoof",
                "description": "",
                "owner_principal_id": "system",
                "enabled": True,
                "is_locked": True,
                "allowed_surfaces": ["uds"],
                "input_schema": {},
                "output_schema": {},
                "data": {},
                "pack_seal": {"pack_id": "b9apack.core", "publisher_id": "b9apub", "manifest_digest": "ab" * 64},
            },
        ):
            with pytest.raises(Exception, match=r"1003"):
                _owner_db_q(
                    "SELECT public.fn_package_import_sealed_pack($1::jsonb, $2::jsonb, 1.0) AS res;",
                    [json.dumps(fake_manifest), json.dumps([sql_bad_node])],
                )
    finally:
        _cleanup_synthetic_b9a()
        _restore_trust_store(orig_trust_bytes)


def test_remediation_f4_under_lock_downgrade_and_non_replayable_rollback() -> None:
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else b'{"publishers": []}\n'
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")

    try:
        _cleanup_synthetic_b9a()
        _write_trust_store([
            {
                "publisher_id": "b9apub",
                "key_id": "k1",
                "suite": crypto_pqc.SUITE_MLDSA87,
                "revoked": False,
                "not_after": "2099-01-01T00:00:00Z",
                "allowed_prefixes": ["b9apack."],
                "public_key_spki_b64": pub_b64,
            }
        ])

        wf_ping = _mk_wf_node(
            class_path="b9apack.ping",
            parent_class_path="b9apack",
            node_id="wf_b9a_ping",
            domain="b9apack",
            tag="ping",
            title="Ping",
            steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'v': 1} | tojson }}", "output_key": "result"}],
        )
        base_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["b9apack"],
            "settings": [],
            "nodes": [_mk_b9a_domain("b9apack"), wf_ping],
        }

        # Partial allow_downgrade_to_seq rejected in seal_bundle [1004]
        with pytest.raises(InvalidParamsError):
            pack_seal.seal_bundle(
                base_bundle,
                pack_id="b9apack.core",
                publisher_id="b9apub",
                key_id="k1",
                pack_version="1.0.0",
                pack_seq=1,
                private_key_pkcs8_der=priv,
                allow_downgrade_to_seq=1,
            )

        # Signed legacy manifest with ONLY allow_downgrade_to_seq rejected [1005]
        s_v1 = pack_seal.seal_bundle(
            base_bundle,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=priv,
        )
        legacy_bundle = copy.deepcopy(s_v1)
        legacy_unsigned = pack_seal._strip_manifest_signature(legacy_bundle["pack_manifest"])
        legacy_unsigned["allow_downgrade_to_seq"] = 1
        legacy_bundle["pack_manifest"] = _sign_arbitrary_manifest(legacy_unsigned, priv)
        with pytest.raises(SealedPackIntegrityError):
            pack_seal.verify_sealed_bundle(
                legacy_bundle,
                existing_install={"pack_id": "b9apack.core", "publisher_id": "b9apub", "pack_seq": 2},
                use_cache=False,
            )

        # Install seq=1 then seq=2
        assert _run_wf("system.package.import_bundle", {"bundle": s_v1, "import_mode": "merge", "dry_run": False})["pack_seq"] == 1
        s_v2 = pack_seal.seal_bundle(
            base_bundle,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="2.0.0",
            pack_seq=2,
            private_key_pkcs8_der=priv,
        )
        assert _run_wf("system.package.import_bundle", {"bundle": s_v2, "import_mode": "merge", "dry_run": False})["pack_seq"] == 2

        # Expired rollback triple fails [1005]
        s_rb_expired = pack_seal.seal_bundle(
            base_bundle,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.1",
            pack_seq=1,
            private_key_pkcs8_der=priv,
            allow_downgrade_to_seq=1,
            allow_downgrade_from_seq=2,
            allow_downgrade_expires_at="2020-01-01T00:00:00Z",
        )
        with pytest.raises(FlockError, match=r"1005"):
            _run_wf("system.package.import_bundle", {"bundle": s_rb_expired, "import_mode": "merge", "dry_run": False})

        # Mismatched from_seq rollback triple fails [1005]
        future_exp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        s_rb_wrong_from = pack_seal.seal_bundle(
            base_bundle,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.2",
            pack_seq=1,
            private_key_pkcs8_der=priv,
            allow_downgrade_to_seq=1,
            allow_downgrade_from_seq=99,
            allow_downgrade_expires_at=future_exp,
        )
        with pytest.raises(FlockError, match=r"1005"):
            _run_wf("system.package.import_bundle", {"bundle": s_rb_wrong_from, "import_mode": "merge", "dry_run": False})

        # Valid signed rollback (2 -> 1) succeeds ONCE...
        s_rb_valid = pack_seal.seal_bundle(
            base_bundle,
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.3",
            pack_seq=1,
            private_key_pkcs8_der=priv,
            allow_downgrade_to_seq=1,
            allow_downgrade_from_seq=2,
            allow_downgrade_expires_at=future_exp,
        )
        rb_res = _run_wf("system.package.import_bundle", {"bundle": s_rb_valid, "import_mode": "merge", "dry_run": False})
        assert rb_res["pack_seq"] == 1

        # ...and replaying the same rollback fails [1005] (installed pack_seq is now 1 != from_seq=2)
        with pytest.raises(FlockError, match=r"1005"):
            _run_wf("system.package.import_bundle", {"bundle": s_rb_valid, "import_mode": "merge", "dry_run": False})

        # Direct SQL fn_package_import_sealed_pack under-lock anti-downgrade & publisher lock enforcement
        inst_nodes_json = json.dumps(s_rb_valid["nodes"])
        with pytest.raises(Exception, match=r"1005"):
            _owner_db_q(
                "SELECT public.fn_package_import_sealed_pack($1::jsonb, $2::jsonb, 1.0) AS res;",
                [json.dumps(s_v1["pack_manifest"]), json.dumps(s_v1["nodes"])],
            )
        with pytest.raises(Exception, match=r"1005"):
            _owner_db_q(
                "SELECT public.fn_package_import_sealed_pack($1::jsonb, $2::jsonb, 1.0) AS res;",
                [json.dumps(s_rb_expired["pack_manifest"]), inst_nodes_json],
            )
        evil_manifest = dict(s_v2["pack_manifest"], publisher_id="evilpub")
        evil_nodes = [dict(n, pack_seal=dict(n["pack_seal"], publisher_id="evilpub")) for n in s_v2["nodes"]]
        with pytest.raises(Exception, match=r"1005"):
            _owner_db_q(
                "SELECT public.fn_package_import_sealed_pack($1::jsonb, $2::jsonb, 1.0) AS res;",
                [json.dumps(evil_manifest), json.dumps(evil_nodes)],
            )
    finally:
        _cleanup_synthetic_b9a()
        _restore_trust_store(orig_trust_bytes)


def test_remediation_f5_signature_bound_manifest_cache() -> None:
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else b'{"publishers": []}\n'
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")

    try:
        _write_trust_store([
            {
                "publisher_id": "b9apub",
                "key_id": "k1",
                "suite": crypto_pqc.SUITE_MLDSA87,
                "revoked": False,
                "not_after": "2099-01-01T00:00:00Z",
                "allowed_prefixes": ["b9apack."],
                "public_key_spki_b64": pub_b64,
            }
        ])
        wf_ping = _mk_wf_node(
            class_path="b9apack.ping",
            parent_class_path="b9apack",
            node_id="wf_b9a_ping",
            domain="b9apack",
            tag="ping",
            title="Ping",
            steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'v': 1} | tojson }}", "output_key": "result"}],
        )
        sealed = pack_seal.seal_bundle(
            {"bundle_version": "2.0", "scope_mode": "domains", "domains": ["b9apack"], "settings": [], "nodes": [_mk_b9a_domain("b9apack"), wf_ping]},
            pack_id="b9apack.core",
            publisher_id="b9apub",
            key_id="k1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=priv,
        )
        manifest = sealed["pack_manifest"]

        # Warm _MANIFEST_VERIFY_CACHE
        first = pack_seal.verify_manifest_signature(manifest, use_cache=True)
        assert first["manifest_sig"] == manifest["signature_b64"]

        # Empty signature_b64 MUST fail [1005] despite warm cache
        empty_sig = dict(manifest, signature_b64="")
        with pytest.raises(SealedPackIntegrityError):
            pack_seal.verify_manifest_signature(empty_sig, use_cache=True)

        # Missing signature_b64 MUST fail [1005] despite warm cache
        missing_sig = dict(manifest)
        missing_sig.pop("signature_b64", None)
        with pytest.raises(SealedPackIntegrityError):
            pack_seal.verify_manifest_signature(missing_sig, use_cache=True)

        # Corrupted signature_b64 MUST miss cache and fail ML-DSA-87 verification [1005]
        raw_sig = bytearray(base64.b64decode(manifest["signature_b64"]))
        raw_sig[len(raw_sig) // 2] ^= 0xFF
        bad_sig = dict(manifest, signature_b64=base64.b64encode(bytes(raw_sig)).decode("ascii"))
        with pytest.raises(SealedPackIntegrityError):
            pack_seal.verify_manifest_signature(bad_sig, use_cache=True)

        # Original valid signature still hits cache cleanly
        second = pack_seal.verify_manifest_signature(manifest, use_cache=True)
        assert second["manifest_sig"] == manifest["signature_b64"]
    finally:
        pack_seal.clear_manifest_verify_cache()
        _restore_trust_store(orig_trust_bytes)
