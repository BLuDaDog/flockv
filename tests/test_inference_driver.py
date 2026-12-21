# SPDX-License-Identifier: Apache-2.0
"""
Unit and integration test suite for vLLM Inference Driver and Substrate.

Verifies strict dynamic database profile resolution, hardware agnosticism,
zero fallback dictionaries, hypervisor IPC container dispatch, vector embeddings,
and daemon integration.
"""

from __future__ import annotations

import asyncio
import os
import pytest
from aiohttp import web

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.inference import AbstractInferenceDriver
from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from substrate.daemon import SubstrateHost
from substrate.inference.drivers.vllm_driver import VllmDriver


@pytest.fixture(autouse=True)
def _inference_test_env(monkeypatch):
    monkeypatch.setenv("FLOCK_INSTANCE", "flock")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "true")


@pytest.mark.asyncio
async def test_vllm_driver_unknown_profile_raises_driver_error():
    """Verify that querying an unknown profile raises DriverError immediately with zero silent fallbacks."""
    # With offline/mock database socket
    driver = VllmDriver(
        hypervisor_socket_path="/tmp/mock_offline_hyp.sock",
        db_socket_path="/tmp/mock_offline_db.sock",
    )
    assert isinstance(driver, AbstractInferenceDriver)

    # 1. Resolving unknown profile raises DriverError
    with pytest.raises(DriverError, match="Profile 'unknown_model_profile_xyz' not found in database"):
        await driver.resolve_profile("unknown_model_profile_xyz")

    # 2. Even common names (like heavy_reasoning) MUST fail loud when not in DB
    with pytest.raises(DriverError, match="Profile 'heavy_reasoning' not found in database"):
        await driver.resolve_profile("heavy_reasoning")

    # 3. ensure_worker with unknown profile also raises DriverError
    with pytest.raises(DriverError, match="Profile 'heavy_reasoning' not found in database"):
        await driver.ensure_worker("heavy_reasoning")


@pytest.mark.asyncio
async def test_vllm_driver_profile_resolution_against_database(tmp_path):
    """Verify profile resolution purely from database record payload via UDS socket."""
    db_sock = str(tmp_path / "database.sock")
    stored_profiles = {
        "deepseek_r1": {
            "model_name": "DeepSeek/DeepSeek-R1-Distill-Qwen-32B",
            "backend": "vllm",
            "device_id": "4",
            "port": 9005,
            "max_model_len": 16384,
            "gpu_memory_utilization": 0.85,
            "quantization": "fp8",
            "timeout_sec": 180,
        },
        "coder_7b": {
            "model_name": "Qwen/Qwen2.5-Coder-7B-Instruct",
            "backend": "vllm",
            "device_id": "0",
            "port": 9006,
            "max_model_len": 32768,
            "gpu_memory_utilization": 0.90,
            "quantization": "awq",
            "timeout_sec": 180,
        },
    }

    async def mock_db_dispatch(req: dict):
        action = req.get("action")
        params = req.get("params", {})
        if action == "query_one":
            q_params = params.get("params") or []
            key = q_params[0] if q_params else None
            if key in stored_profiles:
                return {"status": "ok", "data": stored_profiles[key]}
            return {"status": "ok", "data": None}
        return {"status": "ok"}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    await db_server.serve()

    try:
        driver = VllmDriver(
            hypervisor_socket_path=str(tmp_path / "hyp_offline.sock"),
            db_socket_path=db_sock,
        )

        # 1. Resolve deepseek_r1 dynamically from database
        prof1 = await driver.resolve_profile("deepseek_r1")
        assert prof1["model_name"] == "DeepSeek/DeepSeek-R1-Distill-Qwen-32B"
        assert prof1["device_id"] == "4"
        assert prof1["port"] == 9005
        assert prof1["max_model_len"] == 16384
        assert prof1["gpu_memory_utilization"] == 0.85
        assert prof1["quantization"] == "fp8"

        # 2. Resolve coder_7b dynamically from database
        prof2 = await driver.resolve_profile("coder_7b")
        assert prof2["model_name"] == "Qwen/Qwen2.5-Coder-7B-Instruct"
        assert prof2["device_id"] == "0"
        assert prof2["port"] == 9006

        # 3. Querying unseeded profile on active DB raises DriverError
        with pytest.raises(DriverError, match="Profile 'ghost_profile' not found in database"):
            await driver.resolve_profile("ghost_profile")

    finally:
        await db_server.stop()


