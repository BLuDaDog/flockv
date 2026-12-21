# SPDX-License-Identifier: Apache-2.0
"""
Batch 1 Stabilization & Quick Wins Verification Suite (#95, #102, #104, #109, #111, #117, #118).

Strictly model-agnostic and zero-default compliant.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import asyncpg
import pytest
import redis.exceptions as redis_exc
from aiohttp import streams, test_utils

from cli import launcher
import sdk.edge_gateway as eg
from sdk.exceptions import DriverError, InvalidParamsError
from sdk.ipc.client import UdsClient
from substrate.hypervisor.drivers.docker_driver import DockerDriver
from substrate.inference.drivers.vllm_driver import VllmDriver
from substrate.workflow.drivers import http_client

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_SOCK = (
    os.path.join(os.environ["FLOCK_IPC_DIR"], "workflow.sock")
    if os.environ.get("FLOCK_IPC_DIR")
    else "/tmp/flock_ipc/workflow.sock"
)
DATABASE_SOCK = (
    os.path.join(os.environ["FLOCK_IPC_DIR"], "database.sock")
    if os.environ.get("FLOCK_IPC_DIR")
    else "/tmp/flock_ipc/database.sock"
)


async def _connect_pg() -> asyncpg.Connection:
    from substrate.database.drivers.postgres_driver import PostgresDriver
    import urllib.parse

    dsn = PostgresDriver().dsn
    try:
        return await asyncpg.connect(dsn)
    except OSError:
        parsed = urllib.parse.urlsplit(dsn)
        off = int(os.environ.get("FLOCK_PORT_OFFSET") or 10000)
        netloc = parsed.netloc.split("@")[0] + f"@127.0.0.1:{5432 + off}"
        return await asyncpg.connect(urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)))


def _db_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    async def _run() -> list[dict[str, Any]]:
        if os.path.exists(DATABASE_SOCK):
            c = UdsClient(DATABASE_SOCK, timeout=15.0)
            try:
                res = await c.call("query", {"query": sql, "params": params or []})
                assert res.get("status") == "ok", f"DB UDS query failed: {res}"
                return res.get("data") or []
            finally:
                await c.close()
        conn = await _connect_pg()
        try:
            rows = await conn.fetch(sql, *(params or []))
            return [dict(r) for r in rows]
        finally:
            await conn.close()

    return asyncio.run(_run())


def _run_wf(
    workflow_id: str,
    context: dict[str, Any],
    *,
    principal_id: str = "principal_operator",
    role_id: str = "admin",
    caller: str = "uds",
) -> dict[str, Any]:
    async def _call() -> dict[str, Any]:
        c = UdsClient(WORKFLOW_SOCK, timeout=30.0)
        try:
            return await c.call(
                "trigger_run",
                {
                    "workflow_id": workflow_id,
                    "caller": caller,
                    "principal_id": principal_id,
                    "principal": {"principal_id": principal_id, "role_id": role_id, "origin_surface": caller},
                    "context": context,
                    "sync": True,
                },
            )
        finally:
            await c.close()

    res = asyncio.run(_call())
    assert res.get("status") == "ok", f"Workflow {workflow_id} failed: {res}"
    data = res.get("data", res)
    assert data.get("status") == "completed", f"Workflow {workflow_id} did not complete: {data}"
    return (data.get("output") or {}).get("result") or data.get("output") or {}


# ---------------------------------------------------------------------------
# #117 — Non-empty exception formatting in http_client.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_batch1_117_http_client_timeout_formats_non_empty_scrubbed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """asyncio.TimeoutError has empty str(exc); outbound HTTP error must stay descriptive and scrubbed."""
    monkeypatch.setenv("FLOCK_SECRET_DEMO_KEY", "super-secret-token-xyz")

    class _FakeSession:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeSession":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        def request(self, *args: Any, **kwargs: Any) -> Any:
            raise asyncio.TimeoutError()

    monkeypatch.setattr(http_client, "resolve_and_pin_public_ips", lambda _h, _p: ["93.184.216.34"])
    monkeypatch.setattr(http_client.aiohttp, "ClientSession", _FakeSession)

    contract = {
        "direction": "outbound",
        "base_url": "https://api.example.com",
        "http_method": "GET",
        "allowed_hosts": ["api.example.com"],
        "auth_type": "bearer",
        "auth_header": "Authorization",
        "secret_env_key": "DEMO_KEY",
        "timeout_sec": 7,
    }
    with pytest.raises(DriverError) as exc_info:
        await http_client.execute_outbound_http_request(contract, path="/items", http_method="GET")

    msg = str(exc_info.value)
    assert "Outbound HTTP request execution error for 'https://api.example.com/items':" in msg
    assert "TimeoutError" in msg and "7s" in msg
    assert "super-secret-token-xyz" not in msg

    # Verify _format_exc_detail scrubs secrets even if present in message
    scrubbed = http_client._format_exc_detail(RuntimeError("bad key super-secret-token-xyz"), ["super-secret-token-xyz"], timeout_sec=5.0)
    assert "RuntimeError: bad key" in scrubbed
    assert "super-secret-token-xyz" not in scrubbed
    assert "***REDACTED***" in scrubbed


# ---------------------------------------------------------------------------
# #102 — Edge Gateway EKV reconnect hardening (no ACL/auth masking)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_batch1_102_edge_gateway_ekv_reconnect_and_auth_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stale Redis pool resets cleanly on transient ConnectionError, avoids duplicate publish, and never masks auth errors."""
    monkeypatch.setattr(eg, "_redis_client", None)
    monkeypatch.setattr(eg, "_ws_redis_client", None)
    monkeypatch.setattr(eg, "_redis_reset_lock", None)
    monkeypatch.setattr(eg, "_ws_redis_reset_lock", None)

    assert eg._is_ekv_transient_error(redis_exc.ConnectionError("closed")) is True
    assert eg._is_ekv_transient_error(redis_exc.TimeoutError("timeout")) is True
    assert eg._is_ekv_transient_error(OSError("broken pipe")) is True
    assert eg._is_ekv_transient_error(redis_exc.AuthenticationError("WRONGPASS")) is False
    assert eg._is_ekv_transient_error(redis_exc.ResponseError("NOPERM user cannot publish")) is False

    # Case A: First client fails on subscribe -> pool resets -> second client succeeds (HTTP 200)
    closed_clients: list[str] = []
    publish_counts = {"c1": 0, "c2": 0}

    class FakePubSub:
        def __init__(self, cid: str, behavior: str) -> None:
            self.cid = cid
            self.behavior = behavior
            self.channel = ""

        async def subscribe(self, ch: str) -> None:
            self.channel = ch
            if self.behavior == "fail_subscribe":
                raise redis_exc.ConnectionError("stale pool socket")

        async def get_message(self, **_kwargs: Any) -> dict[str, Any] | None:
            if self.behavior == "fail_wait":
                raise redis_exc.ConnectionError("ekv restarted mid-wait")
            if self.behavior == "auth_error":
                raise redis_exc.ResponseError("NOPERM")
            return {"type": "message", "data": json.dumps({"status": "ok", "http_status": 200, "echo": self.cid})}

        async def unsubscribe(self, *_args: Any) -> None:
            return None

        async def aclose(self) -> None:
            return None

    class FakeRedis:
        def __init__(self, cid: str, behavior: str) -> None:
            self.cid = cid
            self.behavior = behavior

        def pubsub(self) -> FakePubSub:
            return FakePubSub(self.cid, self.behavior)

        async def publish(self, _ch: str, _msg: str) -> int:
            publish_counts[self.cid] = publish_counts.get(self.cid, 0) + 1
            if self.behavior == "fail_auth_publish":
                raise redis_exc.ResponseError("NOPERM permission denied")
            return 1

        async def aclose(self) -> None:
            closed_clients.append(self.cid)

    clients_queue = [FakeRedis("c1", "fail_subscribe"), FakeRedis("c2", "ok")]

    async def fake_get_redis() -> Any:
        if eg._redis_client is None:
            eg._redis_client = clients_queue.pop(0)
        return eg._redis_client

    monkeypatch.setattr(eg, "get_redis", fake_get_redis)
    monkeypatch.setattr(eg, "is_class_path_allowed", lambda _cp: True)
    monkeypatch.setattr(eg, "_check_rate_limit", lambda *_a, **_kw: True)

    def _json_post_req(body: bytes = b"{}") -> Any:
        reader = streams.StreamReader(MagicMock(_reading_paused=False), 65536, loop=asyncio.get_running_loop())
        reader.feed_data(body)
        reader.feed_eof()
        return test_utils.make_mocked_request(
            "POST",
            "/api/edge/room/list",
            match_info={"class_path": "room/list"},
            headers={"Content-Type": "application/json"},
            payload=reader,
        )

    resp = await eg.handle_edge_api(_json_post_req())
    assert resp.status == 200
    assert json.loads(resp.text)["echo"] == "c2"
    assert "c1" in closed_clients
    assert publish_counts["c1"] == 0 and publish_counts["c2"] == 1

    # Case B: Failure AFTER publish must NOT duplicate-publish and must return HTTP 503 + reset pool
    eg._redis_client = None
    publish_counts.clear()
    closed_clients.clear()
    clients_queue = [FakeRedis("mid1", "fail_wait")]
    resp_mid = await eg.handle_edge_api(_json_post_req())
    assert resp_mid.status == 503
    assert publish_counts["mid1"] == 1, "Must NEVER re-publish after publish already succeeded"
    assert "mid1" in closed_clients and eg._redis_client is None

    # Case C: Non-transient ACL error must NOT be retried or converted to 503
    eg._redis_client = None
    clients_queue = [FakeRedis("acl1", "fail_auth_publish")]
    with pytest.raises(redis_exc.ResponseError, match="NOPERM"):
        await eg.handle_edge_api(_json_post_req())


