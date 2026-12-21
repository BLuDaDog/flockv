# SPDX-License-Identifier: Apache-2.0
"""Production Docker socket driver for FlockV OS Hypervisor Substrate."""

from __future__ import annotations

import asyncio
import time
import json
import logging
import os
import posixpath
import re
import shlex
import urllib.parse
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import aiohttp

from sdk.exceptions import DriverConnectionError, DriverError, InvalidParamsError
from sdk.interfaces.hypervisor import AbstractHypervisorDriver
from substrate.hypervisor.drivers.monitors import (
    MonitorManager,
    execute_tcp_send,
    resolve_docker_host_gateway,
)

logger = logging.getLogger("flock.substrate.hypervisor.docker")


def _coerce_bool(val: Any, default: bool = False) -> bool:
    """Coerces booleans, numbers, and Jinja-rendered flag strings into a bool."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        normalized = val.strip().lower()
        if normalized in ("", "0", "false", "no", "n", "off"):
            return False
        if normalized in ("1", "true", "yes", "y", "on"):
            return True
    return bool(val)


class DockerDriver(AbstractHypervisorDriver):
    """Interacts directly with Docker Engine via /var/run/docker.sock."""

    NON_RPC_METHODS = frozenset({
        "format_container_name",
        "is_owned_by_instance",
        "resolve_container_target",
        "ensure_image",
    })

    def __init__(self, socket_path: Optional[str] = None, bus_driver: Optional[Any] = None, **kwargs: Any) -> None:
        self.socket_path = socket_path or os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
        self._session: Optional[aiohttp.ClientSession] = None
        self._last_cpu_times: Optional[tuple[int, int]] = None
        self._spawn_locks: dict[str, asyncio.Lock] = {}

        bus_arg = bus_driver or kwargs.get("bus") or kwargs.get("bus_driver")
        state_url = kwargs.get("state_url") or os.environ.get("FLOCK_STATE_URL")
        if not state_url:
            raise ValueError("FLOCK_STATE_URL is required for DockerDriver (via config kwargs or FLOCK_STATE_URL environment variable)")

        # Resolve concrete bus driver with publish capability
        if isinstance(bus_arg, str):
            try:
                from sdk.bootstrap import load_driver
                resolved = load_driver(bus_arg, url=state_url)
                self.bus = getattr(resolved, "bus", resolved)
            except Exception:
                from substrate.ekv.drivers.redis_bus_driver import RedisBusDriver
                self.bus = RedisBusDriver(url=state_url)
        elif bus_arg is not None:
            self.bus = getattr(bus_arg, "bus", bus_arg)
        else:
            try:
                from substrate.ekv.drivers.composite_ekv_driver import CompositeEkvDriver
                comp = CompositeEkvDriver(url=state_url)
                self.bus = comp.bus
            except Exception:
                from substrate.ekv.drivers.redis_bus_driver import RedisBusDriver
                self.bus = RedisBusDriver(url=state_url)

        if not hasattr(self.bus, "publish"):
            logger.error("Hypervisor DockerDriver initialized without a valid bus driver! bus=%s", self.bus)
        else:
            logger.info("Hypervisor DockerDriver bus initialized successfully.")

        self._monitors = MonitorManager(
            bus_getter=lambda: getattr(self, "bus", None),
            container_state_checker=self._is_container_running,
            container_log_streamer=self._stream_container_logs,
        )

    async def _publish_lifecycle(self, action: str, payload: dict[str, Any]) -> None:
        if not self.bus or not hasattr(self.bus, "publish"):
            return
        channel = f"hypervisor:lifecycle:{action}"
        data = {
            "action": action,
            "timestamp": time.time() if "time" in globals() else asyncio.get_event_loop().time(),
            **payload
        }
        try:
            pub_fn = getattr(self.bus, "publish")
            if asyncio.iscoroutinefunction(pub_fn):
                await pub_fn(channel, json.dumps(data))
            else:
                pub_fn(channel, json.dumps(data))
            logger.info("Published hypervisor lifecycle event to %s: %s", channel, data.get("name") or data.get("container_id"))
        except Exception as exc:
            logger.error("Failed publishing lifecycle event to %s: %s", channel, exc)

    def format_container_name(self, name: str) -> str:
        """
        Formats container name according to FlockV OS sovereign and child naming conventions:
        - Sovereign substrates: {instance}_{substrate} (e.g., flock_database, flock_inference)
        - Child/Worker containers: {instance}_{requested}{N} (e.g., flock_engine0, flock_worker0)
        """
        instance = os.environ.get("FLOCK_INSTANCE")
        if not instance:
            raise ValueError("FLOCK_INSTANCE environment variable is required for format_container_name")
        clean_name = name.lstrip("/")
        prefix = f"{instance}_"
        if clean_name.startswith(prefix):
            return clean_name
        return f"{prefix}{clean_name}"

    @staticmethod
    def _require_instance(context: str) -> str:
        """Returns FLOCK_INSTANCE or raises (zero-default fail-fast)."""
        instance = os.environ.get("FLOCK_INSTANCE")
        if not instance:
            raise ValueError(f"FLOCK_INSTANCE environment variable is required for {context}")
        return instance

    @staticmethod
    def is_owned_by_instance(name: str, labels: Optional[dict[str, Any]], instance: str) -> bool:
        """
        Instance ownership predicate shared by list_containers and resolve_container_target.
        An explicit `flock.instance` label always wins; otherwise the `{instance}_` name prefix decides.
        """
        label_inst = (labels or {}).get("flock.instance")
        if label_inst is not None:
            return label_inst == instance
        return name.lstrip("/").startswith(f"{instance}_")

    async def resolve_container_target(self, container_id_or_name: str) -> str:
        """
        Resolves a target identifier to either a raw hex container ID or formatted container name.
        Raw hex IDs are inspected and rejected unless the container belongs to FLOCK_INSTANCE.
        """
        clean = container_id_or_name.lstrip("/")
        if len(clean) >= 12 and all(c in "0123456789abcdefABCDEF" for c in clean):
            instance = self._require_instance("resolve_container_target")
            status, data = await self._http_request("GET", f"/containers/{clean}/json")
            if status != 200 or not isinstance(data, dict):
                raise DriverError(f"Container '{clean}' not found (HTTP {status})")
            c_name = str(data.get("Name") or "")
            c_labels = (data.get("Config") or {}).get("Labels") or {}
            if not self.is_owned_by_instance(c_name, c_labels, instance):
                raise DriverError(
                    f"Container '{clean}' ({c_name.lstrip('/')}) does not belong to instance '{instance}'; refusing operation"
                )
            return clean
        return self.format_container_name(clean)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = aiohttp.UnixConnector(path=self.socket_path)
            self._session = aiohttp.ClientSession(
                connector=connector,
                headers={"User-Agent": "FlockV-Hypervisor/1.0"},
            )
        return self._session

    async def connect(self) -> None:
        """Verifies connectivity to the Docker socket."""
        if not os.path.exists(self.socket_path):
            raise DriverConnectionError(f"Docker daemon socket not found at {self.socket_path}")

        session = await self._get_session()
        try:
            async with session.get("http://localhost/_ping", timeout=aiohttp.ClientTimeout(total=5.0)) as resp:
                if resp.status != 200:
                    raise DriverConnectionError(f"Docker ping returned HTTP {resp.status}")
        except Exception as exc:
            raise DriverConnectionError(f"Failed to connect to Docker socket at {self.socket_path}: {exc}") from exc

    async def close(self) -> None:
        """Stops all active monitors and closes HTTP/bus sessions."""
        if getattr(self, "_monitors", None) is not None:
            await self._monitors.close_all()
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None
        if getattr(self, "bus", None) is not None and hasattr(self.bus, "close"):
            try:
                close_fn = self.bus.close
                if asyncio.iscoroutinefunction(close_fn):
                    await close_fn()
                else:
                    close_fn()
            except Exception as exc:
                logger.warning("Failed closing hypervisor bus client: %s", exc)

    async def _http_request(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        query_params: Optional[dict[str, Any]] = None,
        binary: bool = False,
    ) -> tuple[int, Any]:
        """Performs an HTTP request against Docker Engine API via Unix Domain Socket."""
        if not os.path.exists(self.socket_path):
            raise DriverConnectionError(f"Docker daemon socket not found at {self.socket_path}")

        session = await self._get_session()
        url = f"http://localhost{path}"
        try:
            async with session.request(method, url, json=body, params=query_params) as resp:
                status = resp.status
                if binary:
                    resp_data = await resp.read()
                    return status, resp_data
                try:
                    resp_data = await resp.json()
                except Exception:
                    resp_data = await resp.text()
                return status, resp_data
        except aiohttp.ClientConnectorError as exc:
            raise DriverConnectionError(f"Failed to connect to Docker socket at {self.socket_path}: {exc}") from exc
        except Exception as exc:
            raise DriverError(f"Docker HTTP request failed: {exc}") from exc

    @staticmethod
    def _normalize_restart_policy(restart_policy: Any) -> Optional[dict[str, Any]]:
        """Validates and normalizes an optional Docker RestartPolicy."""
        if restart_policy is None or restart_policy == "":
            return None
        allowed = ("no", "always", "unless-stopped", "on-failure")
        if isinstance(restart_policy, str):
            name = restart_policy.strip().lower()
            if name not in allowed:
                raise InvalidParamsError(
                    f"[1004] Invalid restart_policy {restart_policy!r}; expected one of {allowed}."
                )
            return {"Name": name}
        if isinstance(restart_policy, dict):
            name = str(restart_policy.get("Name") or restart_policy.get("name") or "").strip().lower()
            if name not in allowed:
                raise InvalidParamsError(
                    f"[1004] Invalid restart_policy Name {name!r}; expected one of {allowed}."
                )
            norm: dict[str, Any] = {"Name": name}
            if "MaximumRetryCount" in restart_policy or "maximum_retry_count" in restart_policy:
                raw_cnt = restart_policy.get("MaximumRetryCount", restart_policy.get("maximum_retry_count"))
                try:
                    cnt = int(raw_cnt)
                except (TypeError, ValueError) as exc:
                    raise InvalidParamsError(f"[1004] Invalid MaximumRetryCount {raw_cnt!r}.") from exc
                if cnt < 0:
                    raise InvalidParamsError(f"[1004] MaximumRetryCount must be >= 0, got {cnt}.")
                norm["MaximumRetryCount"] = cnt
            return norm
        raise InvalidParamsError(f"[1004] Invalid restart_policy type {type(restart_policy).__name__}.")

    @staticmethod
    def _normalize_bind_specs(
        raw_binds: Any,
        raw_mounts: Any = None,
    ) -> set[tuple[str, str, str]]:
        """Normalize Docker Binds / Mounts entries into canonical (src, dst, mode) tuples."""
        normalized: set[tuple[str, str, str]] = set()
        if isinstance(raw_binds, (list, tuple)):
            for b in raw_binds:
                parts = str(b or "").split(":", 2)
                if len(parts) < 2 or not parts[0] or not parts[1]:
                    continue
                src = os.path.normpath(parts[0])
                dst = posixpath.normpath(parts[1])
                mode = (parts[2].strip().lower() if len(parts) == 3 and parts[2].strip() else "rw")
                normalized.add((src, dst, mode))
        if not normalized and isinstance(raw_mounts, (list, tuple)):
            for m in raw_mounts:
                if not isinstance(m, dict):
                    continue
                m_type = str(m.get("Type") or m.get("type") or "bind").strip().lower()
                if m_type != "bind":
                    continue
                src = str(m.get("Source") or m.get("source") or "").strip()
                dst = str(m.get("Destination") or m.get("Target") or m.get("target") or "").strip()
                if not src or not dst:
                    continue
                raw_mode = str(m.get("Mode") or m.get("mode") or "").strip().lower()
                if raw_mode in ("ro", "rw"):
                    mode = raw_mode
                elif m.get("ReadOnly") is True or m.get("RW") is False:
                    mode = "ro"
                else:
                    mode = "rw"
                normalized.add((os.path.normpath(src), posixpath.normpath(dst), mode))
        return normalized

    @staticmethod
    def _normalize_healthcheck(raw_hc: Any) -> Optional[dict[str, Any]]:
        """Validate and normalize an optional Docker container Healthcheck config."""
        if raw_hc is None:
            return None
        if not isinstance(raw_hc, dict):
            raise InvalidParamsError(f"[1004] Invalid healthcheck type {type(raw_hc).__name__}; expected object.")
        raw_test = raw_hc.get("Test") if "Test" in raw_hc else raw_hc.get("test")
        if not isinstance(raw_test, (list, tuple)) or len(raw_test) == 0:
            raise InvalidParamsError("[1004] healthcheck requires non-empty Test command list.")
        test_list = [str(part) for part in raw_test]
        if test_list[0] not in ("NONE", "CMD", "CMD-SHELL"):
            raise InvalidParamsError(
                f"[1004] healthcheck Test[0] must be NONE, CMD, or CMD-SHELL, got {test_list[0]!r}."
            )
        if test_list[0] in ("CMD", "CMD-SHELL") and (len(test_list) < 2 or not any(x.strip() for x in test_list[1:])):
            raise InvalidParamsError("[1004] healthcheck Test command arguments cannot be empty.")

        norm: dict[str, Any] = {"Test": test_list}
        for camel_k, snake_k in (("Interval", "interval"), ("Timeout", "timeout"), ("StartPeriod", "start_period")):
            if camel_k in raw_hc or snake_k in raw_hc:
                v = raw_hc.get(camel_k, raw_hc.get(snake_k))
                if v is not None:
                    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                        raise InvalidParamsError(
                            f"[1004] healthcheck {camel_k} must be a positive integer nanosecond duration, got {v!r}."
                        )
                    norm[camel_k] = v
        if "Retries" in raw_hc or "retries" in raw_hc:
            r = raw_hc.get("Retries", raw_hc.get("retries"))
            if r is not None:
                if isinstance(r, bool) or not isinstance(r, int) or r < 0:
                    raise InvalidParamsError(
                        f"[1004] healthcheck Retries must be a non-negative integer, got {r!r}."
                    )
                norm["Retries"] = r
        return norm

    @classmethod
    def _existing_container_matches_spec(
        cls,
        inspect_data: dict[str, Any],
        image: str,
        cmd_list: Optional[list[str]],
        net_profile: str,
        binds: list[str],
        device_requests: list[dict[str, Any]],
        port_bindings: Optional[dict[str, Any]] = None,
        healthcheck: Optional[dict[str, Any]] = None,
    ) -> bool:
        """Returns True when an existing container inspect payload includes Config/HostConfig matching the target spec."""
        cfg = inspect_data.get("Config")
        hcfg = inspect_data.get("HostConfig")
        if not isinstance(cfg, dict) or not isinstance(hcfg, dict):
            return False
        if str(cfg.get("Image") or "") != image:
            return False
        if cmd_list is not None and list(cfg.get("Cmd") or []) != cmd_list:
            return False
        if str(hcfg.get("NetworkMode") or "") != net_profile:
            return False
        existing_binds = cls._normalize_bind_specs(
            hcfg.get("Binds"),
            inspect_data.get("Mounts") if inspect_data.get("Mounts") is not None else hcfg.get("Mounts"),
        )
        target_binds = cls._normalize_bind_specs(binds)
        if existing_binds != target_binds:
            return False
        if port_bindings is not None and "PortBindings" in hcfg:
            def _norm_ports(pb: Any) -> dict[str, list[tuple[str, str]]]:
                out: dict[str, list[tuple[str, str]]] = {}
                for k, items in (pb or {}).items():
                    if isinstance(items, list):
                        out[str(k)] = sorted(
                            (str(it.get("HostIp") or ""), str(it.get("HostPort") or ""))
                            for it in items if isinstance(it, dict)
                        )
                return out
            if _norm_ports(hcfg.get("PortBindings")) != _norm_ports(port_bindings):
                return False

        def _norm_devs(reqs: Any) -> list[tuple[str, int, tuple[str, ...]]]:
            items: list[tuple[str, int, tuple[str, ...]]] = []
            for req in (reqs or []):
                if isinstance(req, dict):
                    items.append((
                        str(req.get("Driver") or ""),
                        int(req.get("Count") or 0),
                        tuple(sorted(str(d) for d in (req.get("DeviceIDs") or []))),
                    ))
            return sorted(items)

        if _norm_devs(hcfg.get("DeviceRequests")) != _norm_devs(device_requests):
            return False

        if healthcheck is not None:
            cur_hc = cfg.get("Healthcheck")
            if not isinstance(cur_hc, dict):
                return False
            if list(cur_hc.get("Test") or []) != list(healthcheck.get("Test") or []):
                return False
            for fld in ("Interval", "Timeout", "StartPeriod", "Retries"):
                if fld in healthcheck and cur_hc.get(fld) != healthcheck.get(fld):
                    return False
        return True

    async def _ensure_restart_policy_live(
        self,
        container_id: str,
        inspect_data: dict[str, Any],
        requested_policy: Optional[dict[str, Any]],
    ) -> None:
        """Upgrades RestartPolicy in-place via Docker /update when requested policy differs from inspected policy."""
        if requested_policy is None:
            return
        cur_pol = ((inspect_data.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name")
        if str(cur_pol or "").strip().lower() == requested_policy["Name"]:
            return
        up_status, up_res = await self._http_request(
            "POST",
            f"/containers/{container_id}/update",
            body={"RestartPolicy": requested_policy},
        )
        if up_status not in (200, 204):
            logger.warning(
                "Docker /containers/%s/update RestartPolicy=%s returned HTTP %s: %s",
                container_id[:12],
                requested_policy["Name"],
                up_status,
                up_res,
            )

    async def _force_delete_container_wait(self, formatted_name: str) -> None:
        """Force-deletes a container and waits cleanly if Docker reports HTTP 409 removal-in-progress."""
        status, res = await self._http_request(
            "DELETE",
            f"/containers/{formatted_name}",
            query_params={"v": "1", "force": "1"},
        )
        if status in (204, 404):
            return
        if status == 409:
            for _ in range(10):
                await asyncio.sleep(0.3)
                ist, _ = await self._http_request("GET", f"/containers/{formatted_name}/json")
                if ist == 404:
                    return
                status, res = await self._http_request(
                    "DELETE",
                    f"/containers/{formatted_name}",
                    query_params={"v": "1", "force": "1"},
                )
                if status in (204, 404):
                    return
        raise DriverError(f"Failed removing existing container '{formatted_name}' (HTTP {status}): {res}")

    async def _ensure_docker_network(self, net_name: str) -> None:
        """Idempotently creates an instance-scoped bridge network (dmz_net / egress_net) over Docker socket."""
        clean = str(net_name or "").strip()
        if not clean:
            return
        st, _ = await self._http_request("GET", f"/networks/{clean}")
        if st == 200:
            return
        cst, cres = await self._http_request(
            "POST",
            "/networks/create",
            body={"Name": clean, "Driver": "bridge"},
        )
        if cst not in (200, 201, 409):
            raise DriverError(f"Failed creating Docker network '{clean}' (HTTP {cst}): {cres}")

    async def _pull_image_if_missing(self, image: str) -> None:
        """Pulls an image via Docker Engine API when requested by a trusted locked spec."""
        if not re.fullmatch(r"[a-zA-Z0-9._/@:-]+", image):
            raise DriverError(f"[1004] Invalid image reference: {image!r}")
        if "@" in image:
            repo, tag = image, ""
        elif ":" in image.rsplit("/", 1)[-1]:
            repo, tag = image.rsplit(":", 1)
        else:
            repo, tag = image, "latest"
        session = await self._get_session()
        params = {"fromImage": repo}
        if tag:
            params["tag"] = tag
        q = urllib.parse.urlencode(params)
        async with session.post(f"http://localhost/images/create?{q}", timeout=aiohttp.ClientTimeout(total=180.0)) as resp:
            if resp.status not in (200, 201):
                err = await resp.text()
                raise DriverError(f"Failed pulling image '{image}' (HTTP {resp.status}): {err}")
            await resp.read()

    async def _finalize_started_container(
        self,
        container_id: str,
        formatted_name: str,
        image: str,
        net_profile: str,
        want_status: bool,
    ) -> str | dict[str, Any]:
        """Inspects post-start container status (when requested), publishes lifecycle event, and returns ID or status dict."""
        post_state = "running"
        post_running = True
        post_exit_code: Optional[int] = None
        post_finished_at: Optional[str] = None
        post_error = ""

        if want_status:
            await asyncio.sleep(0.25)
            post_status, post_data = await self._http_request("GET", f"/containers/{container_id}/json")
            if post_status == 200 and isinstance(post_data, dict) and isinstance(post_data.get("State"), dict):
                st_obj = post_data["State"]
                post_state = str(st_obj.get("Status") or ("running" if st_obj.get("Running") else "exited")).lower()
                post_running = bool(st_obj.get("Running"))
                post_exit_code = st_obj.get("ExitCode")
                fin_raw = st_obj.get("FinishedAt")
                if self._parse_docker_timestamp(fin_raw) is not None:
                    post_finished_at = str(fin_raw)
                post_error = str(st_obj.get("Error") or "")

        if post_running:
            await self._publish_lifecycle("started", {
                "container_id": container_id,
                "name": formatted_name,
                "image": image,
                "net_profile": net_profile,
                "status": "running",
            })
        else:
            logger.warning(
                "Container '%s' (%s) exited immediately after start (state=%s, exit_code=%s, error=%s)",
                formatted_name,
                container_id[:12],
                post_state,
                post_exit_code,
                post_error,
            )
            await self._publish_lifecycle("exited", {
                "container_id": container_id,
                "name": formatted_name,
                "image": image,
                "net_profile": net_profile,
                "status": post_state,
                "exit_code": post_exit_code,
                "finished_at": post_finished_at,
                "error": post_error,
            })

        if want_status:
            return {
                "container_id": container_id,
                "name": formatted_name,
                "image": image,
                "net_profile": net_profile,
                "state": post_state,
                "running": post_running,
                "exit_code": post_exit_code,
                "finished_at": post_finished_at,
                "error": post_error,
            }
        return container_id

    async def spawn_container(
        self,
        image: Optional[str] = None,
        name: Optional[str] = None,
        command: Optional[list[str] | str] = None,
        mounts: Optional[dict[str, str] | list[dict[str, Any]] | list[str]] = None,
        env: Optional[dict[str, str] | list[str]] = None,
        ports: Optional[dict[str, int | str]] = None,
        device_ids: Optional[list[str | int] | str] = None,
        net_profile: str = "bridge",
        return_status: bool = False,
        restart_policy: Optional[str | dict[str, Any]] = None,
        recreate_on_mismatch: bool = False,
        healthcheck: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> str | dict[str, Any]:
        """
        Spawns an isolated container with optional hardware passthrough, network bindings, and restart policy.
        Reuses running containers (unless force=True or recreate_on_mismatch=True on spec drift) and starts
        matching stopped/exited containers cleanly when force=False; recreates mismatched or forced containers
        without HTTP 409 races.
        When `return_status=True`, briefly verifies post-start state and returns a structured status dict.
        """
        want_status = _coerce_bool(return_status, default=False)
        want_recreate = _coerce_bool(
            kwargs.get("recreate_on_mismatch") if recreate_on_mismatch is False and "recreate_on_mismatch" in kwargs else recreate_on_mismatch,
            default=False,
        )
        image_val = image if image is not None else kwargs.get("image")
        name_val = name if name is not None else (kwargs.get("name") or kwargs.get("container_id_or_name"))
        if not image_val or not str(image_val).strip():
            raise InvalidParamsError("[1004] spawn_container requires an explicit non-empty 'image' parameter.")
        if not name_val or not str(name_val).strip():
            raise InvalidParamsError("[1004] spawn_container requires an explicit non-empty 'name' parameter.")
        image = str(image_val).strip()
        name = str(name_val).strip()

        raw_restart_policy = restart_policy if restart_policy is not None else kwargs.get("restart_policy")
        requested_policy = self._normalize_restart_policy(raw_restart_policy)

        # Positional compatibility if 3rd arg passed as mounts dict/list
        if isinstance(command, (dict, list)) and mounts is None and ("command" in kwargs or "cmd" in kwargs):
            mounts = command
            command = kwargs.get("command") or kwargs.get("cmd")

        instance = os.environ.get("FLOCK_INSTANCE")
        if not instance:
            raise ValueError("FLOCK_INSTANCE environment variable is required for spawn_container")
        host_root = os.environ.get("FLOCK_HOST_ROOT")
        if not host_root:
            raise ValueError("FLOCK_HOST_ROOT environment variable is required for spawn_container")
        ipc_dir = os.environ.get("FLOCK_IPC_DIR")
        if not ipc_dir:
            raise ValueError("FLOCK_IPC_DIR environment variable is required for spawn_container")
        gameserver_dir = str(os.environ.get("FLOCK_GAMESERVER_DIR") or "").strip()
        hf_cache_dir = str(os.environ.get("FLOCK_HF_CACHE_DIR") or "").strip()

        if env is None and "environment" in kwargs:
            env = kwargs.get("environment")

        trusted_locked_spec = _coerce_bool(kwargs.get("_trusted_locked_spec"), default=False)

        raw_hc = healthcheck if healthcheck is not None else kwargs.get("healthcheck")
        if raw_hc is not None and not trusted_locked_spec:
            raise DriverError(
                "[1003] Custom container healthcheck requires a locked system workflow or trusted daemon spec."
            )
        hc_spec = self._normalize_healthcheck(raw_hc)

        # Network isolation: rewrite flock_net / flock_dmz_net / flock_egress_net -> {FLOCK_INSTANCE}_*
        target_net = f"{instance}_net"
        dmz_net = f"{instance}_dmz_net"
        egress_net = f"{instance}_egress_net"
        if net_profile in ("bridge", "flock_net") or ("network" in kwargs or "network_mode" in kwargs):
            raw_net = str(kwargs.get("network") or kwargs.get("network_mode") or net_profile)
            if raw_net in ("flock_net", "bridge"):
                net_profile = target_net
            else:
                net_profile = (
                    raw_net
                    .replace("flock_dmz_net", dmz_net)
                    .replace("flock_egress_net", egress_net)
                    .replace("flock_net", target_net)
                )
        else:
            net_profile = (
                net_profile
                .replace("flock_dmz_net", dmz_net)
                .replace("flock_egress_net", egress_net)
                .replace("flock_net", target_net)
            )

        net_low = str(net_profile or "").strip().lower()
        if net_low.startswith("container:"):
            raise DriverError(
                f"[1003] Forbidden container network namespace sharing (net_profile={net_profile!r})."
            )
        allowed_nets = {target_net.lower(), dmz_net.lower(), egress_net.lower(), "none"}
        if net_low == "host":
            if not trusted_locked_spec:
                raise DriverError(
                    "[1003] net_profile='host' requires a locked system workflow or trusted daemon spec."
                )
        elif net_low not in allowed_nets:
            raise DriverError(
                f"[1003] Forbidden network profile {net_profile!r}; allowed: {sorted(allowed_nets)}"
            )

        formatted_name = self.format_container_name(name)
        force_flag = _coerce_bool(kwargs.get("force"), default=False)

        def _expand_placeholders(raw: str, *, reject_unresolved: bool) -> str:
            p = raw
            if "${FLOCK_GAMESERVER_DIR}" in p:
                if not gameserver_dir:
                    raise InvalidParamsError(
                        "[1004] Placeholder '${FLOCK_GAMESERVER_DIR}' requires FLOCK_GAMESERVER_DIR to be set."
                    )
                p = p.replace("${FLOCK_GAMESERVER_DIR}", gameserver_dir)
            if "${FLOCK_HF_CACHE_DIR}" in p:
                if not hf_cache_dir:
                    raise InvalidParamsError(
                        "[1004] Placeholder '${FLOCK_HF_CACHE_DIR}' requires FLOCK_HF_CACHE_DIR to be set."
                    )
                p = p.replace("${FLOCK_HF_CACHE_DIR}", hf_cache_dir)
            p = p.replace("${FLOCK_HOST_ROOT}", host_root).replace("${ROOT}", host_root)
            p = p.replace("${FLOCK_IPC_DIR}", ipc_dir).replace("${IPC_DIR}", ipc_dir)
            p = p.replace("${FLOCK_INSTANCE}", instance).replace("${INSTANCE}", instance)
            if reject_unresolved and re.search(r"\$\{[A-Za-z0-9_]+\}", p):
                raise InvalidParamsError(f"[1004] Unresolved placeholder in bind mount source: {raw!r}")
            return p

        def _rewrite_host_path(path: str) -> str:
            p = _expand_placeholders(path, reject_unresolved=True)
            if p == "/tmp/flock_ipc" or p.startswith("/tmp/flock_ipc/"):
                p = ipc_dir + p[len("/tmp/flock_ipc"):]
            return p

        def _under_root(path_val: str, root_val: str) -> bool:
            try:
                return os.path.commonpath([root_val, path_val]) == root_val
            except ValueError:
                return False

        host_root_canon = os.path.realpath(host_root)
        ipc_dir_canon = os.path.realpath(ipc_dir)
        gameserver_canon = os.path.realpath(gameserver_dir) if gameserver_dir else ""
        hf_cache_canon = os.path.realpath(hf_cache_dir) if hf_cache_dir else ""
        rooms_root = os.path.realpath(os.path.join(host_root_canon, "data", "rooms"))

        base_roots = tuple(dict.fromkeys(r for r in (host_root_canon, gameserver_canon, hf_cache_canon) if r))
        secrets_roots = tuple(
            os.path.realpath(os.path.join(b, "secrets")) for b in base_roots
        )
        forbidden_exact = frozenset({
            "/", "/etc", "/proc", "/sys", "/var", "/var/run", "/root", "/home",
        })
        _secret_files = ("outbound.env", "node_nsec", "postgres.env", "ekv_sovereign.env", "credentials.env", "pack_publishers.json")
        forbidden_subtrees = (
            os.path.realpath("/proc"),
            os.path.realpath("/sys"),
            os.path.realpath("/var/run/docker.sock"),
            ipc_dir_canon,
            os.path.realpath("/tmp/flock_ipc"),
            os.path.realpath("/tmp/flockvsbx_ipc"),
            *(os.path.realpath(os.path.join(b, "ipc")) for b in base_roots),
            *(
                os.path.realpath(os.path.join(b, "secrets", sf))
                for b in base_roots
                for sf in _secret_files
            ),
        )
        etc_ssl_certs = os.path.realpath("/etc/ssl/certs")
        etc_root = os.path.realpath("/etc")

        rw_trusted_roots: list[str] = [
            rooms_root,
            os.path.realpath(os.path.join(host_root_canon, "data", "gameserver")),
            os.path.realpath(os.path.join(host_root_canon, "data", "database")),
            os.path.realpath(os.path.join(host_root_canon, "data", "caddy")),
            os.path.realpath("/models"),
            os.path.realpath("/flockvos/models"),
        ]
        for ext_root in (gameserver_canon, hf_cache_canon):
            if (
                ext_root
                and ext_root != host_root_canon
                and not _under_root(host_root_canon, ext_root)
                and ext_root not in forbidden_exact
                and not _under_root(ext_root, etc_root)
                and not any(_under_root(ext_root, fb) for fb in forbidden_subtrees)
                and not any(_under_root(ext_root, sr) for sr in secrets_roots)
                and ext_root not in rw_trusted_roots
            ):
                rw_trusted_roots.append(ext_root)

        ro_trusted_roots: list[str] = [
            os.path.realpath(os.path.join(host_root_canon, "domains")),
            os.path.realpath(os.path.join(host_root_canon, "sdk")),
            os.path.realpath(os.path.join(host_root_canon, "packs")),
            os.path.realpath(os.path.join(host_root_canon, "secrets", "tls")),
            os.path.realpath(os.path.join(host_root_canon, "secrets", "inbound.env")),
            etc_ssl_certs,
            os.path.realpath("/usr/share/ca-certificates"),
        ]
        gw_secrets_root = os.path.realpath(os.path.join(host_root_canon, "secrets", "gateways"))

        def _validate_and_format_bind(raw_src: str, raw_dst: str, raw_mode: Optional[str]) -> str:
            src_str = str(raw_src or "").strip()
            dst_str = str(raw_dst or "").strip()
            if not src_str or not dst_str:
                raise InvalidParamsError("[1004] Bind mount requires non-empty host source and container destination.")
            if ":" in dst_str or (raw_mode is not None and raw_mode not in ("ro", "rw")):
                raise InvalidParamsError(f"[1004] Invalid bind mount specification: {src_str!r}:{dst_str!r}:{raw_mode!r}")
            if ".." in src_str.replace("\\", "/").split("/") or ".." in dst_str.replace("\\", "/").split("/"):
                raise InvalidParamsError(f"[1004] Path traversal ('..') forbidden in bind mount: {src_str!r}")
            dst_norm = posixpath.normpath(dst_str)
            if not dst_norm.startswith("/") or dst_norm == "/":
                raise InvalidParamsError(f"[1004] Invalid container destination path: {dst_str!r}")

            rewritten = _rewrite_host_path(src_str)
            canon_src = os.path.realpath(rewritten)
            eff_mode = raw_mode if raw_mode is not None else "rw"

            # Unconditional security blocks (apply even to trusted specs)
            if canon_src in forbidden_exact:
                raise DriverError(f"[1003] Forbidden host mount path: {canon_src}")
            if any(_under_root(canon_src, fb) for fb in forbidden_subtrees):
                raise DriverError(f"[1003] Forbidden host mount path: {canon_src}")
            if re.match(r"^/tmp/[^/]+_ipc(?:/|$)", canon_src):
                raise DriverError(f"[1003] Forbidden IPC socket mount path: {canon_src}")
            if _under_root(canon_src, etc_root) and canon_src != etc_ssl_certs:
                raise DriverError(f"[1003] Forbidden /etc mount path: {canon_src}")
            if any(_under_root(canon_src, sr) for sr in secrets_roots) and eff_mode != "ro":
                raise DriverError(f"[1003] Secrets mounts must strictly be read-only (:ro): {canon_src}")

            if not trusted_locked_spec:
                if not _under_root(canon_src, rooms_root):
                    raise DriverError(
                        f"[1003] Untrusted container mount rejected outside data/rooms: {canon_src}"
                    )
            else:
                in_rw = any(_under_root(canon_src, r) for r in rw_trusted_roots)
                in_ro = any(_under_root(canon_src, r) for r in ro_trusted_roots)
                in_single_gw_secret = (
                    os.path.dirname(canon_src) == gw_secrets_root
                    and bool(re.fullmatch(r"gw_[a-z0-9_-]+\.env", os.path.basename(canon_src)))
                )
                if in_rw:
                    pass
                elif in_ro or in_single_gw_secret:
                    if eff_mode != "ro":
                        raise DriverError(
                            f"[1003] Trusted read-only mount root requires ':ro' mode: {canon_src}"
                        )
                else:
                    raise DriverError(
                        f"[1003] Host mount path is not in trusted allowlist: {canon_src}"
                    )

            return f"{canon_src}:{dst_norm}" + (f":{raw_mode}" if raw_mode is not None else "")

        # Configure mounts / volume bindings with host isolation and strict allowlisting
        binds: list[str] = []
        if mounts:
            if isinstance(mounts, dict):
                for host_path, container_path in mounts.items():
                    binds.append(_validate_and_format_bind(str(host_path), str(container_path), None))
            elif isinstance(mounts, list):
                for m in mounts:
                    if isinstance(m, str):
                        parts = m.split(":")
                        if len(parts) not in (2, 3):
                            raise InvalidParamsError(
                                f"[1004] Invalid string bind mount syntax (expected src:dst or src:dst:ro|rw): {m!r}"
                            )
                        binds.append(_validate_and_format_bind(parts[0], parts[1], parts[2] if len(parts) == 3 else None))
                    elif isinstance(m, dict):
                        hp = m.get("host_path") or m.get("source") or m.get("Source")
                        cp = m.get("container_path") or m.get("target") or m.get("Destination")
                        mode = m.get("mode") or m.get("Mode", "rw")
                        if not str(hp or "").strip():
                            continue
                        if not str(cp or "").strip():
                            raise InvalidParamsError("[1004] Mount object missing container destination path.")
                        binds.append(_validate_and_format_bind(str(hp), str(cp), str(mode)))

        def _rewrite_env_val(val: str) -> str:
            s = val.replace("flock_ekv", f"{instance}_ekv")
            s = s.replace("flock_postgres", f"{instance}_postgres")
            return _expand_placeholders(s, reject_unresolved=False)

        # Configure environment variables with variable rewriting
        env_list: list[str] = []
        if env:
            if isinstance(env, dict):
                env_list = [f"{k}={_rewrite_env_val(str(v))}" for k, v in env.items()]
            elif isinstance(env, list):
                env_list = [_rewrite_env_val(str(x)) for x in env]

        # Configure port bindings with offset (supports optional HostIp via '127.0.0.1:8085' or dict)
        port_offset_str = os.environ.get("FLOCK_PORT_OFFSET")
        port_offset = int(port_offset_str) if port_offset_str else 0
        port_bindings: dict[str, list[dict[str, str]]] = {}
        exposed_ports: dict[str, dict[str, str]] = {}
        if ports:
            for cport, hspec in ports.items():
                key = str(cport) if "/" in str(cport) else f"{cport}/tcp"
                exposed_ports[key] = {}
                host_ip = ""
                raw_hp: Any = hspec
                if isinstance(hspec, dict):
                    host_ip = str(hspec.get("host_ip") or "").strip()
                    raw_hp = hspec.get("host_port")
                elif isinstance(hspec, str) and ":" in hspec:
                    ip_part, hp_part = hspec.rsplit(":", 1)
                    host_ip = ip_part.strip()
                    raw_hp = hp_part.strip()
                try:
                    hp_int = int(raw_hp)
                    if port_offset > 0 and hp_int < port_offset:
                        hp_int += port_offset
                    bound_hport = str(hp_int)
                except (ValueError, TypeError):
                    bound_hport = str(raw_hp)
                binding_entry: dict[str, str] = {"HostPort": bound_hport}
                if host_ip:
                    binding_entry["HostIp"] = host_ip
                port_bindings[key] = [binding_entry]

        # Configure dynamic hardware passthrough (GPU DeviceRequests)
        device_requests: list[dict[str, Any]] = []
        if device_ids:
            if isinstance(device_ids, (list, tuple)):
                dev_strs = [str(d) for d in device_ids]
                if "all" in dev_strs:
                    device_requests.append({
                        "Driver": "nvidia",
                        "Count": -1,
                        "Capabilities": [["gpu"]],
                    })
                else:
                    device_requests.append({
                        "Driver": "nvidia",
                        "DeviceIDs": dev_strs,
                        "Capabilities": [["gpu"]],
                    })
            elif str(device_ids).lower() == "all":
                device_requests.append({
                    "Driver": "nvidia",
                    "Count": -1,
                    "Capabilities": [["gpu"]],
                })
            else:
                device_requests.append({
                    "Driver": "nvidia",
                    "DeviceIDs": [str(device_ids)],
                    "Capabilities": [["gpu"]],
                })

        host_config: dict[str, Any] = {
            "Binds": binds,
            "NetworkMode": net_profile,
            "PortBindings": port_bindings,
            "RestartPolicy": requested_policy or {"Name": "no"},
        }
        if device_requests:
            host_config["DeviceRequests"] = device_requests

        cmd_list: Optional[list[str]] = None
        if command:
            if isinstance(command, list):
                cmd_list = [str(c) for c in command]
            elif isinstance(command, str):
                cmd_list = shlex.split(command)

        payload: dict[str, Any] = {
            "Image": image,
            "Env": env_list,
            "ExposedPorts": exposed_ports,
            "HostConfig": host_config,
            "Labels": {"flock.instance": instance},
        }
        if cmd_list is not None:
            payload["Cmd"] = cmd_list
        if hc_spec is not None:
            payload["Healthcheck"] = hc_spec

        spawn_lock = self._spawn_locks.setdefault(formatted_name, asyncio.Lock())
        async with spawn_lock:
            # 1. Inspect existing container with same name
            inspect_status, inspect_data = await self._http_request("GET", f"/containers/{formatted_name}/json")
            if inspect_status == 200 and isinstance(inspect_data, dict):
                state = inspect_data.get("State", {})
                is_running = bool(state.get("Running", False))
                existing_id = inspect_data.get("Id") or formatted_name
                if is_running and not force_flag:
                    if want_recreate and not self._existing_container_matches_spec(
                        inspect_data, image, cmd_list, net_profile, binds, device_requests, port_bindings=port_bindings, healthcheck=hc_spec
                    ):
                        logger.info(
                            "Running container '%s' (%s) drifted from target spec with recreate_on_mismatch=True; recreating.",
                            formatted_name,
                            existing_id[:12],
                        )
                    else:
                        await self._ensure_restart_policy_live(existing_id, inspect_data, requested_policy)
                        logger.info(
                            "Container '%s' (%s) already running with force=False; returning existing ID idempotently.",
                            formatted_name,
                            existing_id[:12],
                        )
                        if want_status:
                            return {
                                "container_id": existing_id,
                                "name": formatted_name,
                                "image": image,
                                "net_profile": net_profile,
                                "state": str(state.get("Status") or "running").lower(),
                                "running": True,
                                "exit_code": state.get("ExitCode"),
                                "finished_at": state.get("FinishedAt"),
                                "error": str(state.get("Error") or ""),
                            }
                        return existing_id
                if (not is_running) and (not force_flag) and self._existing_container_matches_spec(
                    inspect_data, image, cmd_list, net_profile, binds, device_requests, port_bindings=port_bindings, healthcheck=hc_spec
                ):
                    await self._ensure_restart_policy_live(existing_id, inspect_data, requested_policy)
                    logger.info(
                        "Starting existing stopped container '%s' (%s) cleanly with matching spec.",
                        formatted_name,
                        existing_id[:12],
                    )
                    if net_profile in (dmz_net, egress_net):
                        await self._ensure_docker_network(net_profile)
                    start_status, start_res = await self._http_request("POST", f"/containers/{existing_id}/start")
                    if start_status not in (204, 304):
                        raise DriverError(
                            f"Container start failed for existing '{formatted_name}' with HTTP {start_status}: {start_res}"
                        )
                    return await self._finalize_started_container(
                        existing_id, formatted_name, image, net_profile, want_status
                    )
                await self._force_delete_container_wait(formatted_name)

            if net_profile in (dmz_net, egress_net):
                await self._ensure_docker_network(net_profile)

            # 2. Create container (recovering cleanly if an external race produces HTTP 409 or missing trusted image)
            status, res = await self._http_request(
                "POST",
                "/containers/create",
                body=payload,
                query_params={"name": formatted_name},
            )
            if status == 404 and trusted_locked_spec:
                await self._pull_image_if_missing(image)
                status, res = await self._http_request(
                    "POST",
                    "/containers/create",
                    body=payload,
                    query_params={"name": formatted_name},
                )
            if status == 409:
                r_st, r_data = await self._http_request("GET", f"/containers/{formatted_name}/json")
                if r_st == 200 and isinstance(r_data, dict):
                    r_state = r_data.get("State", {})
                    r_running = bool(r_state.get("Running", False))
                    r_id = r_data.get("Id") or formatted_name
                    if r_running and not force_flag:
                        if want_recreate and not self._existing_container_matches_spec(
                            r_data, image, cmd_list, net_profile, binds, device_requests, port_bindings=port_bindings, healthcheck=hc_spec
                        ):
                            logger.info(
                                "Running container '%s' (%s) drifted on 409 recovery with recreate_on_mismatch=True; recreating.",
                                formatted_name,
                                r_id[:12],
                            )
                        else:
                            await self._ensure_restart_policy_live(r_id, r_data, requested_policy)
                            if want_status:
                                return {
                                    "container_id": r_id,
                                    "name": formatted_name,
                                    "image": image,
                                    "net_profile": net_profile,
                                    "state": str(r_state.get("Status") or "running").lower(),
                                    "running": True,
                                    "exit_code": r_state.get("ExitCode"),
                                    "finished_at": r_state.get("FinishedAt"),
                                    "error": str(r_state.get("Error") or ""),
                                }
                            return r_id
                    if (not r_running) and (not force_flag) and self._existing_container_matches_spec(
                        r_data, image, cmd_list, net_profile, binds, device_requests, port_bindings=port_bindings, healthcheck=hc_spec
                    ):
                        await self._ensure_restart_policy_live(r_id, r_data, requested_policy)
                        start_status, start_res = await self._http_request("POST", f"/containers/{r_id}/start")
                        if start_status not in (204, 304):
                            raise DriverError(
                                f"Container start failed for '{formatted_name}' with HTTP {start_status}: {start_res}"
                            )
                        return await self._finalize_started_container(
                            r_id, formatted_name, image, net_profile, want_status
                        )
                    await self._force_delete_container_wait(formatted_name)
                    status, res = await self._http_request(
                        "POST",
                        "/containers/create",
                        body=payload,
                        query_params={"name": formatted_name},
                    )
            if status not in (200, 201):
                raise DriverError(f"Container create failed for '{formatted_name}' with HTTP {status}: {res}")

            container_id = res.get("Id", "") if isinstance(res, dict) else ""
            if not container_id:
                raise DriverError(f"Container create succeeded but returned no Id: {res}")

            # 3. Start container
            start_status, start_res = await self._http_request("POST", f"/containers/{container_id}/start")
            if start_status not in (204, 304):
                raise DriverError(f"Container start failed for '{container_id}' with HTTP {start_status}: {start_res}")

            return await self._finalize_started_container(
                container_id, formatted_name, image, net_profile, want_status
            )

    async def destroy_container(self, container_id_or_name: Optional[str] = None, force: bool = True, **kwargs: Any) -> bool:
        """Stops and removes an active or stopped container."""
        target_name = container_id_or_name or kwargs.get("name") or kwargs.get("container_id")
        if not target_name:
            raise ValueError("destroy_container requires container_id_or_name, name, or container_id")
        target = await self.resolve_container_target(target_name)
        if getattr(self, "_monitors", None) is not None:
            await self._monitors.stop_monitors_for_container(target)
        stopped_cleanly = False
        if force:
            status, _ = await self._http_request(
                "DELETE",
                f"/containers/{target}",
                query_params={"v": "1", "force": "1"},
            )
            stopped_cleanly = status in (204, 404)
        else:
            await self._http_request("POST", f"/containers/{target}/stop")
            status, _ = await self._http_request(
                "DELETE",
                f"/containers/{target}",
                query_params={"v": "1"},
            )
            stopped_cleanly = status in (204, 404)

        if stopped_cleanly:
            await self._publish_lifecycle("stopped", {
                "name": target,
                "status": "stopped",
                "forced": force
            })
        return stopped_cleanly

    async def stop_container(
        self,
        container_id_or_name: Optional[str] = None,
        force: bool = False,
        **kwargs: Any
    ) -> bool:
        """Stops and removes an active container."""
        target = container_id_or_name or kwargs.get("container_id") or kwargs.get("name")
        if not target:
            raise ValueError("stop_container requires container_id_or_name, container_id, or name")
        return await self.destroy_container(target, force=force)

    async def start_container(
        self,
        container_id_or_name: Optional[str] = None,
        **kwargs: Any,
    ) -> bool:
        """Starts an existing stopped or created container."""
        target_name = container_id_or_name or kwargs.get("container_id") or kwargs.get("name")
        if not target_name:
            raise InvalidParamsError("[1004] start_container requires container_id_or_name, container_id, or name")
        target = await self.resolve_container_target(target_name)
        status, body = await self._http_request("POST", f"/containers/{target}/start")
        if status not in (204, 304):
            err_msg = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else str(body)
            raise DriverError(f"Failed to start container '{target_name}' (HTTP {status}): {err_msg}")
        return True

    async def restart_container(
        self,
        container_id_or_name: Optional[str] = None,
        **kwargs: Any
    ) -> bool:
        """Restarts a running or stopped container."""
        target_name = container_id_or_name or kwargs.get("container_id") or kwargs.get("name")
        if not target_name:
            raise ValueError("restart_container requires container_id_or_name, container_id, or name")
        target = await self.resolve_container_target(target_name)
        status, _ = await self._http_request("POST", f"/containers/{target}/restart")
        return status in (204, 304)

    @staticmethod
    def _demux_docker_bytes(raw_bytes: Any) -> str:
        """Demuxes Docker Engine multiplexed stdout/stderr frames (or decodes raw TTY bytes)."""
        if not isinstance(raw_bytes, (bytes, bytearray)):
            return str(raw_bytes or "")
        data = bytes(raw_bytes)
        if not (len(data) >= 8 and data[0] in (0, 1, 2) and data[1:4] == b"\x00\x00\x00"):
            return data.decode("utf-8", errors="replace")
        chunks: list[str] = []
        i = 0
        n = len(data)
        while i + 8 <= n:
            if data[i] not in (0, 1, 2) or data[i + 1:i + 4] != b"\x00\x00\x00":
                chunks.append(data[i:].decode("utf-8", errors="replace"))
                i = n
                break
            frame_len = int.from_bytes(data[i + 4:i + 8], "big")
            i += 8
            chunks.append(data[i:i + frame_len].decode("utf-8", errors="replace"))
            i += frame_len
        if i < n:
            chunks.append(data[i:].decode("utf-8", errors="replace"))
        return "".join(chunks)

    async def get_container_logs(
        self,
        container_id_or_name: Optional[str] = None,
        tail: int = 200,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Retrieves and demuxes stdout/stderr logs for a managed container runtime."""
        target_name = container_id_or_name or kwargs.get("container") or kwargs.get("name") or kwargs.get("container_id")
        if not target_name:
            raise ValueError("get_container_logs requires container_id_or_name, container, or name")
        target = await self.resolve_container_target(target_name)
        try:
            tail_int = int(tail or 200)
            tail_val = str(tail_int if tail_int > 0 else 200)
        except (ValueError, TypeError):
            tail_val = "200"
        status, raw_bytes = await self._http_request(
            "GET",
            f"/containers/{target}/logs",
            query_params={"stdout": "1", "stderr": "1", "tail": tail_val},
            binary=True,
        )
        if status not in (200, 304):
            err_msg = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, bytes) else str(raw_bytes)
            raise DriverError(f"Failed to fetch logs for '{target_name}' (HTTP {status}): {err_msg}")

        content = self._demux_docker_bytes(raw_bytes)
        return {
            "container": target,
            "tail": int(tail_val),
            "logs": content,
        }

    async def _is_container_running(self, container_target: str) -> bool:
        """Checks whether a resolved instance container is currently in Running state."""
        status, data = await self._http_request("GET", f"/containers/{container_target}/json")
        if status != 200 or not isinstance(data, dict):
            return False
        return bool((data.get("State") or {}).get("Running", False))

    async def _stream_container_logs(self, container_target: str) -> AsyncIterator[str]:
        """Async generator yielding demuxed stdout/stderr lines from Docker follow logs API."""
        status, info = await self._http_request("GET", f"/containers/{container_target}/json")
        if status != 200 or not isinstance(info, dict):
            raise DriverError(f"Container '{container_target}' not found for log streaming (HTTP {status})")
        is_tty = bool((info.get("Config") or {}).get("Tty", False))

        session = await self._get_session()
        params = {"follow": "1", "stdout": "1", "stderr": "1", "tail": "0"}
        async with session.get(
            f"http://localhost/containers/{container_target}/logs",
            params=params,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=5.0),
        ) as resp:
            if resp.status not in (200, 304):
                err_txt = await resp.text()
                raise DriverError(f"Docker log stream failed for '{container_target}' (HTTP {resp.status}): {err_txt}")

            buf = bytearray()
            text_buf = ""
            async for raw_chunk in resp.content.iter_any():
                if not raw_chunk:
                    continue
                if is_tty:
                    text_buf += raw_chunk.decode("utf-8", errors="replace")
                else:
                    buf.extend(raw_chunk)
                    while len(buf) >= 8:
                        if buf[0] not in (0, 1, 2) or buf[1:4] != b"\x00\x00\x00":
                            text_buf += bytes(buf).decode("utf-8", errors="replace")
                            buf.clear()
                            break
                        frame_len = int.from_bytes(buf[4:8], "big")
                        if len(buf) < 8 + frame_len:
                            break
                        payload = bytes(buf[8:8 + frame_len])
                        del buf[:8 + frame_len]
                        text_buf += payload.decode("utf-8", errors="replace")

                while "\n" in text_buf:
                    line, text_buf = text_buf.split("\n", 1)
                    yield line.rstrip("\r")
            if text_buf:
                yield text_buf.rstrip("\r")

    async def start_monitor(
        self,
        monitor_id: Optional[str] = None,
        source_type: Optional[str] = None,
        publish_channel: Optional[str] = None,
        rules: Optional[list[dict[str, Any]]] = None,
        path: Optional[str] = None,
        container: Optional[str] = None,
        static_metadata: Optional[dict[str, Any]] = None,
        from_beginning: bool = False,
        startup_wait_sec: float = 60.0,
        liveness_poll_sec: float = 20.0,
        startup_grace_sec: float = 90.0,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Starts a domain-agnostic file or container_logs monitor publishing matched regex events to EKV bus."""
        container_target: Optional[str] = None
        if container and str(container).strip():
            container_target = await self.resolve_container_target(str(container).strip())
        return await self._monitors.start_monitor(
            monitor_id=str(monitor_id or ""),
            source_type=str(source_type or ""),
            publish_channel=str(publish_channel or ""),
            rules=rules or [],
            path=path,
            container_target=container_target,
            static_metadata=static_metadata,
            from_beginning=_coerce_bool(from_beginning, default=False),
            startup_wait_sec=float(startup_wait_sec if startup_wait_sec is not None else 60.0),
            liveness_poll_sec=float(liveness_poll_sec if liveness_poll_sec is not None else 20.0),
            startup_grace_sec=float(startup_grace_sec if startup_grace_sec is not None else 90.0),
        )

    async def stop_monitor(self, monitor_id: Optional[str] = None, **kwargs: Any) -> dict[str, Any]:
        """Stops a running stream monitor by monitor_id."""
        return await self._monitors.stop_monitor(str(monitor_id or ""))

    async def list_monitors(self, prefix: Optional[str] = None, **kwargs: Any) -> dict[str, Any]:
        """Lists active stream monitors managed by hypervisor."""
        monitors = self._monitors.list_monitors(prefix=prefix)
        return {"status": "ok", "count": len(monitors), "monitors": monitors}

    async def tcp_send(
        self,
        port: int,
        command: str,
        container: Optional[str] = None,
        host: Optional[str] = None,
        auth_prompt: Optional[str] = None,
        auth_secret: Optional[str] = None,
        secret_env_key: Optional[str] = None,
        disconnect_command: Optional[str] = None,
        connect_timeout_sec: float = 2.0,
        read_timeout_sec: float = 1.5,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Sends a local/container TCP line command (with optional banner auth) to an instance container or local host."""
        allowed_ip: Optional[str] = None
        candidates: list[str] = []

        if container and str(container).strip():
            target = await self.resolve_container_target(str(container).strip())
            status, info = await self._http_request("GET", f"/containers/{target}/json")
            if status != 200 or not isinstance(info, dict):
                return {"status": "error", "error": f"Container '{target}' not found (HTTP {status})", "container": target}
            if not (info.get("State") or {}).get("Running", False):
                return {"status": "error", "error": f"Container '{target}' is not running", "container": target}

            net_mode = str((info.get("HostConfig") or {}).get("NetworkMode") or "").strip().lower()
            net_settings = info.get("NetworkSettings") or {}
            networks = net_settings.get("Networks") or {}
            instance = os.environ.get("FLOCK_INSTANCE") or ""
            if instance and isinstance(networks.get(f"{instance}_net"), dict):
                allowed_ip = str(networks[f"{instance}_net"].get("IPAddress") or "").strip() or None
            if not allowed_ip and isinstance(networks, dict):
                for net_info in networks.values():
                    if isinstance(net_info, dict) and net_info.get("IPAddress"):
                        allowed_ip = str(net_info["IPAddress"]).strip()
                        break
            if not allowed_ip:
                allowed_ip = str(net_settings.get("IPAddress") or "").strip() or None

            if host and str(host).strip():
                candidates = [str(host).strip()]
            elif net_mode == "host" or not allowed_ip:
                gw = resolve_docker_host_gateway()
                candidates = [gw] if gw == "127.0.0.1" else [gw, "127.0.0.1"]
            else:
                candidates = [allowed_ip]
        else:
            raw_host = str(host or "").strip()
            if not raw_host or raw_host == "gateway":
                gw = resolve_docker_host_gateway()
                candidates = [gw] if gw == "127.0.0.1" else [gw, "127.0.0.1"]
            else:
                candidates = [raw_host]

        last_res: dict[str, Any] = {"status": "error", "error": "No TCP target host resolved"}
        for cand in candidates:
            last_res = await execute_tcp_send(
                cand,
                port=port,
                command=command,
                allowed_container_ip=allowed_ip,
                auth_prompt=auth_prompt,
                auth_secret=auth_secret,
                secret_env_key=secret_env_key,
                disconnect_command=disconnect_command,
                connect_timeout_sec=connect_timeout_sec,
                read_timeout_sec=read_timeout_sec,
            )
            if last_res.get("status") == "ok":
                return last_res
        return last_res

    async def exec_in_container(
        self,
        container_id_or_name: Optional[str] = None,
        command: Optional[list[str] | str] = None,
        workdir: Optional[str] = None,
        env: Optional[list[str]] = None,
        timeout_sec: float = 15.0,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Executes a command inside an instance-owned container via Docker Engine exec API."""
        target_name = container_id_or_name or kwargs.get("container") or kwargs.get("name") or kwargs.get("container_id")
        if not target_name or not str(target_name).strip():
            raise InvalidParamsError("[1004] exec_in_container requires container_id_or_name, container, or name")
        raw_cmd = command if command is not None else kwargs.get("cmd")
        if isinstance(raw_cmd, list):
            cmd_list = [str(c) for c in raw_cmd if str(c)]
        elif isinstance(raw_cmd, str) and raw_cmd.strip():
            cmd_list = ["/bin/sh", "-c", raw_cmd]
        else:
            raise InvalidParamsError("[1004] exec_in_container requires a non-empty 'command'")

        target = await self.resolve_container_target(str(target_name).strip())
        exec_body: dict[str, Any] = {
            "AttachStdout": True,
            "AttachStderr": True,
            "Cmd": cmd_list,
        }
        if workdir and str(workdir).strip():
            exec_body["WorkingDir"] = str(workdir).strip()
        if isinstance(env, list) and env:
            exec_body["Env"] = [str(x) for x in env]

        status, create_data = await self._http_request("POST", f"/containers/{target}/exec", body=exec_body)
        if status not in (200, 201) or not isinstance(create_data, dict) or not create_data.get("Id"):
            raise DriverError(f"Failed creating exec in '{target}' (HTTP {status}): {create_data}")
        exec_id = str(create_data["Id"])

        async def _run_start() -> tuple[int, Any]:
            return await self._http_request(
                "POST",
                f"/exec/{exec_id}/start",
                body={"Detach": False, "Tty": False},
                binary=True,
            )

        try:
            start_status, raw_out = await asyncio.wait_for(_run_start(), timeout=max(0.5, float(timeout_sec or 15.0)))
        except asyncio.TimeoutError as exc:
            raise DriverError(f"exec_in_container timed out after {timeout_sec}s on '{target}'") from exc
        if start_status not in (200, 204):
            raise DriverError(f"Failed starting exec in '{target}' (HTTP {start_status})")

        _, inspect_data = await self._http_request("GET", f"/exec/{exec_id}/json")
        exit_code = inspect_data.get("ExitCode") if isinstance(inspect_data, dict) else None
        output = self._demux_docker_bytes(raw_out).strip()
        return {
            "status": "ok",
            "container": target,
            "exit_code": exit_code,
            "output": output,
        }

    @staticmethod
    def _parse_docker_timestamp(ts: Any) -> Optional[datetime]:
        """Parses Docker ISO-8601/RFC3339 timestamps (with nanosecond fractions), returning None for empty/zero sentinels."""
        if not ts or not isinstance(ts, str):
            return None
        raw = ts.strip()
        if not raw or raw.startswith("0001-01-01"):
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        m = re.match(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-]\d{2}:\d{2})?$", raw)
        if not m:
            try:
                dt = datetime.fromisoformat(raw)
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            except Exception:
                return None
        base, frac, tz = m.groups()
        if frac:
            frac = (frac + "000000")[:6]
            iso_str = f"{base}.{frac}{tz or '+00:00'}"
        else:
            iso_str = f"{base}{tz or '+00:00'}"
        try:
            dt = datetime.fromisoformat(iso_str)
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None

    async def list_containers(
        self,
        filter_labels: Optional[dict[str, str]] = None,
        include_stopped_hours: Optional[float] = 24.0,
    ) -> list[dict[str, Any]]:
        """
        Lists containers owned by FLOCK_INSTANCE (by `flock.instance` label, or `{instance}_` name prefix
        when unlabeled), optionally filtered by labels.
        By default (`include_stopped_hours=24.0`), running containers plus stopped/exited containers whose
        `State.FinishedAt` falls within the trailing N hours are included; pass `include_stopped_hours=0`
        for running containers only.
        """
        instance = self._require_instance("list_containers")
        if include_stopped_hours is None or str(include_stopped_hours).strip() == "":
            hours = 24.0
        else:
            hours = float(include_stopped_hours)
        params: dict[str, Any] = {"all": "1" if hours > 0 else "0"}
        if filter_labels:
            label_filters = [f"{k}={v}" for k, v in filter_labels.items()]
            params["filters"] = json.dumps({"label": label_filters})

        status, containers = await self._http_request("GET", "/containers/json", query_params=params)
        if status != 200 or not isinstance(containers, list):
            return []

        owned: list[tuple[dict[str, Any], str, dict[str, Any], str]] = []
        stopped_indices: list[int] = []
        active_states = {"running", "restarting", "paused"}
        for c in containers:
            names = c.get("Names", [])
            primary_name = names[0].lstrip("/") if names else ""
            labels = c.get("Labels") or {}
            if not self.is_owned_by_instance(primary_name, labels, instance):
                continue
            c_state = str(c.get("State") or "").strip().lower()
            idx = len(owned)
            owned.append((c, primary_name, labels, c_state))
            if hours > 0 and c_state not in active_states:
                stopped_indices.append(idx)

        inspect_by_idx: dict[int, dict[str, Any]] = {}
        if stopped_indices:
            async def _fetch_inspect(idx: int, cid: str) -> tuple[int, Optional[dict[str, Any]]]:
                st_code, payload = await self._http_request("GET", f"/containers/{cid}/json")
                if st_code == 200 and isinstance(payload, dict):
                    return idx, payload
                return idx, None

            pairs = await asyncio.gather(
                *(_fetch_inspect(idx, str(owned[idx][0].get("Id") or owned[idx][1])) for idx in stopped_indices),
                return_exceptions=True,
            )
            for item in pairs:
                if isinstance(item, tuple) and item[1] is not None:
                    inspect_by_idx[item[0]] = item[1]

        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours) if hours > 0 else None
        result: list[dict[str, Any]] = []
        for idx, (c, primary_name, labels, c_state) in enumerate(owned):
            finished_at: Optional[str] = None
            exit_code: Optional[int] = None
            state_error = ""

            if c_state not in active_states:
                if hours <= 0:
                    continue
                idata = inspect_by_idx.get(idx) or {}
                st_obj = idata.get("State") if isinstance(idata.get("State"), dict) else {}
                raw_finished = st_obj.get("FinishedAt")
                ref_dt = self._parse_docker_timestamp(raw_finished)
                if ref_dt is not None:
                    finished_at = str(raw_finished)
                else:
                    ref_dt = self._parse_docker_timestamp(idata.get("Created"))
                    if ref_dt is None and isinstance(c.get("Created"), (int, float)):
                        ref_dt = datetime.fromtimestamp(float(c["Created"]), tz=timezone.utc)
                if ref_dt is None or (cutoff is not None and ref_dt < cutoff):
                    continue
                if st_obj.get("ExitCode") is not None:
                    exit_code = int(st_obj["ExitCode"])
                state_error = str(st_obj.get("Error") or "")

            result.append({
                "id": c.get("Id", ""),
                "name": primary_name,
                "status": c.get("State", "") or c.get("Status", ""),
                "status_detail": c.get("Status", "") or c.get("State", ""),
                "state": c.get("State", ""),
                "finished_at": finished_at,
                "exit_code": exit_code,
                "error": state_error,
                "labels": labels,
                "image": c.get("Image", ""),
                "created": c.get("Created"),
                "ports": c.get("Ports", []),
            })
        return result

    async def list_active(self, filter_labels: Optional[dict[str, str]] = None) -> list[dict[str, Any]]:
        """Lists active running containers managed by this hypervisor (satisfies AbstractHypervisorDriver.list_active)."""
        return await self.list_containers(filter_labels=filter_labels, include_stopped_hours=0)

    async def reap_orphans(self) -> int:
        """Prunes dead or stopped containers labeled or named under current flock instance."""
        instance = os.environ.get("FLOCK_INSTANCE")
        if not instance:
            raise ValueError("FLOCK_INSTANCE environment variable is required for reap_orphans")
        prefix = f"{instance}_"
        status, stopped = await self._http_request(
            "GET",
            "/containers/json",
            query_params={"all": "1", "filters": json.dumps({"status": ["exited", "dead"]})},
        )
        if status != 200 or not isinstance(stopped, list):
            return 0

        reaped = 0
        for cnt in stopped:
            c_id = cnt.get("Id")
            names = cnt.get("Names", [])
            if any(n.lstrip("/").startswith(prefix) for n in names):
                del_status, _ = await self._http_request(
                    "DELETE",
                    f"/containers/{c_id}",
                    query_params={"v": "1", "force": "1"},
                )
                if del_status in (204, 404):
                    reaped += 1
        return reaped

    async def get_host_telemetry(self) -> dict[str, Any]:
        """Return host CPU and RAM utilization metrics derived strictly from /proc/stat and /proc/meminfo."""
        return await self._read_host_telemetry()

    async def _read_host_telemetry(
        self,
        *,
        stat_path: str = "/proc/stat",
        meminfo_path: str = "/proc/meminfo",
    ) -> dict[str, Any]:
        """Internal host telemetry reader used by get_host_telemetry and unit tests."""
        mem_total_kb = 0
        mem_avail_kb = 0
        if os.path.exists(meminfo_path):
            try:
                with open(meminfo_path, "r", encoding="utf-8") as f:
                    for line in f:
                        parts = line.split(":")
                        if len(parts) == 2:
                            key = parts[0].strip()
                            val_parts = parts[1].strip().split()
                            if val_parts and val_parts[0].isdigit():
                                val = int(val_parts[0])
                                if key == "MemTotal":
                                    mem_total_kb = val
                                elif key == "MemAvailable":
                                    mem_avail_kb = val
                                elif key == "MemFree" and mem_avail_kb == 0:
                                    mem_avail_kb = val
            except Exception as exc:
                logger.warning("Failed to parse %s: %s", meminfo_path, exc)

        ram_total_bytes = mem_total_kb * 1024
        ram_avail_bytes = mem_avail_kb * 1024
        ram_used_bytes = max(0, ram_total_bytes - ram_avail_bytes)
        ram_percent = round((ram_used_bytes / ram_total_bytes) * 100.0, 2) if ram_total_bytes > 0 else 0.0

        cpu_cores = os.cpu_count() or 1
        cpu_percent = 0.0
        if os.path.exists(stat_path):
            try:
                with open(stat_path, "r", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("cpu "):
                            fields = [int(x) for x in line.split()[1:]]
                            if len(fields) >= 4:
                                idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
                                total = sum(fields)
                                if self._last_cpu_times is not None:
                                    prev_idle, prev_total = self._last_cpu_times
                                    delta_idle = idle - prev_idle
                                    delta_total = total - prev_total
                                    if delta_total > 0:
                                        cpu_percent = round((1.0 - (delta_idle / delta_total)) * 100.0, 2)
                                else:
                                    busy = total - idle
                                    cpu_percent = round((busy / total) * 100.0, 2) if total > 0 else 0.0
                                self._last_cpu_times = (idle, total)
                            break
            except Exception as exc:
                logger.warning("Failed to parse %s: %s", stat_path, exc)

        return {
            "cpu_percent": max(0.0, min(100.0, cpu_percent)),
            "cpu_cores": cpu_cores,
            "ram_total_bytes": ram_total_bytes,
            "ram_used_bytes": ram_used_bytes,
            "ram_available_bytes": ram_avail_bytes,
            "ram_percent": max(0.0, min(100.0, ram_percent)),
        }

    async def introspect(self, target: Optional[str] = None) -> dict[str, Any]:
        """
        Two-tier progressive introspection for Hypervisor substrate.
        target=None returns actions and managed hardware/container/monitor objects.
        target="containers" returns active container inventory.
        target="telemetry" returns live CPU/RAM metrics.
        target="monitors" returns active file/log stream monitors.
        """
        if not target or target == "summary":
            return {
                "substrate": "hypervisor",
                "actions": {
                    "list_containers": "Lists active containers (filter_labels: dict).",
                    "get_host_telemetry": "Return host CPU and RAM utilization metrics.",
                    "spawn_container": "Spawns an isolated container with hardware passthrough.",
                    "stop_container": "Stops and removes an active container.",
                    "restart_container": "Restarts a running or stopped container.",
                    "start_monitor": "Starts a file or container_logs stream monitor publishing regex matches to EKV bus.",
                    "stop_monitor": "Stops a running stream monitor by monitor_id.",
                    "list_monitors": "Lists active stream monitors managed by hypervisor.",
                    "tcp_send": "Sends a local/container TCP line command with optional banner auth.",
                    "exec_in_container": "Executes a command inside an instance-owned container.",
                },
                "objects": {
                    "containers": "Active Docker container inventory on the host.",
                    "telemetry": "Live CPU cores, utilization, and RAM allocation metrics.",
                    "monitors": "Active asynchronous file and container log stream monitors.",
                },
            }

        if target == "containers":
            containers = await self.list_containers()
            return {
                "substrate": "hypervisor",
                "object": "containers",
                "count": len(containers),
                "items": [
                    {
                        "id": c["id"][:12],
                        "name": c["name"],
                        "status": c["status"],
                        "image": c["image"],
                        "ports": c["ports"],
                    }
                    for c in containers
                ],
            }

        if target == "telemetry":
            telem = await self.get_host_telemetry()
            return {
                "substrate": "hypervisor",
                "object": "telemetry",
                "data": telem,
            }

        if target == "monitors":
            mons = self._monitors.list_monitors()
            return {
                "substrate": "hypervisor",
                "object": "monitors",
                "count": len(mons),
                "items": mons,
            }

        return {"error": f"Hypervisor object '{target}' not recognized (valid: 'containers', 'telemetry', 'monitors')."}

    def ensure_image(
        self,
        base_image: str,
        requirements_path: Optional[str] = None,
        extra_build_args: Optional[dict[str, str]] = None,
    ) -> str:
        """Ensures a container image exists, building on-demand via deterministic hashing."""
        if not requirements_path:
            return base_image

        from sdk.utils import hash_requirements
        req_hash = hash_requirements(requirements_path)
        if not req_hash:
            return base_image

        target_tag = f"flock-pkg:py311-{req_hash}"

        import subprocess
        inspect_res = subprocess.run(
            ["docker", "image", "inspect", target_tag],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if inspect_res.returncode == 0:
            return target_tag

        req_p = Path(requirements_path).resolve()
        dockerfile = (
            f"FROM {base_image}\n"
            f"COPY {req_p.name} /tmp/requirements.txt\n"
            f"RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt\n"
        )
        build_cmd = [
            "docker", "build",
            "-t", target_tag,
            "--label", "flock.managed=true",
            "--label", f"flock.image_hash={req_hash}",
            "-f", "-",
            str(req_p.parent),
        ]
        build_res = subprocess.run(
            build_cmd,
            input=dockerfile,
            text=True,
            capture_output=True,
        )
        if build_res.returncode != 0:
            raise DriverError(f"DockerDriver failed to build {target_tag}: {build_res.stderr.strip()}")

        return target_tag