@pytest.mark.asyncio
async def test_vllm_driver_ensure_worker_with_hypervisor(tmp_path):
    """Verify ensure_worker() queries profile from DB and dispatches spawn_container to hypervisor."""
    db_sock = str(tmp_path / "database.sock")
    hyp_sock = str(tmp_path / "hypervisor.sock")

    profile_payload = {
        "model_name": "Mistral/Mistral-Small-24B-Instruct",
        "backend": "vllm",
        "device_id": "3",
        "port": 8090,
        "max_model_len": 32768,
        "gpu_memory_utilization": 0.92,
        "quantization": "awq",
        "image": "vllm/vllm-openai:v0.7.2",
        "timeout_sec": 180,
    }

    async def mock_db_dispatch(req: dict):
        if req.get("action") == "query_one":
            q_params = req.get("params", {}).get("params") or []
            if q_params and q_params[0] == "mistral_small":
                return {"status": "ok", "data": profile_payload}
        return {"status": "ok", "data": None}

    spawned_containers = []

    async def mock_hyp_dispatch(req: dict):
        if req.get("action") == "spawn_container":
            spawned_containers.append(req.get("params", {}))
            return {"status": "ok", "container_id": "cont_mistral_3"}
        return {"status": "ok"}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    hyp_server = UdsServer(hyp_sock, mock_hyp_dispatch)
    await db_server.serve()
    await hyp_server.serve()

    try:
        driver = VllmDriver(hypervisor_socket_path=hyp_sock, db_socket_path=db_sock)
        worker = await driver.ensure_worker("mistral_small")

        assert worker["profile"] == "mistral_small"
        assert worker["endpoint"] == "http://127.0.0.1:8090/v1"
        assert worker["model"] == "Mistral/Mistral-Small-24B-Instruct"

        # Verify hypervisor received exact spawn parameters
        assert len(spawned_containers) == 1
        spawn_req = spawned_containers[0]
        assert spawn_req["image"] == "vllm/vllm-openai:v0.7.2"
        assert spawn_req["name"] == "flock_engine3"
        assert spawn_req["net_profile"] == "host"
        assert spawn_req["recreate_on_mismatch"] is True
        assert spawn_req["env"] == {"CUDA_VISIBLE_DEVICES": "0"}
        assert spawn_req["command"] == [
            "--model", "Mistral/Mistral-Small-24B-Instruct",
            "--port", "8090",
            "--gpu-memory-utilization", "0.92",
            "--max-model-len", "32768",
            "--quantization", "awq",
        ]
    finally:
        await db_server.stop()
        await hyp_server.stop()


@pytest.mark.asyncio
async def test_vllm_driver_ensure_worker_offline_hypervisor(tmp_path):
    """Verify ensure_worker() returns endpoint cleanly without crashing when hypervisor is offline."""
    db_sock = str(tmp_path / "database.sock")
    offline_hyp_sock = str(tmp_path / "offline_hyp.sock")

    profile_payload = {
        "model_name": "Llama/Llama-3.1-8B-Instruct",
        "backend": "vllm",
        "device_id": "1",
        "port": 8091,
        "max_model_len": 8192,
        "gpu_memory_utilization": 0.80,
        "image": "vllm/vllm-openai:v0.7.2",
        "timeout_sec": 180,
    }

    async def mock_db_dispatch(req: dict):
        if req.get("action") == "query_one":
            return {"status": "ok", "data": profile_payload}
        return {"status": "ok", "data": None}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    await db_server.serve()

    try:
        driver = VllmDriver(
            hypervisor_socket_path=offline_hyp_sock,
            db_socket_path=db_sock,
        )
        worker = await driver.ensure_worker("llama_8b")
        assert worker["profile"] == "llama_8b"
        assert worker["endpoint"] == "http://127.0.0.1:8091/v1"
        assert worker["model"] == "Llama/Llama-3.1-8B-Instruct"

        # Verify last_spawn_params constructed properly
        params = driver._last_spawn_params
        assert params is not None
        assert params["name"] == "flock_engine1"
        assert params["env"] == {"CUDA_VISIBLE_DEVICES": "0"}
        assert params["command"] == [
            "--model", "Llama/Llama-3.1-8B-Instruct",
            "--port", "8091",
            "--gpu-memory-utilization", "0.8",
            "--max-model-len", "8192",
        ]
    finally:
        await db_server.stop()


