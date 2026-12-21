# SPDX-License-Identifier: Apache-2.0
"""
Unit and integration test suite for Hypervisor Substrate and Docker Driver.

Verifies:
- AbstractHypervisorDriver contract compliance
- Connection and initialization via Docker Unix domain socket
- Dynamic container naming conventions (sovereign and worker/child)
- Dynamic hardware passthrough (GPU DeviceRequests)
- Pre-spawn container cleanup of stopped/exited instances
- Container lifecycle (spawn, destroy, stop, restart, list, reap)
- Host CPU and RAM telemetry extraction from /proc/stat and /proc/meminfo
- Dynamic substrate daemon host bootstrapping and IPC dispatch
"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import patch
import pytest
from aiohttp import web

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.hypervisor import AbstractHypervisorDriver
from sdk.ipc.client import UdsClient
from substrate.daemon import SubstrateHost
from substrate.hypervisor.drivers.docker_driver import DockerDriver


@pytest.fixture(autouse=True)
def setup_hypervisor_test_env(monkeypatch):
    monkeypatch.setenv("FLOCK_INSTANCE", "flock")
    monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/test_root")
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    monkeypatch.setenv("FLOCK_GAMESERVER_DIR", "/srv/shared/gameserver")
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", "/srv/cache/huggingface")
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")


@pytest.mark.asyncio
async def test_docker_driver_initialization():
    """Verify DockerDriver implements AbstractHypervisorDriver and handles socket path."""
    driver = DockerDriver()
    assert isinstance(driver, AbstractHypervisorDriver)
    assert driver.socket_path == "/var/run/docker.sock"

    # Non-existent socket path should fail connect()
    bad_driver = DockerDriver(socket_path="/tmp/non_existent_flock_docker.sock")
    with pytest.raises(DriverConnectionError):
        await bad_driver.connect()

    with pytest.raises(DriverConnectionError):
        await bad_driver.list_containers()

    await bad_driver.close()


def test_container_naming_convention(monkeypatch):
    """Verify container naming follows sovereign and child/worker naming conventions."""
    monkeypatch.setenv("FLOCK_INSTANCE", "flock")
    monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/test_root")
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
    driver = DockerDriver()

    # Sovereign substrates: {instance}_{substrate}
    assert driver.format_container_name("database") == "flock_database"
    assert driver.format_container_name("flock_database") == "flock_database"
    assert driver.format_container_name("/flock_database") == "flock_database"
    assert driver.format_container_name("inference") == "flock_inference"
    assert driver.format_container_name("hypervisor") == "flock_hypervisor"

    # Child/Worker containers: {instance}_{requested}{N}
    assert driver.format_container_name("engine0") == "flock_engine0"
    assert driver.format_container_name("flock_engine0") == "flock_engine0"
    assert driver.format_container_name("worker1") == "flock_worker1"
    assert driver.format_container_name("/flock_worker1") == "flock_worker1"

    # Custom FLOCK_INSTANCE
    monkeypatch.setenv("FLOCK_INSTANCE", "node_alpha")
    assert driver.format_container_name("database") == "node_alpha_database"
    assert driver.format_container_name("engine0") == "node_alpha_engine0"
    assert driver.format_container_name("node_alpha_engine0") == "node_alpha_engine0"


@pytest.mark.asyncio
async def test_resolve_container_target(monkeypatch):
    """Verify target resolution differentiates raw hex container IDs from container names."""
    monkeypatch.setenv("FLOCK_INSTANCE", "flock")
    monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/test_root")
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
    driver = DockerDriver()

    # Container names should be formatted
    assert await driver.resolve_container_target("engine0") == "flock_engine0"
    assert await driver.resolve_container_target("flock_engine0") == "flock_engine0"
    assert await driver.resolve_container_target("my-custom-container") == "flock_my-custom-container"

    # Hex IDs (12 to 64 chars) query docker inspect to check ownership
    hex_id_12 = "e23e8f590021"
    with patch.object(driver, "_http_request", return_value=(200, {"Name": "/flock_test", "Config": {"Labels": {"flock.instance": "flock"}}})):
        assert await driver.resolve_container_target(hex_id_12) == hex_id_12


@pytest.mark.asyncio
async def test_get_container_logs(monkeypatch):
    """Verify get_container_logs retrieves and demuxes multiplexed stream frames."""
    monkeypatch.setenv("FLOCK_INSTANCE", "flock")
    monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/test_root")
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
    driver = DockerDriver()

    raw_frame = b"\x01\x00\x00\x00\x00\x00\x00\x0bHello World\x02\x00\x00\x00\x00\x00\x00\x06Errors"
    with patch.object(driver, "_http_request", return_value=(200, raw_frame)):
        result = await driver.get_container_logs("workflow", tail=50)
        assert result["container"] == "flock_workflow"
        assert result["tail"] == 50
        assert "Hello World" in result["logs"]
        assert "Errors" in result["logs"]

        # String tail handling
        result_str = await driver.get_container_logs("workflow", tail="100")
        assert result_str["tail"] == 100


@pytest.mark.asyncio
async def test_get_host_telemetry_live():
    """Verify telemetry extraction returns expected CPU and RAM utilization metrics."""
    driver = DockerDriver()
    telemetry = await driver.get_host_telemetry()

    assert isinstance(telemetry, dict)
    expected_keys = {
        "cpu_percent",
        "cpu_cores",
        "ram_total_bytes",
        "ram_used_bytes",
        "ram_available_bytes",
        "ram_percent",
    }
    assert expected_keys.issubset(telemetry.keys())

    assert isinstance(telemetry["cpu_percent"], float)
    assert 0.0 <= telemetry["cpu_percent"] <= 100.0
    assert isinstance(telemetry["cpu_cores"], int)
    assert telemetry["cpu_cores"] >= 1
    assert isinstance(telemetry["ram_total_bytes"], int)
    assert telemetry["ram_total_bytes"] > 0
    assert isinstance(telemetry["ram_used_bytes"], int)
    assert telemetry["ram_used_bytes"] >= 0
    assert isinstance(telemetry["ram_available_bytes"], int)
    assert telemetry["ram_available_bytes"] > 0
    assert isinstance(telemetry["ram_percent"], float)
    assert 0.0 <= telemetry["ram_percent"] <= 100.0


@pytest.mark.asyncio
async def test_get_host_telemetry_delta_calculation(tmp_path):
    """Verify CPU delta calculation over consecutive telemetry queries."""
    driver = DockerDriver()

    stat_file = tmp_path / "stat"
    mem_file = tmp_path / "meminfo"

    mem_file.write_text("MemTotal: 1000000 kB\nMemFree: 500000 kB\nMemAvailable: 600000 kB\n")
    # First reading: 100 user, 0 nice, 50 sys, 850 idle (150 busy / 1000 total = 15%)
    stat_file.write_text("cpu  100 0 50 850 0 0 0 0 0 0\ncpu0 100 0 50 850 0 0 0 0 0 0\n")

    t1 = await driver._read_host_telemetry(stat_path=str(stat_file), meminfo_path=str(mem_file))
    assert t1["cpu_percent"] == 15.0  # 150 / 1000 = 15%
    assert t1["ram_percent"] == 40.0  # (1000000 - 600000) / 1000000 = 40%

    # Second reading: +50 busy, +50 idle (50% delta)
    stat_file.write_text("cpu  150 0 50 900 0 0 0 0 0 0\ncpu0 150 0 50 900 0 0 0 0 0 0\n")
    t2 = await driver._read_host_telemetry(stat_path=str(stat_file), meminfo_path=str(mem_file))
    assert t2["cpu_percent"] == 50.0  # 50 busy out of 100 delta


@pytest.mark.asyncio
async def test_list_containers_and_list_active_live():
    """Verify list_containers and list_active against active local Docker socket."""
    if not os.path.exists("/var/run/docker.sock"):
        pytest.skip("Docker socket /var/run/docker.sock not available")

    driver = DockerDriver()
    try:
        containers = await driver.list_containers()
        assert isinstance(containers, list)

        active = await driver.list_active()
        assert isinstance(active, list)
        assert len(active) <= len(containers)
        assert all(str(c.get("state") or "").lower() == "running" for c in active)

        if containers:
            c = containers[0]
            assert "id" in c
            assert "name" in c
            assert "status" in c
            assert "labels" in c
            assert isinstance(c["labels"], dict)
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_spawn_and_destroy_container_mock_engine(tmp_path, monkeypatch):
    """
    Verify complete spawn_container and destroy_container flows using a mock Docker Engine socket:
    - Pre-cleaning: existing stopped/exited container is inspected and deleted before creation
    - Hardware passthrough: DeviceRequests formatted properly for dynamic GPU device_ids
    - Mounts, env, ports formatted properly
    - Container creation and startup
    - Container destruction (force vs graceful)
    """
    monkeypatch.setenv("FLOCK_INSTANCE", "flock")
    monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/test_root")
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    mock_sock = str(tmp_path / "mock_docker.sock")

    recorded_requests: list[dict[str, Any]] = []
    container_state = {"exists": True, "running": False}

    app = web.Application()

    async def handle_ping(request: web.Request) -> web.Response:
        return web.Response(text="OK")

    async def handle_inspect(request: web.Request) -> web.Response:
        name = request.match_info["name"]
        recorded_requests.append({"action": "inspect", "name": name})
        if container_state["exists"]:
            return web.json_response({
                "Id": "existing_c123456789012",
                "Name": f"/{name}",
                "State": {"Running": container_state["running"], "Status": "exited"},
            })
        return web.json_response({"message": "No such container"}, status=404)

    async def handle_delete(request: web.Request) -> web.Response:
        target = request.match_info["target"]
        force = request.query.get("force", "0")
        recorded_requests.append({"action": "delete", "target": target, "force": force})
        container_state["exists"] = False
        return web.Response(status=204)

    async def handle_create(request: web.Request) -> web.Response:
        name = request.query.get("name")
        body = await request.json()
        recorded_requests.append({"action": "create", "name": name, "body": body})
        return web.json_response({"Id": "new_c9876543210ab"}, status=201)

    async def handle_start(request: web.Request) -> web.Response:
        c_id = request.match_info["id"]
        recorded_requests.append({"action": "start", "id": c_id})
        container_state["running"] = True
        return web.Response(status=204)

    async def handle_stop(request: web.Request) -> web.Response:
        c_id = request.match_info["id"]
        recorded_requests.append({"action": "stop", "id": c_id})
        container_state["running"] = False
        return web.Response(status=204)

    async def handle_restart(request: web.Request) -> web.Response:
        c_id = request.match_info["target"]
        recorded_requests.append({"action": "restart", "id": c_id})
        return web.Response(status=204)

    async def handle_list(request: web.Request) -> web.Response:
        return web.json_response([
            {
                "Id": "new_c9876543210ab",
                "Names": ["/flock_engine0"],
                "State": "running",
                "Status": "Up 5 seconds",
                "Labels": {"flock.managed": "true"},
            }
        ])

    app.router.add_get("/_ping", handle_ping)
    app.router.add_get("/containers/{name}/json", handle_inspect)
    app.router.add_delete("/containers/{target}", handle_delete)
    app.router.add_post("/containers/create", handle_create)
    app.router.add_post("/containers/{id}/start", handle_start)
    app.router.add_post("/containers/{id}/stop", handle_stop)
    app.router.add_post("/containers/{target}/restart", handle_restart)
    app.router.add_get("/containers/json", handle_list)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.UnixSite(runner, mock_sock)
    await site.start()

    driver = DockerDriver(socket_path=mock_sock)
    try:
        await driver.connect()

        # 1. Test spawn_container with dynamic GPU passthrough and pre-cleaning
        cid = await driver.spawn_container(
            image="vllm/vllm-openai:v0.7.2",
            name="engine0",
            command=["--model", "Qwen/Qwen2.5-Coder-7B-Instruct", "--port", "9006"],
            mounts={"/models": "/models", "${FLOCK_HF_CACHE_DIR}": "/cache"},
            env={"CUDA_VISIBLE_DEVICES": "0", "MAX_JOBS": "4"},
            ports={"9006": 9006},
            device_ids=["0"],
            net_profile="host",
            _trusted_locked_spec=True,
        )

        assert cid == "new_c9876543210ab"

        # Verify call order: inspect -> delete (preclean) -> create -> start
        actions = [r["action"] for r in recorded_requests]
        assert actions == ["inspect", "delete", "create", "start"]
        assert recorded_requests[0]["name"] == "flock_engine0"
        assert recorded_requests[1]["target"] == "flock_engine0"
        assert recorded_requests[2]["name"] == "flock_engine0"

        create_body = recorded_requests[2]["body"]
        assert create_body["Image"] == "vllm/vllm-openai:v0.7.2"
        assert create_body["Cmd"] == ["--model", "Qwen/Qwen2.5-Coder-7B-Instruct", "--port", "9006"]
        assert set(create_body["Env"]) == {"CUDA_VISIBLE_DEVICES=0", "MAX_JOBS=4"}

        host_cfg = create_body["HostConfig"]
        assert host_cfg["NetworkMode"] == "host"
        assert set(host_cfg["Binds"]) == {"/models:/models", "/srv/cache/huggingface:/cache"}
        assert "DeviceRequests" in host_cfg
        assert host_cfg["DeviceRequests"] == [{
            "Driver": "nvidia",
            "DeviceIDs": ["0"],
            "Capabilities": [["gpu"]],
        }]

        # 1b. SEC-08 negative checks: untrusted mounts & forbidden host paths must fail [1003]
        with pytest.raises(DriverError, match="data/rooms"):
            await driver.spawn_container(
                image="alpine:latest",
                name="bad_untrusted",
                mounts={"/host/models": "/models"},
            )
        with pytest.raises(DriverError, match="/etc"):
            await driver.spawn_container(
                image="alpine:latest",
                name="bad_etc",
                mounts=["/etc/passwd:/passwd:ro"],
                _trusted_locked_spec=True,
            )
        with pytest.raises(DriverError, match="Forbidden host mount path"):
            await driver.spawn_container(
                image="alpine:latest",
                name="bad_ipc",
                mounts={"/tmp/flock_ipc": "/ipc"},
                _trusted_locked_spec=True,
            )
        with pytest.raises(DriverError, match="net_profile='host'"):
            await driver.spawn_container(
                image="alpine:latest",
                name="bad_host_net",
                net_profile="host",
            )

        # 2. Test restart_container
        recorded_requests.clear()
        restart_ok = await driver.restart_container("engine0")
        assert restart_ok is True
        assert recorded_requests[0]["action"] == "restart"
        assert recorded_requests[0]["id"] == "flock_engine0"

        # 3. Test list_containers returns newly running container
        containers = await driver.list_containers()
        assert len(containers) == 1
        assert containers[0]["name"] == "flock_engine0"
        assert containers[0]["status"] == "running"
        assert containers[0]["labels"] == {"flock.managed": "true"}

        # 4. Test graceful destroy_container (force=False)
        recorded_requests.clear()
        destroy_ok = await driver.destroy_container("engine0", force=False)
        assert destroy_ok is True
        assert [r["action"] for r in recorded_requests] == ["stop", "delete"]
        assert recorded_requests[0]["id"] == "flock_engine0"
        assert recorded_requests[1]["target"] == "flock_engine0"
        assert recorded_requests[1]["force"] == "0"

        # 5. Test force stop_container (ABC compatibility)
        recorded_requests.clear()
        stop_ok = await driver.stop_container("engine0", force=True)
        assert stop_ok is True
        assert [r["action"] for r in recorded_requests] == ["delete"]
        assert recorded_requests[0]["target"] == "flock_engine0"
        assert recorded_requests[0]["force"] == "1"

    finally:
        await driver.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_reap_orphans_mock(tmp_path, monkeypatch):
    """Verify reap_orphans only prunes exited containers belonging to the current instance."""
    monkeypatch.setenv("FLOCK_INSTANCE", "flock")
    monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/test_root")
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    mock_sock = str(tmp_path / "mock_docker_reap.sock")

    deleted_containers: list[str] = []

    app = web.Application()

    async def handle_list(request: web.Request) -> web.Response:
        return web.json_response([
            {"Id": "c1", "Names": ["/flock_engine0"], "State": "exited"},
            {"Id": "c2", "Names": ["/flock_worker1"], "State": "dead"},
            {"Id": "c3", "Names": ["/foreign_container"], "State": "exited"},
        ])

    async def handle_delete(request: web.Request) -> web.Response:
        target = request.match_info["target"]
        deleted_containers.append(target)
        return web.Response(status=204)

    app.router.add_get("/containers/json", handle_list)
    app.router.add_delete("/containers/{target}", handle_delete)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.UnixSite(runner, mock_sock)
    await site.start()

    driver = DockerDriver(socket_path=mock_sock)
    try:
        reaped_count = await driver.reap_orphans()
        assert reaped_count == 2
        assert deleted_containers == ["c1", "c2"]
    finally:
        await driver.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_hypervisor_daemon_bootstrap_and_ipc(tmp_path):
    """Verify hypervisor substrate starts cleanly via SubstrateHost and dispatches RPC."""
    ipc_dir = str(tmp_path / "ipc")
    os.makedirs(ipc_dir, exist_ok=True)
    hyp_sock = os.path.join(ipc_dir, "hypervisor.sock")

    host = SubstrateHost("hypervisor", ipc_dir=ipc_dir)
    daemon_task = asyncio.create_task(host.run())

    # Wait for server socket to become available
    for _ in range(50):
        if os.path.exists(hyp_sock):
            break
        await asyncio.sleep(0.05)
    assert os.path.exists(hyp_sock)

    client = UdsClient(hyp_sock, timeout=5.0)
    try:
        # 1. Health check
        res = await client.call("health")
        assert res.get("status") == "healthy"
        assert res.get("substrate") == "hypervisor"

        # 2. Host telemetry action
        res = await client.call("get_host_telemetry")
        assert res.get("status") == "ok"
        telemetry = res.get("data", {})
        assert "cpu_percent" in telemetry
        assert "ram_percent" in telemetry

        # 3. List containers action
        res = await client.call("list_containers")
        assert res.get("status") == "ok"
        assert isinstance(res.get("data"), list)

        # 4. List active action
        res = await client.call("list_active")
        assert res.get("status") == "ok"
        assert isinstance(res.get("data"), list)

    finally:
        await client.close()
        host._stop_event.set()
        await daemon_task


@pytest.mark.asyncio
async def test_spawn_container_idempotent_force_false(tmp_path):
    """
    Verify spawn_container handles force=False and Jinja string 'False' idempotently
    for running containers while honoring force=True/'true' recreation.
    """
    mock_sock = str(tmp_path / "mock_docker_idem.sock")
    recorded_actions: list[str] = []
    state = {"running": True, "id": "running_existing_id_123"}

    app = web.Application()

    async def handle_ping(request: web.Request) -> web.Response:
        return web.Response(text="OK")

    async def handle_inspect(request: web.Request) -> web.Response:
        recorded_actions.append("inspect")
        return web.json_response({
            "Id": state["id"],
            "Name": f"/{request.match_info['name']}",
            "State": {"Running": state["running"], "Status": "running" if state["running"] else "exited"},
        })

    async def handle_delete(request: web.Request) -> web.Response:
        recorded_actions.append("delete")
        return web.Response(status=204)

    async def handle_create(request: web.Request) -> web.Response:
        recorded_actions.append("create")
        return web.json_response({"Id": "recreated_new_id_456"}, status=201)

    async def handle_start(request: web.Request) -> web.Response:
        recorded_actions.append("start")
        return web.Response(status=204)

    app.router.add_get("/_ping", handle_ping)
    app.router.add_get("/containers/{name}/json", handle_inspect)
    app.router.add_delete("/containers/{target}", handle_delete)
    app.router.add_post("/containers/create", handle_create)
    app.router.add_post("/containers/{id}/start", handle_start)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.UnixSite(runner, mock_sock)
    await site.start()

    driver = DockerDriver(socket_path=mock_sock)
    try:
        await driver.connect()

        # 1. force=False (bool) reuses live container idempotently
        recorded_actions.clear()
        cid1 = await driver.spawn_container(image="flock-core-python:latest", name="wan_portal", force=False)
        assert cid1 == "running_existing_id_123"
        assert recorded_actions == ["inspect"]

        # 2. force="False" (Jinja-rendered string) also reuses live container idempotently
        recorded_actions.clear()
        cid2 = await driver.spawn_container(image="flock-core-python:latest", name="wan_portal", force="False")
        assert cid2 == "running_existing_id_123"
        assert recorded_actions == ["inspect"]

        # 3. force="true" tears down and recreates cleanly
        recorded_actions.clear()
        cid3 = await driver.spawn_container(image="flock-core-python:latest", name="wan_portal", force="true")
        assert cid3 == "recreated_new_id_456"
        assert recorded_actions == ["inspect", "delete", "create", "start"]

        # 4. start_container starts existing container via Docker POST /start
        recorded_actions.clear()
        started = await driver.start_container("wan_portal")
        assert started is True
        assert recorded_actions == ["start"]

        # 5. spawn_container without image raises structured [1004] InvalidParamsError
        from sdk.exceptions import InvalidParamsError
        with pytest.raises(InvalidParamsError, match=r"\[1004\]"):
            await driver.spawn_container(name="wan_portal")
    finally:
        await driver.close()
        await runner.cleanup()


class _RecordingBus:
    def __init__(self, fail_with: Exception | None = None):
        self.events: list[tuple[str, dict]] = []
        self.fail_with = fail_with

    async def publish(self, channel: str, message: str) -> int:
        if self.fail_with is not None:
            raise self.fail_with
        self.events.append((channel, json.loads(message)))
        return 1


@pytest.mark.asyncio
async def test_hypervisor_file_monitor_rotation_and_exclusions(tmp_path):
    """Verify domain-agnostic file monitor tailing, rotation reopen, rule filtering, and bus emission."""
    import shutil
    from pathlib import Path

    bus = _RecordingBus()
    driver = DockerDriver(bus_driver=bus)
    mon_dir = Path("/tmp/flock_workspaces") / f"test_hv_rot_{os.getpid()}"
    mon_dir.mkdir(parents=True, exist_ok=True)
    log_file = mon_dir / "app.log"
    log_file.write_text("CHAT 'Server': old pre-eof line\n", encoding="utf-8")

    rules = [
        {
            "event_type": "CHAT_MSG",
            "pattern": r"CHAT '(?P<sender>[^']+)': (?P<message>.*)$",
            "exclude_contains": ["SKIP_ME"],
            "exclude_matches": [
                {"field": "sender", "in": ["Server", ""]},
                {"field": "content", "prefix": "["},
            ],
            "fields": {"sender": "{sender}", "content": "{message}"},
        }
    ]

    try:
        res = await driver.start_monitor(
            monitor_id="gameserver:r1:g1",
            source_type="file",
            path=str(log_file),
            publish_channel="gameserver:g1:stream",
            rules=rules,
            static_metadata={"room_id": "r1", "game_slug": "g1"},
        )
        assert res["status"] == "started"
        await asyncio.sleep(0.15)
        assert bus.events == []  # pre-EOF skipped cleanly

        with open(log_file, "a", encoding="utf-8") as f:
            f.write("CHAT 'Server': ignored echo\n")
            f.write("CHAT 'Alice': [ignored bracket]\n")
            f.write("CHAT 'Alice': SKIP_ME line\n")
            f.write("CHAT 'Alice': hello world\n")
            f.flush()

        for _ in range(25):
            if len(bus.events) >= 1:
                break
            await asyncio.sleep(0.1)

        assert len(bus.events) == 1
        ch, payload = bus.events[0]
        assert ch == "gameserver:g1:stream"
        assert payload["type"] == "CHAT_MSG"
        assert payload["sender"] == "Alice"
        assert payload["content"] == "hello world"
        assert payload["room_id"] == "r1"

        # Simulate truncation / rotation
        log_file.write_text("CHAT 'Bob': after rotate\n", encoding="utf-8")
        for _ in range(25):
            if len(bus.events) >= 2:
                break
            await asyncio.sleep(0.1)
        assert len(bus.events) == 2
        assert bus.events[1][1]["sender"] == "Bob"

        listed = await driver.list_monitors(prefix="gameserver:")
        assert listed["count"] == 1
        assert listed["monitors"][0]["events_published"] == 2
        assert listed["monitors"][0]["publish_errors"] == 0

        stopped = await driver.stop_monitor("gameserver:r1:g1")
        assert stopped["stopped"] is True
        assert (await driver.list_monitors())["count"] == 0
    finally:
        await driver.close()
        shutil.rmtree(mon_dir, ignore_errors=True)
        shutil.rmtree(mon_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_hypervisor_monitor_loud_publish_errors_and_destroy_cleanup(tmp_path):
    """Verify loud publish error tracking and automatic monitor cancellation on destroy_container."""
    import shutil
    from pathlib import Path

    bus = _RecordingBus(fail_with=RuntimeError("ekv offline"))
    mock_sock = f"/tmp/flock_hv_mon_{os.getpid()}.sock"
    app = web.Application()
    app.router.add_delete("/containers/{target}", lambda req: web.Response(status=204))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.UnixSite(runner, mock_sock).start()

    driver = DockerDriver(socket_path=mock_sock, bus_driver=bus)
    mon_dir = Path("/tmp/flock_workspaces") / f"test_hv_err_{os.getpid()}"
    mon_dir.mkdir(parents=True, exist_ok=True)
    log_file = mon_dir / "err.log"
    log_file.write_text("", encoding="utf-8")
    try:
        await driver.start_monitor(
            monitor_id="gameserver:r1:g2",
            source_type="file",
            path=str(log_file),
            container="mygame",
            publish_channel="gameserver:g2:stream",
            rules=[{"event_type": "LINE", "pattern": r"EVT (?P<val>\w+)"}],
        )
        await asyncio.sleep(0.15)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write("EVT boom\n")
            f.flush()

        for _ in range(25):
            mons = (await driver.list_monitors())["monitors"]
            if mons and mons[0]["publish_errors"] >= 1:
                break
            await asyncio.sleep(0.1)
        mons = (await driver.list_monitors())["monitors"]
        assert mons[0]["publish_errors"] >= 1
        assert "ekv offline" in (mons[0]["last_error"] or "")

        # destroy_container must cancel bound monitor automatically
        assert await driver.destroy_container("mygame", force=True) is True
        assert (await driver.list_monitors())["count"] == 0
    finally:
        await driver.close()
        await runner.cleanup()
        shutil.rmtree(mon_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_hypervisor_container_logs_monitor():
    """Verify container_logs monitor streams demuxed Docker frames and publishes matches."""
    bus = _RecordingBus()
    mock_sock = f"/tmp/flock_hv_clogs_{os.getpid()}.sock"
    app = web.Application()

    async def handle_inspect(req: web.Request) -> web.Response:
        return web.json_response({"Name": "/flock_app0", "Config": {"Tty": False}})

    async def handle_logs(req: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(status=200)
        await resp.prepare(req)
        msg = b"READY port=8080\n"
        frame = b"\x01\x00\x00\x00" + len(msg).to_bytes(4, "big") + msg
        # Split across header/payload boundary to test buffered demux
        await resp.write(frame[:6])
        await resp.drain()
        await asyncio.sleep(0.05)
        await resp.write(frame[6:])
        await resp.drain()
        await asyncio.sleep(0.2)
        return resp

    app.router.add_get("/containers/{target}/json", handle_inspect)
    app.router.add_get("/containers/{target}/logs", handle_logs)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.UnixSite(runner, mock_sock).start()

    driver = DockerDriver(socket_path=mock_sock, bus_driver=bus)
    try:
        await driver.start_monitor(
            monitor_id="system:app0",
            source_type="container_logs",
            container="app0",
            publish_channel="system:app0:stream",
            rules=[{"event_type": "SERVICE_READY", "pattern": r"READY port=(?P<port>\d+)"}],
        )
        for _ in range(30):
            if bus.events:
                break
            await asyncio.sleep(0.1)
        assert len(bus.events) == 1
        assert bus.events[0][0] == "system:app0:stream"
        assert bus.events[0][1]["type"] == "SERVICE_READY"
        assert bus.events[0][1]["port"] == "8080"
    finally:
        await driver.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_hypervisor_tcp_send_and_ssrf_guard():
    """Verify tcp_send banner auth, command/exit handshake, and external SSRF rejection."""
    from sdk.exceptions import SecurityCapabilityError

    received_lines: list[str] = []
    client_done = asyncio.Event()

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            writer.write(b"Please enter password:\r\n")
            await writer.drain()
            pw = (await reader.readline()).decode().strip()
            received_lines.append(pw)
            writer.write(b"Logon successful.\r\n")
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    break
                cmd = line.decode().strip()
                received_lines.append(cmd)
                if cmd == "exit":
                    break
                writer.write(b"Day 4, 09:15\r\n")
                await writer.drain()
        finally:
            writer.close()
            client_done.set()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    driver = DockerDriver()
    try:
        res = await driver.tcp_send(
            port=port,
            command="gettime",
            host="127.0.0.1",
            auth_prompt="password:",
            auth_secret="secretpw",
            disconnect_command="exit",
            read_timeout_sec=0.8,
        )
        assert res["status"] == "ok"
        assert "Day 4, 09:15" in res["output"]
        await asyncio.wait_for(client_done.wait(), timeout=1.0)
        assert received_lines == ["secretpw", "gettime", "exit"]

        with pytest.raises(SecurityCapabilityError, match=r"\[2000\]"):
            await driver.tcp_send(port=8081, command="gettime", host="8.8.8.8")
    finally:
        await driver.close()
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_hypervisor_exec_in_container():
    """Verify exec_in_container runs Docker exec API and demuxes stdout/stderr."""
    mock_sock = f"/tmp/flock_hv_exec_{os.getpid()}.sock"
    app = web.Application()

    async def handle_exec_create(req: web.Request) -> web.Response:
        return web.json_response({"Id": "exec_abc_1"}, status=201)

    async def handle_exec_start(req: web.Request) -> web.Response:
        msg = b"ok-from-exec\n"
        return web.Response(body=b"\x01\x00\x00\x00" + len(msg).to_bytes(4, "big") + msg)

    async def handle_exec_inspect(req: web.Request) -> web.Response:
        return web.json_response({"ExitCode": 0})

    app.router.add_post("/containers/{target}/exec", handle_exec_create)
    app.router.add_post("/exec/{id}/start", handle_exec_start)
    app.router.add_get("/exec/{id}/json", handle_exec_inspect)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.UnixSite(runner, mock_sock).start()

    driver = DockerDriver(socket_path=mock_sock)
    try:
        res = await driver.exec_in_container("workflow", ["echo", "ok"])
        assert res["status"] == "ok"
        assert res["container"] == "flock_workflow"
        assert res["exit_code"] == 0
        assert res["output"] == "ok-from-exec"
    finally:
        await driver.close()
        await runner.cleanup()


def test_fs_search_and_monitor_ownership(tmp_path):
    """Verify sandboxed fs_search (text, xml_elements, symlink guard) and monitor domain ownership."""
    from sdk.exceptions import CapabilityDeniedException
    from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
    from substrate.workflow.drivers.fs_search import search_files

    cfg_dir = tmp_path / "Data" / "Config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "Localization.txt").write_text(
        "Key,Source,Context,Changes,English\nitemForge,items,Item,New,Stone Forge\nitemForgeDesc,items,Item,New,Smelts ores cleanly.\n",
        encoding="utf-8",
    )
    (cfg_dir / "items.xml").write_text(
        '<items><item name="itemForge"><property name="Stacknumber" value="1"/></item></items>\n',
        encoding="utf-8",
    )
    (cfg_dir / "notes.log").write_text("alpha line\nbravo forge target\n", encoding="utf-8")

    # Symlink outside root must be ignored
    outside = tmp_path.parent / f"outside_{os.getpid()}.txt"
    outside.write_text("secret outside forge\n", encoding="utf-8")
    try:
        os.symlink(str(outside), str(cfg_dir / "escape.log"))
    except OSError:
        pass
    try:
        text_res = search_files(str(tmp_path), "forge", mode="text", globs=["Data/Config/*.log"])
        assert text_res["count"] == 1
        assert text_res["results"][0]["source"].endswith("notes.log")

        xml_res = search_files(
            str(tmp_path),
            "stone forge",
            mode="xml_elements",
            globs=["Data/Config/{xml}"],
            default_categories=["items"],
            element_tags=["item"],
            lookup_globs=["Data/Config/Localization.txt"],
            lookup_column="English",
        )
        assert xml_res["count"] == 1
        assert xml_res["results"][0]["name"] == "itemForge"
        assert xml_res["results"][0]["display_name"] == "Stone Forge"
    finally:
        if outside.exists():
            outside.unlink()

    # Safeguard #2: domain-scoped monitor_id & publish_channel enforcement
    DagEngineDriver._enforce_hypervisor_monitor_ownership(
        "start_monitor",
        "gameserver",
        {"monitor_id": "gameserver:r1:g1", "publish_channel": "gameserver:g1:stream"},
    )
    DagEngineDriver._enforce_hypervisor_monitor_ownership(
        "start_monitor",
        "system",
        {"monitor_id": "custom:anything", "publish_channel": "any:channel"},
    )
    with pytest.raises(CapabilityDeniedException):
        DagEngineDriver._enforce_hypervisor_monitor_ownership(
            "start_monitor",
            "gameserver",
            {"monitor_id": "room:r1", "publish_channel": "gameserver:g1:stream"},
        )
    with pytest.raises(CapabilityDeniedException):
        DagEngineDriver._enforce_hypervisor_monitor_ownership(
            "start_monitor",
            "gameserver",
            {"monitor_id": "gameserver:r1:g1", "publish_channel": "room:r1:stream"},
        )
    with pytest.raises(CapabilityDeniedException):
        DagEngineDriver._enforce_hypervisor_monitor_ownership(
            "stop_monitor",
            "gameserver",
            {"monitor_id": "identity:other"},
        )


@pytest.mark.asyncio
async def test_reflect_driver_actions_excludes_internal_helpers_and_ekv_set_ops(monkeypatch):
    """
    Verify:
    1. SubstrateHost._reflect_driver_actions excludes NON_RPC_METHODS & @staticmethod helpers.
    2. DagEngineDriver._node_ephemeral_state executes atomic sadd/srem/smembers/sismember + regex_replace.
    """
    from substrate.daemon import SubstrateHost, _merge_action_maps
    from substrate.identity.drivers.secp256k1_driver import Secp256k1Driver
    from substrate.inference.drivers.vllm_driver import VllmDriver
    from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")

    hv_host = SubstrateHost("hypervisor", ipc_dir="/tmp")
    hv_host.driver = DockerDriver()
    hv_actions = _merge_action_maps(
        hv_host._reflect_driver_actions(),
        (hv_host.manifest or {}).get("actions"),
        excluded=hv_host._driver_excluded_actions(),
    )
    for hidden in ("format_container_name", "is_owned_by_instance", "resolve_container_target", "ensure_image"):
        assert hidden not in hv_actions
    for rpc in ("start_monitor", "stop_monitor", "list_monitors", "tcp_send", "exec_in_container"):
        assert rpc in hv_actions

    id_host = SubstrateHost("identity", ipc_dir="/tmp")
    id_host.driver = Secp256k1Driver(private_key_hex="01" * 32)
    id_actions = _merge_action_maps(id_host._reflect_driver_actions(), excluded=id_host._driver_excluded_actions())
    assert "serialize_event" not in id_actions
    assert "sign_event" in id_actions

    inf_host = SubstrateHost("inference", ipc_dir="/tmp")
    inf_host.driver = VllmDriver()
    inf_actions = _merge_action_maps(inf_host._reflect_driver_actions(), excluded=inf_host._driver_excluded_actions())
    assert "ensure_worker" not in inf_actions
    assert "generate" in inf_actions

    class _MemSetState:
        def __init__(self) -> None:
            self.sets: dict[str, set[str]] = {}

        async def sadd(self, key: str, *members: str) -> int:
            s = self.sets.setdefault(key, set())
            before = len(s)
            s.update(members)
            return len(s) - before

        async def srem(self, key: str, *members: str) -> int:
            s = self.sets.get(key)
            if not s:
                return 0
            before = len(s)
            for m in members:
                s.discard(m)
            return before - len(s)

        async def smembers(self, key: str) -> set[str]:
            return set(self.sets.get(key, set()))

        async def sismember(self, key: str, member: str) -> bool:
            return member in self.sets.get(key, set())

    dag = DagEngineDriver(db_socket_path="/tmp/mock_offline_db.sock")
    dag.state = _MemSetState()
    rs = {"workflow_domain": "gameserver", "context": {"run": {"context": {}}, "steps": {}}, "step_log": []}

    await dag._node_ephemeral_state("r1", rs, {"op": "sadd", "key": "gameserver:players:r1:7dtd-0", "value": "bluddog", "output_key": "add1"}, "sadd1")
    assert rs["context"]["steps"]["sadd1"]["output"] == 1
    await dag._node_ephemeral_state("r1", rs, {"op": "sadd", "key": "gameserver:players:r1:7dtd-0", "value": "bluddog", "output_key": "add2"}, "sadd2")
    assert rs["context"]["steps"]["sadd2"]["output"] == 0
    await dag._node_ephemeral_state("r1", rs, {"op": "sismember", "key": "gameserver:players:r1:7dtd-0", "value": "bluddog", "output_key": "ism"}, "ism")
    assert rs["context"]["steps"]["ism"]["output"] is True
    await dag._node_ephemeral_state("r1", rs, {"op": "smembers", "key": "gameserver:players:r1:7dtd-0", "output_key": "mem1"}, "mem1")
    assert rs["context"]["steps"]["mem1"]["output"] == ["bluddog"]
    await dag._node_ephemeral_state("r1", rs, {"op": "srem", "key": "gameserver:players:r1:7dtd-0", "value": "bluddog", "output_key": "rem1"}, "rem1")
    assert rs["context"]["steps"]["rem1"]["output"] == 1
    await dag._node_ephemeral_state("r1", rs, {"op": "srem", "key": "gameserver:players:r1:7dtd-0", "value": "bluddog", "output_key": "rem2"}, "rem2")
    assert rs["context"]["steps"]["rem2"]["output"] == 0

    cleaned = dag._interpolate_string("{{ 'a\\r\\n\\nb\\x07c' | regex_replace('[\\\\x00-\\\\x1f\\\\x7f]+', ' ') }}", {})
    assert cleaned == "a b c"


@pytest.mark.asyncio
async def test_list_containers_24h_stopped_cutoff_and_spawn_return_status(tmp_path):
    """Verify #76: 24h stopped container cutoff, include_stopped_hours=0, and spawn_container(return_status=True)."""
    from aiohttp import web
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    recent_finished = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    stale_finished = (now - timedelta(hours=25)).isoformat().replace("+00:00", "Z")

    containers_payload = [
        {
            "Id": "cid_run_1",
            "Names": ["/flock_workflow"],
            "Image": "flock-core-python:latest",
            "State": "running",
            "Status": "Up 2 hours",
            "Ports": [],
            "Labels": {},
        },
        {
            "Id": "cid_exit_recent",
            "Names": ["/flock_test_recent"],
            "Image": "alpine:latest",
            "State": "exited",
            "Status": "Exited (0) 1 hour ago",
            "Ports": [],
            "Labels": {},
        },
        {
            "Id": "cid_exit_stale",
            "Names": ["/flock_test_stale"],
            "Image": "alpine:latest",
            "State": "exited",
            "Status": "Exited (1) 25 hours ago",
            "Ports": [],
            "Labels": {},
        },
        {
            "Id": "cid_other_inst",
            "Names": ["/other_test_recent"],
            "Image": "alpine:latest",
            "State": "exited",
            "Status": "Exited (0) 1 hour ago",
            "Ports": [],
            "Labels": {},
        },
    ]

    inspect_map = {
        "cid_exit_recent": {
            "Id": "cid_exit_recent",
            "Name": "/flock_test_recent",
            "State": {"Status": "exited", "Running": False, "ExitCode": 0, "Error": "", "FinishedAt": recent_finished},
        },
        "cid_exit_stale": {
            "Id": "cid_exit_stale",
            "Name": "/flock_test_stale",
            "State": {"Status": "exited", "Running": False, "ExitCode": 1, "Error": "", "FinishedAt": stale_finished},
        },
        "imm_exit_id": {
            "Id": "imm_exit_id",
            "Name": "/flock_quick_exit",
            "State": {"Status": "exited", "Running": False, "ExitCode": 2, "Error": "boom", "FinishedAt": recent_finished},
        },
    }

    async def handle_containers_json(request):
        show_all = request.query.get("all", "false").lower() in ("true", "1")
        data = containers_payload if show_all else [c for c in containers_payload if c["State"] == "running"]
        return web.json_response(data)

    async def handle_inspect(request):
        target = request.match_info["target"]
        if target in inspect_map:
            return web.json_response(inspect_map[target])
        return web.json_response({"error": "No such container"}, status=404)

    async def handle_create(request):
        return web.json_response({"Id": "imm_exit_id"}, status=201)

    async def handle_start(request):
        return web.Response(status=204)

    app = web.Application()
    app.router.add_get("/containers/json", handle_containers_json)
    app.router.add_get("/containers/{target}/json", handle_inspect)
    app.router.add_post("/containers/create", handle_create)
    app.router.add_post("/containers/{target}/start", handle_start)

    sock_path = str(tmp_path / "docker.sock")
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.UnixSite(runner, sock_path)
    await site.start()

    driver = DockerDriver(socket_path=sock_path)
    try:
        # 1. Default 24h window includes running + recent stopped (<24h), drops stale (>24h) & non-instance
        listed = await driver.list_containers()
        by_name = {c["name"]: c for c in listed}
        assert "flock_workflow" in by_name
        assert "flock_test_recent" in by_name
        assert "flock_test_stale" not in by_name
        assert "other_test_recent" not in by_name
        assert by_name["flock_workflow"]["status"] == "running"
        assert by_name["flock_test_recent"]["status"] == "exited"
        assert by_name["flock_test_recent"]["exit_code"] == 0
        assert by_name["flock_test_recent"]["finished_at"] == recent_finished

        # 2. include_stopped_hours=0 and list_active() only return running containers
        only_running = await driver.list_containers(include_stopped_hours=0)
        assert [c["name"] for c in only_running] == ["flock_workflow"]
        active = await driver.list_active()
        assert [c["name"] for c in active] == ["flock_workflow"]

        # 3. spawn_container(..., return_status=True) detects immediate container exit
        spawn_res = await driver.spawn_container(image="alpine:latest", name="quick_exit", return_status=True)
        assert isinstance(spawn_res, dict)
        assert spawn_res["container_id"] == "imm_exit_id"
        assert spawn_res["state"] == "exited"
        assert spawn_res["exit_code"] == 2
        assert spawn_res["error"] == "boom"
    finally:
        await driver.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_dynamic_allowlist_and_denylist_no_hardcoded_paths(monkeypatch, tmp_path):
    """Verify allowlist and secrets/ipc denylist derive dynamically from FLOCK_HOST_ROOT, FLOCK_GAMESERVER_DIR, FLOCK_HF_CACHE_DIR."""
    host_root = tmp_path / "inst_root"
    gs_dir = tmp_path / "shared_gs"
    hf_dir = tmp_path / "hf_cache"
    ipc_dir = tmp_path / "inst_ipc"
    for p in (host_root / "secrets", host_root / "ipc", gs_dir / "games" / "7dtd-ul", hf_dir / "hub", ipc_dir):
        p.mkdir(parents=True, exist_ok=True)
    (host_root / "secrets" / "outbound.env").write_text("X=1\n", encoding="utf-8")

    monkeypatch.setenv("FLOCK_INSTANCE", "flock_dyn")
    monkeypatch.setenv("FLOCK_HOST_ROOT", str(host_root))
    monkeypatch.setenv("FLOCK_IPC_DIR", str(ipc_dir))
    monkeypatch.setenv("FLOCK_GAMESERVER_DIR", str(gs_dir))
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(hf_dir))
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")

    driver = DockerDriver()

    async def fake_http(method: str, path: str, body=None, query_params=None):
        if path.startswith("/containers/") and path.endswith("/json"):
            return 404, {"message": "not found"}
        if path == "/containers/create":
            return 201, {"Id": "cid_dyn_1"}
        if "/start" in path:
            return 204, {}
        return 200, {}

    driver._http_request = fake_http  # type: ignore[method-assign]
    try:
        # Allowed mounts under dynamic external roots
        cid = await driver.spawn_container(
            image="ubuntu:22.04",
            name="gs_dyn",
            mounts=[
                {"source": "${FLOCK_GAMESERVER_DIR}/games/7dtd-ul", "target": "/server", "mode": "rw"},
                {"source": "${FLOCK_HF_CACHE_DIR}/hub", "target": "/cache", "mode": "ro"},
            ],
            _trusted_locked_spec=True,
        )
        assert cid == "cid_dyn_1"

        # Dynamically blocked secrets/ and ipc/ under active FLOCK_HOST_ROOT
        for bad_src in (
            "${ROOT}/secrets/outbound.env",
            "${ROOT}/secrets/node_nsec",
            "${ROOT}/secrets/postgres.env",
            "${ROOT}/secrets/ekv_sovereign.env",
            "${ROOT}/secrets/credentials.env",
            "${ROOT}/ipc",
            "${IPC_DIR}",
        ):
            with pytest.raises(DriverError, match="Forbidden"):
                await driver.spawn_container(
                    image="alpine:latest",
                    name="bad_dyn_sec",
                    mounts=[{"source": bad_src, "target": "/bad", "mode": "ro"}],
                    _trusted_locked_spec=True,
                )

        # Misconfigured external FLOCK_GAMESERVER_DIR pointing to '/' or secrets/ must NOT grant allowlist bypass
        for evil_ext in ("/", str(host_root / "secrets"), str(host_root)):
            monkeypatch.setenv("FLOCK_GAMESERVER_DIR", evil_ext)
            with pytest.raises(DriverError):
                await driver.spawn_container(
                    image="alpine:latest",
                    name="bad_ext",
                    mounts=[{"source": "${FLOCK_GAMESERVER_DIR}", "target": "/bad", "mode": "rw"}],
                    _trusted_locked_spec=True,
                )
    finally:
        await driver.close()


