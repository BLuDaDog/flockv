#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 9A.5 Verification Suite: PostgreSQL Least-Privilege Roles, FORCE RLS, & Extended Query Hardening."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import os
from pathlib import Path
import sys
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli import release_deploy
from sdk import crypto_pqc
from sdk import pack_seal
from sdk.exceptions import CapabilityDeniedException, FlockError, SealedPackIntegrityError
from sdk.ipc.client import UdsClient
from tests.test_batch9a_pqc_tls_and_pack_seal import (
    DB_SOCK,
    INSTANCE,
    TRUST_PATH,
    _db_q,
    _mk_b9a_domain,
    _mk_wf_node,
    _owner_db_x,
    _restore_trust_store,
    _run_wf,
    _write_trust_store,
)


async def _db_uds_call(action: str, params: dict[str, Any]) -> Any:
    cli = UdsClient(DB_SOCK, timeout=30.0)
    try:
        res = await cli.call(action, params)
        if isinstance(res, dict) and res.get("status") == "error":
            raise FlockError(str(res.get("error") or res))
        return res.get("data", res) if isinstance(res, dict) else res
    finally:
        await cli.close()


def _db_uds(action: str, params: dict[str, Any]) -> Any:
    return asyncio.run(_db_uds_call(action, params))


def _cleanup_b9a5() -> None:
    _owner_db_x("DELETE FROM public.pack_installs WHERE pack_id LIKE 'b9a5%';")
    _owner_db_x("DELETE FROM public.mode_overrides WHERE target_class_path LIKE 'b9a5%';")
    _owner_db_x(
        "DELETE FROM public.catalog_edges "
        "WHERE source_class_path LIKE 'b9a5%' OR target_class_path LIKE 'b9a5%';"
    )
    _owner_db_x("DELETE FROM public.catalog_revisions WHERE class_path LIKE 'b9a5%';")
    _owner_db_x(
        "DELETE FROM public.audit_ledger "
        "WHERE payload::text LIKE '%b9a5%' OR resource LIKE 'b9a5%';"
    )
    _owner_db_x(
        "DELETE FROM public.workflow_runs "
        "WHERE workflow_id LIKE 'wf_b9a5%' OR workflow_id LIKE 'b9a5%' OR tag LIKE 'b9a5%' "
        "   OR COALESCE(context_json->>'class_path', '') LIKE 'b9a5%';"
    )
    _owner_db_x("UPDATE public.catalog_nodes SET pack_seal = NULL, is_locked = false WHERE class_path LIKE 'b9a5%';")
    _owner_db_x(
        "DELETE FROM public.catalog_nodes WHERE class_path LIKE 'b9a5%' "
        "AND class_path <> 'b9a5pack' AND class_path <> 'b9a5plain';"
    )
    _owner_db_x("DELETE FROM public.catalog_nodes WHERE class_path IN ('b9a5pack', 'b9a5plain');")


