# SPDX-License-Identifier: Apache-2.0
"""
Tests for FlockV llama_cpp local GGUF inference backend, fail-closed command/profile
contracts, reasoning_content / <think> handling, workpool routing, arbiter, and live workflows.

Strictly model-agnostic (zero hardcoded model families or parameter sizes).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from sdk.exceptions import DriverError, FlockError
from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from sdk.utils import normalize_json_schema_property_order, sanitize_tool_syntax, strip_think_blocks
from substrate.inference.drivers.backend_commands import (
    build_llama_cpp_command,
    build_vllm_command,
    normalize_gpu_device_id,
    parse_llama_kv_cache_dtype,
    validate_extra_args,
    validate_gguf_model_relpath,
)
from substrate.inference.drivers.cloud_api_client import _build_provider_payload
from substrate.inference.drivers.engine_arbiter import DynamicEngineArbiter
from substrate.inference.drivers.vllm_driver import VllmDriver
from substrate.inference.drivers.workpool_router import (
    dispatch_via_workpool_or_profile,
    is_cooldown_worthy_error,
    resolve_workpool_or_profile,
)
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


def _sample_llama_profile(**overrides: Any) -> dict[str, Any]:
    prof: dict[str, Any] = {
        "profile_id": "local_gguf_sample",
        "name": "Local GGUF Sample",
        "backend": "llama_cpp",
        "task": "text_to_text",
        "model_name": "suite-a/model-v1-00001-of-00002.gguf",
        "image": "ghcr.io/ggml-org/llama.cpp:server-cuda",
        "device_id": "0",
        "port": 8000,
        "max_model_len": 32768,
        "kv_cache_dtype": "q8_0",
        "temperature": 0.7,
        "top_p": 0.95,
        "max_tokens": 2048,
        "timeout_sec": 180,
        "sampling_params": {"reasoning_effort": "high"},
        "engine_args": {
            "model_alias": "sample-gguf-alias",
            "n_gpu_layers": 99,
            "flash_attn": "on",
            "jinja": True,
            "load_mode": "mmap",
            "lazy_mode": "on",
            "override_tensors": ["per_layer_token_embd=CPU"],
            "spec_type": "draft-mtp",
            "spec_draft_n_max": 1,
            "parallel": 1,
            "reasoning_format": "auto",
            "reasoning": "auto",
        },
        "extra_args": [],
    }
    prof.update(overrides)
    return prof


# ---------------------------------------------------------------------------
# 1. backend_commands.py unit tests
# ---------------------------------------------------------------------------


def test_backend_commands_llama_cpp_full_and_split_kv() -> None:
    prof = _sample_llama_profile(
        kv_cache_dtype="q8_0:q4_0",
        extra_args=["--cache-reuse", "256"],
    )
    cmd = build_llama_cpp_command(prof, "local_gguf_sample")
    assert cmd == [
        "-m", "/models/suite-a/model-v1-00001-of-00002.gguf",
        "--host", "0.0.0.0",
        "--port", "8000",
        "--ctx-size", "32768",
        "-ngl", "99",
        "-fa", "on",
        "--jinja",
        "-a", "sample-gguf-alias",
        "--load-mode", "mmap",
        "--lazy-mode", "on",
        "-ot", "per_layer_token_embd=CPU",
        "-ctk", "q8_0",
        "-ctv", "q4_0",
        "--spec-type", "draft-mtp",
        "--spec-draft-n-max", "1",
        "-np", "1",
        "--reasoning-format", "auto",
        "--reasoning", "auto",
        "--cache-reuse", "256",
    ]

    assert parse_llama_kv_cache_dtype("q8_0", "p") == ("q8_0", "q8_0")
    assert parse_llama_kv_cache_dtype("none", "p") is None
    assert normalize_gpu_device_id("gpu0", "p") == "0"
    assert normalize_gpu_device_id("1", "p") == "1"

    no_jinja = _sample_llama_profile(
        kv_cache_dtype=None,
        engine_args={
            "n_gpu_layers": 0,
            "flash_attn": "off",
            "jinja": False,
        },
    )
    cmd2 = build_llama_cpp_command(no_jinja, "no_jinja")
    assert cmd2 == [
        "-m", "/models/suite-a/model-v1-00001-of-00002.gguf",
        "--host", "0.0.0.0",
        "--port", "8000",
        "--ctx-size", "32768",
        "-ngl", "0",
        "-fa", "off",
        "--no-jinja",
    ]


def test_backend_commands_fail_closed_validation() -> None:
    for bad_rel in (
        "",
        "/models/abs.gguf",
        "\\models\\win.gguf",
        "../escape.gguf",
        "dir/../escape.gguf",
        "dir//double.gguf",
        "repo/has space.gguf",
        "repo/semi;colon.gguf",
        "org/no-extension",
    ):
        with pytest.raises(DriverError):
            validate_gguf_model_relpath(bad_rel, "bad_prof")

    for bad_extra in (
        ["-m", "/tmp/evil.gguf"],
        ["-hf", "org/repo"],
        ["--hf-repo=org/repo"],
        ["--host", "127.0.0.1"],
        ["--port=9000"],
        ["--bad;cmd"],
        ["--has space"],
        ["../dotdot"],
    ):
        with pytest.raises(DriverError):
            validate_extra_args(bad_extra, "bad_extra")

    with pytest.raises(DriverError, match="engine_args"):
        build_llama_cpp_command(_sample_llama_profile(engine_args={}), "missing_ea")

    for forbidden_key in ("model_source", "hf_cache_mount_mode"):
        ea = dict(_sample_llama_profile()["engine_args"])
        ea[forbidden_key] = "invalid_legacy"
        with pytest.raises(DriverError, match=forbidden_key):
            build_llama_cpp_command(_sample_llama_profile(engine_args=ea), "legacy_ea")

    ea_bad_spec = dict(_sample_llama_profile()["engine_args"])
    ea_bad_spec["spec_type"] = "none"
    with pytest.raises(DriverError, match="spec_draft_n_max"):
        build_llama_cpp_command(_sample_llama_profile(engine_args=ea_bad_spec), "bad_spec")

    for bad_dev in ("", "cloud", "cpu", "none", None):
        with pytest.raises(DriverError):
            normalize_gpu_device_id(bad_dev, "bad_dev")

    vllm_cmd = build_vllm_command(
        {
            "model_name": "org/local-model",
            "port": 8001,
            "gpu_memory_utilization": 0.9,
            "max_model_len": 8192,
            "quantization": "awq",
            "enable_prefix_caching": True,
            "enforce_eager": False,
            "kv_cache_dtype": "auto",
            "extra_args": ["--dtype", "float16"],
        },
        "vllm_sample",
    )
    assert vllm_cmd == [
        "--model", "org/local-model",
        "--port", "8001",
        "--gpu-memory-utilization", "0.9",
        "--max-model-len", "8192",
        "--quantization", "awq",
        "--enable-prefix-caching",
        "--kv-cache-dtype", "auto",
        "--dtype", "float16",
    ]


# ---------------------------------------------------------------------------
# 2. VllmDriver ensure_worker, generate, and discover_models
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_vllm_driver_ensure_worker_llama_cpp_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "true")
    hf_cache = tmp_path / "hf_cache"
    (hf_cache / "gguf").mkdir(parents=True)
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(hf_cache))

    db_sock = str(tmp_path / "database.sock")
    hyp_sock = str(tmp_path / "hypervisor.sock")

    stored = {
        "gguf_prof": _sample_llama_profile(),
        "no_backend": {
            "profile_id": "no_backend",
            "model_name": "org/missing-backend",
            "device_id": "0",
            "port": 8005,
            "image": "vllm/vllm-openai:latest",
            "timeout_sec": 180,
        },
        "bad_backend": {
            "profile_id": "bad_backend",
            "backend": "unknown_engine",
            "model_name": "org/bad-backend",
            "device_id": "0",
            "port": 8006,
            "image": "vllm/vllm-openai:latest",
            "timeout_sec": 180,
        },
    }

    async def mock_db(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "query_one":
            key = (req.get("params", {}).get("params") or [None])[0]
            return {"status": "ok", "data": stored.get(key)}
        return {"status": "ok", "data": None}

    spawns: list[dict[str, Any]] = []

    async def mock_hyp(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "spawn_container":
            spawns.append(req.get("params", {}))
            return {"status": "ok", "container_id": "cid_llama_0"}
        return {"status": "ok"}

    db_srv = UdsServer(db_sock, mock_db)
    hyp_srv = UdsServer(hyp_sock, mock_hyp)
    await db_srv.serve()
    await hyp_srv.serve()
    try:
        driver = VllmDriver(hypervisor_socket_path=hyp_sock, db_socket_path=db_sock)
        worker = await driver.ensure_worker("gguf_prof")
        assert worker["backend"] == "llama_cpp"
        assert worker["model"] == "sample-gguf-alias"
        assert worker["endpoint"] == "http://127.0.0.1:8000/v1"
        assert worker["timeout_sec"] == 180

        assert len(spawns) == 1
        sp = spawns[0]
        assert sp["name"] == "flockvsbx_engine0"
        assert sp["image"] == "ghcr.io/ggml-org/llama.cpp:server-cuda"
        assert sp["restart_policy"] == "unless-stopped"
        assert sp["recreate_on_mismatch"] is True
        assert sp["gpus"] == "0"
        assert sp["device_ids"] == ["0"]
        assert sp["env"] == {"CUDA_VISIBLE_DEVICES": "0"}
        assert sp["mounts"] == [
            {
                "host_path": os.path.join(str(hf_cache), "gguf"),
                "container_path": "/models",
                "mode": "ro",
            }
        ]
        assert sp["command"][:4] == [
            "-m", "/models/suite-a/model-v1-00001-of-00002.gguf",
            "--host", "0.0.0.0",
        ]

        with pytest.raises(DriverError, match="missing or unsupported backend"):
            await driver.ensure_worker("no_backend")
        with pytest.raises(DriverError, match="missing or unsupported backend"):
            await driver.ensure_worker("bad_backend")
    finally:
        await db_srv.stop()
        await hyp_srv.stop()


@pytest.mark.asyncio
async def test_vllm_driver_generate_reasoning_content_and_strict_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(tmp_path / "hf_cache"))
    db_sock = str(tmp_path / "database.sock")

    received_payloads: list[dict[str, Any]] = []
    next_reply: dict[str, Any] = {}

    async def chat_handler(request: web.Request) -> web.Response:
        body = await request.json()
        received_payloads.append(body)
        return web.json_response(next_reply)

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    mock_port = site._server.sockets[0].getsockname()[1]

    stored = {
        "gguf_live": _sample_llama_profile(port=mock_port),
        "missing_timeout": _sample_llama_profile(port=mock_port, timeout_sec=None),
        "too_short_timeout": _sample_llama_profile(port=mock_port, timeout_sec=2),
        "too_long_timeout": _sample_llama_profile(port=mock_port, timeout_sec=999),
    }

    async def mock_db(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "query_one":
            key = (req.get("params", {}).get("params") or [None])[0]
            return {"status": "ok", "data": stored.get(key)}
        return {"status": "ok", "data": None}

    db_srv = UdsServer(db_sock, mock_db)
    await db_srv.serve()

    driver = VllmDriver(hypervisor_socket_path=str(tmp_path / "no_hyp.sock"), db_socket_path=db_sock)
    try:
        # 1. Fail-closed timeout checks (no silent fallback)
        for bad_prof in ("missing_timeout", "too_short_timeout", "too_long_timeout"):
            with pytest.raises(DriverError, match="timeout_sec"):
                await driver.generate("hi", bad_prof)

        # 2. Length truncation during reasoning: content=None, reasoning_content non-empty -> no crash, no spill into text
        next_reply = {
            "model": "sample-gguf-alias",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "length",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "reasoning_content": "step 1: analyzing partial thought before token budget",
                    },
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 16, "total_tokens": 28},
        }
        res_len = await driver.generate("Think hard", "gguf_live")
        assert res_len["text"] == ""
        assert res_len["reasoning_content"] == "step 1: analyzing partial thought before token budget"
        assert res_len["finish_reason"] == "length"
        assert received_payloads[-1]["reasoning_effort"] == "high"

        # 3. Per-request override to reasoning_effort="off" and empty string stripping
        next_reply = {
            "model": "sample-gguf-alias",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"ok": true}'},
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
        res_off = await driver.generate("Return JSON", "gguf_live", sampling_params={"reasoning_effort": "off"})
        assert res_off["text"] == '{"ok": true}'
        assert "reasoning_content" not in res_off
        assert received_payloads[-1]["reasoning_effort"] == "off"

        await driver.generate("Clear effort", "gguf_live", sampling_params={"reasoning_effort": ""})
        assert "reasoning_effort" not in received_payloads[-1]

        # 4. llama_cpp strips orphan leading </think> and paired <think>...</think> from text while preserving reasoning_content
        next_reply = {
            "model": "sample-gguf-alias",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": '</think>{"ok":true}',
                        "reasoning_content": "kept reasoning intact",
                    },
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
        }
        res_leading_tag = await driver.generate("Suppressed think JSON", "gguf_live", sampling_params={"reasoning_effort": "off"})
        assert res_leading_tag["text"] == '{"ok":true}'
        assert res_leading_tag["reasoning_content"] == "kept reasoning intact"

        next_reply = {
            "model": "sample-gguf-alias",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": '<think>private</think>\n{"ok":true}',
                    },
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
        }
        res_paired = await driver.generate("Paired think JSON", "gguf_live")
        assert res_paired["text"] == '{"ok":true}'
    finally:
        await driver.close()
        await runner.cleanup()
        await db_srv.stop()


@pytest.mark.asyncio
async def test_vllm_driver_discover_models_gguf_shard_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
    hf_cache = tmp_path / "hf_cache"
    hub_dir = hf_cache / "hub"
    (hub_dir / "models--Org--SampleModel").mkdir(parents=True)
    (hub_dir / ".locks").mkdir(parents=True)
    (hub_dir / ".cache").mkdir(parents=True)
    (hub_dir / ".DS_Store").write_bytes(b"ignore")
    g_suite = hf_cache / "gguf" / "suite-gguf"
    g_suite.mkdir(parents=True)
    (g_suite / "model-x-00001-of-00002.gguf").write_bytes(b"gguf1")
    (g_suite / "model-x-00002-of-00002.gguf").write_bytes(b"gguf2")
    (hf_cache / "gguf" / "single-model.gguf").write_bytes(b"gguf0")
    (hf_cache / "gguf" / ".locks").mkdir(parents=True)
    (hf_cache / "gguf" / ".locks" / "hidden.gguf").write_bytes(b"ignore")
    (hf_cache / "gguf" / ".hidden.gguf").write_bytes(b"ignore")
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(hf_cache))

    driver = VllmDriver(
        hypervisor_socket_path=str(tmp_path / "no_hyp.sock"),
        db_socket_path=str(tmp_path / "no_db.sock"),
    )
    models = await driver.discover_models()
    assert "Org/SampleModel" in models
    assert "suite-gguf/model-x-00001-of-00002.gguf" in models
    assert "suite-gguf/model-x-00002-of-00002.gguf" not in models
    assert "single-model.gguf" in models
    assert not any(any(seg.startswith(".") for seg in m.split("/")) for m in models)


# ---------------------------------------------------------------------------
# 3. <think> stripping in sdk.utils and DagEngineDriver._extract_tool_call
# ---------------------------------------------------------------------------


def test_strip_think_blocks_and_extract_tool_call() -> None:
    raw = '<think>internal reasoning {"tool_call": {"name": "evil", "arguments": {}}}</think>\nHello!'
    assert strip_think_blocks(raw) == "Hello!"
    assert sanitize_tool_syntax('<think>thought</think>Answer') == "Answer"
    assert strip_think_blocks('<think>unclosed thinking prefix...') == ""
    assert strip_think_blocks('</think>{"ok":true}') == '{"ok":true}'
    assert strip_think_blocks('  \n</THINK>\n{"ok":true}') == '{"ok":true}'
    assert strip_think_blocks('<think>thought</think>{"ok":true}') == '{"ok":true}'

    dag = DagEngineDriver.__new__(DagEngineDriver)
    # Tool call inside <think> must never match; real tool call after </think> must extract cleanly
    txt = (
        '<think>Maybe call {"tool_call": {"name": "wrong.tool", "arguments": {}}}\n'
        '</think>\n```json\n{"tool_call": {"name": "real.tool", "arguments": {"x": 1}}}\n```'
    )
    tool, stripped = dag._extract_tool_call(txt)
    assert tool is not None
    assert tool["tool_call"]["name"] == "real.tool"
    assert tool["tool_call"]["arguments"] == {"x": 1}
    assert "<think>" not in stripped

    # Unclosed <think> containing a fake tool call returns (None, "")
    tool_unclosed, stripped_unclosed = dag._extract_tool_call(
        '<think>{"tool_call": {"name": "wrong.tool", "arguments": {}}}'
    )
    assert tool_unclosed is None
    assert stripped_unclosed == ""


# ---------------------------------------------------------------------------
# 4. workpool_router & DynamicEngineArbiter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_workpool_router_llama_cpp_routing_and_overflow_markers(tmp_path: Path) -> None:
    # Context overflow markers for llama.cpp must NOT trigger worker cooldown
    assert is_cooldown_worthy_error(DriverError("HTTP 400: request exceeds the available context size")) is False
    assert is_cooldown_worthy_error(DriverError("HTTP 400: prompt too long for n_ctx=32768")) is False
    assert is_cooldown_worthy_error(DriverError("HTTP 503: upstream unavailable")) is True

    # resolve_workpool_or_profile fails closed when backend is missing
    db_sock = str(tmp_path / "database.sock")

    async def mock_db(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "query_one":
            return {
                "status": "ok",
                "data": {
                    "node_id": "broken_prof",
                    "kind": "cognitive_profile",
                    "title": "Broken",
                    "data": {"model_name": "org/m", "port": 8000},
                },
            }
        return {"status": "ok", "data": None}

    db_srv = UdsServer(db_sock, mock_db)
    await db_srv.serve()
    client = UdsClient(db_sock, timeout=3.0)
    try:
        with pytest.raises(DriverError, match="missing valid 'backend'"):
            await resolve_workpool_or_profile(client, "broken_prof")
    finally:
        await client.close()
        await db_srv.stop()

    # dispatch_via_workpool_or_profile routes llama_cpp via _local_caller, NOT _cloud_caller
    local_hits: list[tuple[Any, ...]] = []
    cloud_hits: list[dict[str, Any]] = []

    async def fake_local(prof_id: str, prompt: str, sampling_params: Any, *, timeout: float = 180.0) -> dict[str, Any]:
        local_hits.append((prof_id, prompt, sampling_params, timeout))
        return {"status": "ok", "data": {"text": "local gguf reply", "model": "sample-gguf-alias", "usage": {}}}

    async def fake_cloud(*_a: Any, **_kw: Any) -> dict[str, Any]:
        cloud_hits.append({"called": True})
        return {"text": "unexpected cloud"}

    resolved_llama = {
        "kind": "cognitive_profile",
        "pool_id": None,
        "strategy": "direct",
        "cooldown_sec": 60,
        "member": {
            "profile_id": "local_gguf",
            "name": "Local GGUF",
            "data": _sample_llama_profile(),
            "endpoint_data": None,
        },
    }
    res = await dispatch_via_workpool_or_profile(
        prompt="Ping",
        model_profile="local_gguf",
        sampling_params={"max_tokens": 64},
        _local_caller=fake_local,
        _cloud_caller=fake_cloud,
        _resolved_override=resolved_llama,
    )
    assert res is not None and res["status"] == "ok"
    assert res["data"]["text"] == "local gguf reply"
    assert res["data"]["attempts"][0]["backend"] == "llama_cpp"
    assert len(local_hits) == 1
    assert local_hits[0][0] == "local_gguf"
    assert len(cloud_hits) == 0


@pytest.mark.asyncio
async def test_engine_arbiter_llama_cpp_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    hf_cache = tmp_path / "hf_cache"
    (hf_cache / "gguf").mkdir(parents=True)
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(hf_cache))
    monkeypatch.delenv("FLOCK_ENGINE_IMAGE", raising=False)

    hyp_sock = str(tmp_path / "hypervisor.sock")
    spawns: list[dict[str, Any]] = []

    async def mock_hyp(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "spawn_container":
            spawns.append(req.get("params", {}))
            return {"status": "ok", "container_id": "arb_cid"}
        return {"status": "ok"}

    hyp_srv = UdsServer(hyp_sock, mock_hyp)
    await hyp_srv.serve()
    try:
        arbiter = DynamicEngineArbiter(hypervisor_sock=hyp_sock)

        # Missing image & invalid backend must fail closed
        with pytest.raises(DriverError, match="explicit backend"):
            await arbiter.ensure_engine(0, "org/m", backend="", image="img:latest")
        with pytest.raises(DriverError, match="explicit container 'image'"):
            await arbiter.ensure_engine(0, "org/m", backend="vllm", image=None)

        info = await arbiter.ensure_engine(
            0,
            "suite-a/model-v1-00001-of-00002.gguf",
            backend="llama_cpp",
            image="ghcr.io/ggml-org/llama.cpp:server-cuda",
            port=8000,
            max_model_len=32768,
            kv_cache_dtype="q8_0",
            engine_args={
                "model_alias": "arb-alias",
                "n_gpu_layers": 99,
                "flash_attn": "on",
                "jinja": True,
            },
        )
        assert info["backend"] == "llama_cpp"
        assert info["container_name"] == "flockvsbx_engine0"
        assert len(spawns) == 1
        assert spawns[0]["recreate_on_mismatch"] is True
        assert spawns[0]["restart_policy"] == "unless-stopped"
        assert spawns[0]["mounts"] == [
            {
                "host_path": os.path.join(str(hf_cache), "gguf"),
                "container_path": "/models",
                "mode": "ro",
            }
        ]
    finally:
        await hyp_srv.stop()


# ---------------------------------------------------------------------------
# 5. Live Sandbox Workflows: cognition.profile.* & system.topology.snapshot
# ---------------------------------------------------------------------------


async def _run_wf(
    wf: UdsClient,
    workflow_id: str,
    principal: dict[str, Any],
    context: dict[str, Any],
    caller: str = "http",
) -> dict[str, Any]:
    return await wf.call(
        "trigger_run",
        {
            "workflow_id": workflow_id,
            "caller": caller,
            "principal_id": principal["principal_id"],
            "principal": principal,
            "context": context,
            "sync": True,
        },
    )


def _unwrap_wf(res: dict[str, Any]) -> dict[str, Any]:
    data = res.get("data") if isinstance(res, dict) else {}
    if isinstance(data, dict) and data.get("declarative_output") is not None:
        return data["declarative_output"]
    out = data.get("output") if isinstance(data, dict) else {}
    if isinstance(out, dict):
        if out.get("declarative_output") is not None:
            return out["declarative_output"]
        if "result" in out and out["result"] is not None:
            return out["result"]
    return out if isinstance(out, dict) else {}


@pytest.mark.asyncio
async def test_live_cognition_profile_llama_cpp_workflows() -> None:
    ipc_dir = os.environ.get("FLOCK_IPC_DIR", "/tmp/flock_ipc")
    wf_sock = os.path.join(ipc_dir, "workflow.sock")
    db_sock = os.path.join(ipc_dir, "database.sock")
    if not os.path.exists(wf_sock) or not os.path.exists(db_sock):
        pytest.skip("Sandbox workflow/database UDS sockets not active")

    wf = UdsClient(wf_sock, timeout=20.0)
    db = UdsClient(db_sock, timeout=10.0)
    admin = {"principal_id": "principal_operator", "role": "admin", "role_id": "admin"}
    member = {"principal_id": "member_test", "role": "member", "role_id": "member"}
    tmp_eid = "tmp_llamacpp_eng"
    tmp_eng_cp = f"cognition.engine.{tmp_eid}"
    tmp_pid = "tmp_llamacpp_test"
    tmp_cp = f"cognition.profile.{tmp_pid}"

    engine_ctx: dict[str, Any] = {
        "engine_id": tmp_eid,
        "name": "Temp GGUF Engine Test",
        "model_name": "local-suite/test-model-00001-of-00002.gguf",
        "backend": "llama_cpp",
        "device_id": "0",
        "port": 18999,
        "max_model_len": 16384,
        "gpu_memory_utilization": 0.9,
        "quantization": "",
        "kv_cache_dtype": "q8_0",
        "is_boot_preset": False,
        "image": "ghcr.io/ggml-org/llama.cpp:server-cuda",
        "enable_prefix_caching": False,
        "enforce_eager": False,
        "api_base_url": "",
        "endpoint_class_path": "",
        "allowed_hosts": [],
        "secret_env_key": "",
        "engine_args": {
            "model_alias": "tmp-gguf-alias",
            "n_gpu_layers": 99,
            "flash_attn": "on",
            "jinja": True,
            "load_mode": "mmap",
            "lazy_mode": "on",
            "override_tensors": ["per_layer_token_embd=CPU"],
            "spec_type": "draft-mtp",
            "spec_draft_n_max": 1,
            "parallel": 1,
            "reasoning_format": "auto",
            "reasoning": "auto",
        },
        "extra_args": ["--cache-reuse", "128"],
    }

    prof_ctx: dict[str, Any] = {
        "profile_id": tmp_pid,
        "name": "Temp GGUF Integration Test",
        "engine_id": tmp_eid,
        "task": "text_to_text",
        "is_default": False,
        "temperature": 0.7,
        "top_p": 0.95,
        "max_tokens": 2048,
        "timeout_sec": 180,
        "reasoning_effort": "high",
    }

    try:
        # 1. RBAC rejection
        with pytest.raises(FlockError):
            await _run_wf(wf, "cognition.engine.save", member, dict(engine_ctx))

        # 2. [1004] validation rejections on engine and slim profile
        bad_ea = dict(engine_ctx["engine_args"])
        bad_ea["model_source"] = "hf_cache"
        for bad_patch in (
            {"model_name": "/models/abs.gguf"},
            {"model_name": "../escape.gguf"},
            {"model_name": "org/not-gguf"},
            {"engine_args": bad_ea},
            {"extra_args": ["-hf", "org/repo"]},
        ):
            bad_ctx = dict(engine_ctx)
            bad_ctx.update(bad_patch)
            with pytest.raises(FlockError):
                await _run_wf(wf, "cognition.engine.save", admin, bad_ctx)

        # Save valid engine first
        eng_res = _unwrap_wf(await _run_wf(wf, "cognition.engine.save", admin, dict(engine_ctx)))
        assert eng_res["engine"]["engine_id"] == tmp_eid
        assert eng_res["engine"]["backend"] == "llama_cpp"

        with pytest.raises(FlockError):
            await _run_wf(wf, "cognition.profile.save", member, dict(prof_ctx))
        for bad_prof_patch in (
            {"timeout_sec": ""},
            {"timeout_sec": 2},
            {"reasoning_effort": "invalid_effort"},
        ):
            bad_pctx = dict(prof_ctx)
            bad_pctx.update(bad_prof_patch)
            with pytest.raises(FlockError):
                await _run_wf(wf, "cognition.profile.save", admin, bad_pctx)

        # 3. Save valid llama_cpp profile & read back via list
        save_res = _unwrap_wf(await _run_wf(wf, "cognition.profile.save", admin, dict(prof_ctx)))
        assert save_res["profile"]["profile_id"] == tmp_pid
        assert save_res["profile"]["engine_id"] == tmp_eid
        assert save_res["profile"]["backend"] == "llama_cpp"

        list_res = _unwrap_wf(await _run_wf(wf, "cognition.profile.list", admin, {}))
        by_id = {p["profile_id"]: p for p in list_res["profiles"]}
        assert tmp_pid in by_id
        saved_p = by_id[tmp_pid]
        assert saved_p["backend"] == "llama_cpp"
        assert saved_p["engine_id"] == tmp_eid
        assert saved_p["port"] == 18999
        assert saved_p["kv_cache_dtype"] == "q8_0"
        assert saved_p["timeout_sec"] == 180
        assert saved_p["reasoning_effort"] == "high"
        assert saved_p["engine_args"]["reasoning"] == "auto"
        assert saved_p["extra_args"] == ["--cache-reuse", "128"]

        # 3b. Verify "xhigh" reasoning_effort is accepted and persisted cleanly
        xhigh_ctx = dict(prof_ctx)
        xhigh_ctx["reasoning_effort"] = "xhigh"
        save_xhigh = _unwrap_wf(await _run_wf(wf, "cognition.profile.save", admin, xhigh_ctx))
        assert save_xhigh["profile"]["reasoning_effort"] == "xhigh"

        # 4. discover_models returns models list without hidden dot entries
        disc_res = _unwrap_wf(await _run_wf(wf, "cognition.profile.discover_models", admin, {}))
        assert isinstance(disc_res.get("models"), list)
        assert not any(any(seg.startswith(".") for seg in str(m).split("/")) for m in disc_res["models"])

        # 5. system.topology.snapshot classifies llama_cpp as local GPU profile & engine
        topo_res = _unwrap_wf(await _run_wf(wf, "system.topology.snapshot", admin, {}))
        topo_by_id = {p["profile_id"]: p for p in topo_res["profiles"]}
        assert tmp_pid in topo_by_id
        assert topo_by_id[tmp_pid]["backend"] == "llama_cpp"
        assert topo_by_id[tmp_pid]["port"] == 18999
        assert not topo_by_id[tmp_pid].get("api_base_url")
        topo_eng_by_id = {e["engine_id"]: e for e in topo_res["engines"]}
        assert tmp_eid in topo_eng_by_id

        # 6. cognition.context.sift fails closed [1004] when model_profile is omitted
        with pytest.raises(FlockError, match="model_profile"):
            await _run_wf(
                wf,
                "cognition.context.sift",
                admin,
                {"scope_id": "test_missing_prof", "transcript": "User: hi\nAssistant: hello"},
                caller="uds",
            )
    finally:
        try:
            await _run_wf(wf, "cognition.profile.delete", admin, {"profile_id": tmp_pid})
        except Exception:
            pass
        try:
            await _run_wf(wf, "cognition.engine.delete", admin, {"engine_id": tmp_eid})
        except Exception:
            pass
        try:
            await db.call(
                "execute",
                {"query": "DELETE FROM catalog_revisions WHERE class_path = ANY($1::text[]);", "params": [[tmp_cp, tmp_eng_cp]]},
            )
        except Exception:
            pass
        await wf.close()
        await db.close()


@pytest.mark.asyncio
async def test_backend_safe_reasoning_effort_and_sampling_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(tmp_path / "hf_cache"))
    db_sock = str(tmp_path / "database.sock")

    received_payloads: list[dict[str, Any]] = []

    async def chat_handler(request: web.Request) -> web.Response:
        received_payloads.append(await request.json())
        return web.json_response(
            {
                "model": "mock-model",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    mock_port = site._server.sockets[0].getsockname()[1]

    vllm_prof = {
        "profile_id": "vllm_local",
        "name": "vLLM Local",
        "backend": "vllm",
        "task": "text_to_text",
        "model_name": "org/sample-hf",
        "device_id": "1",
        "port": mock_port,
        "max_model_len": 32000,
        "gpu_memory_utilization": 0.85,
        "quantization": "",
        "kv_cache_dtype": "",
        "image": "vllm/vllm-openai:latest",
        "temperature": 0.55,
        "top_p": 0.9,
        "max_tokens": 3072,
        "timeout_sec": 120,
        "sampling_params": {
            "temperature": 0.55,
            "top_p": 0.9,
            "max_tokens": 3072,
            "reasoning_effort": "high",
        },
        "extra_args": [],
    }
    onnx_prof = {
        "profile_id": "onnx_local",
        "name": "ONNX Local",
        "backend": "cpu_onnx",
        "task": "text_to_text",
        "model_name": "org/sample-onnx",
        "device_id": "cpu",
        "port": mock_port,
        "max_model_len": 4096,
        "image": "flock-core-python:latest",
        "temperature": 0.3,
        "top_p": 0.85,
        "max_tokens": 512,
        "timeout_sec": 60,
        "sampling_params": {"temperature": 0.3, "top_p": 0.85, "max_tokens": 512},
        "extra_args": [],
    }
    stored = {
        "llama_prof": _sample_llama_profile(
            port=mock_port,
            temperature=0.6,
            top_p=0.88,
            max_tokens=4096,
            sampling_params={"temperature": 0.6, "top_p": 0.88, "max_tokens": 4096, "reasoning_effort": "high"},
        ),
        "vllm_prof": vllm_prof,
        "onnx_prof": onnx_prof,
    }

    async def mock_db(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "query_one":
            key = (req.get("params", {}).get("params") or [None])[0]
            return {"status": "ok", "data": stored.get(key)}
        return {"status": "ok", "data": None}

    db_srv = UdsServer(db_sock, mock_db)
    await db_srv.serve()
    driver = VllmDriver(hypervisor_socket_path=str(tmp_path / "no_hyp.sock"), db_socket_path=db_sock)
    try:
        # llama_cpp: None sampling keys fall back cleanly to profile values, reasoning_effort forwarded
        await driver.generate(
            "Hello",
            "llama_prof",
            sampling_params={"temperature": None, "top_p": None, "max_tokens": None},
        )
        p_llama = received_payloads[-1]
        assert p_llama["temperature"] == 0.6
        assert p_llama["top_p"] == 0.88
        assert p_llama["max_tokens"] == 4096
        assert p_llama["reasoning_effort"] == "high"

        await driver.generate("Zero effort", "llama_prof", sampling_params={"reasoning_effort": "off"})
        assert received_payloads[-1]["reasoning_effort"] == "off"

        # vllm & cpu_onnx: reasoning_effort stripped regardless of profile or request sampling_params
        await driver.generate("vLLM call", "vllm_prof", sampling_params={"reasoning_effort": "off", "max_tokens": None})
        p_vllm = received_payloads[-1]
        assert "reasoning_effort" not in p_vllm
        assert p_vllm["max_tokens"] == 3072
        assert p_vllm["temperature"] == 0.55

        await driver.generate("ONNX call", "onnx_prof", sampling_params={"reasoning_effort": "high"})
        assert "reasoning_effort" not in received_payloads[-1]
    finally:
        await driver.close()
        await runner.cleanup()
        await db_srv.stop()

    # Cloud payload builder: OpenAI accepts low/medium/high only; Anthropic & Gemini always strip reasoning_effort
    oa_prof = {"temperature": 0.4, "top_p": 0.9, "max_tokens": 1024, "sampling_params": {"reasoning_effort": "medium"}}
    _, oa_med, _ = _build_provider_payload("openai_api", "gpt-sample", "Hi", oa_prof, {}, "https://api.openai.com/v1")
    assert oa_med["reasoning_effort"] == "medium"

    _, oa_high, _ = _build_provider_payload("openai_api", "gpt-sample", "Hi", oa_prof, {"reasoning_effort": "high"}, "https://api.openai.com/v1")
    assert oa_high["reasoning_effort"] == "high"

    for unsupported in ("off", "xhigh"):
        _, oa_strip, _ = _build_provider_payload(
            "openai_api", "gpt-sample", "Hi", oa_prof, {"reasoning_effort": unsupported}, "https://api.openai.com/v1"
        )
        assert "reasoning_effort" not in oa_strip

    _, ant_body, _ = _build_provider_payload(
        "anthropic_api", "claude-sample", "Hi", oa_prof, {"reasoning_effort": "high"}, "https://api.anthropic.com/v1"
    )
    assert "reasoning_effort" not in ant_body

    _, gem_body, _ = _build_provider_payload(
        "gemini_api", "gemini-sample", "Hi", oa_prof, {"reasoning_effort": "high"}, "https://generativelanguage.googleapis.com/v1beta"
    )
    assert "reasoning_effort" not in gem_body
    assert "reasoning_effort" not in (gem_body.get("generationConfig") or {})


@pytest.mark.asyncio
async def test_normalize_json_schema_property_order_across_drivers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL jsonb re-sorts properties keys; both local and cloud drivers must restore `required` order."""
    scrambled_response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "structured_assessment",
            "strict": True,
            "schema": {
                "type": "object",
                "required": ["executive_summary", "mechanism", "impact_vectors", "confidence", "rationale"],
                "properties": {
                    # Intentional Postgres jsonb key order (shorter/alphabetical first)
                    "rationale": {"type": "string"},
                    "mechanism": {"type": "string"},
                    "confidence": {"type": "integer"},
                    "optional_note": {"type": "string"},
                    "impact_vectors": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["dimension", "direction", "channel"],
                            "properties": {
                                "channel": {"type": "string"},
                                "dimension": {"type": "string"},
                                "direction": {"type": "string"},
                                "extra_meta": {"type": "string"},
                            },
                            "additionalProperties": False,
                        },
                    },
                    "executive_summary": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
    }

    expected_top_order = [
        "executive_summary",
        "mechanism",
        "impact_vectors",
        "confidence",
        "rationale",
        "optional_note",
    ]
    expected_nested_order = ["dimension", "direction", "channel", "extra_meta"]

    # 1. Pure helper reorders recursively, keeps trailing optional properties, and does not mutate input
    original_top_keys = list(scrambled_response_format["json_schema"]["schema"]["properties"].keys())
    original_nested_keys = list(
        scrambled_response_format["json_schema"]["schema"]["properties"]["impact_vectors"]["items"]["properties"].keys()
    )
    normalized = normalize_json_schema_property_order(scrambled_response_format)
    norm_schema = normalized["json_schema"]["schema"]
    assert list(norm_schema["properties"].keys()) == expected_top_order
    assert list(norm_schema["properties"]["impact_vectors"]["items"]["properties"].keys()) == expected_nested_order
    assert list(scrambled_response_format["json_schema"]["schema"]["properties"].keys()) == original_top_keys
    assert (
        list(scrambled_response_format["json_schema"]["schema"]["properties"]["impact_vectors"]["items"]["properties"].keys())
        == original_nested_keys
    )

    # 2. VllmDriver.generate() emits normalized property order on wire
    monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
    monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
    monkeypatch.setenv("FLOCK_HF_CACHE_DIR", str(tmp_path / "hf_cache"))
    db_sock = str(tmp_path / "database.sock")

    received_payloads: list[dict[str, Any]] = []

    async def chat_handler(request: web.Request) -> web.Response:
        received_payloads.append(await request.json())
        return web.json_response(
            {
                "model": "mock-model",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            }
        )

    app = web.Application()
    app.router.add_post("/v1/chat/completions", chat_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    mock_port = site._server.sockets[0].getsockname()[1]

    llama_prof = _sample_llama_profile(port=mock_port)

    async def mock_db(req: dict[str, Any]) -> dict[str, Any]:
        if req.get("action") == "query_one":
            key = (req.get("params", {}).get("params") or [None])[0]
            return {"status": "ok", "data": llama_prof if key == "llama_prof" else None}
        return {"status": "ok", "data": None}

    db_srv = UdsServer(db_sock, mock_db)
    await db_srv.serve()
    driver = VllmDriver(hypervisor_socket_path=str(tmp_path / "no_hyp.sock"), db_socket_path=db_sock)
    try:
        await driver.generate(
            "Analyze",
            "llama_prof",
            sampling_params={"response_format": scrambled_response_format},
        )
        sent_schema = received_payloads[-1]["response_format"]["json_schema"]["schema"]
        assert list(sent_schema["properties"].keys()) == expected_top_order
        assert list(sent_schema["properties"]["impact_vectors"]["items"]["properties"].keys()) == expected_nested_order
    finally:
        await driver.close()
        await runner.cleanup()
        await db_srv.stop()

    # 3. Cloud API client preserves `required` key order across openai_api, anthropic_api, and gemini_api
    cloud_prof = {"temperature": 0.4, "top_p": 0.9, "max_tokens": 1024}
    _, oa_body, _ = _build_provider_payload(
        "openai_api",
        "gpt-sample",
        "Hi",
        cloud_prof,
        {"response_format": scrambled_response_format},
        "https://api.openai.com/v1",
    )
    oa_schema = oa_body["response_format"]["json_schema"]["schema"]
    assert list(oa_schema["properties"].keys()) == expected_top_order
    assert list(oa_schema["properties"]["impact_vectors"]["items"]["properties"].keys()) == expected_nested_order

    _, ant_body, _ = _build_provider_payload(
        "anthropic_api",
        "claude-sample",
        "Hi",
        cloud_prof,
        {"response_format": scrambled_response_format},
        "https://api.anthropic.com/v1",
    )
    ant_schema = ant_body["tools"][0]["input_schema"]
    assert list(ant_schema["properties"].keys()) == expected_top_order
    assert list(ant_schema["properties"]["impact_vectors"]["items"]["properties"].keys()) == expected_nested_order

    _, gem_body, _ = _build_provider_payload(
        "gemini_api",
        "gemini-sample",
        "Hi",
        cloud_prof,
        {"response_format": scrambled_response_format},
        "https://generativelanguage.googleapis.com/v1beta",
    )
    gem_schema = gem_body["generationConfig"]["responseSchema"]
    assert list(gem_schema["properties"].keys()) == expected_top_order
    assert list(gem_schema["properties"]["impact_vectors"]["items"]["properties"].keys()) == expected_nested_order
