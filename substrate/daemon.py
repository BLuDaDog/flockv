# SPDX-License-Identifier: Apache-2.0
"""Universal Substrate Daemon Host for FlockV OS with Dynamic Config Bootstrapping."""

from __future__ import annotations

import os
import sys

# Prevent /flockvos/substrate from shadowing Python stdlib 'http'
_script_dir = os.path.dirname(os.path.abspath(__file__))
while _script_dir in sys.path:
    sys.path.remove(_script_dir)

_repo_root = os.path.abspath(os.path.join(_script_dir, ".."))
if _repo_root not in sys.path:
    sys.path.insert(0, _repo_root)

import argparse
import asyncio
import inspect
import json
import logging
import signal
from typing import Any, Optional

from sdk.bootstrap import load_driver
from sdk.exceptions import UnknownActionError
from sdk.ipc.server import UdsServer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
)
logger = logging.getLogger("flock.daemon")

_EXCLUDED_LIFECYCLE_ACTIONS = frozenset({
    "connect", "close", "transaction", "acquire", "prewarm",
    "run", "start", "stop", "shutdown", "initialize", "cleanup",
    "start_background_tasks", "stop_background_tasks",
})


def _merge_action_maps(
    reflected: dict[str, dict[str, Any]],
    *overlays: Any,
    excluded: Optional[set[str] | frozenset[str]] = None,
) -> dict[str, Any]:
    """Merges live reflected RPC signatures with rich descriptions/schemas from driver introspect/manifest."""
    blocked = _EXCLUDED_LIFECYCLE_ACTIONS | set(excluded or ())
    merged: dict[str, Any] = {
        k: dict(v) for k, v in reflected.items() if k not in blocked
    }
    for overlay in overlays:
        if isinstance(overlay, list):
            for k in overlay:
                name = str(k or "").strip()
                if not name or name in blocked:
                    continue
                if name not in merged:
                    merged[name] = {"doc": "", "arguments": [], "parameters": {}}
        elif isinstance(overlay, dict):
            for raw_k, val in overlay.items():
                name = str(raw_k or "").strip()
                if not name or name in blocked:
                    continue
                if name in merged and isinstance(merged[name], dict):
                    base = dict(merged[name])
                    if isinstance(val, str):
                        base["description"] = val
                        if not base.get("doc"):
                            base["doc"] = val
                        merged[name] = base
                    elif isinstance(val, dict):
                        combined = {**base, **val}
                        if "parameters" not in val and "parameters" in base:
                            combined["parameters"] = base["parameters"]
                        if "arguments" not in val and "arguments" in base:
                            combined["arguments"] = base["arguments"]
                        merged[name] = combined
                else:
                    merged[name] = dict(val) if isinstance(val, dict) else val
    return dict(sorted(merged.items(), key=lambda kv: kv[0]))