def test_b9a5_database_container_least_privilege_posture_and_rls() -> None:
    """Verify flockvsbx_database mounts zero superuser creds, connects as flock_app, and enforces FORCE RLS with 0 SECDEF."""
    db_ctr = f"{INSTANCE}_database"
    st, info = release_deploy._docker_json_request("GET", f"/containers/{db_ctr}/json")
    assert st == 200 and info.get("State", {}).get("Running") is True

    mounts = info.get("Mounts") or []
    mount_srcs = [str(m.get("Source") or "") for m in mounts]
    mount_dsts = [str(m.get("Destination") or "") for m in mounts]
    assert not any(s.endswith("/secrets/postgres.env") for s in mount_srcs), f"{db_ctr} must NEVER mount postgres.env: {mount_srcs}"
    assert "/run/secrets/postgres.env" not in mount_dsts
    assert "/run/secrets/postgres_runtime.env" in mount_dsts
    assert "/run/secrets/pack_publishers.json" in mount_dsts
    assert "/run/secrets/pack_ipc_token.env" in mount_dsts

    env_items = (info.get("Config") or {}).get("Env") or []
    assert not any(str(e).startswith("FLOCK_POSTGRES_ENV_FILE=") for e in env_items)
    assert any(str(e) == "FLOCK_POSTGRES_RUNTIME_ENV_FILE=/run/secrets/postgres_runtime.env" for e in env_items)

    # Check active connection role via database.sock
    role_rows = _db_q("SELECT current_user, session_user;")
    assert role_rows == [{"current_user": "flock_app", "session_user": "flock_app"}]

    # Check PostgreSQL role flags and schema privileges
    pg_roles = _db_q(
        "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolcanlogin, rolreplication, rolbypassrls "
        "FROM pg_roles WHERE rolname IN ('flock_app', 'flock_pack_installer') ORDER BY rolname;"
    )
    assert len(pg_roles) == 2
    for r in pg_roles:
        assert r["rolcanlogin"] is True
        assert r["rolsuper"] is False
        assert r["rolcreatedb"] is False
        assert r["rolcreaterole"] is False
        assert r["rolreplication"] is False
        assert r["rolbypassrls"] is False

    pub_privs = _db_q(
        "SELECT has_schema_privilege('public', 'public', 'CREATE') AS pub_create, "
        "       has_schema_privilege('flock_app', 'public', 'CREATE') AS app_create, "
        "       has_database_privilege('flock_app', current_database(), 'TEMP') AS app_temp, "
        "       has_table_privilege('flock_app', 'public.catalog_nodes', 'TRUNCATE') AS app_trunc, "
        "       has_table_privilege('flock_app', 'public.pack_installs', 'INSERT') AS app_pi_ins, "
        "       has_table_privilege('flock_app', 'public.pack_installs', 'SELECT') AS app_pi_sel, "
        "       has_function_privilege('flock_app', 'public.fn_package_import_sealed_pack(jsonb,jsonb,double precision,jsonb)', 'EXECUTE') AS app_imp_seal, "
        "       has_function_privilege('flock_app', 'public.fn_package_uninstall_pack(text,text)', 'EXECUTE') AS app_uninst_seal;"
    )[0]
    assert pub_privs["pub_create"] is False
    assert pub_privs["app_create"] is False
    assert pub_privs["app_temp"] is True
    assert pub_privs["app_trunc"] is False
    assert pub_privs["app_pi_ins"] is False
    assert pub_privs["app_pi_sel"] is True
    assert pub_privs["app_imp_seal"] is False
    assert pub_privs["app_uninst_seal"] is False

    # Zero SECURITY DEFINER functions in public
    secdef = _db_q(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = 'public' AND p.prosecdef;"
    )
    assert secdef == [], f"Unexpected SECURITY DEFINER functions in public: {secdef}"

    # FORCE RLS enabled on catalog_nodes and catalog_edges
    rls_rows = _db_q(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relname IN ('catalog_nodes', 'catalog_edges') "
        "ORDER BY c.relname;"
    )
    assert rls_rows == [
        {"relname": "catalog_edges", "relrowsecurity": True, "relforcerowsecurity": True},
        {"relname": "catalog_nodes", "relrowsecurity": True, "relforcerowsecurity": True},
    ]

    # introspect() never leaks internal verified-pack RPC methods
    intro = _db_uds("introspect", {"target": "summary"})
    actions = set((intro.get("actions") or {}).keys())
    assert "apply_verified_pack" not in actions
    assert "uninstall_verified_pack" not in actions