@pytest.mark.asyncio
async def test_vllm_driver_embed():
    """Verify embed() raises DriverError when unconfigured and dispatches cleanly to mock /embeddings."""
    # 1. Verify DriverError raised when no embedding model configured or available
    unconfigured_driver = VllmDriver(db_socket_path="/tmp/mock_offline_db.sock")
    with pytest.raises(DriverError) as exc:
        await unconfigured_driver.embed("Test without model")
    assert "No embedding model configured or available" in str(exc.value)
    await unconfigured_driver.close()

    # 2. Mock HTTP server for /v1/embeddings
    received_requests = []

    async def mock_embeddings_handler(request: web.Request):
        data = await request.json()
        received_requests.append(data)
        return web.json_response({
            "object": "list",
            "data": [
                {
                    "object": "embedding",
                    "embedding": [0.123] * 384,
                    "index": 0,
                }
            ],
            "model": data.get("model", "bge-small"),
        })

    app = web.Application()
    app.router.add_post("/v1/embeddings", mock_embeddings_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()

    port = site._server.sockets[0].getsockname()[1]
    endpoint = f"http://127.0.0.1:{port}/v1"

    driver = VllmDriver(
        embedding_endpoint=endpoint,
        embedding_model="BAAI/bge-small-en-v1.5",
    )
    try:
        vec = await driver.embed("FlockV OS Dynamic Agnostic Intelligence")
        assert isinstance(vec, list)
        assert len(vec) == 384
        assert all(isinstance(val, float) for val in vec)
        assert vec[0] == 0.123

        assert len(received_requests) == 1
        assert received_requests[0]["input"] == "FlockV OS Dynamic Agnostic Intelligence"
        assert received_requests[0]["model"] == "BAAI/bge-small-en-v1.5"
    finally:
        await driver.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_vllm_driver_list_models_from_database(tmp_path):
    """Verify list_models() dynamically enumerates profiles stored in the database."""
    db_sock = str(tmp_path / "database.sock")

    db_rows = [
        {
            "entity_id": "profile_alpha",
            "data": {
                "backend": "vllm",
                "model_name": "Model-A",
                "port": 8100,
                "device_id": "0",
                "max_model_len": 4096,
            },
        },
        {
            "entity_id": "profile_beta",
            "data": {
                "backend": "vllm",
                "model_name": "Model-B",
                "port": 8101,
                "device_id": "1",
                "max_model_len": 8192,
            },
        },
    ]

    async def mock_db_dispatch(req: dict):
        if req.get("action") == "query":
            return {"status": "ok", "data": db_rows}
        return {"status": "ok", "data": []}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    await db_server.serve()

    try:
        driver = VllmDriver(db_socket_path=db_sock)
        models = await driver.list_models()
        assert len(models) == 2
        prof_map = {m["profile"]: m for m in models}
        assert "profile_alpha" in prof_map
        assert "profile_beta" in prof_map
        assert prof_map["profile_alpha"]["endpoint"] == "http://127.0.0.1:8100/v1"
        assert prof_map["profile_beta"]["endpoint"] == "http://127.0.0.1:8101/v1"
    finally:
        await db_server.stop()


@pytest.mark.asyncio
async def test_vllm_driver_generate_and_stream(tmp_path):
    """Verify generate() and stream_generate() dispatches chat completion HTTP requests."""
    db_sock = str(tmp_path / "database.sock")

    # Start mock HTTP server simulating vLLM worker on ephemeral port
    received_requests = []

    async def chat_handler(request: web.Request):
        data = await request.json()
        received_requests.append(data)
        return web.json_response({
            "model": data.get("model", "Qwen/Qwen2.5-32B-Test"),
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "Synthesized reasoning output",
                    },
                }
            ],
            "usage": {"total_tokens": 42},
        })

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    mock_port = site._server.sockets[0].getsockname()[1]

    profile_payload = {
        "model_name": "Qwen/Qwen2.5-32B-Test",
        "backend": "vllm",
        "device_id": "0",
        "port": mock_port,
        "max_model_len": 8192,
        "image": "vllm/vllm-openai:v0.7.2",
        "timeout_sec": 180,
    }

    async def mock_db_dispatch(req: dict):
        if req.get("action") == "query_one":
            return {"status": "ok", "data": profile_payload}
        return {"status": "ok", "data": None}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    await db_server.serve()

    try:
        driver = VllmDriver(
            hypervisor_socket_path=str(tmp_path / "hyp_off.sock"),
            db_socket_path=db_sock,
        )
        await driver.connect()

        res = await driver.generate(
            prompt="Compute prime factors",
            model_profile="qwen_test",
            sampling_params={"temperature": 0.1, "max_tokens": 1024},
        )

        assert res["text"] == "Synthesized reasoning output"
        assert res["model"] == "Qwen/Qwen2.5-32B-Test"
        assert res["usage"]["total_tokens"] == 42

        assert len(received_requests) == 1
        assert received_requests[0]["messages"] == [{"role": "user", "content": "Compute prime factors"}]
        assert received_requests[0]["temperature"] == 0.1
        assert received_requests[0]["max_tokens"] == 1024

        # Verify stream_generate
        stream_out = await driver.stream_generate("Compute stream", "qwen_test")
        assert stream_out == "Synthesized reasoning output"

        await driver.close()
    finally:
        await runner.cleanup()
        await db_server.stop()