# ---------------------------------------------------------------------------
# #111 — Port-aware Docker HEALTHCHECK on local inference workers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_batch1_111_docker_and_vllm_port_aware_healthchecks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inference workers emit port-aware healthchecks and DockerDriver detects Healthcheck drift cleanly."""
    hc_llama = VllmDriver._build_worker_healthcheck("llama_cpp", 8000)
    assert hc_llama["Test"][0] == "CMD-SHELL"
    assert "http://127.0.0.1:8000/health" in hc_llama["Test"][1]
    assert "python3 -c" in hc_llama["Test"][1]
    assert hc_llama["StartPeriod"] == 120_000_000_000

    hc_vllm = VllmDriver._build_worker_healthcheck("vllm", 8001)
    assert "http://127.0.0.1:8001/health" in hc_vllm["Test"][1]

    hc_onnx = VllmDriver._build_worker_healthcheck("cpu_onnx", 8002)
    assert hc_onnx["Test"][0] == "CMD" and hc_onnx["Test"][1] == "python3"
    assert "http://127.0.0.1:8002/health" in hc_onnx["Test"][3]

    # Drift detection: baked :8080 Healthcheck mismatches target :8000 -> recreates when opt-in healthcheck passed
    inspect_old = {
        "Config": {
            "Image": "ghcr.io/ggml-org/llama.cpp:server-cuda",
            "Cmd": ["-m", "/models/m.gguf", "--port", "8000"],
            "Healthcheck": {"Test": ["CMD", "curl", "-f", "http://localhost:8080/health"]},
        },
        "HostConfig": {
            "NetworkMode": "host",
            "Binds": ["/hf/gguf:/models:ro"],
            "PortBindings": {},
            "DeviceRequests": [{"Driver": "nvidia", "Count": 0, "DeviceIDs": ["0"]}],
        },
    }
    assert DockerDriver._existing_container_matches_spec(
        inspect_old,
        "ghcr.io/ggml-org/llama.cpp:server-cuda",
        ["-m", "/models/m.gguf", "--port", "8000"],
        "host",
        ["/hf/gguf:/models:ro"],
        [{"Driver": "nvidia", "DeviceIDs": ["0"], "Capabilities": [["gpu"]]}],
        healthcheck=None,
    ) is True
    assert DockerDriver._existing_container_matches_spec(
        inspect_old,
        "ghcr.io/ggml-org/llama.cpp:server-cuda",
        ["-m", "/models/m.gguf", "--port", "8000"],
        "host",
        ["/hf/gguf:/models:ro"],
        [{"Driver": "nvidia", "DeviceIDs": ["0"], "Capabilities": [["gpu"]]}],
        healthcheck=hc_llama,
    ) is False

    # DockerDriver.spawn_container sends Healthcheck in /containers/create and rejects untrusted callers
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_HOST_ROOT", str(tmp_path))
    monkeypatch.setenv("FLOCK_IPC_DIR", str(tmp_path / "ipc"))
    drv = DockerDriver(socket_path=str(tmp_path / "no_docker.sock"))

    with pytest.raises(DriverError, match="1003"):
        await drv.spawn_container(
            image="python:3.11-slim",
            name="untrusted_hc",
            healthcheck=hc_onnx,
        )

    with pytest.raises(InvalidParamsError, match="1004"):
        await drv.spawn_container(
            image="python:3.11-slim",
            name="bad_hc",
            healthcheck={"Test": ["INVALID"]},
            _trusted_locked_spec=True,
        )

    captured_create_bodies: list[dict[str, Any]] = []

    async def fake_http(method: str, path: str, body: Any = None, **_kw: Any) -> tuple[int, Any]:
        if method == "GET" and path.endswith("/json"):
            return 404, {"message": "not found"}
        if method == "POST" and path == "/containers/create":
            captured_create_bodies.append(body)
            return 201, {"Id": "cid_123456"}
        if method == "POST" and path.endswith("/start"):
            return 204, ""
        return 200, {}

    monkeypatch.setattr(drv, "_http_request", fake_http)
    monkeypatch.setattr(drv, "_publish_lifecycle", lambda *_a, **_kw: asyncio.sleep(0))
    cid = await drv.spawn_container(
        image="ghcr.io/ggml-org/llama.cpp:server-cuda",
        name="flockvsbx_engine0",
        net_profile="host",
        healthcheck=hc_llama,
        _trusted_locked_spec=True,
    )
    assert cid == "cid_123456"
    assert captured_create_bodies[0]["Healthcheck"] == hc_llama