def test_b9a5_kernel_denials_rls_ipc_token_sync_and_pg_dump() -> None:
    """
    Exercise all Batch 9A.5 kernel denials through flockvsbx_database UDS (`flock_app`),
    plus Q1/Q3/Guardrail-2/Guardrail-3 guarantees.
    """
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else b'{"publishers": []}\n'
    prov = crypto_pqc.get_default_provider()
    priv, pub = prov.generate_signing_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")

    try:
        _cleanup_b9a5()
        _write_trust_store([
            {
                "publisher_id": "b9a5pub",
                "key_id": "k1",
                "suite": crypto_pqc.SUITE_MLDSA87,
                "revoked": False,
                "not_after": "2099-01-01T00:00:00Z",
                "allowed_prefixes": ["b9a5pack."],
                "public_key_spki_b64": pub_b64,
            }
        ])

        # Install an unsealed helper workflow for probe (i) and Guardrail-2 sync coexistence
        plain_bundle = {
            "bundle_version": "2.0",
            "scope_mode": "domains",
            "domains": ["b9a5plain"],
            "settings": [],
            "nodes": [
                _mk_b9a_domain("b9a5plain"),
                _mk_wf_node(
                    class_path="b9a5plain.ping",
                    parent_class_path="b9a5plain",
                    node_id="wf_b9a5_plain_ping",
                    domain="b9a5plain",
                    tag="ping",
                    title="Unsealed Plain Ping",
                    steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'plain': true} | tojson }}", "output_key": "result"}],
                    is_locked=False,
                ),
                _mk_wf_node(
                    class_path="b9a5plain.try_pack_apply",
                    parent_class_path="b9a5plain",
                    node_id="wf_b9a5_try_apply",
                    domain="b9a5plain",
                    tag="try_pack_apply",
                    title="Unauthorized Direct Apply Dispatch",
                    steps=[{
                        "id": "call_db",
                        "type": "service_dispatch",
                        "substrate": "database",
                        "action": "apply_verified_pack",
                        "params": {"bundle": {}, "ipc_token": "forged"},
                    }],
                    is_locked=False,
                ),
                _mk_wf_node(
                    class_path="b9a5plain.try_pack_uninst",
                    parent_class_path="b9a5plain",
                    node_id="wf_b9a5_try_uninst",
                    domain="b9a5plain",
                    tag="try_pack_uninst",
                    title="Unauthorized Direct Uninstall Dispatch",
                    steps=[{
                        "id": "call_db",
                        "type": "service_dispatch",
                        "substrate": "database",
                        "action": "uninstall_verified_pack",
                        "params": {"pack_id": "b9a5pack.core", "actor_pid": "attacker", "ipc_token": "forged"},
                    }],
                    is_locked=False,
                ),
            ],
        }
        assert _run_wf("system.package.import_bundle", {"bundle": plain_bundle, "import_mode": "merge", "dry_run": False})["status"] == "applied"

        wf_ping = _mk_wf_node(
            class_path="b9a5pack.ping",
            parent_class_path="b9a5pack",
            node_id="wf_b9a5_ping",
            domain="b9a5pack",
            tag="ping",
            title="B9A5 Sealed Ping",
            steps=[{"id": "ret", "type": "transform", "mapping": "{{ {'pong': 905} | tojson }}", "output_key": "result"}],
        )
        wf_caller = _mk_wf_node(
            class_path="b9a5pack.caller",
            parent_class_path="b9a5pack",
            node_id="wf_b9a5_caller",
            domain="b9a5pack",
            tag="caller",
            title="B9A5 Sealed Caller",
            steps=[
                {"id": "sub", "type": "workflow_call", "class_path": "b9a5pack.ping", "context": {}, "output_key": "sub"},
                {"id": "ret", "type": "transform", "mapping": "{{ steps.sub.result | tojson }}", "output_key": "result"},
            ],
        )
        sealed = pack_seal.seal_bundle(
            {
                "bundle_version": "2.0",
                "scope_mode": "domains",
                "domains": ["b9a5pack"],
                "settings": [],
                "nodes": [_mk_b9a_domain("b9a5pack"), wf_ping, wf_caller],
            },
            pack_id="b9a5pack.core",
            publisher_id="b9a5pub",
            key_id="k1",
            pack_version="1.0.0",
            pack_seq=1,
            private_key_pkcs8_der=priv,
        )
        imp = _run_wf("system.package.import_bundle", {"bundle": sealed, "import_mode": "merge", "dry_run": False})
        assert imp["status"] == "applied"
        assert _run_wf("b9a5pack.caller", {}) == {"pong": 905}

        # (a) COPY ... TO PROGRAM rejected for flock_app
        with pytest.raises(Exception) as exc_a:
            _db_uds("execute", {"query": "COPY (SELECT 1) TO PROGRAM 'id';", "params": []})
        assert "permission denied" in str(exc_a.value).lower() or "superuser" in str(exc_a.value).lower()

        # (b) ALTER TABLE ... DISABLE TRIGGER ALL rejected for flock_app
        with pytest.raises(Exception) as exc_b:
            _db_uds("execute", {"query": "ALTER TABLE public.catalog_nodes DISABLE TRIGGER ALL;", "params": []})
        assert "must be owner" in str(exc_b.value).lower()

        # (c) SET LOCAL session_replication_role = replica rejected for flock_app
        with pytest.raises(Exception) as exc_c:
            _db_uds("execute_returning", {"query": "SET LOCAL session_replication_role = replica;", "params": []})
        assert "permission denied" in str(exc_c.value).lower()

        # (d) TRUNCATE catalog_nodes rejected for flock_app
        with pytest.raises(Exception) as exc_d:
            _db_uds("execute", {"query": "TRUNCATE public.catalog_nodes;", "params": []})
        assert "permission denied" in str(exc_d.value).lower()

        # (e) Direct UPDATE / DELETE on sealed catalog_nodes & catalog_edges blocked by FORCE RLS
        upd_cnt = _db_uds("execute", {
            "query": "UPDATE public.catalog_nodes SET title = 'Tampered' WHERE class_path = $1::text;",
            "params": ["b9a5pack.ping"],
        })
        assert upd_cnt == 0
        del_cnt = _db_uds("execute", {
            "query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;",
            "params": ["b9a5pack.ping"],
        })
        assert del_cnt == 0
        # Trying to stamp pack_seal onto an unsealed row hits RLS WITH CHECK violation
        with pytest.raises(Exception) as exc_e1:
            _db_uds("execute", {
                "query": "UPDATE public.catalog_nodes SET pack_seal = '{\"pack_id\":\"fake\"}'::jsonb WHERE class_path = $1::text;",
                "params": ["b9a5plain.ping"],
            })
        assert "row-level security" in str(exc_e1.value).lower()

        # Sealed catalog_edges protected against DELETE and unauthorized INSERT by flock_app
        pre_edges = _db_q("SELECT edge_id FROM public.catalog_edges WHERE source_class_path LIKE 'b9a5pack%';")
        assert len(pre_edges) >= 1, f"Expected sealed catalog_edges for b9a5pack, got {pre_edges}"
        edge_del = _db_uds("execute", {
            "query": "DELETE FROM public.catalog_edges WHERE source_class_path LIKE 'b9a5pack%';",
            "params": [],
        })
        assert edge_del == 0
        with pytest.raises(Exception) as exc_e2:
            _db_uds("execute", {
                "query": "INSERT INTO public.catalog_edges (source_class_path, rel_type, target_class_path, metadata) VALUES ('b9a5pack.ping', 'calls_workflow', 'b9a5plain.ping', '{}'::jsonb);",
                "params": [],
            })
        assert "row-level security" in str(exc_e2.value).lower()

        still_ok = _db_q("SELECT title, pack_seal->>'pack_id' AS pid FROM public.catalog_nodes WHERE class_path = 'b9a5pack.ping';")
        assert still_ok == [{"title": "B9A5 Sealed Ping", "pid": "b9a5pack.core"}]

        # (f) Direct INSERT into catalog_nodes with forged pack_seal rejected by FORCE RLS
        with pytest.raises(Exception) as exc_f:
            _db_uds("execute", {
                "query": (
                    "INSERT INTO public.catalog_nodes "
                    "(class_path, parent_class_path, node_id, kind, domain, tier, title, description, owner_principal_id, enabled, is_locked, allowed_surfaces, input_schema, output_schema, data, pack_seal) "
                    "VALUES ('b9a5plain.forged', 'b9a5plain', 'wf_b9a5_forged', 'workflow', 'b9a5plain', 'primitive', 'Forged', '', 'system', true, true, '{}'::text[], '{}'::jsonb, '{}'::jsonb, '{}'::jsonb, '{\"pack_id\":\"fake\"}'::jsonb);"
                ),
                "params": [],
            })
        assert "row-level security" in str(exc_f.value).lower()

        # (g) Direct INSERT / UPDATE / DELETE on public.pack_installs rejected for flock_app
        for stmt in (
            "INSERT INTO public.pack_installs (pack_id, publisher_id, key_id, pack_version, pack_seq, manifest_digest, manifest_sig, manifest_json, node_list, installed_at) VALUES ('x','p','k','1',1,'d','s','{}'::jsonb,'[]'::jsonb,1.0);",
            "UPDATE public.pack_installs SET pack_seq = 999 WHERE pack_id = 'b9a5pack.core';",
            "DELETE FROM public.pack_installs WHERE pack_id = 'b9a5pack.core';",
        ):
            with pytest.raises(Exception) as exc_g:
                _db_uds("execute", {"query": stmt, "params": []})
            assert "permission denied" in str(exc_g.value).lower()

        # (h) Direct EXECUTE on fn_package_import_sealed_pack / fn_package_uninstall_pack rejected for flock_app
        for fn_stmt in (
            "SELECT public.fn_package_import_sealed_pack('{}'::jsonb, '[]'::jsonb, 1.0);",
            "SELECT public.fn_package_uninstall_pack('b9a5pack.core', 'attacker');",
        ):
            with pytest.raises(Exception) as exc_h:
                _db_uds("execute_returning", {"query": fn_stmt, "params": []})
            assert "permission denied" in str(exc_h.value).lower()

        # (i) Direct workflow service_dispatch to database.apply_verified_pack / uninstall_verified_pack rejected [1003]
        for wf_bad in ("b9a5plain.try_pack_apply", "b9a5plain.try_pack_uninst"):
            with pytest.raises(CapabilityDeniedException, match=r"1003"):
                _run_wf(wf_bad, {})

        # (j) Direct database UDS call without valid ipc_token or with tampered bundle rejected directly by PostgresDriver
        with pytest.raises(CapabilityDeniedException, match=r"1003"):
            _db_uds("apply_verified_pack", {"bundle": sealed, "ipc_token": "wrong_token"})
        with pytest.raises(CapabilityDeniedException, match=r"1003"):
            _db_uds("uninstall_verified_pack", {"pack_id": "b9a5pack.core", "actor_pid": "attacker", "ipc_token": ""})

        real_tok = pack_seal.resolve_pack_ipc_token()
        tampered = copy.deepcopy(sealed)
        tampered["nodes"][1]["title"] = "Modified Payload"
        with pytest.raises(SealedPackIntegrityError, match=r"1005"):
            _db_uds("apply_verified_pack", {"bundle": tampered, "ipc_token": real_tok})

        # (k) Multi-statement smuggling rejected by PostgreSQL Extended Query Protocol (execute, execute_returning, query)
        smuggle_sql = "SELECT 1; DELETE FROM public.audit_ledger WHERE false;"
        for db_act in ("execute", "execute_returning", "query"):
            with pytest.raises(Exception) as exc_k:
                _db_uds(db_act, {"query": smuggle_sql, "params": []})
            assert "multiple commands into a prepared statement" in str(exc_k.value).lower()

        # (l) Guardrail 2: Normal unsigned sync_scoped import_bundle runs as flock_app without hitting RLS while sealed pack is installed
        bundle_path = REPO_ROOT / "substrate" / "database" / "release_bundle.json"
        rel_bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        sync_res = _run_wf(
            "system.package.import_bundle",
            {"bundle": rel_bundle, "import_mode": "sync_scoped", "dry_run": False},
        )
        assert sync_res["status"] == "applied"
        assert _run_wf("b9a5pack.caller", {}) == {"pong": 905}

        # (m) Guardrail 3: Owner pg_dump --clean --if-exists succeeds with active FORCE RLS & sealed pack
        dump_bytes = release_deploy.docker_exec(
            f"{INSTANCE}_postgres",
            ["pg_dump", "-U", "flock", "-d", "flock", "--clean", "--if-exists"],
        )
        dump_txt = dump_bytes.decode("utf-8", errors="replace")
        assert "ENABLE ROW LEVEL SECURITY" in dump_txt
        assert "FORCE ROW LEVEL SECURITY" in dump_txt
        assert "b9a5pack.core" in dump_txt
        assert "b9a5pack.ping" in dump_txt

        # Verify T1 system.package.uninstall_pack routes through workflow.uninstall_package_pack -> flock_pack_installer cleanly
        uninst = _run_wf("system.package.uninstall_pack", {"pack_id": "b9a5pack.core"})
        assert uninst["status"] == "uninstalled"
        assert uninst["pack_id"] == "b9a5pack.core"
        assert _db_q("SELECT 1 FROM public.pack_installs WHERE pack_id = 'b9a5pack.core';") == []
        assert _db_q("SELECT 1 FROM public.catalog_nodes WHERE class_path LIKE 'b9a5pack%';") == []
        uninst_aud = _db_q(
            "SELECT action FROM public.audit_ledger WHERE action = 'PACK_UNINSTALLED' AND resource = 'b9a5pack.core';"
        )
        assert len(uninst_aud) == 1
    finally:
        _cleanup_b9a5()
        _restore_trust_store(orig_trust_bytes)
