#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""
Batch 16A Verification Suite:
  - Self-contained `ui_assets` contract validation (`[1004]`)
  - ML-DSA-87 manifest `asset_digests` integrity & `pack_id` scoping (`[1005]`/`[1003]`)
  - Legacy asset-less sealed pack backward compatibility
  - Live air-gapped EKV pack asset serving (`X-Flock-Pack-Asset-Source: ekv`, ETag/304,
    immutable Cache-Control, nosniff, CSP) with ZERO files on disk
  - Immediate HTTP 404 after both `uninstall_pack` and `uninstall_domain`
  - `FORCE RLS` blocking `flock_app` tampering on sealed `public.pack_ui_assets`
  - One-command `./fos pack export` round-trip (unsealed & sealed + `--www-dir` + Core-14 rejection)
  - Self-contained `triage` pack embedding `triage_queue.js` and serving strictly from EKV
"""

from __future__ import annotations

import asyncio
import base64
import copy
import datetime
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from packs.triage.build_pack import PACK_EXTENSION_HOOKS, build_triage_bundle
from sdk.crypto_pqc import SUITE_MLDSA87, get_default_provider
from sdk.exceptions import CapabilityDeniedException, InvalidParamsError, SealedPackIntegrityError
from sdk.ipc.client import UdsClient
from sdk.pack_seal import (
    MAX_PACK_UI_ASSET_BYTES,
    MAX_PACK_UI_ASSET_FILES,
    MAX_PACK_UI_ASSETS_TOTAL_BYTES,
    _write_trust_store_in_place,
    clear_manifest_verify_cache,
    cli_main as pack_cli_main,
    compute_ui_asset_digest,
    jcs_canonicalize,
    load_ui_assets_from_dir,
    seal_bundle,
    validate_ui_assets,
    verify_sealed_bundle,
)

INSTANCE = os.environ.get("FLOCK_INSTANCE") or "flockvsbx"
PORT_OFFSET = int(os.environ.get("FLOCK_PORT_OFFSET") or "10000")
IPC_DIR = os.environ.get("FLOCK_IPC_DIR") or f"/tmp/{INSTANCE}_ipc"
WF_SOCK = os.path.join(IPC_DIR, "workflow.sock")
DB_SOCK = os.path.join(IPC_DIR, "database.sock")
PORTAL_HTTP_URL = f"http://127.0.0.1:{8085 + PORT_OFFSET}"
TRUST_FILE = REPO_ROOT / "secrets" / "pack_publishers.json"


def _db_q(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    async def _run() -> list[dict[str, Any]]:
        c = UdsClient(DB_SOCK, timeout=15.0)
        try:
            r = await c.call("query", {"query": sql, "params": params or []})
            assert r.get("status") != "error", f"DB query error: {r}"
            return list(r.get("data") or [])
        finally:
            await c.close()

    return asyncio.run(_run())


def _db_x(sql: str, params: list[Any] | None = None) -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        c = UdsClient(DB_SOCK, timeout=15.0)
        try:
            r = await c.call("execute", {"query": sql, "params": params or []})
            return r
        finally:
            await c.close()

    return asyncio.run(_run())


def _run_wf(class_path: str, context: dict[str, Any], *, principal_id: str = "principal_operator") -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        c = UdsClient(WF_SOCK, timeout=60.0)
        try:
            res = await c.call(
                "trigger_run",
                {
                    "tag_or_id": class_path,
                    "context": context,
                    "caller": "uds",
                    "principal_id": principal_id,
                    "sync": True,
                },
            )
        finally:
            await c.close()
        assert res.get("status") == "ok", f"{class_path} UDS error: {res}"
        data = res.get("data", res)
        assert data.get("status") == "completed", f"{class_path} failed: {data}"
        return (data.get("output") or {}).get("result")

    return asyncio.run(_run())


def _http_req(path: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
    req = urllib.request.Request(f"{PORTAL_HTTP_URL}{path}", headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, body


def _make_minimal_domain_bundle(dom: str, *, include_ui_assets: dict[str, str] | None = None) -> dict[str, Any]:
    nodes = [
        {
            "class_path": dom,
            "parent_class_path": "$INSTANCE",
            "node_id": f"dom_{dom}",
            "kind": "domain",
            "domain": dom,
            "tier": "primitive",
            "title": f"Smoke {dom}",
            "description": f"Ephemeral Batch 16A test domain {dom}.",
            "owner_principal_id": "system",
            "enabled": True,
            "is_locked": False,
            "allowed_surfaces": [],
            "input_schema": {},
            "output_schema": {},
            "data": {"icon": "box"},
        },
        {
            "class_path": f"{dom}.ping",
            "parent_class_path": dom,
            "node_id": f"wf_{dom}_ping",
            "kind": "workflow",
            "domain": dom,
            "tier": "primitive",
            "title": f"{dom} Ping",
            "description": "Simple health workflow.",
            "owner_principal_id": "system",
            "enabled": True,
            "is_locked": False,
            "allowed_surfaces": ["uds"],
            "input_schema": {},
            "output_schema": {},
            "data": {
                "workflow_id": f"wf_{dom}_ping",
                "tag": "ping",
                "category": dom,
                "tier": "primitive",
                "default_role": "admin",
                "ai_invokable": False,
                "is_template": False,
                "render_mode": "standard",
                "steps": [
                    {
                        "id": "ok_step",
                        "type": "transform",
                        "depends_on": [],
                        "mapping": {"ok": True},
                        "output_key": "result",
                    }
                ],
                "output_mapping": {},
            },
        },
    ]
    bundle: dict[str, Any] = {
        "bundle_version": "2.0",
        "scope_mode": "domains",
        "domains": [dom],
        "include_settings": True,
        "counts": {
            "nodes": len(nodes),
            "settings": 0,
            "modes": 0,
            "workpools": 0,
            "engines": 0,
            "profiles": 0,
            "seed_skills": 0,
            "auth_providers": 0,
        },
        "nodes": nodes,
        "settings": [],
        "modes": [],
        "workpools": [],
        "engines": [],
        "profiles": [],
        "seed_skills": [],
        "auth_providers": [],
    }
    if include_ui_assets is not None:
        bundle["ui_assets"] = include_ui_assets
        bundle["counts"]["ui_assets"] = len(include_ui_assets)
    return bundle


def _make_trust_entry(pub_id: str, key_id: str, spki_der: bytes, prefixes: list[str]) -> dict[str, Any]:
    not_after = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30)).isoformat().replace("+00:00", "Z")
    return {
        "publisher_id": pub_id,
        "key_id": key_id,
        "suite": SUITE_MLDSA87,
        "public_key_spki_b64": base64.b64encode(spki_der).decode("ascii"),
        "allowed_prefixes": prefixes,
        "not_after": not_after,
        "revoked": False,
    }


def test_ui_assets_validation_rules() -> None:
    ok = validate_ui_assets({
        "widget.js": "export const ok = true;\n",
        "styles.css": ".x { color: inherit; }\n",
        "logo.svg": "<svg xmlns='http://www.w3.org/2000/svg'></svg>",
    })
    assert list(ok.keys()) == ["logo.svg", "styles.css", "widget.js"]
    assert validate_ui_assets(None) == {}
    assert validate_ui_assets({}) == {}

    bad_cases = [
        "not-a-dict",
        {"../evil.js": "x"},
        {"sub/file.js": "x"},
        {".hidden.js": "x"},
        {"index.html": "<html></html>"},
        {"script.py": "print(1)"},
        {"bad..name.js": "x"},
        {"nul.js": "abc\x00def"},
        {"non_str.js": 123},
        {"big.js": "a" * (MAX_PACK_UI_ASSET_BYTES + 1)},
        {f"f{i}.js": "x" for i in range(MAX_PACK_UI_ASSET_FILES + 1)},
        {f"t{i}.js": "a" * (450 * 1024) for i in range(5)},  # 2.25 MB > 2 MB total
    ]
    for idx, case in enumerate(bad_cases):
        with pytest.raises(InvalidParamsError) as ei:
            validate_ui_assets(case)
        assert "[1004]" in str(ei.value), f"case {idx}: {ei.value}"

    assert MAX_PACK_UI_ASSETS_TOTAL_BYTES == 2 * 1024 * 1024


def test_mldsa87_asset_digests_integrity_and_legacy_compat(tmp_path: Path) -> None:
    prov = get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    trust_path = tmp_path / "pack_publishers.json"
    trust_path.write_text(
        json.dumps({
            "publishers": [
                _make_trust_entry("pub_t", "k1", pub, ["smoke16a.", "triage."]),
            ]
        }),
        encoding="utf-8",
    )

    # 1. Legacy asset-less pack omits asset_digests and stays backward-compatible
    legacy_bundle = _make_minimal_domain_bundle("smoke16a")
    sealed_legacy = seal_bundle(
        legacy_bundle,
        pack_id="smoke16a",
        publisher_id="pub_t",
        key_id="k1",
        pack_version="1.0.0",
        pack_seq=1,
        private_key_pkcs8_der=priv,
    )
    assert "asset_digests" not in sealed_legacy["pack_manifest"]
    ver_legacy = verify_sealed_bundle(sealed_legacy, trust_file_path=trust_path, use_cache=False)
    assert ver_legacy["ui_assets"] == {}

    # Attaching unsigned ui_assets to an asset-less manifest MUST fail [1005]
    injected = copy.deepcopy(sealed_legacy)
    injected["ui_assets"] = {"evil.js": "console.log('pwn')"}
    with pytest.raises(SealedPackIntegrityError) as ei:
        verify_sealed_bundle(injected, trust_file_path=trust_path, use_cache=False)
    assert "[1005]" in str(ei.value)

    # 2. Triage self-contained pack embeds triage_queue.js and detects 1-byte tamper / extra / missing
    triage_raw = build_triage_bundle()
    assert "triage_queue.js" in triage_raw.get("ui_assets", {})
    assert triage_raw["counts"]["ui_assets"] == 1
    jcs_canonicalize(triage_raw, allow_floats=False)

    triage_sealed = seal_bundle(
        triage_raw,
        pack_id="triage",
        publisher_id="pub_t",
        key_id="k1",
        pack_version="1.1.0",
        pack_seq=2,
        private_key_pkcs8_der=priv,
        extension_hooks=list(PACK_EXTENSION_HOOKS),
    )
    assert "triage_queue.js" in triage_sealed["pack_manifest"]["asset_digests"]
    ver_triage = verify_sealed_bundle(triage_sealed, trust_file_path=trust_path, use_cache=False)
    assert ver_triage["ui_assets"]["triage_queue.js"] == triage_raw["ui_assets"]["triage_queue.js"]

    # Tamper 1 byte
    bad_byte = copy.deepcopy(triage_sealed)
    bad_byte["ui_assets"]["triage_queue.js"] = bad_byte["ui_assets"]["triage_queue.js"] + " "
    with pytest.raises(SealedPackIntegrityError) as ei:
        verify_sealed_bundle(bad_byte, trust_file_path=trust_path, use_cache=False)
    assert "[1005]" in str(ei.value)

    # Extra unsigned file
    bad_extra = copy.deepcopy(triage_sealed)
    bad_extra["ui_assets"]["extra.js"] = "export default 1;"
    with pytest.raises(SealedPackIntegrityError) as ei:
        verify_sealed_bundle(bad_extra, trust_file_path=trust_path, use_cache=False)
    assert "[1005]" in str(ei.value)

    # Missing signed file
    bad_miss = copy.deepcopy(triage_sealed)
    del bad_miss["ui_assets"]["triage_queue.js"]
    with pytest.raises(SealedPackIntegrityError) as ei:
        verify_sealed_bundle(bad_miss, trust_file_path=trust_path, use_cache=False)
    assert "[1005]" in str(ei.value)

    # Cross-prefix pack_id hijack MUST fail [1003]
    wrong_pub_trust = tmp_path / "wrong_trust.json"
    wrong_pub_trust.write_text(
        json.dumps({"publishers": [_make_trust_entry("pub_t", "k1", pub, ["otherdom."])]}),
        encoding="utf-8",
    )
    other_bundle = _make_minimal_domain_bundle("otherdom", include_ui_assets={"a.js": "export const x = 1;"})
    cross_sealed = seal_bundle(
        other_bundle,
        pack_id="triage",
        publisher_id="pub_t",
        key_id="k1",
        pack_version="1.0.0",
        pack_seq=1,
        private_key_pkcs8_der=priv,
    )
    with pytest.raises(CapabilityDeniedException) as ei:
        verify_sealed_bundle(cross_sealed, trust_file_path=wrong_pub_trust, use_cache=False)
    assert "[1003]" in str(ei.value)

    # load_ui_assets_from_dir rejects subdirectory and .html
    good_dir = tmp_path / "good_www"
    good_dir.mkdir()
    (good_dir / "a.js").write_text("export const a = 1;", encoding="utf-8")
    assert load_ui_assets_from_dir(good_dir) == {"a.js": "export const a = 1;"}
    (good_dir / "bad.html").write_text("<b>no</b>", encoding="utf-8")
    with pytest.raises(InvalidParamsError):
        load_ui_assets_from_dir(good_dir)

    assert compute_ui_asset_digest("a.js", "x") != compute_ui_asset_digest("b.js", "x")


def test_live_ekv_serving_uninstall_rls_export_and_triage(tmp_path: Path) -> None:
    if not os.path.exists(WF_SOCK) or not os.path.exists(DB_SOCK):
        pytest.skip("Live sandbox IPC sockets unavailable")

    orig_trust_bytes = TRUST_FILE.read_bytes()
    orig_trust = json.loads(orig_trust_bytes.decode("utf-8"))
    prov = get_default_provider()
    priv, pub = prov.generate_signing_keypair()

    # Track cleanup targets
    created_sealed_packs: list[str] = []
    created_unsealed_domains: list[str] = []

    try:
        # Temporarily trust ephemeral publisher for smoke16a. and triage. (in-place write preserves :ro bind inode)
        new_trust = copy.deepcopy(orig_trust)
        new_trust["publishers"].append(
            _make_trust_entry("pub_smoke16a", "k1", pub, ["smoke16a.", "smoke16b.", "triage."])
        )
        _write_trust_store_in_place(TRUST_FILE, new_trust)
        clear_manifest_verify_cache()

        # ── 1. Self-contained SEALED pack `smoke16a` (ZERO files on disk!) ──
        assert not (REPO_ROOT / "packs" / "smoke16a").exists()
        js_body = "export const batch = '16A';\n"
        sealed_16a = seal_bundle(
            _make_minimal_domain_bundle("smoke16a", include_ui_assets={"widget.js": js_body}),
            pack_id="smoke16a",
            publisher_id="pub_smoke16a",
            key_id="k1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=priv,
        )
        dry = _run_wf(
            "system.package.import_bundle",
            {"bundle": sealed_16a, "import_mode": "merge", "dry_run": True},
        )
        assert dry["sealed_pack"] is True
        assert dry["counts"]["ui_assets"] == 1
        assert dry["ui_assets_to_upsert"] == ["widget.js"]

        applied = _run_wf(
            "system.package.import_bundle",
            {"bundle": sealed_16a, "import_mode": "merge", "dry_run": False},
        )
        created_sealed_packs.append("smoke16a")
        assert applied["status"] == "applied"
        assert applied["counts"]["ui_assets"] == 1

        # Serve strictly from air-gapped EKV (versioned => immutable, unversioned => no-cache, ETag => 304)
        st, hdrs, body = _http_req("/packs/smoke16a/widget.js?v=1")
        assert st == 200, f"expected 200 from EKV, got {st} ({body})"
        assert body == js_body
        assert hdrs.get("x-flock-pack-asset-source") == "ekv"
        assert hdrs.get("content-type", "").startswith("application/javascript")
        assert hdrs.get("cache-control") == "public, max-age=31536000, immutable"
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert "default-src 'self'" in hdrs.get("content-security-policy", "")
        etag = hdrs.get("etag", "")
        assert etag.startswith('"') and etag.endswith('"')

        st_304, _, _ = _http_req("/packs/smoke16a/widget.js?v=1", headers={"If-None-Match": etag})
        assert st_304 == 304

        st_nc, hdrs_nc, _ = _http_req("/packs/smoke16a/widget.js")
        assert st_nc == 200
        assert hdrs_nc.get("cache-control") == "no-cache"

        # list_installed reports ui_asset_count == 1
        inst_inv = _run_wf("system.package.list_installed", {})
        sm_entry = next(p for p in inst_inv["sealed_packs"] if p["pack_id"] == "smoke16a")
        assert sm_entry["ui_asset_count"] == 1

        # FORCE RLS prevents flock_app from mutating sealed pack_ui_assets rows
        upd_res = _db_x(
            "UPDATE public.pack_ui_assets SET content = 'tampered' WHERE pack_id = 'smoke16a' AND filename = 'widget.js';"
        )
        assert upd_res.get("status") == "error" or _db_q(
            "SELECT content FROM public.pack_ui_assets WHERE pack_id = 'smoke16a' AND filename = 'widget.js';"
        )[0]["content"] == js_body

        # ./fos pack export preserves existing sealed pack_manifest + ui_assets without --seal (Q3=A)
        reexp_path = tmp_path / "smoke16a_reexport.flock.json"
        pack_cli_main([
            "export", "--domain", "smoke16a", "--out", str(reexp_path), "--ipc-dir", IPC_DIR,
        ])
        reexp = json.loads(reexp_path.read_text(encoding="utf-8"))
        assert reexp["ui_assets"] == {"widget.js": js_body}
        assert reexp["pack_manifest"]["pack_id"] == "smoke16a"
        verify_sealed_bundle(reexp, trust_file_path=TRUST_FILE, use_cache=False)

        # Uninstall sealed pack -> immediate HTTP 404
        uninst = _run_wf("system.package.uninstall_pack", {"pack_id": "smoke16a"})
        created_sealed_packs.remove("smoke16a")
        assert uninst["status"] == "uninstalled"
        assert uninst["deleted_ui_assets_count"] == 1
        st_gone, _, _ = _http_req("/packs/smoke16a/widget.js?v=1")
        assert st_gone == 404

        # ── 2. Unsealed domain `smoke16b` with embedded CSS (ZERO files on disk!) ──
        assert not (REPO_ROOT / "packs" / "smoke16b").exists()
        css_body = ".smoke16b { display: flex; }\n"
        unsealed_16b = _make_minimal_domain_bundle("smoke16b", include_ui_assets={"style.css": css_body})
        u_dry = _run_wf(
            "system.package.import_bundle",
            {"bundle": unsealed_16b, "import_mode": "merge", "dry_run": True},
        )
        assert u_dry["counts"]["ui_assets"] == 1
        assert u_dry["ui_assets_to_upsert"] == ["style.css"]

        u_app = _run_wf(
            "system.package.import_bundle",
            {"bundle": unsealed_16b, "import_mode": "merge", "dry_run": False},
        )
        created_unsealed_domains.append("smoke16b")
        assert u_app["counts"]["ui_assets"] == 1

        st_css, hdrs_css, body_css = _http_req("/packs/smoke16b/style.css?v=1")
        assert st_css == 200
        assert body_css == css_body
        assert hdrs_css.get("x-flock-pack-asset-source") == "ekv"
        assert hdrs_css.get("content-type", "").startswith("text/css")

        # Export via `system.package.export_bundle` preserves unsealed ui_assets
        exp_16b = _run_wf(
            "system.package.export_bundle",
            {"scope_mode": "domains", "domains": ["smoke16b"], "include_settings": True},
        )
        assert exp_16b["ui_assets"] == {"style.css": css_body}
        assert exp_16b["counts"]["ui_assets"] == 1

        # ./fos pack export --www-dir --seal round-trip & Core-14 rejection
        with pytest.raises(SealedPackIntegrityError) as ei_core:
            pack_cli_main(["export", "--domain", "system", "--out", str(tmp_path / "bad.json"), "--ipc-dir", IPC_DIR])
        assert "[1005]" in str(ei_core.value)

        key_path = tmp_path / "pub.priv.der"
        key_path.write_bytes(priv)
        www_dir = tmp_path / "www_16b"
        www_dir.mkdir()
        (www_dir / "style.css").write_text(".smoke16b { display: grid; }\n", encoding="utf-8")
        sealed_out = tmp_path / "smoke16b.flock.json"
        pack_cli_main([
            "export", "--domain", "smoke16b", "--out", str(sealed_out),
            "--www-dir", str(www_dir), "--seal",
            "--key", str(key_path), "--pack-id", "smoke16b",
            "--publisher-id", "pub_smoke16a", "--key-id", "k1",
            "--pack-version", "1.2.0", "--pack-seq", "3",
            "--ipc-dir", IPC_DIR,
        ])
        exported_sealed = json.loads(sealed_out.read_text(encoding="utf-8"))
        ver_exp = verify_sealed_bundle(exported_sealed, trust_file_path=TRUST_FILE, use_cache=False)
        assert ver_exp["ui_assets"]["style.css"] == ".smoke16b { display: grid; }\n"

        # Uninstall unsealed domain -> immediate HTTP 404
        u_del = _run_wf(
            "system.package.uninstall_domain",
            {"domain": "smoke16b", "confirm_domain": "smoke16b", "purge_data_records": True},
        )
        created_unsealed_domains.remove("smoke16b")
        assert u_del["removed_ui_assets"] == 1
        st_css_gone, _, _ = _http_req("/packs/smoke16b/style.css?v=1")
        assert st_css_gone == 404

        # ── 3. Self-contained `triage` pack serves triage_queue.js from EKV (precedence over disk) ──
        triage_sealed = seal_bundle(
            build_triage_bundle(),
            pack_id="triage",
            publisher_id="pub_smoke16a",
            key_id="k1",
            pack_version="1.1.0",
            pack_seq=2,
            private_key_pkcs8_der=priv,
            extension_hooks=list(PACK_EXTENSION_HOOKS),
        )
        t_app = _run_wf(
            "system.package.import_bundle",
            {"bundle": triage_sealed, "import_mode": "merge", "dry_run": False},
        )
        created_sealed_packs.append("triage")
        assert t_app["counts"]["ui_assets"] == 1
        st_tr, hdrs_tr, body_tr = _http_req("/packs/triage/triage_queue.js?v=8")
        assert st_tr == 200
        assert hdrs_tr.get("x-flock-pack-asset-source") == "ekv"
        assert "createModule" in body_tr
    finally:
        for pid in list(created_sealed_packs):
            try:
                _run_wf("system.package.uninstall_pack", {"pack_id": pid})
            except Exception:
                pass
        for dom in list(created_unsealed_domains):
            try:
                _run_wf("system.package.uninstall_domain", {"domain": dom, "confirm_domain": dom, "purge_data_records": True})
            except Exception:
                pass
        # Restore original trust store in-place (preserving inode)
        _write_trust_store_in_place(TRUST_FILE, orig_trust)
        clear_manifest_verify_cache()
        assert _db_q("SELECT count(*)::int AS c FROM public.pack_installs;")[0]["c"] == 0
        assert _db_q("SELECT count(*)::int AS c FROM public.pack_ui_assets;")[0]["c"] == 0
