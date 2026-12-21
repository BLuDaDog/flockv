# SPDX-License-Identifier: Apache-2.0
"""Dynamic Engine Arbiter Driver for FlockV OS.

Discovers physical compute resources at runtime and manages worker
lifecycles dynamically via hypervisor IPC without hardcoded device profiles.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Optional

from sdk.exceptions import DriverError
from sdk.ipc.client import UdsClient
from substrate.inference.drivers.backend_commands import (
    build_llama_cpp_command,
    build_vllm_command,
    normalize_gpu_device_id,
)

logger = logging.getLogger("flock.driver.inference.arbiter")


class DynamicEngineArbiter:
    """Discovers host hardware and orchestrates engine containers dynamically."""

    def __init__(
        self,
        hypervisor_sock: str = "/tmp/flock_ipc/hypervisor.sock",
        base_port: int = 8000,
        default_image: Optional[str] = None,
    ) -> None:
        self.hypervisor_sock = hypervisor_sock
        self.base_port = base_port
        self.default_image = (
            str(default_image).strip()
            if default_image
            else os.environ.get("FLOCK_ENGINE_IMAGE", "").strip()
        )
        self.managed_endpoints: dict[int, dict[str, Any]] = {}

    def detect_accelerators(self) -> list[dict[str, Any]]:
        """Discovers physical GPUs and capacity dynamically via NVML or sysfs."""
        devices = []
        try:
            import pynvml
            pynvml.nvmlInit()
            device_count = pynvml.nvmlDeviceGetCount()
            for i in range(device_count):
                handle = pynvml.nvmlDeviceGetHandleByIndex(i)
                mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                name = pynvml.nvmlDeviceGetName(handle)
                devices.append({
                    "index": i,
                    "name": name.decode("utf-8") if isinstance(name, bytes) else str(name),
                    "total_memory_mb": int(mem_info.total / (1024 * 1024)),
                    "free_memory_mb": int(mem_info.free / (1024 * 1024)),
                })
            pynvml.nvmlShutdown()
        except Exception as exc:
            logger.warning("NVML hardware discovery fallback (CPU/Mock): %s", exc)
        return devices

    async def ensure_engine(
        self,
        device_index: int,
        model_name: str,
        *,
        backend: str,
        image: Optional[str] = None,
        net_profile: str = "host",
        port: Optional[int] = None,
        max_model_len: Optional[int] = None,
        gpu_utilization: Optional[float] = None,
        kv_cache_dtype: Optional[str] = None,
        quantization: Optional[str] = None,
        enable_prefix_caching: Optional[bool] = None,
        enforce_eager: Optional[bool] = None,
        engine_args: Optional[dict[str, Any]] = None,
        extra_args: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Ensures an engine container is active on the designated device ordinal."""
        norm_backend = str(backend or "").strip().lower()
        if norm_backend not in ("vllm", "llama_cpp"):
            raise DriverError(
                f"DynamicEngineArbiter.ensure_engine requires explicit backend 'vllm' or 'llama_cpp', got {backend!r}"
            )
        eff_image = str(image or self.default_image or "").strip()
        if not eff_image:
            raise DriverError(
                f"DynamicEngineArbiter.ensure_engine requires explicit container 'image' for backend={norm_backend!r}"
            )

        dev_id_str = normalize_gpu_device_id(device_index, f"engine{device_index}")
        eff_port = int(port if port is not None else (self.base_port + int(dev_id_str)))
        instance = os.environ.get("FLOCK_INSTANCE", "flock")
        container_name = f"{instance}_engine{dev_id_str}"

        if device_index in self.managed_endpoints:
            active = self.managed_endpoints[device_index]
            if active.get("model") == model_name and active.get("backend") == norm_backend:
                return active

        hf_cache_dir = os.environ["FLOCK_HF_CACHE_DIR"].strip()
        if not hf_cache_dir:
            raise ValueError("FLOCK_HF_CACHE_DIR environment variable must be a non-empty path")

        prof_cfg: dict[str, Any] = {
            "model_name": model_name,
            "backend": norm_backend,
            "image": eff_image,
            "device_id": dev_id_str,
            "port": eff_port,
            "max_model_len": max_model_len,
            "gpu_memory_utilization": gpu_utilization,
            "kv_cache_dtype": kv_cache_dtype,
            "quantization": quantization,
            "enable_prefix_caching": enable_prefix_caching,
            "enforce_eager": enforce_eager,
            "engine_args": engine_args,
            "extra_args": extra_args,
        }
        prof_label = f"arbiter_gpu_{dev_id_str}"
        if norm_backend == "llama_cpp":
            cmd = build_llama_cpp_command(prof_cfg, prof_label)
            mounts = [
                {
                    "host_path": os.path.join(hf_cache_dir, "gguf"),
                    "container_path": "/models",
                    "mode": "ro",
                }
            ]
        else:
            cmd = build_vllm_command(prof_cfg, prof_label)
            mounts = [
                {
                    "host_path": hf_cache_dir,
                    "container_path": "/root/.cache/huggingface",
                    "mode": "ro",
                }
            ]

        client = UdsClient(self.hypervisor_sock, timeout=30.0)
        try:
            spawn_params = {
                "name": container_name,
                "image": eff_image,
                "command": cmd,
                "device_ids": [dev_id_str],
                "env": {"CUDA_VISIBLE_DEVICES": "0"},
                "net_profile": net_profile,
                "restart_policy": "unless-stopped",
                "recreate_on_mismatch": True,
                "_trusted_locked_spec": True,
                "mounts": mounts,
            }
            res = await client.call("spawn_container", spawn_params)
            if isinstance(res, dict) and res.get("status") == "error":
                raise DriverError(str(res.get("error") or res))
        except DriverError:
            raise
        except Exception as err:
            raise DriverError(f"Failed to spawn engine container on GPU {device_index}: {err}") from err
        finally:
            await client.close()

        endpoint_info = {
            "device_index": device_index,
            "port": eff_port,
            "backend": norm_backend,
            "model": model_name,
            "container_name": container_name,
            "url": f"http://{container_name}:{eff_port}/v1",
        }
        self.managed_endpoints[device_index] = endpoint_info
        return endpoint_info
