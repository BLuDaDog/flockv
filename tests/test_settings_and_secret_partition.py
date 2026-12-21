# SPDX-License-Identifier: Apache-2.0
"""Unit & contract tests for Batch F1: Domain-Owned kind='setting' Nodes (DSS), system.settings.*, & DMZ Secret Partitioning."""

from __future__ import annotations

import json
import os
from pathlib import Path

import aiohttp
from aiohttp import web
import pytest

import sdk.edge_gateway as eg
from sdk.exceptions import CapabilityDeniedException, SecurityCapabilityError
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.http_client import resolve_secret_value

REPO_ROOT = Path(__file__).resolve().parent.parent
INIT_SQL_PATH = REPO_ROOT / "substrate" / "database" / "schema" / "init.sql"


def _load_init_nodes() -> dict[str, dict]:
    src = INIT_SQL_PATH.read_text(encoding="utf-8")
    copy_start = src.index("COPY public.catalog_nodes ")
    copy_end = src.index("\n\\.\n", copy_start)
    header = src[copy_start : src.index("\n", copy_start)]
    cols = [c.strip() for c in header[header.index("(") + 1 : header.index(")")].split(",")]
    cp_idx = cols.index("class_path")
    kind_idx = cols.index("kind")
    domain_idx = cols.index("domain")
    tier_idx = cols.index("tier")
    en_idx = cols.index("enabled")
    locked_idx = cols.index("is_locked")
    data_idx = cols.index("data")

    def unescape_copy(s: str) -> str:
        out = []
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({"n": "\n", "r": "\r", "t": "\t", "\\": "\\"}.get(nxt, nxt))
                i += 2
            else:
                out.append(ch)
                i += 1
        return "".join(out)

    by_cp = {}
    for line in src[src.index("\n", copy_start) + 1 : copy_end].splitlines():
        if not line:
            continue
        parts = line.split("\t")
        cp = parts[cp_idx]
        by_cp[cp] = {
            "class_path": cp,
            "kind": parts[kind_idx],
            "domain": parts[domain_idx],
            "tier": parts[tier_idx],
            "enabled": parts[en_idx] == "t",
            "is_locked": parts[locked_idx] == "t",
            "data": json.loads(unescape_copy(parts[data_idx])),
        }
    return by_cp


def test_outbound_resolve_secret_value_partitioning_and_no_bare_env_leak(tmp_path, monkeypatch):
    """Outbound http_client reads FLOCK_OUTBOUND_SECRETS_FILE, ignores credentials.env, and blocks bare env exfiltration."""
    outbound_file = tmp_path / "outbound.env"
    creds_file = tmp_path / "credentials.env"
    outbound_file.write_text("FLOCK_SECRET_FRED_API_KEY=fred-secret-123\n", encoding="utf-8")
    creds_file.write_text("FLOCK_SECRET_LEAKED_IN_CREDS=should-not-be-read\n", encoding="utf-8")

    monkeypatch.setenv("FLOCK_OUTBOUND_SECRETS_FILE", str(outbound_file))
    monkeypatch.setenv("FLOCK_SECRETS_FILE", str(creds_file))
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://internal-secret-url:6379/0")

    # 1. Resolves outbound secret from outbound.env
    assert resolve_secret_value("FRED_API_KEY") == "fred-secret-123"

    # 2. Never reads from credentials.env even if FLOCK_SECRETS_FILE points to it
    with pytest.raises(SecurityCapabilityError):
        resolve_secret_value("LEAKED_IN_CREDS")

    # 3. Never resolves bare non-FLOCK_SECRET_ process env vars (prevents exfiltrating FLOCK_STATE_URL)
    with pytest.raises(SecurityCapabilityError):
        resolve_secret_value("FLOCK_STATE_URL")