@pytest.mark.asyncio
async def test_inference_daemon_with_database_substrate(tmp_path):
    """Verify inference substrate daemon integration with dynamic database profile resolution."""
    ipc_dir = str(tmp_path / "ipc")
    os.makedirs(ipc_dir, exist_ok=True)
    db_sock = os.path.join(ipc_dir, "database.sock")

    # Mock embedding server for embed RPC
    async def mock_embed_handler(request: web.Request):
        req_data = await request.json()
        return web.json_response({
            "object": "list",
            "data": [{"object": "embedding", "embedding": [0.05] * 384, "index": 0}],
            "model": req_data.get("model", "embedding"),
        })

    app_embed = web.Application()
    app_embed.router.add_post("/v1/embeddings", mock_embed_handler)
    runner_embed = web.AppRunner(app_embed)
    await runner_embed.setup()
    site_embed = web.TCPSite(runner_embed, "127.0.0.1", 0)
    await site_embed.start()
    embed_port = site_embed._server.sockets[0].getsockname()[1]

    catalog_profiles = {
        "sovereign_70b": {
            "profile_id": "sovereign_70b",
            "name": "sovereign_70b",
            "backend": "vllm",
            "model_name": "Sovereign-LLM-70B",
            "device_id": "0",
            "port": 8120,
            "max_model_len": 16384,
            "gpu_memory_utilization": 0.95,
            "quantization": "awq",
            "image": "vllm/vllm-openai:v0.7.2",
            "timeout_sec": 180,
        },
        "embedding": {
            "profile_id": "embedding",
            "name": "embedding",
            "backend": "cpu_onnx",
            "task": "embed",
            "model_name": "BAAI/bge-small-en-v1.5",
            "device_id": "cpu",
            "port": embed_port,
            "image": "python:3.11-slim",
            "timeout_sec": 60,
        },
    }

    async def mock_db_dispatch(req: dict):
        action = req.get("action")
        params = req.get("params", {})
        q = params.get("query", "")
        if action == "query_one":
            q_params = params.get("params") or []
            key = q_params[0] if q_params else None
            return {"status": "ok", "data": catalog_profiles.get(key)}
        if action == "query":
            if "is_boot_preset" in q:
                return {"status": "ok", "data": []}
            return {"status": "ok", "data": list(catalog_profiles.values())}
        return {"status": "ok", "data": None}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    await db_server.serve()

    # 2. Launch inference daemon host
    inf_host = SubstrateHost("inference", ipc_dir=ipc_dir)
    inf_task = asyncio.create_task(inf_host.run())
    await asyncio.sleep(0.1)

    inf_client = UdsClient(inf_host.socket_path, timeout=5.0)
    try:
        # Introspect
        intro = await inf_client.call("introspect")
        assert intro["status"] == "healthy"
        assert intro["substrate"] == "inference"

        # Embed RPC
        embed_res = await inf_client.call("embed", {"text": "Vector test"})
        assert embed_res["status"] == "ok"
        assert len(embed_res["data"]) == 384

        # Ensure Worker RPC resolving from seeded catalog_nodes profile
        worker_res = await inf_client.call("ensure_worker", {"model_profile": "sovereign_70b"})
        assert worker_res["status"] == "ok"
        assert worker_res["data"]["profile"] == "sovereign_70b"
        assert worker_res["data"]["endpoint"] == "http://127.0.0.1:8120/v1"
        assert worker_res["data"]["model"] == "Sovereign-LLM-70B"

        # Ensure Worker RPC with unseeded profile fails loud with DriverError
        with pytest.raises(Exception):
            await inf_client.call("ensure_worker", {"model_profile": "unseeded_phantom"})

    finally:
        await inf_client.close()
        await runner_embed.cleanup()
        inf_host._stop_event.set()
        await inf_task
        await db_server.stop()


