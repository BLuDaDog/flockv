# SPDX-License-Identifier: Apache-2.0
"""Domain-agnostic streaming monitors and local/container TCP dispatch helpers for Hypervisor."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import socket
import struct
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Optional

from sdk.exceptions import DriverConnectionError, InvalidParamsError, SecurityCapabilityError
from substrate.workflow.drivers.http_client import resolve_secret_value

logger = logging.getLogger("flock.substrate.hypervisor.monitors")

ALLOWED_MONITOR_ROOTS = ("/data/rooms", "/flockvos/data/rooms", "/tmp/flock_workspaces")


def resolve_readable_monitor_path(path: str) -> str:
    """Validates and normalizes a readable host/container path under allowed read-only roots."""
    if not isinstance(path, str) or not path.strip():
        raise InvalidParamsError("[1004] Monitor 'path' must be a non-empty string")
    raw = path.strip()
    if not os.path.isabs(raw):
        raise InvalidParamsError(f"[1004] Monitor 'path' must be absolute: '{raw}'")

    candidate = raw
    if (candidate == "/data" or candidate.startswith("/data/")) and not os.path.exists("/data") and os.path.exists("/flockvos/data"):
        candidate = "/flockvos" + candidate

    real = os.path.realpath(candidate)
    allowed = False
    for root in ALLOWED_MONITOR_ROOTS:
        canon_root = os.path.realpath(root)
        try:
            if os.path.commonpath([canon_root, real]) == canon_root:
                allowed = True
                break
        except ValueError:
            continue
    if not allowed:
        raise SecurityCapabilityError(
            f"[2000] Monitor path '{raw}' resolves outside allowed roots {ALLOWED_MONITOR_ROOTS}"
        )
    return real


def compile_monitor_rules(rules: Any) -> list[dict[str, Any]]:
    """Validates and pre-compiles declarative regex match rules for a stream monitor."""
    if isinstance(rules, str) and rules.strip().startswith("["):
        try:
            rules = json.loads(rules)
        except Exception as exc:
            raise InvalidParamsError(f"[1004] Invalid JSON in monitor 'rules': {exc}") from exc
    if not isinstance(rules, list) or len(rules) == 0:
        raise InvalidParamsError("[1004] Monitor 'rules' must be a non-empty list of rule objects")

    compiled: list[dict[str, Any]] = []
    for idx, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise InvalidParamsError(f"[1004] Monitor rule #{idx} must be a dict")
        ev_type = str(rule.get("event_type") or rule.get("type") or "").strip()
        pattern_str = rule.get("pattern")
        if not ev_type or not isinstance(pattern_str, str) or not pattern_str:
            raise InvalidParamsError(f"[1004] Monitor rule #{idx} requires non-empty 'event_type' and 'pattern'")
        try:
            regex = re.compile(pattern_str)
        except re.error as exc:
            raise InvalidParamsError(f"[1004] Invalid regex in monitor rule '{ev_type}': {exc}") from exc

        exclude_contains = [str(s) for s in (rule.get("exclude_contains") or []) if str(s)]
        fields = rule.get("fields")
        if fields is not None and not isinstance(fields, dict):
            raise InvalidParamsError(f"[1004] Monitor rule '{ev_type}' 'fields' must be a dict if provided")

        compiled_excludes: list[dict[str, Any]] = []
        for ex in rule.get("exclude_matches") or []:
            if not isinstance(ex, dict) or not ex.get("field"):
                continue
            ex_entry = dict(ex)
            if "regex" in ex_entry:
                try:
                    ex_entry["_compiled_re"] = re.compile(str(ex_entry["regex"]))
                except re.error as exc:
                    raise InvalidParamsError(f"[1004] Invalid exclude_matches regex in rule '{ev_type}': {exc}") from exc
            compiled_excludes.append(ex_entry)

        compiled.append({
            "event_type": ev_type,
            "regex": regex,
            "exclude_contains": exclude_contains,
            "exclude_matches": compiled_excludes,
            "fields": dict(fields) if isinstance(fields, dict) else None,
            "stop_on_match": bool(rule.get("stop_on_match", True)),
        })
    return compiled


class _EmptyDefaultDict(dict):
    def __missing__(self, key: str) -> str:
        return ""


def _rule_excluded(extracted: dict[str, Any], exclude_matches: list[dict[str, Any]]) -> bool:
    for ex in exclude_matches:
        field_val = str(extracted.get(str(ex["field"]), ""))
        if "equals" in ex and field_val == str(ex["equals"]):
            return True
        if "in" in ex and isinstance(ex["in"], (list, tuple, set)):
            if field_val in [str(v) for v in ex["in"]]:
                return True
        if "prefix" in ex and field_val.startswith(str(ex["prefix"])):
            return True
        if "_compiled_re" in ex and ex["_compiled_re"].search(field_val):
            return True
    return False


def evaluate_line_rules(
    line: str,
    compiled_rules: list[dict[str, Any]],
    static_metadata: Optional[dict[str, Any]] = None,
    monitor_id: str = "",
) -> list[dict[str, Any]]:
    """Evaluates a single log line against compiled rules and produces EKV bus payloads."""
    if not line:
        return []
    events: list[dict[str, Any]] = []
    base_meta = dict(static_metadata) if isinstance(static_metadata, dict) else {}

    for rule in compiled_rules:
        if any(ex in line for ex in rule["exclude_contains"]):
            continue
        match = rule["regex"].search(line)
        if not match:
            continue

        raw_groups = {k: (v.strip() if isinstance(v, str) else ("" if v is None else str(v))) for k, v in match.groupdict().items()}
        if rule["fields"] is not None:
            fmt_ctx = _EmptyDefaultDict(raw_groups)
            extracted = {
                str(out_k): str(tpl).format_map(fmt_ctx).strip()
                for out_k, tpl in rule["fields"].items()
            }
        else:
            extracted = raw_groups

        if _rule_excluded(extracted, rule["exclude_matches"]):
            continue

        payload: dict[str, Any] = {
            **base_meta,
            **extracted,
            "type": rule["event_type"],
            "event_type": rule["event_type"],
            "monitor_id": monitor_id,
            "timestamp": time.time(),
        }
        events.append(payload)
        if rule["stop_on_match"]:
            break

    return events


def resolve_docker_host_gateway() -> str:
    """Resolves container network default gateway IP (without hardcoded subnet fallback lists)."""
    gw = os.environ.get("FLOCK_HOST_GATEWAY")
    if gw:
        return gw.strip()
    try:
        with open("/proc/net/route", "r", encoding="utf-8") as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) >= 3 and parts[1] == "00000000":
                    return socket.inet_ntoa(struct.pack("<L", int(parts[2], 16)))
    except Exception:
        pass
    return "127.0.0.1"


def _validate_local_tcp_target(host: str, allowed_container_ip: Optional[str] = None) -> str:
    """Restricts tcp_send exclusively to loopback, Docker host gateway, or verified container IP."""
    h = str(host or "").strip()
    if not h:
        raise InvalidParamsError("[1004] tcp_send requires a resolved target host")

    gateway_ip = resolve_docker_host_gateway()
    if h in ("127.0.0.1", "localhost", "::1", gateway_ip):
        return h
    if allowed_container_ip and h == allowed_container_ip:
        return h

    # Refuse arbitrary hostnames, private LAN scans, cloud metadata IPs, or external hosts
    try:
        ip_obj = ipaddress.ip_address(h)
        if ip_obj.is_loopback:
            return h
    except ValueError:
        pass
    raise SecurityCapabilityError(
        f"[2000] tcp_send denied target host '{h}': only loopback, host gateway ({gateway_ip}), "
        "or resolved instance container IPs are permitted"
    )


async def execute_tcp_send(
    host: str,
    port: int,
    command: str,
    *,
    allowed_container_ip: Optional[str] = None,
    auth_prompt: Optional[str] = None,
    auth_secret: Optional[str] = None,
    secret_env_key: Optional[str] = None,
    disconnect_command: Optional[str] = None,
    connect_timeout_sec: float = 2.0,
    read_timeout_sec: float = 1.5,
    max_response_bytes: int = 65536,
) -> dict[str, Any]:
    """Executes a single line-oriented local/container TCP command with optional auth handshake."""
    target_host = _validate_local_tcp_target(host, allowed_container_ip=allowed_container_ip)
    try:
        target_port = int(port)
    except (TypeError, ValueError) as exc:
        raise InvalidParamsError(f"[1004] tcp_send invalid port '{port}'") from exc
    if not (1 <= target_port <= 65535):
        raise InvalidParamsError(f"[1004] tcp_send port must be 1..65535, got {target_port}")

    if not isinstance(command, str) or not command.strip():
        raise InvalidParamsError("[1004] tcp_send requires a non-empty 'command'")
    if "\r" in command or "\n" in command:
        raise InvalidParamsError("[1004] tcp_send 'command' must be a single line without CR/LF")

    secret_val = str(auth_secret or "")
    if not secret_val and secret_env_key:
        secret_val = resolve_secret_value(str(secret_env_key)) or ""

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(target_host, target_port),
            timeout=max(0.2, float(connect_timeout_sec or 2.0)),
        )
    except Exception as exc:
        return {
            "status": "error",
            "error": f"Failed TCP connection to {target_host}:{target_port}: {exc}",
            "host": target_host,
            "port": target_port,
        }

    read_budget = max(0.2, float(read_timeout_sec or 1.5))
    try:
        if auth_prompt:
            banner = b""
            try:
                banner = await asyncio.wait_for(reader.read(2048), timeout=read_budget)
            except asyncio.TimeoutError:
                pass
            if str(auth_prompt).lower().encode("utf-8") in banner.lower() and secret_val:
                writer.write((secret_val + "\r\n").encode("utf-8"))
                await writer.drain()
                try:
                    await asyncio.wait_for(reader.read(2048), timeout=min(1.0, read_budget))
                except asyncio.TimeoutError:
                    pass

        writer.write((command.strip() + "\r\n").encode("utf-8"))
        await writer.drain()

        chunks: list[bytes] = []
        total_bytes = 0
        deadline = time.monotonic() + read_budget
        while time.monotonic() < deadline and total_bytes < max_response_bytes:
            try:
                chunk = await asyncio.wait_for(reader.read(4096), timeout=min(0.35, read_budget))
                if not chunk:
                    break
                chunks.append(chunk)
                total_bytes += len(chunk)
            except asyncio.TimeoutError:
                break

        if disconnect_command and isinstance(disconnect_command, str) and disconnect_command.strip():
            try:
                writer.write((disconnect_command.strip() + "\r\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                pass

        output = b"".join(chunks).decode("utf-8", errors="replace").strip()
        return {
            "status": "ok",
            "host": target_host,
            "port": target_port,
            "command": command.strip(),
            "output": output,
        }
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


class MonitorManager:
    """Manages async file-tail and container-log stream monitors with EKV pub/sub emission."""

    def __init__(
        self,
        *,
        bus_getter: Callable[[], Any],
        container_state_checker: Callable[[str], Awaitable[bool]],
        container_log_streamer: Callable[[str], AsyncIterator[str]],
    ) -> None:
        self._get_bus = bus_getter
        self._is_container_running = container_state_checker
        self._stream_container_logs = container_log_streamer
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._meta: dict[str, dict[str, Any]] = {}

    def _require_bus(self) -> Any:
        bus = self._get_bus()
        if bus is None or not hasattr(bus, "publish"):
            raise DriverConnectionError("Hypervisor MonitorManager requires an initialized EKV bus publisher")
        return bus

    async def _publish_event(self, meta: dict[str, Any], payload: dict[str, Any]) -> None:
        channel = meta["publish_channel"]
        bus = self._get_bus()
        if bus is None or not hasattr(bus, "publish"):
            meta["publish_errors"] = int(meta.get("publish_errors", 0)) + 1
            meta["last_error"] = "No EKV bus publisher available"
            logger.error("Monitor '%s' cannot publish to %s: no bus publisher", meta["monitor_id"], channel)
            return
        try:
            pub_fn = bus.publish
            msg = json.dumps(payload)
            if asyncio.iscoroutinefunction(pub_fn):
                await pub_fn(channel, msg)
            else:
                pub_fn(channel, msg)
            meta["events_published"] = int(meta.get("events_published", 0)) + 1
            meta["last_event_at"] = time.time()
        except Exception as exc:
            meta["publish_errors"] = int(meta.get("publish_errors", 0)) + 1
            meta["last_error"] = str(exc)
            logger.error("Monitor '%s' failed publishing to channel '%s': %s", meta["monitor_id"], channel, exc)

    async def start_monitor(
        self,
        monitor_id: str,
        source_type: str,
        publish_channel: str,
        rules: list[dict[str, Any]],
        *,
        path: Optional[str] = None,
        container_target: Optional[str] = None,
        static_metadata: Optional[dict[str, Any]] = None,
        from_beginning: bool = False,
        startup_wait_sec: float = 60.0,
        liveness_poll_sec: float = 20.0,
        startup_grace_sec: float = 90.0,
    ) -> dict[str, Any]:
        mon_id = str(monitor_id or "").strip()
        if not mon_id:
            raise InvalidParamsError("[1004] start_monitor requires a non-empty 'monitor_id'")
        src_type = str(source_type or "").strip().lower()
        if src_type not in ("file", "container_logs"):
            raise InvalidParamsError(f"[1004] Unsupported monitor source_type '{src_type}' (expected 'file' or 'container_logs')")
        channel = str(publish_channel or "").strip()
        if not channel:
            raise InvalidParamsError("[1004] start_monitor requires a non-empty 'publish_channel'")

        compiled_rules = compile_monitor_rules(rules)
        resolved_path: Optional[str] = None
        if src_type == "file":
            resolved_path = resolve_readable_monitor_path(path or "")
        elif not container_target:
            raise InvalidParamsError("[1004] container_logs monitor requires 'container'")

        # Ensure EKV bus publisher exists right when starting a monitor
        self._require_bus()

        # Replace any existing monitor with identical monitor_id cleanly
        await self.stop_monitor(mon_id)

        meta: dict[str, Any] = {
            "monitor_id": mon_id,
            "source_type": src_type,
            "path": resolved_path,
            "container": container_target,
            "publish_channel": channel,
            "rule_count": len(compiled_rules),
            "static_metadata": dict(static_metadata) if isinstance(static_metadata, dict) else {},
            "started_at": time.time(),
            "events_published": 0,
            "publish_errors": 0,
            "last_event_at": None,
            "last_error": None,
            "from_beginning": bool(from_beginning),
            "startup_wait_sec": float(startup_wait_sec if startup_wait_sec is not None else 60.0),
            "liveness_poll_sec": float(liveness_poll_sec if liveness_poll_sec is not None else 20.0),
            "startup_grace_sec": float(startup_grace_sec if startup_grace_sec is not None else 90.0),
        }
        self._meta[mon_id] = meta

        if src_type == "file":
            task = asyncio.create_task(self._run_file_monitor(meta, compiled_rules))
        else:
            task = asyncio.create_task(self._run_container_logs_monitor(meta, compiled_rules))
        self._tasks[mon_id] = task
        logger.info("Started hypervisor %s monitor '%s' -> %s", src_type, mon_id, channel)

        return {
            "status": "started",
            "monitor_id": mon_id,
            "source_type": src_type,
            "path": resolved_path,
            "container": container_target,
            "publish_channel": channel,
            "rule_count": len(compiled_rules),
        }

    async def stop_monitor(self, monitor_id: str) -> dict[str, Any]:
        mon_id = str(monitor_id or "").strip()
        if not mon_id:
            raise InvalidParamsError("[1004] stop_monitor requires a non-empty 'monitor_id'")
        task = self._tasks.pop(mon_id, None)
        self._meta.pop(mon_id, None)
        stopped = False
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            stopped = True
        elif task is not None:
            stopped = True
        return {"status": "stopped" if stopped else "not_found", "monitor_id": mon_id, "stopped": stopped}

    async def stop_monitors_for_container(self, container_target: str) -> list[str]:
        """Cancels any active monitors bound to `container_target`."""
        clean_target = str(container_target or "").lstrip("/")
        matching = [
            mon_id
            for mon_id, m in list(self._meta.items())
            if (m.get("container") or "").lstrip("/") == clean_target
        ]
        for mon_id in matching:
            await self.stop_monitor(mon_id)
        return matching

    def list_monitors(self, prefix: Optional[str] = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        pfx = str(prefix).strip() if prefix else ""
        for mon_id, meta in sorted(self._meta.items()):
            if pfx and not mon_id.startswith(pfx):
                continue
            task = self._tasks.get(mon_id)
            out.append({
                "monitor_id": mon_id,
                "source_type": meta["source_type"],
                "path": meta.get("path"),
                "container": meta.get("container"),
                "publish_channel": meta["publish_channel"],
                "rule_count": meta["rule_count"],
                "running": bool(task and not task.done()),
                "started_at": meta["started_at"],
                "events_published": meta["events_published"],
                "publish_errors": meta["publish_errors"],
                "last_event_at": meta["last_event_at"],
                "last_error": meta["last_error"],
            })
        return out

    async def close_all(self) -> None:
        for mon_id in list(self._tasks.keys()):
            await self.stop_monitor(mon_id)

    async def _run_file_monitor(self, meta: dict[str, Any], compiled_rules: list[dict[str, Any]]) -> None:
        mon_id = meta["monitor_id"]
        file_path = meta["path"]
        container_target = meta.get("container")
        started_at = meta["started_at"]
        startup_wait = max(0.5, meta["startup_wait_sec"])
        liveness_poll = max(1.0, meta["liveness_poll_sec"])
        startup_grace = max(0.0, meta["startup_grace_sec"])

        try:
            deadline = time.monotonic() + startup_wait
            while self._tasks.get(mon_id) is asyncio.current_task() and not os.path.exists(file_path):
                if time.monotonic() >= deadline:
                    logger.info("Stopping monitor '%s': file '%s' did not appear within %.1fs", mon_id, file_path, startup_wait)
                    return
                await asyncio.sleep(0.5)

            if self._tasks.get(mon_id) is not asyncio.current_task():
                return

            f = open(file_path, "r", encoding="utf-8", errors="replace")
            try:
                cur_ino = os.stat(file_path).st_ino
                if not meta.get("from_beginning"):
                    f.seek(0, os.SEEK_END)
            except OSError:
                cur_ino = None

            last_liveness_check = time.monotonic()
            try:
                while self._tasks.get(mon_id) is asyncio.current_task():
                    line = f.readline()
                    if line:
                        stripped = line.rstrip("\r\n")
                        for ev in evaluate_line_rules(stripped, compiled_rules, meta["static_metadata"], mon_id):
                            await self._publish_event(meta, ev)
                        continue

                    await asyncio.sleep(0.25)

                    now_mono = time.monotonic()
                    if container_target and (time.time() - started_at) >= startup_grace and (now_mono - last_liveness_check) >= liveness_poll:
                        last_liveness_check = now_mono
                        try:
                            alive = await self._is_container_running(container_target)
                        except Exception:
                            alive = True
                        if not alive:
                            logger.info("Bound container '%s' stopped; auto-stopping monitor '%s'", container_target, mon_id)
                            break

                    try:
                        st = os.stat(file_path)
                        if st.st_ino != cur_ino or st.st_size < f.tell():
                            logger.info("Detected rotation/truncation on '%s'; reopening monitor '%s'", file_path, mon_id)
                            f.close()
                            f = open(file_path, "r", encoding="utf-8", errors="replace")
                            cur_ino = st.st_ino
                    except FileNotFoundError:
                        pass
            finally:
                f.close()
        except asyncio.CancelledError:
            logger.info("Cancelled file monitor '%s'", mon_id)
            raise
        except Exception as exc:
            meta["last_error"] = str(exc)
            logger.error("File monitor '%s' terminated with error: %s", mon_id, exc)
        finally:
            if self._tasks.get(mon_id) is asyncio.current_task():
                self._tasks.pop(mon_id, None)
                self._meta.pop(mon_id, None)

    async def _run_container_logs_monitor(self, meta: dict[str, Any], compiled_rules: list[dict[str, Any]]) -> None:
        mon_id = meta["monitor_id"]
        container_target = meta["container"]
        try:
            async for line in self._stream_container_logs(container_target):
                if self._tasks.get(mon_id) is not asyncio.current_task():
                    break
                for ev in evaluate_line_rules(line, compiled_rules, meta["static_metadata"], mon_id):
                    await self._publish_event(meta, ev)
        except asyncio.CancelledError:
            logger.info("Cancelled container_logs monitor '%s'", mon_id)
            raise
        except Exception as exc:
            meta["last_error"] = str(exc)
            logger.error("container_logs monitor '%s' terminated with error: %s", mon_id, exc)
        finally:
            if self._tasks.get(mon_id) is asyncio.current_task():
                self._tasks.pop(mon_id, None)
                self._meta.pop(mon_id, None)