@pytest.mark.asyncio
async def test_edge_gateway_header_secret_fails_closed_when_unprovisioned(tmp_path, monkeypatch):
    """edge_gateway header_secret auth returns 503 (never fails open) and ignores outbound.env."""
    empty_inbound = tmp_path / "inbound.env"
    empty_inbound.write_text("# empty\n", encoding="utf-8")
    outbound = tmp_path / "outbound.env"
    outbound.write_text("UNPROVISIONED_WEBHOOK_SECRET=wrong-outbound-secret\n", encoding="utf-8")
    monkeypatch.setenv("FLOCK_INBOUND_SECRETS_FILE", str(empty_inbound))
    monkeypatch.setenv("FLOCK_SECRETS_FILE", str(outbound))
    monkeypatch.setenv("FLOCK_ALLOWED_CLASS_PATHS", "legislation.dashboard.*")

    with pytest.raises(KeyError):
        eg._resolve_inbound_secret_value("UNPROVISIONED_WEBHOOK_SECRET")

    async def fake_load_eps(force_refresh: bool = False):
        return [
            {
                "class_path": "legislation.portal.webhook_rpc",
                "worker_class_path": "legislation.portal",
                "data": {
                    "direction": "inbound",
                    "http_method": "POST",
                    "route_path": "/api/webhook/test",
                    "auth_mode": "header_secret",
                    "header_name": "X-Webhook-Token",
                    "secret_env_key": "UNPROVISIONED_WEBHOOK_SECRET",
                    "target_workflow": "legislation.dashboard.list",
                    "run_as_principal": "ident_guest",
                },
            }
        ]

    monkeypatch.setattr(eg, "_load_worker_endpoints", fake_load_eps)
    monkeypatch.setattr(eg, "WORKER_CLASS_PATH", "legislation.portal")

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", eg.handle_inbound_or_static)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"http://127.0.0.1:{port}/api/webhook/test",
                headers={"X-Webhook-Token": "any-supplied-token"},
                json={},
            ) as resp:
                assert resp.status == 503
                body = await resp.json()
                assert "not provisioned" in body.get("error", "")
    finally:
        await runner.cleanup()


def test_edge_gateway_redis_url_requires_real_credential_no_literal_fallback(tmp_path, monkeypatch):
    """_resolve_edge_redis_url fails closed [1003] when FLOCK_GW_EKV_USER/PASS & FLOCK_GW_SECRETS_FILE are missing."""
    empty_gw = tmp_path / "gw.env"
    empty_gw.write_text("# no password\n", encoding="utf-8")
    monkeypatch.setenv("FLOCK_GW_SECRETS_FILE", str(empty_gw))
    monkeypatch.delenv("FLOCK_EKV_URL", raising=False)
    monkeypatch.delenv("FLOCK_EDGE_REDIS_URL", raising=False)
    monkeypatch.delenv("FLOCK_GW_EKV_USER", raising=False)
    monkeypatch.delenv("FLOCK_GW_EKV_PASS", raising=False)
    monkeypatch.delenv("FLOCK_EDGE_DMZ_PASS", raising=False)
    monkeypatch.delenv("FLOCK_HTTP_LAN_PASS", raising=False)
    monkeypatch.setenv("FLOCK_EKV_ENDPOINT", "redis://flockvsbx_ekv:6379/0")

    with pytest.raises(ValueError, match=r"\[1003\]"):
        eg._resolve_edge_redis_url()


def test_authorize_workflow_trigger_t1_system_settings_delegation(monkeypatch):
    """T1 domain workflows can invoke system.settings.{get,list,set}, while identity.user.* T2 workflows cannot delegate."""
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://flockvsbx_ekv:6379/0")
    driver = DagEngineDriver(db_socket_path="/tmp/mock_db_f1.sock")

    restricted_principal = {
        "principal_id": "ident_restricted",
        "role_id": "guest",
        "capabilities": ["workflow.legislation.dashboard.*"],
    }
    settings_get_dag = {
        "class_path": "system.settings.get",
        "domain": "system",
        "category": "settings",
        "tag": "get",
        "tier": "primitive",
        "default_role": "member",
    }

    # 1. Direct call without system.settings.* capability fails closed
    with pytest.raises(CapabilityDeniedException):
        driver._authorize_workflow_trigger(restricted_principal, settings_get_dag)

    # 2. Delegated call from T1 domain parent succeeds
    t1_parent = {
        "class_path": "legislation.dashboard.list",
        "workflow_domain": "legislation",
        "workflow_tier": "primitive",
    }
    driver._authorize_workflow_trigger(restricted_principal, settings_get_dag, parent_state=t1_parent)

    # 3. Call from identity.user.* T2 parent is never implicitly delegated
    t2_parent = {
        "class_path": "identity.user.ident_restricted.my_flow",
        "workflow_domain": "identity",
        "workflow_tier": "composite",
    }
    with pytest.raises(CapabilityDeniedException):
        driver._authorize_workflow_trigger(restricted_principal, settings_get_dag, parent_state=t2_parent)