@pytest.mark.asyncio
async def test_vllm_driver_prefix_caching_and_eager_flags(tmp_path):
    """Verify vLLM command includes prefix caching, eager mode, kv cache dtype, and awq_marlin."""
    db_sock = str(tmp_path / "database.sock")
    hyp_sock = str(tmp_path / "hypervisor.sock")

    profile_payload = {
        "model_name": "Qwen/Qwen2.5-Coder-32B-Instruct-AWQ",
        "backend": "vllm",
        "device_id": "0",
        "port": 8000,
        "max_model_len": 8192,
        "gpu_memory_utilization": 0.95,
        "quantization": "awq_marlin",
        "enable_prefix_caching": True,
        "enforce_eager": "t",
        "kv_cache_dtype": "fp8",
        "image": "vllm/vllm-openai:v0.7.2",
        "timeout_sec": 180,
    }

    async def mock_db_dispatch(req: dict):
        if req.get("action") == "query_one":
            return {"status": "ok", "data": profile_payload}
        return {"status": "ok", "data": None}

    spawned_containers = []

    async def mock_hyp_dispatch(req: dict):
        if req.get("action") == "spawn_container":
            spawned_containers.append(req.get("params", {}))
            return {"status": "ok", "container_id": "cont_qwen_0"}
        return {"status": "ok"}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    hyp_server = UdsServer(hyp_sock, mock_hyp_dispatch)
    await db_server.serve()
    await hyp_server.serve()

    try:
        driver = VllmDriver(hypervisor_socket_path=hyp_sock, db_socket_path=db_sock)
        worker = await driver.ensure_worker("heavy_reasoning")

        assert len(spawned_containers) == 1
        spawn_req = spawned_containers[0]
        cmd = spawn_req["command"]

        assert "--quantization" in cmd
        assert cmd[cmd.index("--quantization") + 1] == "awq_marlin"
        assert "--enable-prefix-caching" in cmd
        assert "--enforce-eager" in cmd
        assert "--kv-cache-dtype" in cmd
        assert cmd[cmd.index("--kv-cache-dtype") + 1] == "fp8"
        assert spawn_req["env"] == {"CUDA_VISIBLE_DEVICES": "0"}
    finally:
        await db_server.stop()
        await hyp_server.stop()


