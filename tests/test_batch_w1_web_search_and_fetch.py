# SPDX-License-Identifier: Apache-2.0
"""Batch W1 (Track 3) integration verification: web search, SSRF-hardened web.fetch & legislation.research."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import ssl
import urllib.parse
import urllib.request
import uuid

import pytest

from sdk.exceptions import CapabilityDeniedException
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW_SOCK = "/tmp/flock_ipc/workflow.sock"
DATABASE_SOCK = "/tmp/flock_ipc/database.sock"


def _uds(sock_path: str, action: str, params: dict, timeout: float = 90.0) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(sock_path)
    s.sendall(json.dumps({"action": action, "params": params}).encode("utf-8") + b"\n")
    buf = b""
    while b"\n" not in buf:
        c = s.recv(65536)
        if not c:
            break
        buf += c
    s.close()
    parsed = json.loads(buf.decode("utf-8", errors="replace").splitlines()[0])
    if parsed.get("error"):
        raise RuntimeError(f"UDS error: {parsed['error']}")
    return parsed.get("result", parsed)


def _db_query(sql: str, params: list | None = None) -> list[dict]:
    res = _uds(DATABASE_SOCK, "query", {"query": sql, "params": params or []})
    return res.get("data") or []


def _db_execute(sql: str, params: list | None = None) -> dict:
    return _uds(DATABASE_SOCK, "execute", {"query": sql, "params": params or []})


def _run_wf(cp: str, ctx: dict, pid: str = "principal_operator", caller: str = "uds") -> dict:
    res = _uds(
        WORKFLOW_SOCK,
        "trigger_run",
        {"tag_or_id": cp, "context": ctx, "caller": caller, "principal_id": pid, "sync": True},
    )
    d = res.get("data", res)
    if d.get("status") == "failed":
        raise RuntimeError(f"Workflow failed: {d.get('error')}")
    return d["output"]["result"]


def _docker_req(method: str, path: str, body: dict | None = None) -> tuple[int, bytes]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(15.0)
    s.connect("/var/run/docker.sock")
    data = json.dumps(body).encode("utf-8") if body is not None else b""
    s.sendall(
        f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n".encode("utf-8")
        + data
    )
    buf = bytearray()
    while True:
        c = s.recv(65536)
        if not c:
            break
        buf.extend(c)
    s.close()
    head, payload = bytes(buf).split(b"\r\n\r\n", 1)
    status = int(head.split(b"\r\n", 1)[0].split()[1])
    if b"transfer-encoding: chunked" in head.lower():
        out = bytearray()
        i = 0
        while i < len(payload):
            j = payload.find(b"\r\n", i)
            if j == -1:
                break
            sz = int(payload[i:j].split(b";", 1)[0].strip(), 16)
            if sz == 0:
                break
            out.extend(payload[j + 2 : j + 2 + sz])
            i = j + 2 + sz + 2
        payload = bytes(out)
    return status, payload


@pytest.mark.skipif(not os.path.exists(DATABASE_SOCK), reason="Live database.sock not present")
def test_batch_w1_catalog_contracts_and_flat_settings():
    doms = _db_query("SELECT class_path, kind, is_locked FROM public.catalog_nodes WHERE class_path = 'web'")
    assert len(doms) == 1 and doms[0]["kind"] == "domain" and doms[0]["is_locked"] is True

    dot_settings = _db_query("SELECT class_path FROM public.catalog_nodes WHERE class_path ~ '^(web|legislation)\\.settings(\\.|$)'")
    assert dot_settings == [], f"Unexpected .settings folders: {dot_settings}"

    web_settings = _db_query("SELECT class_path, parent_class_path, is_locked FROM public.catalog_nodes WHERE domain = 'web' AND kind = 'setting' ORDER BY class_path")
    assert len(web_settings) == 14
    assert all(r["parent_class_path"] == "web" and r["is_locked"] is False for r in web_settings)

    leg_res_settings = {
        r["class_path"]: r
        for r in _db_query("SELECT class_path, parent_class_path, is_locked FROM public.catalog_nodes WHERE domain = 'legislation' AND kind = 'setting'")
    }
    for k in (
        "legislation.digest_profile",
        "legislation.full_text_allowed_hosts",
        "legislation.full_text_max_bytes",
        "legislation.full_text_max_chars",
        "legislation.full_text_min_chars",
        "legislation.full_text_digest_max_tokens",
        "legislation.full_text_timeout_sec",
        "legislation.full_text_user_agent",
        "legislation.tool_output_max_chars",
    ):
        assert k in leg_res_settings
        assert leg_res_settings[k]["parent_class_path"] == "legislation"
        assert leg_res_settings[k]["is_locked"] is False

    w_node = _db_query("SELECT is_locked, data FROM public.catalog_nodes WHERE class_path = 'web.searxng' AND kind = 'worker'")[0]
    assert w_node["is_locked"] is True
    assert "@sha256:fc1d81d7e9d04d3c8b3e23c7162feddf5c3d6aecd32e67a56eaabcb8d8747f79" in w_node["data"]["runtime"]["image"]
    assert w_node["data"].get("public_ports") == {}
    assert w_node["data"]["config_mount"]["source"] == "${FLOCK_HOST_ROOT}/domains/web/searxng/settings.yml"

    ep = _db_query("SELECT is_locked, data FROM public.catalog_nodes WHERE class_path = 'web.api.searxng' AND kind = 'endpoint'")[0]
    assert ep["is_locked"] is True
    assert ep["data"]["base_url"] == "http://${FLOCK_INSTANCE}_web_searxng:8080"
    assert ep["data"]["allowed_hosts"] == ["${FLOCK_INSTANCE}_web_searxng:8080"]

    ent = _db_query("SELECT is_locked, data FROM public.catalog_nodes WHERE class_path = 'web.page' AND kind = 'entity'")[0]
    assert ent["is_locked"] is True and ent["data"]["external_key_pattern"] == "^page:[a-f0-9]{24}$"

    wfs = _db_query(
        "SELECT class_path, is_locked, data FROM public.catalog_nodes WHERE class_path IN "
        "('web.searxng.launch', 'web.search', 'web.fetch', 'web.cache.prune', 'legislation.research.read_full_text') ORDER BY class_path"
    )
    assert len(wfs) == 5
    ai_true = set()
    for wf in wfs:
        assert wf["is_locked"] is True
        raw_txt = json.dumps(wf["data"])
        assert "| default(" not in raw_txt and "|default(" not in raw_txt, f"Zero-default violation in {wf['class_path']}"
        if wf["data"].get("ai_invokable") is True:
            ai_true.add(wf["class_path"])
    assert ai_true == {"web.search", "web.fetch", "legislation.research.read_full_text"}

    # Guest role & WAN legislation.portal MUST NOT receive web.* or legislation.research.*
    guest_caps = _db_query("SELECT data->'capabilities' AS c FROM public.catalog_nodes WHERE class_path = 'identity.role.guest'")[0]["c"]
    assert not any("web." in c or "legislation.research" in c for c in guest_caps)
    leg_portal = _db_query("SELECT data->'allowed_class_paths' AS a FROM public.catalog_nodes WHERE class_path = 'legislation.portal'")[0]["a"]
    assert not any("legislation.research" in a or "web." in a for a in leg_portal)


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch_w1_rbac_bypass_and_zero_default_validation():
    # Guest denied [1003] across edge-exposed W1 workflows, and on UDS for cron/uds-only web.cache.prune
    for cp, ctx, surf in (
        ("web.search", {"query": "test", "limit": 2}, "edge"),
        ("web.fetch", {"url": "https://example.com/", "question": "test", "force_refresh": False}, "edge"),
        ("legislation.research.read_full_text", {"external_key": "fr:2026-22051", "question": "summary", "text_version": "latest"}, "edge"),
        ("web.searxng.launch", {}, "edge"),
        ("web.cache.prune", {}, "uds"),
    ):
        with pytest.raises(RuntimeError, match=r"1003|Forbidden|lacks capability"):
            _run_wf(cp, ctx, pid="ident_edge_3f9fada1", caller=surf)

    # Member denied [1003] on admin workflows, and surface gate rejects edge on web.cache.prune
    for cp, ctx, surf in (("web.searxng.launch", {}, "edge"), ("web.cache.prune", {}, "uds")):
        with pytest.raises(RuntimeError, match=r"1003|Forbidden|lacks capability"):
            _run_wf(cp, ctx, pid="ident_edge_82fb8096", caller=surf)
    with pytest.raises(RuntimeError, match=r"2000|rejects surface"):
        _run_wf("web.cache.prune", {}, pid="principal_operator", caller="edge")

    # Tightener #3: raw workflow.web_fetch cannot be invoked directly over UDS or as member+agent tool call
    with pytest.raises(RuntimeError, match=r"1003|Forbidden"):
        _uds(
            WORKFLOW_SOCK,
            "web_fetch",
            {
                "url": "https://example.com/",
                "allowed_hosts": [],
                "max_bytes": 100000,
                "max_redirects": 2,
                "timeout_sec": 10,
                "max_chars": 5000,
                "user_agent": "BypassTest/1.0",
                "accepted_content_types": ["text/html"],
            },
        )
    assert DagEngineDriver._check_caps_for_action(
        ["workflow.web.fetch", "workflow.*"],
        "workflow",
        "web_fetch",
        workflow_domain=None,
        is_direct_tool_call=True,
    ) is False

    # Zero-default [1004] validation for missing / invalid parameters
    bad_cases = [
        ("web.search", {"query": "test"}),
        ("web.search", {"limit": 3}),
        ("web.search", {"query": "test", "limit": 0}),
        ("web.search", {"query": "test", "limit": 2, "categories": "bogus"}),
        ("web.search", {"query": "test", "limit": 2, "time_range": "decade"}),
        ("web.fetch", {"url": "https://example.com/", "question": "what?"}),
        ("web.fetch", {"url": "https://example.com/", "force_refresh": False}),
        ("web.fetch", {"question": "what?", "force_refresh": False}),
        ("legislation.research.read_full_text", {"external_key": "fr:2026-22051", "question": "what?"}),
        ("legislation.research.read_full_text", {"external_key": "fr:2026-22051", "question": "what?", "text_version": "ih"}),
        ("legislation.research.read_full_text", {"external_key": "bad:key", "question": "what?", "text_version": "latest"}),
    ]
    for cp, ctx in bad_cases:
        with pytest.raises(RuntimeError, match=r"1004"):
            _run_wf(cp, ctx, pid="ident_edge_82fb8096", caller="edge")


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch_w1_live_ssrf_blocking():
    ssrf_urls = [
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://2130706433/",
        "http://192.168.1.1/",
        "http://10.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://flockvsbx_postgres:5432/",
        "http://flockvsbx_ekv:6379/",
        "http://flockvsbx_web_searxng:8080/",
        "https://example.com:8443/",
        "file:///etc/passwd",
        "http://user:pw@example.com/",
    ]
    for bad_url in ssrf_urls:
        with pytest.raises(RuntimeError, match=r"1002|1004|2000|rejected"):
            _run_wf(
                "web.fetch",
                {"url": bad_url, "question": "Read this target", "force_refresh": True},
                pid="ident_edge_82fb8096",
                caller="edge",
            )


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch_w1_live_searxng_container_and_web_search():
    rc, raw = _docker_req("GET", "/containers/flockvsbx_web_searxng/json")
    assert rc == 200
    info = json.loads(raw)
    assert info["State"]["Running"] is True
    assert (info["HostConfig"].get("PortBindings") or {}) == {}
    for _port_k, bindings in (info["NetworkSettings"].get("Ports") or {}).items():
        assert not bindings
    nets = info["NetworkSettings"].get("Networks") or {}
    assert "flockvsbx_egress_net" in nets and "flockvsbx_net" not in nets
    mounts = [m for m in (info.get("Mounts") or []) if m.get("Destination") == "/etc/searxng/settings.yml"]
    assert len(mounts) == 1 and mounts[0].get("RW") is False

    rc_ex, resp_ex = _docker_req(
        "POST",
        "/containers/flockvsbx_web_searxng/exec",
        {"AttachStdout": True, "AttachStderr": True, "Cmd": ["test", "-f", "/etc/searxng/settings.yml"]},
    )
    assert rc_ex == 201
    ex_id = json.loads(resp_ex)["Id"]
    _docker_req("POST", f"/exec/{ex_id}/start", {"Detach": False, "Tty": False})
    _, st_ex = _docker_req("GET", f"/exec/{ex_id}/json")
    assert json.loads(st_ex).get("ExitCode") == 0

    srch = _run_wf(
        "web.search",
        {"query": "Federal Reserve interest rates", "limit": 4},
        pid="ident_edge_82fb8096",
        caller="edge",
    )
    assert srch["status"] == "ok" and srch["total_returned"] >= 1
    assert len(json.dumps(srch, indent=2)) <= 8000
    for item in srch["results"]:
        sp = urllib.parse.urlsplit(item["url"])
        assert sp.scheme in ("http", "https") and sp.hostname and "." in sp.hostname


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch_w1_live_web_fetch_caching_and_scoped_prune():
    url = "https://www.npr.org/2026/11/22/nx-s1-6048710/lebanon-israel-army-conflict-homes"
    existing_before = _db_query(
        "SELECT record_id FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text",
        [url],
    )
    miss = _run_wf(
        "web.fetch",
        {"url": url, "question": "Who pulled back and who moved into the southern Lebanon village?", "force_refresh": True},
        pid="ident_edge_82fb8096",
        caller="edge",
    )
    assert miss["status"] == "ok" and miss["cached"] is False
    assert isinstance(miss.get("title"), str) and "StepStringOutput" not in miss["title"]
    assert isinstance(miss.get("char_count"), int) and miss["char_count"] >= 200
    assert isinstance(miss.get("final_url"), str) and miss["final_url"].startswith("https://")
    assert len(json.dumps(miss, indent=2)) <= 8000

    hit = _run_wf(
        "web.fetch",
        {"url": url, "question": "What happened to villagers' homes?", "force_refresh": False},
        pid="ident_edge_82fb8096",
        caller="edge",
    )
    assert hit["status"] == "ok" and hit["cached"] is True
    assert isinstance(hit.get("title"), str) and "StepStringOutput" not in hit["title"]
    assert isinstance(hit.get("char_count"), int) and hit["char_count"] >= 200
    assert isinstance(hit.get("final_url"), str) and hit["final_url"].startswith("https://")
    assert len(json.dumps(hit, indent=2)) <= 8000

    cached_rows = _db_query(
        "SELECT external_key, data FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text",
        [url],
    )
    assert len(cached_rows) == 1
    norm_txt = re.sub(r"\s+", " ", cached_rows[0]["data"]["extracted_text"]).strip()
    for ex in hit["key_excerpts"]:
        assert ex in norm_txt

    # Insert one expired web.page probe row and verify web.cache.prune deletes ONLY expired web.page
    probe_key = "page:0000000000000000deadbeef"
    try:
        _run_wf(
            "system.data.upsert",
            {
                "class_path": "web.page",
                "external_key": probe_key,
                "observed_at": "2020-01-01T00:00:00Z",
                "data": {
                    "url": "https://example.com/expired-probe",
                    "final_url": "https://example.com/expired-probe",
                    "host": "example.com",
                    "title": "Expired Probe",
                    "content_type": "text/plain",
                    "extracted_text": "Expired probe page text",
                    "char_count": 23,
                    "truncated": False,
                    "fetched_at": "2020-01-01T00:00:00Z",
                    "expires_at": "2020-01-01T01:00:00Z",
                },
            },
        )
        pruned = _run_wf("web.cache.prune", {})
        assert pruned["status"] == "ok" and pruned["deleted_count"] >= 1
        assert _db_query("SELECT record_id FROM public.data_records WHERE external_key = $1::text", [probe_key]) == []
        # Fresh NPR web.page must remain untouched
        assert len(_db_query("SELECT record_id FROM public.data_records WHERE external_key = $1::text", [cached_rows[0]["external_key"]])) == 1
    finally:
        _db_execute("DELETE FROM public.data_records WHERE class_path = 'web.page' AND external_key = $1::text", [probe_key])
        if not existing_before:
            _db_execute("DELETE FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text", [url])


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch_w1_live_empty_spa_bot_wall_github_html_and_poisoned_prune():
    spa_url = "https://todomvc.com/examples/react/dist/"
    reddit_url = "https://www.reddit.com/r/PostgreSQL/"
    gh_url = "https://github.com/aio-libs/aiohttp/releases"
    spa_key = "page:" + hashlib.sha256(spa_url.encode("utf-8")).hexdigest()[:24]
    compact_plain_key = "page:deadbeef0000000000000002"

    existing_gh = _db_query(
        "SELECT record_id FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text",
        [gh_url],
    )
    try:
        # 1. JS-only SPA returns structured js_required with metadata, never caching 0-char page
        spa_res = _run_wf(
            "web.fetch",
            {"url": spa_url, "question": "What does this app do?", "force_refresh": True},
            pid="ident_edge_82fb8096",
            caller="edge",
        )
        assert spa_res["status"] == "js_required"
        assert spa_res["cached"] is False
        assert spa_res["http_status"] == 200
        assert spa_res["char_count"] == 0 and spa_res["raw_bytes"] > 0
        assert spa_res["title"] == "TodoMVC: React"
        assert spa_res["description"] != ""
        assert _db_query("SELECT record_id FROM public.data_records WHERE class_path = 'web.page' AND external_key = $1::text", [spa_key]) == []

        # 2. HTTP 200 JS proof-of-work bot interstitial -> blocked_by_bot_challenge, never cached
        rd_res = _run_wf(
            "web.fetch",
            {"url": reddit_url, "question": "What are the top discussions?", "force_refresh": True},
            pid="ident_edge_82fb8096",
            caller="edge",
        )
        assert rd_res["status"] == "blocked_by_bot_challenge"
        assert rd_res["cached"] is False
        assert _db_query("SELECT record_id FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text", [reddit_url]) == []

        # 3. Weighted Accept header fetches GitHub Releases as rendered text/html instead of application/json
        gh_res = _run_wf(
            "web.fetch",
            {"url": gh_url, "question": "What are the recent aiohttp releases?", "force_refresh": True},
            pid="ident_edge_82fb8096",
            caller="edge",
        )
        assert gh_res["status"] == "ok" and gh_res["cached"] is False
        assert isinstance(gh_res.get("title"), str) and "StepStringOutput" not in gh_res["title"]
        assert isinstance(gh_res.get("char_count"), int) and gh_res["char_count"] >= 1000
        assert isinstance(gh_res.get("final_url"), str) and gh_res["final_url"].startswith("https://")
        gh_cached = _db_query(
            "SELECT data->>'content_type' AS ct FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text",
            [gh_url],
        )
        assert len(gh_cached) == 1 and gh_cached[0]["ct"] == "text/html"

        # 4. Content-type-aware poisoned cache ignore + web.cache.prune cleanup (Guardrail 1 + Q3)
        _run_wf(
            "system.data.upsert",
            {
                "class_path": "web.page",
                "external_key": spa_key,
                "observed_at": "2026-12-01T00:00:00Z",
                "data": {
                    "url": spa_url,
                    "final_url": spa_url,
                    "host": "todomvc.com",
                    "title": "Poisoned Empty Cache",
                    "content_type": "text/html",
                    "extracted_text": "Tiny poisoned stub.",
                    "char_count": 19,
                    "truncated": False,
                    "fetched_at": "2026-12-01T00:00:00Z",
                    "expires_at": "2099-01-01T00:00:00Z",
                },
            },
        )
        _run_wf(
            "system.data.upsert",
            {
                "class_path": "web.page",
                "external_key": compact_plain_key,
                "observed_at": "2026-12-01T00:00:00Z",
                "data": {
                    "url": "https://example.com/compact-plain-probe",
                    "final_url": "https://example.com/compact-plain-probe",
                    "host": "example.com",
                    "title": "Compact Plain Probe",
                    "content_type": "text/plain",
                    "extracted_text": "Compact valid plain text payload.",
                    "char_count": 33,
                    "truncated": False,
                    "fetched_at": "2026-12-01T00:00:00Z",
                    "expires_at": "2099-01-01T00:00:00Z",
                },
            },
        )

        # Even with force_refresh=False, poisoned HTML cache entry MUST be ignored
        miss_poison = _run_wf(
            "web.fetch",
            {"url": spa_url, "question": "What is on this page?", "force_refresh": False},
            pid="ident_edge_82fb8096",
            caller="edge",
        )
        assert miss_poison["status"] == "js_required" and miss_poison["cached"] is False

        # web.cache.prune deletes poisoned HTML row while preserving compact valid text/plain row
        pruned = _run_wf("web.cache.prune", {})
        assert pruned["status"] == "ok" and pruned["deleted_count"] >= 1
        assert _db_query("SELECT record_id FROM public.data_records WHERE external_key = $1::text", [spa_key]) == []
        assert len(_db_query("SELECT record_id FROM public.data_records WHERE external_key = $1::text", [compact_plain_key])) == 1
    finally:
        _db_execute(
            "DELETE FROM public.data_records WHERE class_path = 'web.page' AND external_key IN ($1::text, $2::text)",
            [spa_key, compact_plain_key],
        )
        _db_execute(
            "DELETE FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text",
            [reddit_url],
        )
        if not existing_gh:
            _db_execute(
                "DELETE FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text",
                [gh_url],
            )


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch_w1_live_legislation_read_full_text_and_introspection():
    eo = _run_wf(
        "legislation.research.read_full_text",
        {
            "external_key": "fr:2026-22051",
            "question": "What actions and 180-day deadline does this Executive Order direct to reduce housing costs?",
            "text_version": "latest",
        },
        pid="ident_edge_82fb8096",
        caller="edge",
    )
    assert eo["status"] == "ok" and eo["windowing_applied"] is False
    assert urllib.parse.urlsplit(eo["official_url"]).hostname in {"www.congress.gov", "www.govinfo.gov", "www.federalregister.gov"}
    assert len(json.dumps(eo, indent=2)) <= 8000

    bill = _run_wf(
        "legislation.research.read_full_text",
        {
            "external_key": "congress:119:hr:1531",
            "question": "Which international financial institutions or frameworks are covered if Taiwan is threatened?",
            "text_version": "latest",
        },
        pid="ident_edge_82fb8096",
        caller="edge",
    )
    assert bill["status"] == "ok" and bill["windowing_applied"] is False
    assert urllib.parse.urlsplit(bill["official_url"]).hostname in {"www.congress.gov", "www.govinfo.gov", "www.federalregister.gov"}
    assert len(bill["verbatim_excerpts"]) >= 1
    assert len(json.dumps(bill, indent=2)) <= 8000

    intro = _run_wf("system.domain.introspect", {"domain": "web"})
    setting_cps = {s["class_path"] for s in intro["settings"]}
    assert "web.digest_profile" in setting_cps
    assert not any(".settings." in cp for cp in setting_cps)

    stats = _run_wf("system.data.stats", {"include_empty_legacy": False})
    by_cp = {row["class_path"]: row for row in (stats.get("contracts") or [])}
    assert "web.page" in by_cp

    init_path = os.path.join(ROOT, "substrate", "database", "schema", "init.sql")
    with open(init_path, "r", encoding="utf-8") as f:
        init_sql = f.read()
    assert "dom_web" in init_sql
    assert "wrk_web_searxng" in init_sql
    assert "ent_web_page" in init_sql
    assert "wf_legislation_research_read_full_text" in init_sql
    assert "web.settings\t" not in init_sql


@pytest.mark.asyncio
@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
async def test_batch_w1_1_n_segment_cbac_and_live_agent_tool_execution(monkeypatch):
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    driver = DagEngineDriver(db_socket_path=DATABASE_SOCK, ipc_dir="/tmp/flock_ipc")

    # 1. Parity checks via live inspect_tool_catalog for admin+robin, member+robin, guest+robin
    for pid, expected_status in (
        ("ident_edge_96b0c91d", "allowed"),
        ("ident_edge_82fb8096", "allowed"),
        ("ident_edge_3f9fada1", "denied"),
    ):
        cat = _uds(
            WORKFLOW_SOCK,
            "inspect_tool_catalog",
            {"caller_principal_id": pid, "persona_id": "ident_robin", "include_denied": True},
        )
        cat_data = cat.get("data", cat)
        by_cp = {t["class_path"]: t for t in (cat_data.get("tools") or [])}
        assert by_cp["web.search"]["cbac_status"] == expected_status
        assert by_cp["web.fetch"]["cbac_status"] == expected_status
        assert by_cp["legislation.research.read_full_text"]["cbac_status"] == expected_status
        assert by_cp["substrate.workflow.web_fetch"]["cbac_status"] == "denied"
        if pid in ("ident_edge_96b0c91d", "ident_edge_82fb8096"):
            assert by_cp["substrate.hypervisor.spawn_container"]["cbac_status"] == "requires_approval"

    npr_url = "https://www.npr.org/2026/11/22/nx-s1-6048710/lebanon-israel-army-conflict-homes"
    existing_npr = _db_query(
        "SELECT record_id FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text",
        [npr_url],
    )

    try:
        # 2. Live _execute_substrate_tool dispatch under BOTH admin ∩ ident_robin (BLu_SANDBOX) AND member ∩ ident_robin
        for pid in ("ident_edge_96b0c91d", "ident_edge_82fb8096"):
            caller = await driver._load_principal_from_db(pid, origin_surface="edge", hop_surface="edge")
            persona = await driver._load_principal_from_db("ident_robin", origin_surface="edge", hop_surface="edge")
            effective = driver._intersect_principals(caller, persona)

            fake_run_id = f"run_w11_verify_{uuid.uuid4().hex[:8]}"
            driver._active_runs[fake_run_id] = {
                "run_id": fake_run_id,
                "workflow_id": "wf_tool_loop",
                "class_path": "cognition.core.tool_loop",
                "workflow_domain": "cognition",
                "workflow_tier": "primitive",
                "principal": caller,
                "principal_info": effective,
                "context": {},
            }
            try:
                intro_res = await driver._execute_substrate_tool(
                    "system.domain.introspect",
                    {"domain": "web"},
                    principal_info=effective,
                    run_id=fake_run_id,
                    step_id="execute_tool",
                )
                assert intro_res["status"] == "ok" and intro_res["workflow"] == "system.domain.introspect"
                intro_payload = intro_res["result"]["output"]["result"]
                assert list(intro_payload.keys())[:3] == ["domain", "summary", "workflows"]

                search_res = await driver._execute_substrate_tool(
                    "system.domain.introspect",
                    {"domain": "legislation"},
                    principal_info=effective,
                    run_id=fake_run_id,
                    step_id="execute_tool",
                )
                assert search_res["status"] == "ok" and search_res["workflow"] == "system.domain.introspect"
                assert "legislation.research.read_full_text" in {
                    w["class_path"] for w in search_res["result"]["output"]["result"]["workflows"]
                }

                # Execute web.search via _execute_substrate_tool inside flockvsbx_workflow (where flockvsbx_net DNS resolves)
                in_c_code = "\n".join([
                    "import asyncio, json, os, uuid",
                    "from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver",
                    f"pid = {pid!r}",
                    "ipc = os.environ.get('FLOCK_IPC_DIR', '/tmp/flock_ipc')",
                    "async def main():",
                    "    d = DagEngineDriver(db_socket_path=os.path.join(ipc, 'database.sock'), ipc_dir=ipc)",
                    "    c = await d._load_principal_from_db(pid, origin_surface='edge', hop_surface='edge')",
                    "    p = await d._load_principal_from_db('ident_robin', origin_surface='edge', hop_surface='edge')",
                    "    eff = d._intersect_principals(c, p)",
                    "    rid = 'run_w11_ws_' + uuid.uuid4().hex[:8]",
                    "    d._active_runs[rid] = {'run_id': rid, 'workflow_id': 'wf_tool_loop', 'class_path': 'cognition.core.tool_loop', 'workflow_domain': 'cognition', 'workflow_tier': 'primitive', 'principal': c, 'principal_info': eff, 'context': {}}",
                    "    try:",
                    "        res = await d._execute_substrate_tool('web.search', {'query': 'Indonesia confectionery factory fire', 'limit': 3}, principal_info=eff, run_id=rid, step_id='execute_tool')",
                    "        print('JSON_OUT:' + json.dumps({'status': res.get('status'), 'workflow': res.get('workflow'), 'total': res.get('result', {}).get('output', {}).get('result', {}).get('total_returned')}))",
                    "    finally:",
                    "        await d.close()",
                    "asyncio.run(main())",
                ])
                rc_ex, resp_ex = _docker_req(
                    "POST",
                    "/containers/flockvsbx_workflow/exec",
                    {"AttachStdout": True, "AttachStderr": True, "Cmd": ["python3", "-c", in_c_code]},
                )
                assert rc_ex == 201
                ex_id = json.loads(resp_ex)["Id"]
                _, raw_out = _docker_req("POST", f"/exec/{ex_id}/start", {"Detach": False, "Tty": False})
                decoded_out = raw_out.decode("utf-8", errors="replace")
                m_ws = re.search(r"JSON_OUT:(\{[^\r\n]+\})", decoded_out)
                assert m_ws, f"Expected JSON_OUT from container web.search exec, got: {decoded_out}"
                ws_summary = json.loads(m_ws.group(1))
                assert ws_summary["status"] == "ok"
                assert ws_summary["workflow"] == "web.search"
                assert int(ws_summary["total"] or 0) >= 1

                fetch_res = await driver._execute_substrate_tool(
                    "web.fetch",
                    {"url": npr_url, "question": "Who pulled back from the southern Lebanon village?", "force_refresh": False},
                    principal_info=effective,
                    run_id=fake_run_id,
                    step_id="execute_tool",
                )
                assert fetch_res["status"] == "ok" and fetch_res["workflow"] == "web.fetch"

                leg_res = await driver._execute_substrate_tool(
                    "legislation.research.read_full_text",
                    {
                        "external_key": "congress:119:hr:1531",
                        "question": "Which international financial institutions are named in SEC. 2?",
                        "text_version": "latest",
                    },
                    principal_info=effective,
                    run_id=fake_run_id,
                    step_id="execute_tool",
                )
                assert leg_res["status"] == "ok" and leg_res["workflow"] == "legislation.research.read_full_text"

                # Raw workflow.web_fetch and unknown N-segment lookup must remain blocked / denied
                with pytest.raises(CapabilityDeniedException):
                    await driver._execute_substrate_tool(
                        "workflow.web_fetch",
                        {"url": "https://example.com/", "allowed_hosts": [], "max_bytes": 1000, "max_redirects": 0, "timeout_sec": 5, "max_chars": 1000, "user_agent": "t", "accepted_content_types": ["text/plain"]},
                        principal_info=effective,
                        run_id=fake_run_id,
                        step_id="execute_tool",
                    )
            finally:
                driver._active_runs.pop(fake_run_id, None)

        # 3. Guest ∩ ident_robin must be denied on web.search, web.fetch, legislation.research.read_full_text
        guest_c = await driver._load_principal_from_db("ident_edge_3f9fada1", origin_surface="edge", hop_surface="edge")
        robin_p = await driver._load_principal_from_db("ident_robin", origin_surface="edge", hop_surface="edge")
        guest_eff = driver._intersect_principals(guest_c, robin_p)
        guest_run_id = f"run_w11_guest_{uuid.uuid4().hex[:8]}"
        driver._active_runs[guest_run_id] = {
            "run_id": guest_run_id,
            "workflow_id": "wf_tool_loop",
            "class_path": "cognition.core.tool_loop",
            "workflow_domain": "cognition",
            "workflow_tier": "primitive",
            "principal": guest_c,
            "principal_info": guest_eff,
            "context": {},
        }
        try:
            for denied_tool, args in (
                ("web.search", {"query": "test", "limit": 2}),
                ("web.fetch", {"url": "https://example.com/", "question": "test", "force_refresh": False}),
                ("legislation.research.read_full_text", {"external_key": "fr:2026-22051", "question": "test", "text_version": "latest"}),
            ):
                with pytest.raises(CapabilityDeniedException):
                    await driver._execute_substrate_tool(
                        denied_tool, args, principal_info=guest_eff, run_id=guest_run_id, step_id="execute_tool"
                    )
        finally:
            driver._active_runs.pop(guest_run_id, None)
    finally:
        if not existing_npr:
            _db_execute("DELETE FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text", [npr_url])
        await driver.close()


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch_w1_1_base_port_offset_resolution_and_guest_news_detail():
    # Overloaded zero-default SQL functions public.fn_resolve_instance_url
    rows = _db_query(
        """
        SELECT
            public.fn_resolve_instance_url('https://192.0.2.28:8495') AS inst_leg,
            public.fn_resolve_instance_url('https://192.0.2.28:8496') AS inst_news,
            public.fn_resolve_instance_url('https://192.0.2.28:8495', 10000) AS off_10k,
            public.fn_resolve_instance_url('https://192.0.2.28:8495', 0) AS off_0,
            public.fn_resolve_instance_url('https://news.flockv.com', 10000) AS portless_10k,
            public.fn_resolve_instance_url('https://news.flockv.com', 0) AS portless_0,
            public.fn_resolve_instance_url('https://192.0.2.28:60000', 10000) AS overflow_bad,
            public.fn_resolve_instance_url('https://192.0.2.28:8495', -1) AS neg_bad;
        """
    )[0]
    assert rows["inst_leg"] == "https://192.0.2.28:18495"
    assert rows["inst_news"] == "https://192.0.2.28:18496"
    assert rows["off_10k"] == "https://192.0.2.28:18495"
    assert rows["off_0"] == "https://192.0.2.28:8495"
    assert rows["portless_10k"] == "https://news.flockv.com"
    assert rows["portless_0"] == "https://news.flockv.com"
    assert rows["overflow_bad"] == ""
    assert rows["neg_bad"] == ""

    # Single-source worker public URL resolution (zero redundant URL settings)
    deleted_rows = _db_query(
        "SELECT class_path FROM public.catalog_nodes WHERE kind = 'setting' AND class_path IN ('news.digest_base_url', 'news.legislation_base_url', 'legislation.alert_base_url');"
    )
    assert deleted_rows == []

    worker_urls = _db_query(
        """
        SELECT
            public.fn_resolve_worker_public_url('legislation.portal') AS inst_gov,
            public.fn_resolve_worker_public_url('news.portal') AS inst_news,
            public.fn_resolve_worker_public_url('legislation.portal', 0) AS gov_0,
            public.fn_resolve_worker_public_url('news.portal', 0) AS news_0,
            public.fn_resolve_worker_public_url('legislation.portal', 10000) AS gov_10k,
            public.fn_resolve_worker_public_url('news.portal', 10000) AS news_10k;
        """
    )[0]
    assert worker_urls["gov_0"] == "https://gov.flockv.com"
    assert worker_urls["news_0"] == "https://news.flockv.com"
    assert worker_urls["gov_10k"] == "https://gov.flockv.com:10443"
    assert worker_urls["news_10k"] == "https://news.flockv.com:10443"

    # legislation.alerts.dispatch_one and news.digest.dispatch_one resolve worker public_host + offset cleanly
    leg_dry = _run_wf("legislation.alerts.dispatch_one", {"target_external_key": "fr:2026-22051", "dry_run": True})
    assert leg_dry["dashboard_url"] == "https://gov.flockv.com:10443/?key=fr%3A2026-22051"

    story_key = _db_query("SELECT external_key FROM public.data_records WHERE class_path = 'news.story' ORDER BY observed_at DESC LIMIT 1")[0]["external_key"]
    news_dry = _run_wf("news.digest.dispatch_one", {"story_external_key": story_key, "dry_run": True})
    assert news_dry["dashboard_url"] == f"https://news.flockv.com:10443/?key={urllib.parse.quote(story_key, safe='')}"

    # Guest access on news.dashboard.detail over UDS and WAN HTTPS Caddy :10443 (news.flockv.com)
    guest_uds = _run_wf("news.dashboard.detail", {"external_key": story_key}, pid="ident_edge_3f9fada1", caller="edge")
    assert guest_uds["status"] == "ok" and guest_uds["found"] is True

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    payload_b = json.dumps({"external_key": story_key}).encode("utf-8")
    raw_req = (
        f"POST /api/public/news.dashboard.detail HTTP/1.1\r\n"
        f"Host: news.flockv.com:10443\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(payload_b)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + payload_b
    with socket.create_connection(("127.0.0.1", 10443), timeout=15) as raw_sock:
        with ctx.wrap_socket(raw_sock, server_hostname="news.flockv.com") as tls_sock:
            tls_sock.sendall(raw_req)
            raw_resp = bytearray()
            while True:
                chunk = tls_sock.recv(65536)
                if not chunk:
                    break
                raw_resp.extend(chunk)
    head_b, body_b = bytes(raw_resp).split(b"\r\n\r\n", 1)
    status_code = int(head_b.split(b"\r\n", 1)[0].split()[1])
    assert status_code == 200
    if b"transfer-encoding: chunked" in head_b.lower():
        decoded = bytearray()
        idx = 0
        while idx < len(body_b):
            nl = body_b.find(b"\r\n", idx)
            if nl == -1:
                break
            sz = int(body_b[idx:nl].split(b";", 1)[0].strip(), 16)
            if sz == 0:
                break
            decoded.extend(body_b[nl + 2 : nl + 2 + sz])
            idx = nl + 2 + sz + 2
        body_b = bytes(decoded)
    body = json.loads(body_b.decode("utf-8"))
    res_d = body.get("data", body).get("result", body)
    assert res_d["status"] == "ok" and res_d["found"] is True


def test_batch_w1_1_init_sql_portability_and_no_18xxx_ports():
    init_path = os.path.join(ROOT, "substrate", "database", "schema", "init.sql")
    with open(init_path, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()

    sandbox_port_re = re.compile(r":(?:18080|18085|18485|18090|18443|18095|18495|18096|18496)\b")
    in_nodes_copy = False
    bad_rows: list[str] = []
    for line in lines:
        if line.startswith("COPY public.catalog_nodes "):
            in_nodes_copy = True
            continue
        if in_nodes_copy:
            if line == r"\.":
                in_nodes_copy = False
                continue
            cols = line.split("\t")
            if len(cols) >= 16:
                cp, kind, data_raw = cols[0], cols[3], cols[15]
                if kind in ("setting", "endpoint", "surface", "worker") and sandbox_port_re.search(data_raw):
                    bad_rows.append(f"{kind}:{cp}:{data_raw[:200]}")
                if "flockvsbx_web_searxng" in line:
                    bad_rows.append(f"searxng_host:{cp}")
    assert bad_rows == [], f"Non-portable 18xxx port or flockvsbx_web_searxng in init.sql: {bad_rows}"


@pytest.mark.asyncio
@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
async def test_batch_w1_2_tool_loop_1004_schema_hint_self_correction_and_no_user_bleed(monkeypatch):
    """Verify _execute_substrate_tool [1004] propagation, wf_tool_loop lookup_tool_schema self-correction, and bleed removal."""
    from sdk.ipc.client import UdsClient
    from substrate.workflow.drivers import workflow_graph as wg

    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    driver = DagEngineDriver(db_socket_path=DATABASE_SOCK, ipc_dir="/tmp/flock_ipc")
    fake_run_id = f"run_w12_prop_{uuid.uuid4().hex[:8]}"

    try:
        # 1. _execute_substrate_tool propagates [1004] instead of masking as "not found or disabled"
        caller = await driver._load_principal_from_db("ident_edge_96b0c91d", origin_surface="edge", hop_surface="edge")
        persona = await driver._load_principal_from_db("ident_robin", origin_surface="edge", hop_surface="edge")
        effective = driver._intersect_principals(caller, persona)
        driver._active_runs[fake_run_id] = {
            "run_id": fake_run_id,
            "workflow_id": "wf_tool_loop",
            "class_path": "cognition.core.tool_loop",
            "workflow_domain": "cognition",
            "workflow_tier": "primitive",
            "principal": caller,
            "principal_info": effective,
            "context": {},
        }
        try:
            err_1004 = await driver._execute_substrate_tool(
                "web.search",
                {"query": "Indonesia factory fire"},
                principal_info=effective,
                run_id=fake_run_id,
                step_id="execute_tool",
            )
            assert err_1004["status"] == "failed"
            assert err_1004["workflow"] == "web.search"
            assert err_1004["error_code"] == 1004
            assert "[1004]" in err_1004["error"]
            assert "not found or disabled" not in err_1004["error"]

            missing_res = await driver._execute_substrate_tool(
                "web.nonexistent_xyz",
                {},
                principal_info=effective,
                run_id=fake_run_id,
                step_id="execute_tool",
            )
            assert missing_res == {"error": "Workflow 'web.nonexistent_xyz' not found or disabled"}
        finally:
            driver._active_runs.pop(fake_run_id, None)

        # 2. Declarative wf_tool_loop catalog & DCG compilation check
        wf_rows = _db_query(
            "SELECT data FROM public.catalog_nodes WHERE class_path = 'cognition.core.tool_loop' AND kind = 'workflow' LIMIT 1;"
        )
        assert wf_rows
        wf_data = wf_rows[0]["data"] if isinstance(wf_rows[0]["data"], dict) else json.loads(wf_rows[0]["data"])
        wf_dumped = json.dumps(wf_data)
        assert "| default(" not in wf_dumped and "|default(" not in wf_dumped
        steps_by_id = {s["id"]: s for s in wf_data["steps"]}
        assert steps_by_id["generate_turn"]["params"]["sampling_params"]["stop"] == [
            "<|im_end|>",
            "<|im_start|>",
            "\n[User:",
            "\n[Assistant:",
        ]
        assert steps_by_id["finalize_reply"]["depends_on"] == ["route_tool_state", "loop_guard"]
        assert "lookup_tool_schema" in steps_by_id
        compiled = wg.compile_graph(wf_data["steps"], wf_data.get("max_iterations"))
        assert compiled.roots

        # 3. Deterministic in-process cognition.core.tool_loop test for BOTH admin ∩ robin & member ∩ robin
        orig_call = UdsClient.call
        scripted_turns = [
            '```json\n{"tool_call": {"name": "web.search", "arguments": {"query": "Indonesia confectionery factory fire"}}}\n```',
            '```json\n{"tool_call": {"name": "news.dashboard.list", "arguments": {"limit": 2, "offset": 0}}}\n```',
            "Here is a verified summary of recent briefs.\n[User: ident_edge_96b0c91d]: Yes please\n[Assistant: ident_robin]: Sure!",
        ]
        captured_gen_calls: list[dict] = []

        async def _fake_call(self_client: UdsClient, action: str, params: dict | None = None):
            if str(self_client.socket_path).endswith("inference.sock") and action == "generate":
                idx = len(captured_gen_calls)
                captured_gen_calls.append(params or {})
                return {
                    "status": "ok",
                    "data": {
                        "text": scripted_turns[idx],
                        "model": "Qwen/Qwen2.5-14B-Instruct-AWQ",
                        "usage": {"total_tokens": 50},
                    },
                }
            return await orig_call(self_client, action, params)

        monkeypatch.setattr(UdsClient, "call", _fake_call)
        try:
            for pid in ("ident_edge_96b0c91d", "ident_edge_82fb8096"):
                captured_gen_calls.clear()
                res = await driver.trigger_run(
                    tag_or_id="cognition.core.tool_loop",
                    context={
                        "room_id": "sanctuary_3b27cf2b",
                        "persona_id": "ident_robin",
                        "model_profile": "default",
                        "formatted_prompt": "<|im_start|>user\nTest prompt<|im_end|>\n<|im_start|>assistant\n",
                    },
                    caller="uds",
                    principal_id=pid,
                    sync=True,
                )
                assert res["status"] == "completed"
                assert len(captured_gen_calls) == 3
                for call_p in captured_gen_calls:
                    assert call_p["sampling_params"]["stop"] == [
                        "<|im_end|>",
                        "<|im_start|>",
                        "\n[User:",
                        "\n[Assistant:",
                    ]

                prompt_iter2 = captured_gen_calls[1]["prompt"]
                assert "[OBSERVATION: web.search]" in prompt_iter2
                assert '"input_schema"' in prompt_iter2
                assert '"limit"' in prompt_iter2
                assert "Retry with required parameters matching input_schema." in prompt_iter2

                prompt_iter3 = captured_gen_calls[2]["prompt"]
                assert "[OBSERVATION: news.dashboard.list]" in prompt_iter3
                obs2_tail = prompt_iter3.split("[OBSERVATION: news.dashboard.list]", 1)[1]
                assert "Retry with required parameters matching input_schema." not in obs2_tail

                final_reply = res["output"]["steps"]["finalize_reply"]["reply"]
                assert final_reply == "Here is a verified summary of recent briefs."
        finally:
            monkeypatch.setattr(UdsClient, "call", orig_call)
    finally:
        await driver.close()

    # 4. Live cognition.core.turn over live workflow.sock (BLu_SANDBOX + ident_robin)
    live_res = _uds(
        WORKFLOW_SOCK,
        "trigger_run",
        {
            "tag_or_id": "cognition.core.turn",
            "context": {
                "room_id": "sanctuary_3b27cf2b",
                "persona_id": "ident_robin",
                "author_principal_id": "ident_edge_96b0c91d",
                "content": "Can you search the web for the latest details on what caused the Indonesia confectionery factory fire?",
                "skip_memory_anchors": True,
            },
            "caller": "uds",
            "principal_id": "ident_edge_96b0c91d",
            "sync": True,
        },
        timeout=120.0,
    )
    live_d = live_res.get("data", live_res)
    assert live_d["status"] == "completed"
    live_reply = live_d["output"]["steps"]["bundle_core_result"]["reply"]
    assert isinstance(live_reply, str) and len(live_reply.strip()) > 30
    for forbidden_bleed in ("[User:", "[Assistant:", "<|im_end|>", "<|im_start|>"):
        assert forbidden_bleed not in live_reply, f"Forbidden turn bleed {forbidden_bleed!r} in live reply"


@pytest.mark.asyncio
@pytest.mark.skipif(not os.path.exists(DATABASE_SOCK), reason="Live database.sock not present")
async def test_wf_tool_loop_finalize_reply_unpaired_trailing_fence(monkeypatch):
    """Ensure finalize_reply strips orphaned trailing markdown fences while preserving balanced code blocks."""
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://localhost:16379/0")
    wf_rows = _db_query(
        "SELECT data FROM public.catalog_nodes WHERE class_path = 'cognition.core.tool_loop' AND kind = 'workflow' LIMIT 1;"
    )
    assert wf_rows
    wf_data = wf_rows[0]["data"] if isinstance(wf_rows[0]["data"], dict) else json.loads(wf_rows[0]["data"])
    raw_dumped = json.dumps(wf_data)
    assert "| default(" not in raw_dumped and "|default(" not in raw_dumped
    assert "System online and operational." not in raw_dumped
    steps_by_id = {s["id"]: s for s in wf_data["steps"]}
    assert "guard_reply_nonempty" in steps_by_id and "fail_empty_reply" in steps_by_id
    assert steps_by_id["fail_empty_reply"]["error_code"] == 1002
    pipeline = steps_by_id["finalize_reply"]["pipeline"]

    driver = DagEngineDriver(db_socket_path=DATABASE_SOCK, ipc_dir="/tmp/flock_ipc")
    try:
        cases = [
            ("Plain reply.\n```", "Plain reply."),
            ("Plain reply.\n```json", "Plain reply."),
            ("Here is code:\n```python\nprint(1)\n```", "Here is code:\n```python\nprint(1)\n```"),
            ("Here is code:\n```python\nprint(1)\n```\nDone.\n```", "Here is code:\n```python\nprint(1)\n```\nDone."),
            ("```", ""),
        ]
        for raw_txt, expected in cases:
            out = driver._execute_transform_operations(
                pipeline,
                {"steps": {"generate_turn": {"output": {"data": {"text": raw_txt}}}}},
            )
            assert out["reply"] == expected
    finally:
        await driver.close()