def test_init_sql_batch_f1_settings_and_secret_partition_contracts():
    """Verifies init.sql contains setting DDL, 10 setting nodes, 3 system.settings.* workflows, and zero literal gateway passwords."""
    src = INIT_SQL_PATH.read_text(encoding="utf-8")
    assert "CREATE FUNCTION public.fn_setting_value_error(" in src
    assert "CREATE FUNCTION public.fn_catalog_setting_contract()" in src
    assert "CREATE TRIGGER trg_catalog_nodes_setting_contract" in src
    assert "'setting'::text" in src
    assert "FLOCK_SECRET_CONGRESS_API_KEY" not in src
    assert "flock_edge_dmz_pass" not in src
    assert "flock_http_lan_pass" not in src

    nodes = _load_init_nodes()

    # Starter template
    assert "system.default.setting" in nodes
    assert nodes["system.default.setting"]["kind"] == "setting"
    assert nodes["system.default.setting"]["enabled"] is False
    assert nodes["system.default.setting"]["is_locked"] is False

    # Governed system.settings.* workflows
    for wf_cp in ("system.settings.get", "system.settings.list", "system.settings.set"):
        assert wf_cp in nodes
        w = nodes[wf_cp]
        assert w["kind"] == "workflow" and w["domain"] == "system" and w["tier"] == "primitive"
        assert w["is_locked"] is True and w["data"]["ai_invokable"] is False
        raw = json.dumps(w["data"])
        assert "| default(" not in raw and "|default(" not in raw

    # Redundant <domain>.settings folder classes must be absent (system.settings preserved)
    for obsolete in ("workflow.settings", "household.settings", "legislation.settings", "news.settings"):
        assert obsolete not in nodes, f"Obsolete setting grouping folder still in init.sql: {obsolete}"
    assert "system.settings" in nodes and nodes["system.settings"]["kind"] == "class"

    # Domain-owned settings (flat directly under domain)
    expected_settings = {
        "workflow.runs_retention_days": ("integer", 7),
        "workflow.prune_stale_running": ("boolean", True),
        "legislation.cognitive_profile": ("string", "heavy_reasoning"),
        "legislation.ingest_limit": ("integer", 20),
        "legislation.max_analyze": ("integer", 5),
        "legislation.include_ceremonial": ("boolean", False),
        "legislation.include_procedural": ("boolean", False),
        "legislation.reanalyze_stale": ("boolean", True),
        "legislation.stale_only": ("boolean", False),
    }
    for scp, (vtype, val) in expected_settings.items():
        assert scp in nodes, f"Missing setting {scp} in init.sql"
        sn = nodes[scp]
        assert sn["kind"] == "setting" and sn["enabled"] is True and sn["is_locked"] is False
        assert sn["data"]["value_type"] == vtype
        assert sn["data"]["value"] == val

    # http.gateway.launch must never mount outbound.env and must pass FLOCK_EKV_ENDPOINT without embedded passwords
    gw_data = nodes["http.gateway.launch"]["data"]
    gw_raw = json.dumps(gw_data)
    assert "outbound.env" not in gw_raw
    assert "FLOCK_EKV_ENDPOINT" in gw_raw
    assert "FLOCK_EKV_URL" not in gw_raw