@pytest.mark.asyncio
async def test_vllm_driver_prewarm_multi_boot_presets(tmp_path):
    """Verify prewarm() queries boot presets and spawns workers for all designated profiles."""
    db_sock = str(tmp_path / "database.sock")
    hyp_sock = str(tmp_path / "hypervisor.sock")

    profiles = {
        "heavy_reasoning": {
            "profile_id": "heavy_reasoning",
            "backend": "vllm",
            "model_name": "Qwen/Qwen2.5-Coder-32B-Instruct-AWQ",
            "device_id": "0",
            "port": 8000,
            "quantization": "awq_marlin",
            "image": "vllm/vllm-openai:v0.7.2",
            "timeout_sec": 180,
            "is_boot_preset": True,
        },
        "fast_orchestrator": {
            "profile_id": "fast_orchestrator",
            "backend": "vllm",
            "model_name": "Qwen/Qwen2.5-14B-Instruct-AWQ",
            "device_id": "1",
            "port": 8001,
            "quantization": "awq",
            "image": "vllm/vllm-openai:v0.7.2",
            "timeout_sec": 180,
            "is_boot_preset": True,
        },
    }

    executed_queries = []

    async def mock_db_dispatch(req: dict):
        action = req.get("action")
        if action in ("query", "query_one"):
            q = req.get("params", {}).get("query", "")
            executed_queries.append(q)
            if action == "query" and "is_boot_preset" in q:
                return {"status": "ok", "data": list(profiles.values())}
            if action == "query_one":
                p_id = (req.get("params", {}).get("params") or [None])[0]
                return {"status": "ok", "data": profiles.get(p_id)}
        return {"status": "ok", "data": None}

    spawned = []

    async def mock_hyp_dispatch(req: dict):
        if req.get("action") == "spawn_container":
            spawned.append(req.get("params", {}))
            return {"status": "ok", "container_id": f"cont_{len(spawned)}"}
        return {"status": "ok"}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    hyp_server = UdsServer(hyp_sock, mock_hyp_dispatch)
    await db_server.serve()
    await hyp_server.serve()

    try:
        driver = VllmDriver(hypervisor_socket_path=hyp_sock, db_socket_path=db_sock)
        await driver.prewarm()

        # Check that boot presets query was executed
        assert any("is_boot_preset" in q and "TRUE" in q.upper() for q in executed_queries)

        # Check that both workers were spawned
        assert len(spawned) == 2
        names = {s["name"] for s in spawned}
        assert "flock_engine0" in names
        assert "flock_engine1" in names
    finally:
        await db_server.stop()
        await hyp_server.stop()


@pytest.mark.asyncio
async def test_vllm_driver_hf_cache_dir_required_for_embed_and_discover(tmp_path, monkeypatch):
    """Verify VllmDriver reads FLOCK_HF_CACHE_DIR fail-closed for embed worker mounts and discover_models()."""
    db_sock = str(tmp_path / "database.sock")
    hyp_sock = str(tmp_path / "hypervisor.sock")
    hf_cache = tmp_path / "hf_cache"
    model_dir = hf_cache / "hub" / "models--BAAI--bge-small-en-v1.5"
    model_dir.mkdir(parents=True, exist_ok=True)

    embed_profile = {
        "profile_id": "embed",
        "model_name": "BAAI/bge-small-en-v1.5",
        "backend": "cpu_onnx",
        "task": "embed",
        "device_id": "cpu",
        "port": 8002,
        "image": "python:3.11-slim",
        "timeout_sec": 60,
    }

    async def mock_db_dispatch(req: dict):
        if req.get("action") == "query_one":
            return {"status": "ok", "data": embed_profile}
        if req.get("action") == "query":
            return {"status": "ok", "data": []}
        return {"status": "ok", "data": None}

    spawned: list[dict] = []

    async def mock_hyp_dispatch(req: dict):
        if req.get("action") == "spawn_container":
            spawned.append(req.get("params", {}))
            return {"status": "ok", "container_id": "cid_embed0"}
        return {"status": "ok"}

    db_server = UdsServer(db_sock, mock_db_dispatch)
    hyp_server = UdsServer(hyp_sock, mock_hyp_dispatch)
    await db_server.serve()
    await hyp_server.serve()

    try:
        monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
        driver = VllmDriver(hypervisor_socket_path=hyp_sock, db_socket_path=db_sock)

        monkeypatch.delenv("FLOCK_HF_CACHE_DIR", raising=False)
        with pytest.raises((KeyError, ValueError)):
            await driver.ensure_worker("embed")
        with pytest.raises((KeyError, ValueError)):
            await driver.discover_models()

        monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(hf_cache))
        worker = await driver.ensure_worker("embed")
        assert worker["profile"] == "embed"
        assert driver._last_spawn_params is not None
        assert driver._last_spawn_params["mounts"][0]["host_path"] == str(hf_cache)

        discovered = await driver.discover_models()
        assert "BAAI/bge-small-en-v1.5" in discovered
    finally:
        await db_server.stop()
        await hyp_server.stop()