# ---------------------------------------------------------------------------
# #118 — Read-only ./fos tunnel CLI helper
# ---------------------------------------------------------------------------


def test_batch1_118_tunnel_plan_and_read_only_cli() -> None:
    """build_tunnel_plan and ./fos tunnel compute exact offset ports without side effects and fail closed."""
    plan_0 = launcher.build_tunnel_plan("flock", 0)
    assert plan_0["ssh_command"].startswith("ssh -N ")
    assert "-L 8085:127.0.0.1:8085" in plan_0["ssh_command"]
    assert "-L 8095:127.0.0.1:8095" in plan_0["ssh_command"]
    assert "-L 8096:127.0.0.1:8096" in plan_0["ssh_command"]
    assert "-L 443:127.0.0.1:443" in plan_0["ssh_command"]
    assert "-L 5432:" not in plan_0["ssh_command"]
    assert plan_0["ssh_command"].endswith("<user@host>")

    plan_sbx = launcher.build_tunnel_plan("flockvsbx", 10000, "ops@gpu-host", include_all=True)
    assert "-L 18085:127.0.0.1:18085" in plan_sbx["ssh_command"]
    assert "-L 18095:127.0.0.1:18095" in plan_sbx["ssh_command"]
    assert "-L 18096:127.0.0.1:18096" in plan_sbx["ssh_command"]
    assert "-L 18090:127.0.0.1:18090" in plan_sbx["ssh_command"]
    assert "-L 18443:127.0.0.1:18443" in plan_sbx["ssh_command"]
    assert "-L 10443:127.0.0.1:10443" in plan_sbx["ssh_command"]
    assert "-L 17777:127.0.0.1:17777" in plan_sbx["ssh_command"]
    assert "-L 15432:127.0.0.1:15432" in plan_sbx["ssh_command"]
    assert "-L 16379:127.0.0.1:16379" in plan_sbx["ssh_command"]
    assert plan_sbx["ssh_command"].endswith("ops@gpu-host")

    with pytest.raises(ValueError):
        launcher.build_tunnel_plan("flock", -1)
    with pytest.raises(ValueError):
        launcher.build_tunnel_plan("flock", 60000)

    # CLI fail-closed when FLOCK_PORT_OFFSET missing/empty or invalid
    bad_env = {k: v for k, v in os.environ.items() if k != "FLOCK_PORT_OFFSET"}
    for bad_offset in ("", "not_int"):
        proc_bad = subprocess.run(
            [sys.executable, str(REPO_ROOT / "cli/launcher.py"), "tunnel"],
            env={
                "PATH": bad_env.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
                "FLOCK_INSTANCE": "tmp",
                "FLOCK_PORT_OFFSET": bad_offset,
                "FLOCK_HOST_ROOT": "/nonexistent",
                "FLOCK_IPC_DIR": "/nonexistent",
                "FLOCK_GAMESERVER_DIR": "/nonexistent",
                "FLOCK_HF_CACHE_DIR": "/nonexistent",
            },
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_bad.returncode != 0

    proc_ok = subprocess.run(
        [sys.executable, str(REPO_ROOT / "cli/launcher.py"), "tunnel", "dev@box", "--all"],
        env={
            **os.environ,
            "FLOCK_INSTANCE": "flockvsbx",
            "FLOCK_PORT_OFFSET": "10000",
            "FLOCK_HOST_ROOT": str(REPO_ROOT),
            "FLOCK_IPC_DIR": "/tmp/flockvsbx_ipc",
            "FLOCK_GAMESERVER_DIR": "/tmp/gs",
            "FLOCK_HF_CACHE_DIR": "/tmp/hf",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert "ssh -N -L 18085:127.0.0.1:18085" in proc_ok.stdout
    assert "dev@box" in proc_ok.stdout
    assert "http://127.0.0.1:18096/" in proc_ok.stdout


# ---------------------------------------------------------------------------
# #95 & #104 — Zero-cap SQL dashboard pagination & single-source worker URLs
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not os.path.exists(WORKFLOW_SOCK), reason="Live workflow.sock not present")
def test_batch1_95_and_104_live_pagination_and_worker_url_resolution() -> None:
    """Verify SQL pagination (>500 capable) and single-source worker public URL resolution."""
    # 1. No 500-row ceiling remains in news.dashboard.list or legislation.dashboard.list
    wf_rows = _db_query(
        """
        SELECT class_path, data
        FROM public.catalog_nodes
        WHERE kind = 'workflow' AND class_path IN ('news.dashboard.list', 'legislation.dashboard.list');
        """
    )
    assert len(wf_rows) == 2
    for row in wf_rows:
        dumped = json.dumps(row["data"])
        assert '"limit": 500' not in dumped and "LIMIT 500" not in dumped
        assert "| default(" not in dumped and "|default(" not in dumped

    # 2. Live multi-page SQL pagination on both dashboards (non-overlapping pages, accurate totals & facets)
    p1_news = _run_wf("news.dashboard.list", {"limit": 10, "offset": 0}, principal_id="ident_edge_3f9fada1", role_id="guest", caller="edge")
    p2_news = _run_wf("news.dashboard.list", {"limit": 10, "offset": 10}, principal_id="ident_edge_3f9fada1", role_id="guest", caller="edge")
    assert p1_news["total_count"] == p1_news["unfiltered_story_count"] >= 20
    assert len(p1_news["stories"]) == 10 and len(p2_news["stories"]) == 10
    assert {s["external_key"] for s in p1_news["stories"]}.isdisjoint({s["external_key"] for s in p2_news["stories"]})
    assert sum(int(v) for v in p1_news["category_counts"].values()) <= p1_news["unfiltered_story_count"]

    p1_leg = _run_wf("legislation.dashboard.list", {"limit": 20, "offset": 0, "hide_ceremonial": True, "hide_procedural": True}, principal_id="ident_edge_3f9fada1", role_id="guest", caller="edge")
    p2_leg = _run_wf("legislation.dashboard.list", {"limit": 20, "offset": 20, "hide_ceremonial": True, "hide_procedural": True}, principal_id="ident_edge_3f9fada1", role_id="guest", caller="edge")
    assert p1_leg["total_count"] == (p1_leg["bill_count"] + p1_leg["rule_count"])
    assert len(p1_leg["bills"]) == 20 and len(p2_leg["bills"]) == 20
    assert {b["external_key"] for b in p1_leg["bills"]}.isdisjoint({b["external_key"] for b in p2_leg["bills"]})

    news_sql = next(r["data"]["steps"][3]["params"]["query"] for r in wf_rows if r["class_path"] == "news.dashboard.list")

    async def _check_505() -> None:
        conn = await _connect_pg()
        try:
            tx = conn.transaction()
            await tx.start()
            try:
                for i in range(460):
                    await conn.execute(
                        """
                        INSERT INTO public.data_records (record_id, class_path, domain, owner_principal_id, external_key, data, observed_at)
                        VALUES ($1, 'news.story', 'news', 'system', $2, $3::jsonb, NOW() - ($4::int * interval '1 day'));
                        """,
                        f"rec_b1_505_{i}",
                        f"news:story:b1_synth_{i}",
                        json.dumps({"story_id": f"b1_{i}", "neutral_headline": f"Synth {i}", "factual_summary": "S", "category": "world", "importance_score": 10, "sensationalism_index": 5, "source_count": 1}),
                        1000 + i,
                    )
                res_tail = await conn.fetchrow(news_sql, 10, 505, "", False, 0, "observed_at")
                assert res_tail["unfiltered_story_count"] >= 520
                assert res_tail["total_count"] >= 520
                stories = json.loads(res_tail["stories_json"]) if isinstance(res_tail["stories_json"], str) else res_tail["stories_json"]
                assert len(stories) == 10, f"Offset 505 must still return 10 rows beyond legacy 500 cap, got {len(stories)}"
            finally:
                await tx.rollback()
        finally:
            await conn.close()

    asyncio.run(_check_505())

    # 3. Single-source worker URL resolution + zero redundant settings
    redundant = _db_query(
        "SELECT class_path FROM public.catalog_nodes WHERE kind = 'setting' AND class_path IN ('news.digest_base_url', 'news.legislation_base_url', 'legislation.alert_base_url');"
    )
    assert redundant == []

    w_urls = _db_query(
        """
        SELECT
            public.fn_resolve_worker_public_url('legislation.portal', 0) AS gov_0,
            public.fn_resolve_worker_public_url('legislation.portal', 10000) AS gov_10k,
            public.fn_resolve_worker_public_url('news.portal', 0) AS news_0,
            public.fn_resolve_worker_public_url('news.portal', 10000) AS news_10k;
        """
    )[0]
    assert w_urls["gov_0"] == "https://gov.flockv.com"
    assert w_urls["gov_10k"] == "https://gov.flockv.com:10443"
    assert w_urls["news_0"] == "https://news.flockv.com"
    assert w_urls["news_10k"] == "https://news.flockv.com:10443"

    # Port-only worker fallback + fail-closed checks inside rolled-back tx
    async def _check_worker_url_edge_cases() -> None:
        conn = await _connect_pg()
        try:
            tx = conn.transaction()
            await tx.start()
            try:
                await conn.execute(
                    """
                    UPDATE public.catalog_nodes
                    SET data = jsonb_set(data, '{public_host}', '""'::jsonb, true)
                    WHERE class_path = 'news.portal' AND kind = 'worker';
                    """
                )
                assert await conn.fetchval("SELECT public.fn_resolve_worker_public_url('news.portal', 0);") == "http://127.0.0.1:8096"
                assert await conn.fetchval("SELECT public.fn_resolve_worker_public_url('news.portal', 10000);") == "http://127.0.0.1:18096"
                sp1 = conn.transaction()
                await sp1.start()
                try:
                    with pytest.raises(asyncpg.PostgresError, match="1004"):
                        await conn.fetchval("SELECT public.fn_resolve_worker_public_url('missing.worker', 0);")
                finally:
                    await sp1.rollback()

                sp2 = conn.transaction()
                await sp2.start()
                try:
                    with pytest.raises(asyncpg.PostgresError, match="1004"):
                        await conn.fetchval("SELECT public.fn_resolve_worker_public_url('news.portal', -1);")
                finally:
                    await sp2.rollback()
            finally:
                await tx.rollback()
        finally:
            await conn.close()

    asyncio.run(_check_worker_url_edge_cases())

    # Live news.dashboard.detail resolves linked federal policies with https://gov.flockv.com:10443
    linked_story = _db_query(
        """
        SELECT r.external_key
        FROM public.data_records r
        JOIN public.data_edges e ON e.source_record_id = r.record_id
        WHERE r.class_path = 'news.story' AND e.relation_type = 'related_policy'
        ORDER BY r.observed_at DESC NULLS LAST
        LIMIT 1;
        """
    )
    if linked_story:
        det = _run_wf("news.dashboard.detail", {"external_key": linked_story[0]["external_key"]}, principal_id="ident_edge_3f9fada1", role_id="guest", caller="edge")
        assert det["related_policies"]
        assert det["related_policies"][0]["dashboard_url"].startswith("https://gov.flockv.com:10443/?key=")