@pytest.mark.skipif(not os.path.exists("/tmp/flock_ipc/workflow.sock"), reason="Live workflow.sock not present")
def test_live_flat_settings_and_system_class_save_contract():
    """Verifies live flat system.settings.{get,list,set} and Tightener #2: system.class.save supports flat domain/class/user settings while rejecting .settings."""
    import socket as _socket

    def _uds(sock_path: str, action: str, params: dict) -> dict:
        s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        s.settimeout(30.0)
        s.connect(sock_path)
        s.sendall(json.dumps({"action": action, "params": params}).encode("utf-8") + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        parsed = json.loads(buf.decode("utf-8", errors="replace").splitlines()[0])
        if parsed.get("error"):
            raise RuntimeError(f"UDS error: {parsed['error']}")
        return parsed.get("result", parsed)

    def _run_wf(cp: str, ctx: dict, pid: str = "principal_operator", caller: str = "uds") -> dict:
        res = _uds(
            "/tmp/flock_ipc/workflow.sock",
            "trigger_run",
            {"tag_or_id": cp, "context": ctx, "caller": caller, "principal_id": pid, "sync": True},
        )
        d = res.get("data", res)
        if d.get("status") == "failed":
            raise RuntimeError(f"Workflow failed: {d.get('error')}")
        return d

    # 1. system.settings.list & get across flat domain settings
    listed = _run_wf("system.settings.list", {"domain": "legislation"})["output"]["result"]
    assert listed["status"] == "ok"
    cps = {s["class_path"] for s in listed["settings"]}
    assert "legislation.max_analyze" in cps
    assert not any(".settings." in cp for cp in cps)

    got = _run_wf("system.settings.get", {"class_path": "legislation.max_analyze"})["output"]["result"]
    assert got["status"] == "ok" and got["class_path"] == "legislation.max_analyze"

    # Non-admin member cannot read domain settings directly [1003]
    with pytest.raises(RuntimeError, match=r"1003|lacks capability"):
        _run_wf("system.settings.get", {"class_path": "legislation.max_analyze"}, pid="ident_edge_82fb8096", caller="edge")

    # 2. system.class.save allows flat <domain>.<key>, <domain>.<class>.<key>, and identity.user.<pid>.<key>
    valid_temps = [
        ("legislation.n11_tmp_dom_flag", "legislation", "legislation"),
        ("legislation.alerts.n11_tmp_cls_flag", "legislation.alerts", "legislation"),
        ("identity.user.ident_edge_82fb8096.n11_tmp_usr_flag", "identity.user.ident_edge_82fb8096", "identity"),
    ]
    try:
        for cp, parent_cp, dom in valid_temps:
            saved = _run_wf(
                "system.class.save",
                {
                    "class_path": cp,
                    "parent_class_path": parent_cp,
                    "kind": "setting",
                    "domain": dom,
                    "title": f"Temp Setting {cp}",
                    "description": "Batch N1.1 temporary verification setting",
                    "enabled": True,
                    "is_locked": False,
                    "data": {"value_type": "boolean", "value": True},
                },
            )["output"]["result"]
            assert saved.get("status") == "ok" and (saved.get("node") or {}).get("class_path") == cp
            fetched = _run_wf("system.settings.get", {"class_path": cp})["output"]["result"]
            assert fetched["value"] is True

        # Rejects obsolete .settings. paths & malformed identity.user.<key> at both workflow validator [1002] and DB trigger [1004]
        for bad_cp, bad_parent, bad_dom in (
            ("legislation.settings.n11_bad", "legislation", "legislation"),
            ("identity.user.n11_bad_key", "identity.user", "identity"),
            ("system.settings.n11_bad_sys", "system.settings", "system"),
        ):
            with pytest.raises(RuntimeError, match=r"1002"):
                _run_wf(
                    "system.class.save",
                    {
                        "class_path": bad_cp,
                        "parent_class_path": bad_parent,
                        "kind": "setting",
                        "domain": bad_dom,
                        "title": "Invalid Setting",
                        "enabled": True,
                        "is_locked": False,
                        "data": {"value_type": "boolean", "value": True},
                    },
                )
            with pytest.raises(RuntimeError, match=r"1004"):
                _uds(
                    "/tmp/flock_ipc/database.sock",
                    "execute",
                    {
                        "query": (
                            "INSERT INTO public.catalog_nodes "
                            "(class_path, parent_class_path, node_id, kind, domain, tier, title, owner_principal_id, enabled, is_locked, data) "
                            "VALUES ($1::text, $2::text, $3::text, 'setting', $4::text, 'system', 'Invalid', 'system', true, false, '{\"value_type\":\"boolean\",\"value\":true}'::jsonb);"
                        ),
                        "params": [bad_cp, bad_parent, "set_bad_" + bad_cp.replace(".", "_"), bad_dom],
                    },
                )
    finally:
        for cp, _, _ in valid_temps:
            try:
                _run_wf("system.class.delete", {"class_path": cp})
            except Exception:
                _uds("/tmp/flock_ipc/database.sock", "execute", {"query": "DELETE FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [cp]})
            _uds("/tmp/flock_ipc/database.sock", "execute", {"query": "DELETE FROM public.catalog_revisions WHERE class_path = $1::text;", "params": [cp]})