class SubstrateHost:
    """Manages the lifecycle and RPC dispatch for an individual substrate."""

    def __init__(self, name: str, ipc_dir: Optional[str] = None) -> None:
        resolved_ipc_dir = ipc_dir or os.environ.get("FLOCK_IPC_DIR")
        if not resolved_ipc_dir:
            raise ValueError(f"FLOCK_IPC_DIR is required for substrate '{name}' (via ipc_dir argument or FLOCK_IPC_DIR environment variable)")
        self.name = name
        self.ipc_dir = resolved_ipc_dir
        self.socket_path = os.path.join(resolved_ipc_dir, f"{name}.sock")
        self.driver: Any = None
        self.manifest: Optional[dict[str, Any]] = None
        self.server: Optional[UdsServer] = None
        self._stop_event = asyncio.Event()
        self._load_manifest()

    def _load_manifest(self) -> None:
        """Loads substrate/<name>/manifest.json into self.manifest if present."""
        manifest_path = os.path.join(_repo_root, "substrate", self.name, "manifest.json")
        if not os.path.exists(manifest_path):
            alt_path = f"/flockvos/substrate/{self.name}/manifest.json"
            if os.path.exists(alt_path):
                manifest_path = alt_path

        if os.path.exists(manifest_path):
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    self.manifest = json.load(f)
                logger.info("Loaded manifest for substrate '%s' (tier %s)", self.name, self.manifest.get("tier"))
            except Exception as exc:
                logger.warning("Failed to parse manifest for substrate '%s': %s", self.name, exc)

    async def initialize_driver(self) -> None:
        """
        Dynamically loads /flockvos/substrate/{name}/config.json, resolves
        the active driver class via sdk.bootstrap.load_driver, and awaits connect().
        """
        if self.manifest is None:
            self._load_manifest()

        config_path = os.path.join(_repo_root, "substrate", self.name, "config.json")
        if not os.path.exists(config_path):
            alt_path = f"/flockvos/substrate/{self.name}/config.json"
            if os.path.exists(alt_path):
                config_path = alt_path
            else:
                raise FileNotFoundError(
                    f"Configuration file not found for substrate '{self.name}': {config_path}"
                )

        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)

        active_driver = config.get("active_driver")
        if not active_driver:
            raise ValueError(f"Missing 'active_driver' in configuration for substrate '{self.name}'")

        drivers = config.get("drivers", {})
        driver_entry = drivers.get(active_driver, {})

        kwargs: dict[str, Any] = {}
        if isinstance(driver_entry, dict):
            driver_class_path = driver_entry.get("class", active_driver)
            for k, v in driver_entry.items():
                if k in ("class", "env_var"):
                    continue
                if isinstance(v, str) and v.startswith("env:"):
                    env_var = v[4:]
                    env_val = os.environ.get(env_var)
                    if not env_val:
                        raise ValueError(f"Required environment variable '{env_var}' for config key '{k}' in substrate '{self.name}' is unset or empty.")
                    kwargs[k] = env_val
                elif isinstance(v, str) and v.startswith("${") and v.endswith("}"):
                    env_var = v[2:-1]
                    env_val = os.environ.get(env_var)
                    if not env_val:
                        raise ValueError(f"Required environment variable '{env_var}' for config key '{k}' in substrate '{self.name}' is unset or empty.")
                    kwargs[k] = env_val
                elif not k.startswith("default_"):
                    kwargs[k] = v

            # If custom ipc_dir is configured, remap default socket paths
            if self.ipc_dir != "/tmp/flock_ipc":
                for k, v in list(kwargs.items()):
                    if isinstance(v, str) and v.startswith("/tmp/flock_ipc/"):
                        kwargs[k] = os.path.join(self.ipc_dir, os.path.basename(v))
        elif isinstance(driver_entry, str):
            driver_class_path = driver_entry
            kwargs = config.get("params", {})
        else:
            driver_class_path = active_driver
            kwargs = config.get("params", {})

        logger.info(
            "Bootstrapping substrate '%s' with driver '%s' (active: '%s')",
            self.name,
            driver_class_path,
            active_driver,
        )
        self.driver = load_driver(driver_class_path, **kwargs)

        if hasattr(self.driver, "connect"):
            connect_fn = getattr(self.driver, "connect")
            if asyncio.iscoroutinefunction(connect_fn):
                await connect_fn()
            else:
                connect_fn()

    def _driver_excluded_actions(self) -> set[str]:
        """Collects lifecycle, NON_RPC_METHODS, and @_non_rpc helper names to hide from RPC schemas."""
        excluded: set[str] = set(_EXCLUDED_LIFECYCLE_ACTIONS)
        if self.driver is None:
            return excluded
        for owner in (type(self.driver), self.driver):
            raw_non_rpc = getattr(owner, "NON_RPC_METHODS", None)
            if isinstance(raw_non_rpc, (set, frozenset, list, tuple)):
                excluded.update(str(m).strip() for m in raw_non_rpc if str(m).strip())
        return excluded

    def _reflect_driver_actions(self) -> dict[str, dict[str, Any]]:
        """Reflects public callable RPC methods and signatures from self.driver (excluding helpers/lifecycle)."""
        actions: dict[str, dict[str, Any]] = {}
        if self.driver is None:
            return {"introspect": {"doc": "Introspect substrate actions and objects.", "arguments": ["target"], "parameters": {}}}

        driver_cls = type(self.driver)
        excluded_names = self._driver_excluded_actions()
        for name in dir(self.driver):
            if name.startswith("_") or name in excluded_names:
                continue
            try:
                static_attr = inspect.getattr_static(driver_cls, name, None)
                if isinstance(static_attr, staticmethod) or bool(getattr(static_attr, "_non_rpc", False)):
                    continue
                member = getattr(self.driver, name)
                if not callable(member) or bool(getattr(member, "_non_rpc", False)):
                    continue
                sig = inspect.signature(member)
                args_info: dict[str, Any] = {}
                for p_name, param in sig.parameters.items():
                    if p_name in ("self", "cls"):
                        continue
                    has_default = param.default is not inspect.Parameter.empty
                    is_var = param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
                    default_val = param.default if has_default else None
                    try:
                        json.dumps(default_val)
                    except (TypeError, OverflowError):
                        default_val = str(default_val)
                    args_info[p_name] = {
                        "type": str(param.annotation) if param.annotation != inspect.Parameter.empty else "Any",
                        "default": default_val,
                        "required": (not has_default) and (not is_var),
                    }
                actions[name] = {
                    "doc": inspect.getdoc(member) or "",
                    "arguments": list(args_info.keys()),
                    "parameters": args_info,
                }
            except Exception:
                pass

        actions.setdefault(
            "introspect",
            {"doc": "Introspect substrate actions and objects.", "arguments": ["target"], "parameters": {}},
        )
        return dict(sorted(actions.items(), key=lambda kv: kv[0]))

    async def dispatch(self, req: dict[str, Any]) -> dict[str, Any]:
        """Dynamically dispatches RPC calls to self.driver, retaining health and introspect."""
        action = req.get("action", "")
        params = req.get("params", {})

        if action == "health":
            return {
                "substrate": self.name,
                "status": "healthy",
                "socket": self.socket_path,
                "pid": os.getpid(),
            }

        if action == "introspect":
            target = params.get("target") if isinstance(params, dict) else None
            excluded_names = self._driver_excluded_actions()
            reflected_actions = self._reflect_driver_actions()
            manifest_actions = (self.manifest or {}).get("actions", {}) if isinstance(self.manifest, dict) else None

            # 1. Custom Driver Introspection (Rich Domain Reflection) merged with live reflected RPC signatures
            if hasattr(self.driver, "introspect") and callable(self.driver.introspect):
                try:
                    if asyncio.iscoroutinefunction(self.driver.introspect):
                        driver_res = await self.driver.introspect(target=target)
                    else:
                        driver_res = self.driver.introspect(target=target)

                    is_summary = (not target) or (str(target).strip() == "summary")
                    driver_actions = driver_res.get("actions", {}) if (is_summary and isinstance(driver_res, dict)) else None
                    merged_actions = _merge_action_maps(reflected_actions, manifest_actions, driver_actions, excluded=excluded_names)
                    manifest_runtime = self.manifest.get("runtime") if isinstance(self.manifest, dict) else None
                    if is_summary and isinstance(driver_res, dict):
                        driver_res = {**driver_res, "actions": merged_actions}
                        if isinstance(manifest_runtime, dict):
                            driver_res["runtime"] = manifest_runtime

                    res = {
                        "status": "healthy",
                        "substrate": self.name,
                        "socket": self.socket_path,
                        "pid": os.getpid(),
                        "actions": merged_actions,
                        "objects": driver_res.get("objects", {}) if isinstance(driver_res, dict) else {},
                        "data": driver_res,
                    }
                    if self.manifest is not None:
                        res["manifest"] = self.manifest
                    return res
                except Exception as exc:
                    logger.warning("Custom driver introspect failed for '%s': %s", self.name, exc)

            # 2. Generic Python Reflection Fallback merged with manifest metadata
            actions = _merge_action_maps(reflected_actions, manifest_actions, excluded=excluded_names)
            fallback_data: dict[str, Any] = {
                "substrate": self.name,
                "actions": actions,
                "objects": {},
            }
            manifest_runtime = self.manifest.get("runtime") if isinstance(self.manifest, dict) else None
            if isinstance(manifest_runtime, dict):
                fallback_data["runtime"] = manifest_runtime
            res = {
                "status": "healthy",
                "substrate": self.name,
                "socket": self.socket_path,
                "pid": os.getpid(),
                "actions": actions,
                "objects": {},
                "data": fallback_data,
            }
            if self.manifest is not None:
                res["manifest"] = self.manifest
            return res

        if action == "get_manifest":
            return {
                "status": "ok",
                "substrate": self.name,
                "manifest": self.manifest,
                "data": self.manifest,
            }

        if hasattr(self.driver, action):
            method = getattr(self.driver, action)
            try:
                if asyncio.iscoroutinefunction(method):
                    res = await method(**params)
                else:
                    res = method(**params)
            except TypeError as te:
                logger.warning(f"RPC signature mismatch for '{action}': {te}")
                return {
                    "status": "error",
                    "error": f"InvalidParamsError: {te}"
                }
            return {"status": "ok", "data": res}

        raise UnknownActionError(f"Action '{action}' is not supported by substrate '{self.name}'")

    async def run(self) -> None:
        """Initialize driver, bind UDS server, and handle clean teardown."""
        if self.driver is None:
            await self.initialize_driver()

        os.makedirs(self.ipc_dir, exist_ok=True)
        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass

        self.server = UdsServer(self.socket_path, self.dispatch)
        await self.server.serve()
        logger.info("Substrate '%s' listening on %s", self.name, self.socket_path)

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, lambda: self._stop_event.set())
            except NotImplementedError:
                pass

        await self._stop_event.wait()
        logger.info("Stopping substrate '%s'...", self.name)
        if self.server:
            await self.server.stop()

        if hasattr(self.driver, "close"):
            close_fn = getattr(self.driver, "close")
            if asyncio.iscoroutinefunction(close_fn):
                await close_fn()
            else:
                close_fn()

        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass

        logger.info("Substrate '%s' stopped cleanly.", self.name)


def main() -> None:
    parser = argparse.ArgumentParser(description="FlockV Substrate Daemon")
    parser.add_argument("name", help="Substrate name (e.g. database, ekv, workflow)")
    parser.add_argument("--ipc-dir", default=None, help="Directory for IPC UDS sockets")
    args = parser.parse_args()

    ipc_dir = args.ipc_dir or os.environ.get("FLOCK_IPC_DIR")
    if not ipc_dir:
        sys.exit("[!] Error: FLOCK_IPC_DIR is required (specify --ipc-dir or set FLOCK_IPC_DIR).")

    host = SubstrateHost(args.name, ipc_dir=ipc_dir)
    try:
        asyncio.run(host.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
