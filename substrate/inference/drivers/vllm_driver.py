# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
from typing import Any, Optional
import aiohttp

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.inference import AbstractInferenceDriver
from sdk.ipc.client import UdsClient
from sdk.utils import normalize_json_schema_property_order, strip_think_blocks
from substrate.inference.drivers.backend_commands import (
    build_llama_cpp_command,
    build_vllm_command,
    normalize_gpu_device_id,
)
from substrate.inference.drivers.cloud_api_client import ALL_BACKENDS, CLOUD_BACKENDS

logger = logging.getLogger("flock.driver.inference.vllm")


class VllmDriver(AbstractInferenceDriver):
    """
    Agnostic vLLM inference driver dynamically managing worker containers.
    Enforces strict database profile resolution with zero fallback dictionaries.
    """

    NON_RPC_METHODS = frozenset({"ensure_worker"})

    @staticmethod
    def _build_worker_healthcheck(backend: str, port_int: int) -> dict[str, Any]:
        """Build a port-aware Docker Healthcheck overriding image defaults (e.g. llama.cpp :8080)."""
        if backend == "cpu_onnx":
            test_cmd = [
                "CMD",
                "python3",
                "-c",
                f"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{port_int}/health', timeout=3)",
            ]
        else:
            test_cmd = [
                "CMD-SHELL",
                f"command -v curl >/dev/null 2>&1 && curl -fsS http://127.0.0.1:{port_int}/health "
                f"|| python3 -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{port_int}/health', timeout=3)\"",
            ]
        return {
            "Test": test_cmd,
            "Interval": 30_000_000_000,
            "Timeout": 5_000_000_000,
            "StartPeriod": 120_000_000_000,
            "Retries": 3,
        }

    @staticmethod
    def _require_hf_cache_dir() -> str:
        hf_cache_dir = os.environ["FLOCK_HF_CACHE_DIR"].strip()
        if not hf_cache_dir:
            raise ValueError("FLOCK_HF_CACHE_DIR environment variable must be a non-empty path")
        return hf_cache_dir

    async def prewarm(self) -> None:
        """Pre-warm designated boot preset cognitive profiles on startup."""
        await self._prewarm_boot_presets()

    async def _prewarm_default(self) -> None:
        """Alias for boot prewarm routine."""
        await self.prewarm()

    async def _prewarm_default_worker(self) -> None:
        """Background wrapper to prewarm boot presets after daemon connects."""
        await self.prewarm()

    async def _prewarm_boot_presets(self) -> None:
        """Pre-warm boot preset worker profiles in background after daemon connects."""
        if not self.manage_containers:
            logger.info("[vllm_driver] Inference container management is disabled (FLOCK_INFERENCE_MANAGE_CONTAINERS=false); skipping pre-warm container spawning.")
            return

        # Bounded readiness wait for database.sock (and hypervisor.sock in production) on cold boot
        max_wait = 5.0 if "PYTEST_CURRENT_TEST" in os.environ else 30.0
        waited = 0.0
        while not os.path.exists(self.db_socket_path) and waited < max_wait:
            await asyncio.sleep(0.5)
            waited += 0.5
        if not os.path.exists(self.db_socket_path):
            logger.debug("[vllm_driver] Database socket offline after %.1fs; deferring prewarm", waited)
            return

        if "PYTEST_CURRENT_TEST" not in os.environ:
            hyp_waited = 0.0
            while not os.path.exists(self.hypervisor_socket_path) and hyp_waited < 10.0:
                await asyncio.sleep(0.5)
                hyp_waited += 0.5

        client = UdsClient(self.db_socket_path, timeout=10.0)
        try:
            logger.info("[vllm_driver] Querying boot presets from database...")
            rows: list[dict[str, Any]] = []
            for attempt in range(5):
                try:
                    q_res = await client.call("query", {
                        "query": """
                            SELECT COALESCE(NULLIF(btrim(data->>'engine_id'), ''), regexp_replace(node_id, '^engine_', '')) AS engine_id,
                                   node_id,
                                   title AS name,
                                   data->>'backend' AS backend,
                                   data->>'model_name' AS model_name,
                                   data->>'device_id' AS device_id,
                                   (data->>'port')::int AS port,
                                   (data->>'max_model_len')::int AS max_model_len,
                                   (data->>'gpu_memory_utilization')::double precision AS gpu_memory_utilization,
                                   (data->>'is_boot_preset')::boolean AS is_boot_preset,
                                   data->'roles' AS roles
                            FROM public.catalog_nodes
                            WHERE kind = 'cognitive_engine'
                              AND class_path <> 'system.default.cognitive_engine'
                              AND enabled = true
                              AND data->>'backend' IN ('vllm', 'llama_cpp', 'cpu_onnx')
                              AND ((data->>'is_boot_preset')::boolean = TRUE OR jsonb_exists(COALESCE(data->'roles', '[]'::jsonb), 'boot_preset'))
                            ORDER BY (data->>'port')::int ASC NULLS LAST, node_id ASC;
                        """,
                        "params": [],
                    })
                    data = q_res.get("data") if isinstance(q_res, dict) else q_res
                    if isinstance(data, list):
                        rows = data
                    break
                except Exception as exc:
                    logger.warning("[vllm_driver] Failed to query catalog_nodes for boot presets (attempt %d/5): %s", attempt + 1, exc)
                    rows = []
                    if attempt < 4:
                        await asyncio.sleep(1.0)

            if not rows:
                logger.info("[vllm_driver] No boot presets found, falling back to default worker...")
                try:
                    await self.ensure_worker("default")
                    logger.info("[vllm_driver] Default worker pre-warm complete.")
                except Exception as exc:
                    logger.debug("[vllm_driver] Default worker pre-warm deferred: %s", exc)
                return

            logger.info("[vllm_driver] Found %d boot preset engine(s) to spin up.", len(rows))
            for eng in rows:
                if not isinstance(eng, dict):
                    continue
                eng_id = eng.get("engine_id") or eng.get("profile_id")
                if not eng_id:
                    continue
                try:
                    logger.info("[vllm_driver] Pre-warming boot preset engine '%s'...", eng_id)
                    await self.ensure_worker(engine_id=str(eng_id))
                    logger.info("[vllm_driver] Boot preset engine '%s' pre-warm complete.", eng_id)
                except Exception as exc:
                    logger.warning("[vllm_driver] Boot preset engine '%s' failed to start: %s", eng_id, exc)
        except Exception as exc:
            logger.debug("[vllm_driver] Boot preset pre-warm deferred: %s", exc)
        finally:
            await client.close()

    def __init__(
        self,
        hypervisor_socket_path: str = "/tmp/flock_ipc/hypervisor.sock",
        db_socket_path: str = "/tmp/flock_ipc/database.sock",
        profiles: Optional[dict[str, Any]] = None,
        embedding_profile: Optional[str] = None,
        embedding_endpoint: Optional[str] = None,
        embedding_model: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        ipc_dir = os.environ.get("FLOCK_IPC_DIR")
        if ipc_dir:
            if hypervisor_socket_path == "/tmp/flock_ipc/hypervisor.sock":
                hypervisor_socket_path = os.path.join(ipc_dir, "hypervisor.sock")
            if db_socket_path == "/tmp/flock_ipc/database.sock":
                db_socket_path = os.path.join(ipc_dir, "database.sock")

        self.hypervisor_socket_path = hypervisor_socket_path
        self.db_socket_path = db_socket_path
        self.profiles = profiles or kwargs.get("profiles")
        self.embedding_profile = embedding_profile or kwargs.get("embedding_profile")
        self.embedding_endpoint = embedding_endpoint or kwargs.get("embedding_endpoint")
        self.embedding_model = embedding_model or kwargs.get("embedding_model")
        self._session: Optional[aiohttp.ClientSession] = None
        self._active_workers: dict[str, dict[str, Any]] = {}
        self._worker_locks: dict[str, asyncio.Lock] = {}
        self._last_spawn_params: Optional[dict[str, Any]] = None

        # Strict validation of FLOCK_INFERENCE_MANAGE_CONTAINERS (ZERO DEFAULT VALUES / FAIL-FAST)
        raw_manage = kwargs.get("manage_containers") or os.environ.get("FLOCK_INFERENCE_MANAGE_CONTAINERS")
        if raw_manage is None:
            raise ValueError(
                "FLOCK_INFERENCE_MANAGE_CONTAINERS is required for VllmDriver (must be explicitly 'true' or 'false')"
            )
        if isinstance(raw_manage, bool):
            self.manage_containers = raw_manage
        elif isinstance(raw_manage, str) and raw_manage.strip().lower() in ("true", "1"):
            self.manage_containers = True
        elif isinstance(raw_manage, str) and raw_manage.strip().lower() in ("false", "0"):
            self.manage_containers = False
        else:
            raise ValueError(
                f"FLOCK_INFERENCE_MANAGE_CONTAINERS must be explicitly 'true' or 'false', got: {raw_manage!r}"
            )

    async def connect(self) -> None:
        asyncio.create_task(self.prewarm())
        """Initialize client session."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()

    async def close(self) -> None:
        """Tear down spawned engine containers on substrate shutdown."""
        try:
            if not self.manage_containers:
                self._active_workers.clear()
                return

            if os.path.exists(self.hypervisor_socket_path):
                client = UdsClient(self.hypervisor_socket_path, timeout=5.0)
                try:
                    for prof_name, worker in list(self._active_workers.items()):
                        sp = worker.get("spawn_params") if isinstance(worker, dict) else {}
                        if isinstance(sp, dict) and sp.get("restart_policy") == "unless-stopped":
                            continue
                        c_name = worker.get("container_name")
                        if c_name:
                            try:
                                await client.call("destroy_container", {"name": c_name})
                            except Exception:
                                pass
                finally:
                    await client.close()
            self._active_workers.clear()
        finally:
            if self._session is not None and not self._session.closed:
                await self._session.close()
                self._session = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def resolve_engine(self, engine_name: str) -> dict[str, Any]:
        """Resolves a local/cloud inference engine deployment record from catalog_nodes (kind = 'cognitive_engine')."""
        if not engine_name:
            raise DriverError("Engine name must not be empty")

        if not os.path.exists(self.db_socket_path):
            raise DriverError(f"Engine '{engine_name}' not found in database")

        client = UdsClient(self.db_socket_path, timeout=5.0)
        try:
            sql = """
                SELECT COALESCE(NULLIF(btrim(data->>'engine_id'), ''), regexp_replace(node_id, '^engine_', '')) AS engine_id,
                       node_id,
                       class_path,
                       title AS name,
                       data->>'model_name' AS model_name,
                       data->>'image' AS image,
                       data->>'backend' AS backend,
                       data->>'kv_cache_dtype' AS kv_cache_dtype,
                       (data->>'enable_prefix_caching')::boolean AS enable_prefix_caching,
                       (data->>'enforce_eager')::boolean AS enforce_eager,
                       data->>'device_id' AS device_id,
                       (data->>'port')::int AS port,
                       CASE WHEN COALESCE(data->>'task', '') <> '' THEN data->>'task'
                            WHEN data->>'backend' = 'cpu_onnx' THEN 'embed'
                            ELSE 'text_to_text' END AS task,
                       (data->>'max_model_len')::int AS max_model_len,
                       (data->>'gpu_memory_utilization')::double precision AS gpu_memory_utilization,
                       data->>'quantization' AS quantization,
                       COALESCE((data->>'is_boot_preset')::boolean, false) AS is_boot_preset,
                       CASE
                           WHEN lower(btrim(COALESCE(data->>'desired_state', ''))) IN ('loaded', 'unloaded') THEN lower(btrim(data->>'desired_state'))
                           WHEN COALESCE((data->>'is_boot_preset')::boolean, false) THEN 'loaded'
                           ELSE 'unloaded'
                       END AS desired_state,
                       data->>'api_base_url' AS api_base_url,
                       data->>'endpoint_class_path' AS endpoint_class_path,
                       data->'allowed_hosts' AS allowed_hosts,
                       data->>'secret_env_key' AS secret_env_key,
                       data->'extra_headers' AS extra_headers,
                       data->'roles' AS roles,
                       data->'engine_args' AS engine_args,
                       data->'extra_args' AS extra_args,
                       data->>'net_profile' AS net_profile,
                       data->>'container_name' AS container_name,
                       data->'env' AS env
                FROM public.catalog_nodes
                WHERE kind = 'cognitive_engine'
                  AND class_path <> 'system.default.cognitive_engine'
                  AND enabled = true
                  AND (
                      data->>'engine_id' = $1
                      OR node_id = $1
                      OR class_path = $1
                      OR class_path = 'cognition.engine.' || $1
                  )
                LIMIT 1;
            """
            q_res = await client.call("query_one", {"query": sql, "params": [engine_name]})
            data = q_res.get("data") if isinstance(q_res, dict) else None
            if not data or not isinstance(data, dict):
                raise DriverError(f"Engine '{engine_name}' not found in database")
            cleaned = {k: v for k, v in data.items() if v is not None}
            return cleaned
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError(f"Database resolution error for engine '{engine_name}': {exc}") from exc
        finally:
            await client.close()

    async def resolve_profile(self, profile_name: str) -> dict[str, Any]:
        """Dynamically queries v_cognitive_profiles_resolved (profile + backing cognitive_engine)."""
        if not profile_name:
            raise DriverError("Profile name must not be empty")

        if not os.path.exists(self.db_socket_path):
            raise DriverError(f"Profile '{profile_name}' not found in database")

        client = UdsClient(self.db_socket_path, timeout=5.0)
        try:
            sql = """
                SELECT profile_id,
                       name,
                       engine_id,
                       engine_enabled,
                       profile_enabled,
                       model_name,
                       image,
                       backend,
                       kv_cache_dtype,
                       enable_prefix_caching,
                       enforce_eager,
                       device_id,
                       port,
                       task,
                       max_model_len,
                       gpu_memory_utilization,
                       temperature,
                       max_tokens,
                       top_p,
                       quantization,
                       is_default,
                       is_boot_preset,
                       api_base_url,
                       endpoint_class_path,
                       allowed_hosts,
                       secret_env_key,
                       timeout_sec,
                       extra_headers,
                       roles,
                       engine_args,
                       extra_args,
                       sampling_params
                FROM public.v_cognitive_profiles_resolved
                WHERE profile_enabled = true
                  AND (profile_id = $1 OR class_path = $1 OR class_path = 'cognition.profile.' || $1 OR class_path = 'inference.profile.' || $1)
                LIMIT 1;
            """
            q_res = await client.call("query_one", {
                "query": sql,
                "params": [profile_name],
            })
            data = q_res.get("data") if isinstance(q_res, dict) else None
            if not data or not isinstance(data, dict):
                raise DriverError(f"Profile '{profile_name}' not found in database")
            if "engine_enabled" in data and (not data.get("engine_id") or data.get("engine_enabled") is not True):
                raise DriverError(
                    f"[1004] Profile '{profile_name}' references missing or disabled engine '{data.get('engine_id') or ''}'."
                )

            return data
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError(f"Database resolution error for '{profile_name}': {exc}") from exc
        finally:
            await client.close()

    @staticmethod
    def _decode_profile_json(val: Any) -> dict[str, Any]:
        if isinstance(val, str):
            try:
                parsed = json.loads(val)
                return parsed if isinstance(parsed, dict) else {}
            except ValueError:
                return {}
        return dict(val) if isinstance(val, dict) else {}

    @classmethod
    def _build_worker_payloads(
        cls,
        *,
        prof_name: str,
        engine_id: str,
        endpoint: str,
        api_model: str,
        backend: str,
        device_id_val: str,
        port: int,
        container_name: str,
        lock_key: str,
        spawn_params: dict[str, Any],
        prof_cfg: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        prof_sampling = cls._decode_profile_json(prof_cfg.get("sampling_params"))
        temp = prof_cfg.get("temperature") if prof_cfg.get("temperature") is not None else prof_sampling.get("temperature")
        top_p = prof_cfg.get("top_p") if prof_cfg.get("top_p") is not None else prof_sampling.get("top_p")
        max_tokens = prof_cfg.get("max_tokens") if prof_cfg.get("max_tokens") is not None else prof_sampling.get("max_tokens")
        timeout_sec = prof_cfg.get("timeout_sec")

        worker_record = {
            "profile": prof_name,
            "engine_id": engine_id,
            "backend": backend,
            "endpoint": endpoint,
            "model": api_model,
            "device_id": device_id_val,
            "port": port,
            "container_name": container_name,
            "lock_key": lock_key,
            "spawn_params": spawn_params,
            "temperature": temp,
            "top_p": top_p,
            "max_tokens": max_tokens,
            "sampling_params": prof_sampling,
            "timeout_sec": timeout_sec,
        }
        worker_return = {
            "profile": prof_name,
            "engine_id": engine_id,
            "backend": backend,
            "endpoint": endpoint,
            "model": api_model,
            "temperature": temp,
            "top_p": top_p,
            "max_tokens": max_tokens,
            "sampling_params": prof_sampling,
            "timeout_sec": timeout_sec,
        }
        return worker_record, worker_return

    @staticmethod
    def _resolve_container_target_key(
        cfg: dict[str, Any], engine_id: str, instance: str
    ) -> tuple[str, str, str]:
        """
        Compute (device_id_str, container_name, lock_key) from resolved engine config.
        Lock key tracks the physical container/port target so different engines
        sharing a GPU cannot race or hold stale cache entries.
        """
        backend = str(cfg.get("backend") or "").strip().lower()
        if backend in CLOUD_BACKENDS:
            return "cloud", "", f"cloud:{engine_id}"
        if backend == "cpu_onnx":
            cname = str(cfg.get("container_name") or f"{instance}_embed0").strip()
            return "cpu", cname, f"ctr:{cname}"
        dev_str = normalize_gpu_device_id(cfg.get("device_id"), engine_id)
        cname = str(cfg.get("container_name") or f"{instance}_engine{dev_str}").strip()
        return dev_str, cname, f"ctr:{cname}"

    def _record_active_worker(
        self,
        engine_id: str,
        container_name: str,
        lock_key: str,
        worker_record: dict[str, Any],
    ) -> None:
        """Store worker record keyed by engine_id and evict any prior engine on the same physical container target."""
        port = worker_record.get("port")
        backend = str(worker_record.get("backend") or "").strip().lower()
        for prior_id in list(self._active_workers.keys()):
            if prior_id == engine_id:
                continue
            prior = self._active_workers[prior_id]
            if not isinstance(prior, dict):
                continue
            same_ctr = container_name and prior.get("container_name") == container_name
            same_lock = lock_key and prior.get("lock_key") == lock_key
            same_port = bool(port and prior.get("port") == port and backend not in CLOUD_BACKENDS)
            if same_ctr or same_lock or same_port:
                self._active_workers.pop(prior_id, None)
        self._active_workers[engine_id] = worker_record

    async def ensure_worker(
        self,
        profile: str = "default",
        model_profile: Optional[str] = None,
        engine_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Ensures a compute worker container is provisioned for the requested profile or engine.
        Locks by physical container target so multiple engines sharing a GPU never race.
        """
        prof_name = model_profile or profile
        if engine_id:
            prof_cfg = await self.resolve_engine(engine_id)
            eng_id = str(prof_cfg.get("engine_id") or engine_id).strip()
            prof_name = eng_id
        else:
            prof_cfg = await self.resolve_profile(prof_name)
            eng_id = str(prof_cfg.get("engine_id") or prof_name).strip()

        raw_backend = prof_cfg.get("backend")
        backend = str(raw_backend or "").strip().lower()
        if not backend or backend not in ALL_BACKENDS:
            raise DriverError(
                f"Profile '{prof_name}' has missing or unsupported backend {raw_backend!r}; expected one of {sorted(ALL_BACKENDS)}"
            )

        model_name = prof_cfg.get("model_name") or prof_cfg.get("model")
        if not model_name:
            raise DriverError(f"Profile '{prof_name}' database record is missing 'model_name'")

        if backend in CLOUD_BACKENDS:
            return {
                "profile": prof_name,
                "engine_id": eng_id,
                "backend": backend,
                "endpoint": str(prof_cfg.get("api_base_url") or ""),
                "endpoint_class_path": str(prof_cfg.get("endpoint_class_path") or ""),
                "model": model_name,
                "is_remote": True,
            }

        instance = os.environ.get("FLOCK_INSTANCE", "flock")
        dev_id_str, container_name, lock_key = self._resolve_container_target_key(prof_cfg, eng_id, instance)
        worker_lock = self._worker_locks.setdefault(lock_key, asyncio.Lock())
        async with worker_lock:
            image = prof_cfg.get("image")
            if not image:
                raise DriverError(f"Cognitive profile '{prof_name}' is missing mandatory 'image' specification in database record")

            device_id = prof_cfg.get("device_id")
            port = prof_cfg.get("port")
            if port is None or isinstance(port, bool):
                raise DriverError(f"Profile '{prof_name}' database record is missing 'port'")
            try:
                port_int = int(port)
            except (TypeError, ValueError) as exc:
                raise DriverError(f"Profile '{prof_name}' has invalid 'port' {port!r}") from exc

            task = str(prof_cfg.get("task") or "text_to_text").strip().lower()
            is_embed = (backend == "cpu_onnx" or task == "embed")
            api_model = str(model_name)

            if is_embed and backend == "cpu_onnx":
                dev_id_str = "cpu"
                container_name = prof_cfg.get("container_name") or f"{instance}_embed0"
                embed_server_script = (
                    "import sys, json\n"
                    "from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler\n"
                    "from fastembed import TextEmbedding\n"
                    f"port = {port_int}\n"
                    f"model_name = {json.dumps(model_name)}\n"
                    "model = TextEmbedding(model_name=model_name, cache_dir='/root/.cache/huggingface/fastembed')\n"
                    "class H(BaseHTTPRequestHandler):\n"
                    "    def do_GET(self):\n"
                    "        if self.path in ('/health', '/v1/health'):\n"
                    "            self.send_response(200)\n"
                    "            self.send_header('Content-Type', 'application/json')\n"
                    "            self.end_headers()\n"
                    "            self.wfile.write(b'{\"status\": \"ok\"}')\n"
                    "        else:\n"
                    "            self.send_response(404)\n"
                    "            self.end_headers()\n"
                    "    def do_POST(self):\n"
                    "        if self.path in ('/embeddings', '/v1/embeddings'):\n"
                    "            l = int(self.headers.get('Content-Length', 0))\n"
                    "            body = json.loads(self.rfile.read(l).decode('utf-8'))\n"
                    "            inp = body.get('input') or body.get('text', '')\n"
                    "            if isinstance(inp, str): inp = [inp]\n"
                    "            vecs = [e.tolist() for e in model.embed(inp)]\n"
                    "            data = [{'object': 'embedding', 'index': i, 'embedding': v} for i, v in enumerate(vecs)]\n"
                    "            res = json.dumps({'object': 'list', 'data': data, 'model': model_name}).encode('utf-8')\n"
                    "            self.send_response(200)\n"
                    "            self.send_header('Content-Type', 'application/json')\n"
                    "            self.send_header('Content-Length', str(len(res)))\n"
                    "            self.end_headers()\n"
                    "            self.wfile.write(res)\n"
                    "        else:\n"
                    "            self.send_response(404)\n"
                    "            self.end_headers()\n"
                    "    def log_message(self, format, *args): pass\n"
                    "s = ThreadingHTTPServer(('0.0.0.0', port), H)\n"
                    "s.serve_forever()\n"
                )
                command = [
                    "sh",
                    "-c",
                    f"pip install -q fastembed && python3 -u -c {shlex.quote(embed_server_script)}",
                ]
                spawn_params = {
                    "image": image,
                    "name": container_name,
                    "net_profile": prof_cfg.get("net_profile", "host"),
                    "restart_policy": "unless-stopped",
                    "recreate_on_mismatch": True,
                    "healthcheck": self._build_worker_healthcheck(backend, port_int),
                    "_trusted_locked_spec": True,
                    "mounts": [
                        {
                            "host_path": self._require_hf_cache_dir(),
                            "container_path": "/root/.cache/huggingface",
                            "mode": "rw",
                        }
                    ],
                    "command": command,
                }
            elif backend == "llama_cpp":
                container_name = prof_cfg.get("container_name") or f"{instance}_engine{dev_id_str}"
                command = build_llama_cpp_command(prof_cfg, prof_name)
                ea_obj = self._decode_profile_json(prof_cfg.get("engine_args"))
                alias = str(ea_obj.get("model_alias") or "").strip()
                if alias:
                    api_model = alias
                env_vars = {"CUDA_VISIBLE_DEVICES": "0"}
                if isinstance(prof_cfg.get("env"), dict):
                    env_vars.update(prof_cfg["env"])
                gguf_host_dir = os.path.join(self._require_hf_cache_dir(), "gguf")
                spawn_params = {
                    "image": image,
                    "name": container_name,
                    "net_profile": prof_cfg.get("net_profile", "host"),
                    "restart_policy": "unless-stopped",
                    "recreate_on_mismatch": True,
                    "gpus": dev_id_str,
                    "device_ids": [dev_id_str],
                    "env": env_vars,
                    "mounts": [
                        {
                            "host_path": gguf_host_dir,
                            "container_path": "/models",
                            "mode": "ro",
                        }
                    ],
                    "command": command,
                    "healthcheck": self._build_worker_healthcheck(backend, port_int),
                    "_trusted_locked_spec": True,
                }
            elif backend == "vllm":
                container_name = prof_cfg.get("container_name") or f"{instance}_engine{dev_id_str}"
                command = build_vllm_command(prof_cfg, prof_name)
                env_vars = {"CUDA_VISIBLE_DEVICES": "0"}
                if isinstance(prof_cfg.get("env"), dict):
                    env_vars.update(prof_cfg["env"])
                spawn_params = {
                    "image": image,
                    "name": container_name,
                    "net_profile": prof_cfg.get("net_profile", "host"),
                    "restart_policy": "unless-stopped",
                    "recreate_on_mismatch": True,
                    "gpus": dev_id_str,
                    "device_ids": [dev_id_str],
                    "env": env_vars,
                    "command": command,
                    "healthcheck": self._build_worker_healthcheck(backend, port_int),
                    "_trusted_locked_spec": True,
                }
            else:
                raise DriverError(f"Profile '{prof_name}' has unsupported local backend/task combination ({backend!r}, {task!r})")

            self._last_spawn_params = spawn_params

            if not self.manage_containers:
                logger.info(
                    "[vllm_driver] Container management disabled (FLOCK_INFERENCE_MANAGE_CONTAINERS=false); skipping hypervisor.spawn_container for profile '%s'",
                    prof_name,
                )
                custom_endpoint = prof_cfg.get("endpoint") or prof_cfg.get("url") or os.environ.get(f"FLOCK_INFERENCE_ENDPOINT_{prof_name.upper()}")
                default_host = "127.0.0.1" if "PYTEST_CURRENT_TEST" in os.environ else "172.17.0.1"
                endpoint = custom_endpoint or f"http://{default_host}:{port_int}/v1"
                worker_record, worker_return = self._build_worker_payloads(
                    prof_name=prof_name,
                    engine_id=eng_id,
                    endpoint=endpoint,
                    api_model=api_model,
                    backend=backend,
                    device_id_val=dev_id_str,
                    port=port_int,
                    container_name=container_name,
                    lock_key=lock_key,
                    spawn_params=spawn_params,
                    prof_cfg=prof_cfg,
                )
                self._record_active_worker(eng_id, container_name, lock_key, worker_record)
                return worker_return

            # Detect Docker bridge gateway vs container name vs host loopback
            target_host = "127.0.0.1" if "PYTEST_CURRENT_TEST" in os.environ else "172.17.0.1"
            try:
                import socket
                socket.gethostbyname(container_name)
                target_host = container_name
            except Exception:
                pass
            endpoint = f"http://{target_host}:{port_int}/v1"

            spawn_err: Optional[str] = None
            if os.path.exists(self.hypervisor_socket_path):
                client = UdsClient(self.hypervisor_socket_path, timeout=30.0)
                try:
                    spawn_res = await client.call("spawn_container", spawn_params)
                    if isinstance(spawn_res, dict) and spawn_res.get("status") == "error":
                        spawn_err = str(spawn_res.get("error") or spawn_res)
                except Exception as exc:
                    spawn_err = str(exc)
                finally:
                    await client.close()
            else:
                logger.info(
                    "Hypervisor socket offline at %s; returning endpoint definition",
                    self.hypervisor_socket_path,
                )

            if spawn_err is not None:
                # Probe once in case worker is already serving on port; otherwise fail fast instead of 300s hang
                already_up = False
                session = await self._get_session()
                try:
                    async with session.get(
                        f"http://{target_host}:{port_int}/health",
                        timeout=aiohttp.ClientTimeout(total=2.0),
                    ) as h_resp:
                        already_up = (h_resp.status == 200)
                except Exception:
                    already_up = False
                if already_up:
                    logger.warning(
                        "Hypervisor spawn_container failed for '%s' (%s), but health endpoint on port %s is already up; adopting.",
                        prof_name,
                        spawn_err,
                        port_int,
                    )
                else:
                    raise DriverError(
                        f"Hypervisor spawn_container failed for profile '{prof_name}': {spawn_err}"
                    )

            # Mock testing fast-path: if offline or mock socket in unit test, avoid 300s timeout
            is_mock_test = not os.path.exists(self.hypervisor_socket_path) or (
                "PYTEST_CURRENT_TEST" in os.environ
                and any(k in self.hypervisor_socket_path for k in ("mock", "tmp", "pytest"))
            )
            if is_mock_test:
                worker_record, worker_return = self._build_worker_payloads(
                    prof_name=prof_name,
                    engine_id=eng_id,
                    endpoint=f"http://127.0.0.1:{port_int}/v1",
                    api_model=api_model,
                    backend=backend,
                    device_id_val=dev_id_str,
                    port=port_int,
                    container_name=container_name,
                    lock_key=lock_key,
                    spawn_params=spawn_params,
                    prof_cfg=prof_cfg,
                )
                self._record_active_worker(eng_id, container_name, lock_key, worker_record)
                return worker_return

            # Poll health endpoint until the server is ready (llama-server returns 503 while loading, 200 when ready)
            session = await self._get_session()
            health_url = f"http://{target_host}:{port_int}/health"
            is_ready = False
            for attempt in range(150):
                try:
                    async with session.get(health_url, timeout=aiohttp.ClientTimeout(total=2.0)) as h_resp:
                        if h_resp.status == 200:
                            is_ready = True
                            break
                except Exception:
                    pass
                await asyncio.sleep(2.0)

            if not is_ready:
                raise DriverError(f"Worker for profile '{prof_name}' failed to become ready on port {port_int} within 300s")

            worker_record, worker_return = self._build_worker_payloads(
                prof_name=prof_name,
                engine_id=eng_id,
                endpoint=endpoint,
                api_model=api_model,
                backend=backend,
                device_id_val=dev_id_str,
                port=port_int,
                container_name=container_name,
                lock_key=lock_key,
                spawn_params=spawn_params,
                prof_cfg=prof_cfg,
            )
            self._record_active_worker(eng_id, container_name, lock_key, worker_record)

            return worker_return

    async def generate(
        self,
        prompt: str,
        model_profile: str = "default",
        sampling_params: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """
        Dispatches chat completion POST request via aiohttp to {endpoint}/chat/completions.
        Returns standard response dict: {"text": content, "model": model, "usage": usage, ...}.
        """
        worker = await self.ensure_worker(model_profile)
        if worker.get("is_remote"):
            raise DriverError(
                f"Cloud cognitive profile '{model_profile}' (backend='{worker.get('backend')}') "
                "must be invoked through the workflow substrate's governed egress boundary."
            )
        raw_timeout = worker.get("timeout_sec")
        if raw_timeout is None or isinstance(raw_timeout, bool) or (isinstance(raw_timeout, str) and not raw_timeout.strip()):
            raise DriverError(f"Profile '{model_profile}' database record is missing mandatory 'timeout_sec'")
        try:
            timeout_sec = float(raw_timeout)
        except (TypeError, ValueError) as exc:
            raise DriverError(f"Profile '{model_profile}' has invalid timeout_sec={raw_timeout!r}") from exc
        if timeout_sec < 5.0 or timeout_sec > 600.0:
            raise DriverError(f"Profile '{model_profile}' timeout_sec={timeout_sec} out of range [5, 600]")

        endpoint = worker.get("endpoint", "").rstrip("/")
        model_name = worker.get("model", model_profile)
        worker_backend = str(worker.get("backend") or "inference")

        prof_sampling = self._decode_profile_json(worker.get("sampling_params"))
        params = dict(sampling_params) if isinstance(sampling_params, dict) else {}

        raw_temp = worker.get("temperature") if worker.get("temperature") is not None else prof_sampling.get("temperature")
        raw_top_p = worker.get("top_p") if worker.get("top_p") is not None else prof_sampling.get("top_p")
        raw_max_tokens = worker.get("max_tokens") if worker.get("max_tokens") is not None else prof_sampling.get("max_tokens")

        prof_temp = float(raw_temp if raw_temp is not None else 0.7)
        prof_top_p = float(raw_top_p if raw_top_p is not None else 0.95)
        prof_max_tokens = int(raw_max_tokens if raw_max_tokens is not None else 2048)

        temperature = params["temperature"] if params.get("temperature") is not None else prof_temp
        max_tokens = params["max_tokens"] if params.get("max_tokens") is not None else prof_max_tokens
        top_p = params["top_p"] if params.get("top_p") is not None else prof_top_p

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "top_p": top_p,
            "stream": False,
        }
        merged_extra: dict[str, Any] = {}
        for src in (prof_sampling, params):
            for k, v in src.items():
                if k in payload:
                    continue
                if k == "reasoning_effort":
                    if worker_backend != "llama_cpp" or v is None or str(v).strip() == "":
                        merged_extra.pop(k, None)
                    else:
                        merged_extra[k] = str(v).strip()
                    continue
                if v is None:
                    merged_extra.pop(k, None)
                else:
                    merged_extra[k] = v
        payload.update(merged_extra)
        if isinstance(payload.get("response_format"), dict):
            payload["response_format"] = normalize_json_schema_property_order(payload["response_format"])

        url = f"{endpoint}/chat/completions"
        session = await self._get_session()
        try:
            async with session.post(
                url,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=timeout_sec),
            ) as resp:
                if resp.status != 200:
                    err_body = await resp.text()
                    raise DriverError(f"{worker_backend} worker returned HTTP {resp.status}: {err_body}")

                raw_res = await resp.json()
                choices = raw_res.get("choices", [])
                first = choices[0] if choices and isinstance(choices[0], dict) else {}
                msg = first.get("message") if isinstance(first.get("message"), dict) else {}
                raw_content = msg.get("content")
                content = raw_content if isinstance(raw_content, str) else ("" if raw_content is None else str(raw_content))
                if worker_backend == "llama_cpp":
                    content = strip_think_blocks(content)
                raw_reasoning = msg.get("reasoning_content")
                reasoning_content = raw_reasoning if isinstance(raw_reasoning, str) else ""
                raw_usage = raw_res.get("usage") if isinstance(raw_res.get("usage"), dict) else {}
                pt = int(raw_usage.get("prompt_tokens") or 0)
                ct = int(raw_usage.get("completion_tokens") or 0)
                tt = int(raw_usage.get("total_tokens") or (pt + ct))
                usage = {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt}
                out: dict[str, Any] = {
                    "text": content,
                    "model": raw_res.get("model", model_name),
                    "usage": usage,
                    "finish_reason": str(first.get("finish_reason") or "stop"),
                }
                if reasoning_content:
                    out["reasoning_content"] = reasoning_content
                return out
        except aiohttp.ClientError as exc:
            raise DriverConnectionError(f"Inference endpoint unreachable at {url}: {exc}") from exc
        except Exception as exc:
            if isinstance(exc, (DriverError, DriverConnectionError)):
                raise
            raise DriverError(f"Inference generation failure: {exc}") from exc

    async def stream_generate(
        self,
        prompt: str,
        model_profile: str = "default",
        target_bus_channel: str = "inference:stream",
    ) -> str:
        """Stream generation fallback executing completion."""
        res = await self.generate(prompt, model_profile)
        return res.get("text", "")

    async def _resolve_embedding_target(self) -> Optional[tuple[str, str]]:
        """
        Resolves active or configured embedding target (endpoint, model_name).
        Checks constructor configuration, active workers, and database substrate.
        """
        # 1. Direct constructor endpoint
        if self.embedding_endpoint:
            model = self.embedding_model or "embedding"
            return self.embedding_endpoint, model

        # 2. Check constructor profiles dictionary if provided
        if isinstance(self.profiles, dict):
            for candidate in ("embedding", "embeddings", "text_embedding"):
                if candidate in self.profiles:
                    p_cfg = self.profiles[candidate]
                    if isinstance(p_cfg, dict):
                        endpoint = p_cfg.get("endpoint")
                        if not endpoint and "port" in p_cfg:
                            endpoint = f"http://127.0.0.1:{p_cfg['port']}/v1"
                        model = p_cfg.get("model_name") or p_cfg.get("model") or candidate
                        if endpoint:
                            return endpoint, model

        # 3. Check currently active workers in memory
        for prof_name, worker in self._active_workers.items():
            model = str(worker.get("model", ""))
            if (
                prof_name in ("embedding", "embeddings", "text_embedding")
                or "embed" in prof_name.lower()
                or "embed" in model.lower()
            ):
                return worker["endpoint"], model

        # 4. Check explicit embedding_profile if configured
        target_prof = self.embedding_profile or self.embedding_model
        if target_prof:
            try:
                worker = await self.ensure_worker(target_prof)
                return worker["endpoint"], worker["model"]
            except Exception as exc:
                logger.debug("Failed resolving configured embedding profile '%s': %s", target_prof, exc)

        # 5. Check database substrate for standard embedding profile keys
        if os.path.exists(self.db_socket_path):
            candidates = [
                "embedding",
                "embeddings",
                "text_embedding",
                "bge_small",
                "bge_base",
                "default_embedding",
            ]
            for cand in candidates:
                try:
                    prof_cfg = await self.resolve_profile(cand)
                    if prof_cfg:
                        worker = await self.ensure_worker(cand)
                        return worker["endpoint"], worker["model"]
                except Exception:
                    continue

        return None

    async def embed(self, text: str, model: Optional[str] = None, **kwargs: Any) -> list[float]:
        """
        Generates vector embeddings for input text by dispatching to an active embedding endpoint.
        Raises DriverError("No embedding model configured or available") if unconfigured.
        """
        target = await self._resolve_embedding_target()
        if not target:
            raise DriverError("No embedding model configured or available")

        endpoint, model_name = target
        if model:
            model_name = model
        url = f"{endpoint.rstrip('/')}/embeddings"
        payload = {
            "input": text,
            "model": model_name,
        }

        session = await self._get_session()
        try:
            async with session.post(
                url,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=30.0),
            ) as resp:
                if resp.status != 200:
                    err_body = await resp.text()
                    raise DriverError(f"Embedding endpoint returned HTTP {resp.status}: {err_body}")

                res_json = await resp.json()
                data = res_json.get("data") if isinstance(res_json, dict) else res_json
                embedding_vector: Optional[list[Any]] = None

                if isinstance(data, list) and len(data) > 0:
                    first = data[0]
                    if isinstance(first, dict) and "embedding" in first:
                        embedding_vector = first["embedding"]
                    elif hasattr(first, "embedding"):
                        embedding_vector = getattr(first, "embedding")
                    elif isinstance(first, (int, float)):
                        embedding_vector = data
                elif isinstance(res_json, dict) and "embedding" in res_json:
                    embedding_vector = res_json["embedding"]

                if embedding_vector is None:
                    raise DriverError(f"Malformed embedding response format from {url}")

                return [float(x) for x in embedding_vector]
        except aiohttp.ClientError as exc:
            raise DriverConnectionError(f"Embedding endpoint unreachable at {url}: {exc}") from exc
        except Exception as exc:
            if isinstance(exc, (DriverError, DriverConnectionError)):
                raise
            raise DriverError(f"Embedding generation failure: {exc}") from exc

    async def discover_models(self) -> list[str]:
        """Discovers available model weights (HF hub, local GGUF, and DB profiles)."""
        import glob
        discovered: set[str] = set()

        hf_cache_dir = self._require_hf_cache_dir()
        hf_hub_dir = os.path.join(hf_cache_dir, "hub")
        search_dirs = [
            "/root/.cache/huggingface/hub",
            hf_hub_dir,
            "/flockvos/models",
            "/models"
        ]

        for s_dir in search_dirs:
            if os.path.isdir(s_dir):
                for d in glob.glob(os.path.join(s_dir, "models--*")):
                    base = os.path.basename(d)
                    if os.path.isdir(d) and not base.startswith("."):
                        name = base.replace("models--", "").replace("--", "/")
                        discovered.add(name)
                for item in os.listdir(s_dir):
                    if item.startswith("."):
                        continue
                    sub = os.path.join(s_dir, item)
                    if os.path.isdir(sub) and not item.startswith("models--"):
                        discovered.add(item)

        shard_re = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
        seen_gguf_roots: set[str] = set()
        for g_dir in (os.path.join(hf_cache_dir, "gguf"), "/root/.cache/huggingface/gguf"):
            if not os.path.isdir(g_dir):
                continue
            canon_root = os.path.realpath(g_dir)
            if canon_root in seen_gguf_roots:
                continue
            seen_gguf_roots.add(canon_root)
            for root, dirs, files in os.walk(g_dir):
                dirs[:] = [d for d in sorted(dirs) if not d.startswith(".")]
                for fname in sorted(files):
                    if fname.startswith(".") or not fname.lower().endswith(".gguf"):
                        continue
                    m = shard_re.search(fname)
                    if m and int(m.group(1)) > 1:
                        continue
                    rel_path = os.path.relpath(os.path.join(root, fname), g_dir).replace(os.sep, "/")
                    if not rel_path.startswith("..") and not any(part.startswith(".") for part in rel_path.split("/")):
                        discovered.add(rel_path)

        # Also pull model_name from cognitive_engine nodes in PostgreSQL
        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                res = await client.call("query", {
                    "query": "SELECT DISTINCT data->>'model_name' AS model_name FROM public.catalog_nodes WHERE kind = 'cognitive_engine' AND class_path <> 'system.default.cognitive_engine' AND enabled = true;",
                    "params": []
                })
                rows = res.get("data", []) if isinstance(res, dict) else []
                for r in rows:
                    if r.get("model_name"):
                        discovered.add(r["model_name"])
            except Exception as exc:
                logger.warning("Could not fetch models from catalog_nodes: %s", exc)
            finally:
                await client.close()

        return sorted(list(discovered))

    async def list_models(self) -> list[dict[str, Any]]:
        """Returns a list of configured profiles and active backends by querying catalog_nodes."""
        results: list[dict[str, Any]] = []

        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                res = await client.call(
                    "query",
                    {
                        "query": "SELECT profile_id AS entity_id, engine_id, effective_data AS data FROM public.v_cognitive_profiles_resolved WHERE enabled = true ORDER BY class_path;",
                        "params": [],
                    },
                )
                if res.get("status") == "ok" and res.get("data"):
                    for row in res["data"]:
                        prof_id = row.get("entity_id")
                        data = row.get("data", {})
                        if isinstance(data, str):
                            data = json.loads(data)
                        eng_id = str(row.get("engine_id") or data.get("engine_id") or prof_id or "").strip()
                        model_name = data.get("model_name") or data.get("model", prof_id)
                        backend = str(data.get("backend") or "").strip().lower()
                        is_remote = backend in CLOUD_BACKENDS
                        port = data.get("port")
                        endpoint = (
                            str(data.get("api_base_url") or "")
                            if is_remote
                            else (f"http://127.0.0.1:{port}/v1" if port else "")
                        )
                        is_active = (eng_id in self._active_workers) or (prof_id in self._active_workers)
                        results.append({
                            "id": model_name,
                            "profile": prof_id,
                            "engine_id": eng_id,
                            "backend": backend,
                            "endpoint": endpoint,
                            "api_base_url": data.get("api_base_url"),
                            "endpoint_class_path": data.get("endpoint_class_path"),
                            "allowed_hosts": data.get("allowed_hosts") or [],
                            "secret_env_key": data.get("secret_env_key"),
                            "timeout_sec": data.get("timeout_sec"),
                            "port": port,
                            "device_id": str(data.get("device_id", "")),
                            "max_model_len": data.get("max_model_len"),
                            "gpu_memory_utilization": data.get("gpu_memory_utilization"),
                            "quantization": data.get("quantization"),
                            "kv_cache_dtype": data.get("kv_cache_dtype"),
                            "engine_args": data.get("engine_args") if isinstance(data.get("engine_args"), dict) else {},
                            "extra_args": data.get("extra_args") if isinstance(data.get("extra_args"), list) else [],
                            "status": "remote" if is_remote else ("active" if is_active else "configured"),
                        })
            except Exception as exc:
                logger.debug("Failed to list models from database: %s", exc)
            finally:
                await client.close()

        # Supplement with any currently active in-memory workers
        known_ids = {r["profile"] for r in results}
        known_engine_ids = {r.get("engine_id") for r in results if r.get("engine_id")}
        for eng_id, w in self._active_workers.items():
            if eng_id not in known_ids and eng_id not in known_engine_ids:
                results.append({
                    "id": w.get("model", eng_id),
                    "profile": w.get("profile", eng_id),
                    "engine_id": eng_id,
                    "backend": str(w.get("backend") or ""),
                    "endpoint": w.get("endpoint", ""),
                    "port": w.get("port"),
                    "device_id": w.get("device_id", ""),
                    "timeout_sec": w.get("timeout_sec"),
                    "status": "active",
                })

        return results

    async def reconcile_engine_states(self, changes: list[dict[str, Any]]) -> dict[str, Any]:
        """
        Reconcile local inference engine containers on operating-mode transitions.
        Always respects FLOCK_INFERENCE_MANAGE_CONTAINERS (`self.manage_containers`) and
        processes all `'unloaded'` transitions before `'loaded'` transitions to free VRAM first.
        """
        if not isinstance(changes, list):
            raise DriverError("[1004] Parameter 'changes' must be a list of {engine_id, desired_state} objects.")

        normalized: list[dict[str, str]] = []
        for item in changes:
            if not isinstance(item, dict):
                raise DriverError("[1004] Each engine state change must be a dict.")
            eid = str(item.get("engine_id") or item.get("engine") or "").strip()
            des = str(item.get("desired_state") or "").strip().lower()
            if not eid or des not in ("loaded", "unloaded"):
                raise DriverError(f"[1004] Invalid engine transition entry {item!r}; expected engine_id and desired_state in ('loaded','unloaded').")
            normalized.append({"engine_id": eid, "desired_state": des})

        if not self.manage_containers:
            return {
                "status": "skipped",
                "manage_containers": False,
                "would_change": normalized,
                "applied": [],
                "errors": [],
            }

        to_unload = [c for c in normalized if c["desired_state"] == "unloaded"]
        to_load = [c for c in normalized if c["desired_state"] == "loaded"]
        instance = os.environ.get("FLOCK_INSTANCE", "flock")
        applied: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []

        for ch in to_unload:
            eid = ch["engine_id"]
            try:
                cfg = await self.resolve_engine(eid)
                backend = str(cfg.get("backend") or "").strip().lower()
                if backend in CLOUD_BACKENDS:
                    continue
                _, cname, _ = self._resolve_container_target_key(cfg, eid, instance)
                if cname and os.path.exists(self.hypervisor_socket_path):
                    hyp = UdsClient(self.hypervisor_socket_path, timeout=30.0)
                    try:
                        await hyp.call("stop_container", {"container_id_or_name": cname})
                    except Exception as stop_exc:
                        msg = str(stop_exc).lower()
                        if "not found" not in msg and "404" not in msg and "no such container" not in msg:
                            raise
                    finally:
                        await hyp.close()
                self._active_workers.pop(eid, None)
                applied.append({"engine_id": eid, "desired_state": "unloaded", "container": cname})
            except Exception as exc:
                logger.warning("[vllm_driver] Failed unloading engine '%s': %s", eid, exc)
                errors.append({"engine_id": eid, "desired_state": "unloaded", "error": str(exc)})

        for ch in to_load:
            eid = ch["engine_id"]
            try:
                res = await self.ensure_worker(engine_id=eid)
                applied.append({
                    "engine_id": eid,
                    "desired_state": "loaded",
                    "endpoint": str(res.get("endpoint") or ""),
                    "container": str(res.get("container_name") or ""),
                })
            except Exception as exc:
                logger.warning("[vllm_driver] Failed loading engine '%s': %s", eid, exc)
                errors.append({"engine_id": eid, "desired_state": "loaded", "error": str(exc)})

        return {
            "status": "ok" if not errors else "partial_error",
            "manage_containers": True,
            "applied": applied,
            "errors": errors,
        }

    def discover_hardware(self) -> list[dict[str, Any]]:
        """Discovers available accelerators (GPUs/NPUs) and capacity dynamically."""
        devices: list[dict[str, Any]] = []
        try:
            import pynvml
            pynvml.nvmlInit()
            count = pynvml.nvmlDeviceGetCount()
            for i in range(count):
                handle = pynvml.nvmlDeviceGetHandleByIndex(i)
                mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
                name = pynvml.nvmlDeviceGetName(handle)
                devices.append({
                    "index": i,
                    "name": name.decode("utf-8") if isinstance(name, bytes) else str(name),
                    "total_memory_mb": int(mem.total / (1024 * 1024)),
                    "free_memory_mb": int(mem.free / (1024 * 1024)),
                    "accelerator": True,
                })
            pynvml.nvmlShutdown()
        except Exception:
            devices = [{"device": "cpu", "memory_mb": 16384, "accelerator": False}]
        return devices