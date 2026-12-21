# SPDX-License-Identifier: Apache-2.0
"""
Unit test suite verifying Multi-Instance Isolation & Zero-Default Fail-Fast Invariants.
"""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from sdk.exceptions import DriverConnectionError, DriverError, InvalidParamsError
from sdk.interfaces.hypervisor import AbstractHypervisorDriver
from substrate.daemon import SubstrateHost
from substrate.hypervisor.drivers.docker_driver import DockerDriver
from substrate.ekv.drivers.composite_ekv_driver import CompositeEkvDriver
from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
from substrate.ekv.drivers.redis_bus_driver import RedisBusDriver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.inference.drivers.vllm_driver import VllmDriver
from sdk.edge_gateway import _resolve_edge_redis_url


class TestZeroDefaultFailFast:
    """Verifies that missing configuration variables trigger immediate failures (no fallbacks)."""

    def test_daemon_missing_ipc_dir_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_IPC_DIR", raising=False)
        with pytest.raises(ValueError, match="FLOCK_IPC_DIR is required"):
            SubstrateHost("database", ipc_dir=None)

    def test_daemon_missing_env_var_in_config_raises(self, monkeypatch):
        monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/test_ipc")
        monkeypatch.delenv("FLOCK_STATE_URL", raising=False)
        host = SubstrateHost("ekv", ipc_dir="/tmp/test_ipc")
        import asyncio
        with pytest.raises(ValueError, match="FLOCK_STATE_URL.*is unset or empty"):
            asyncio.run(host.initialize_driver())

    def test_composite_ekv_driver_missing_url_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_STATE_URL", raising=False)
        with pytest.raises(ValueError, match="FLOCK_STATE_URL is required"):
            CompositeEkvDriver()

    def test_redis_state_driver_missing_url_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_STATE_URL", raising=False)
        with pytest.raises(ValueError, match="FLOCK_STATE_URL is required"):
            RedisStateDriver()

    def test_redis_bus_driver_missing_url_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_BUS_URL", raising=False)
        monkeypatch.delenv("FLOCK_STATE_URL", raising=False)
        with pytest.raises(ValueError, match="FLOCK_BUS_URL or FLOCK_STATE_URL is required"):
            RedisBusDriver()

    def test_dag_engine_driver_missing_state_url_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_STATE_URL", raising=False)
        with pytest.raises(ValueError, match="FLOCK_STATE_URL is required"):
            DagEngineDriver()

    def test_docker_driver_missing_state_url_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_STATE_URL", raising=False)
        with pytest.raises(ValueError, match="FLOCK_STATE_URL is required"):
            DockerDriver()

    def test_docker_driver_format_container_name_missing_instance_raises(self, monkeypatch):
        monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
        monkeypatch.delenv("FLOCK_INSTANCE", raising=False)
        driver = DockerDriver()
        with pytest.raises(ValueError, match="FLOCK_INSTANCE environment variable is required"):
            driver.format_container_name("engine0")

    def test_docker_driver_reap_orphans_missing_instance_raises(self, monkeypatch):
        monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
        monkeypatch.delenv("FLOCK_INSTANCE", raising=False)
        driver = DockerDriver()
        import asyncio
        with pytest.raises(ValueError, match="FLOCK_INSTANCE environment variable is required"):
            asyncio.run(driver.reap_orphans())

    def test_vllm_driver_missing_manage_containers_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", raising=False)
        with pytest.raises(ValueError, match="FLOCK_INFERENCE_MANAGE_CONTAINERS is required"):
            VllmDriver()

    def test_vllm_driver_invalid_manage_containers_raises(self, monkeypatch):
        monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "invalid_value")
        with pytest.raises(ValueError, match="must be explicitly 'true' or 'false'"):
            VllmDriver()

    def test_edge_gateway_missing_urls_raises(self, monkeypatch):
        monkeypatch.delenv("FLOCK_EDGE_REDIS_URL", raising=False)
        monkeypatch.delenv("FLOCK_STATE_URL", raising=False)
        monkeypatch.delenv("FLOCK_INSTANCE", raising=False)
        with pytest.raises(ValueError, match="FLOCK_STATE_URL or FLOCK_EDGE_REDIS_URL is required"):
            _resolve_edge_redis_url()

    def test_vllm_driver_missing_hf_cache_dir_raises(self, monkeypatch):
        import asyncio
        monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
        monkeypatch.delenv("FLOCK_HF_CACHE_DIR", raising=False)
        driver = VllmDriver(
            hypervisor_socket_path="/nonexistent/hyp.sock",
            db_socket_path="/nonexistent/db.sock",
        )
        with pytest.raises((KeyError, ValueError)):
            asyncio.run(driver.discover_models())

        async def mock_resolve(_p):
            return {
                "profile_id": "embed",
                "model_name": "BAAI/bge-small-en-v1.5",
                "image": "python:3.11-slim",
                "backend": "cpu_onnx",
                "task": "embed",
                "port": 8002,
            }

        driver.resolve_profile = mock_resolve  # type: ignore[method-assign]
        with pytest.raises((KeyError, ValueError)):
            asyncio.run(driver.ensure_worker("embed"))

        monkeypatch.setenv("FLOCK_HF_CACHE_DIR", "   ")
        with pytest.raises(ValueError, match="FLOCK_HF_CACHE_DIR"):
            asyncio.run(driver.ensure_worker("embed"))

    def test_postgres_driver_missing_host_root_or_ipc_raises_and_reconciles(self, monkeypatch):
        import asyncio
        pytest.importorskip("asyncpg")
        from substrate.database.drivers.postgres_driver import PostgresDriver
        driver = PostgresDriver(dsn="postgresql://flock:pass@127.0.0.1:5432/flock")
        monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
        monkeypatch.delenv("FLOCK_HOST_ROOT", raising=False)
        monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc")
        with pytest.raises(DriverConnectionError, match="FLOCK_HOST_ROOT"):
            asyncio.run(driver.connect())

        monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/sandbox")
        monkeypatch.delenv("FLOCK_IPC_DIR", raising=False)
        with pytest.raises(DriverConnectionError, match="FLOCK_IPC_DIR"):
            asyncio.run(driver.connect())

        executed: list[tuple[str, tuple[str, ...]]] = []

        class _FakeTx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

        class _FakeConn:
            def transaction(self):
                return _FakeTx()

            async def execute(self, sql, *args):
                executed.append((sql, args))
                return "UPDATE 1"

        class _FakeAcquire:
            async def __aenter__(self):
                return _FakeConn()

            async def __aexit__(self, *_args):
                return False

        class _FakePool:
            def acquire(self):
                return _FakeAcquire()

        driver._pool = _FakePool()  # type: ignore[assignment]
        asyncio.run(driver._reconcile_instance_root("flockvsbx", "/srv/flock/sandbox", "/tmp/flockvsbx_ipc"))
        assert len(executed) == 1
        sql_text, sql_args = executed[0]
        assert "host_path" in sql_text and "ipc_dir" in sql_text
        assert sql_args == ("flockvsbx", "/srv/flock/sandbox", "/tmp/flockvsbx_ipc")


class TestHypervisorIsolation:
    """Verifies DockerDriver hypervisor network rewriting, mount isolation, env rewriting, and port offsets."""

    @pytest.fixture(autouse=True)
    def setup_env(self, monkeypatch):
        monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
        monkeypatch.setenv("FLOCK_HOST_ROOT", "/srv/flock/sandbox")
        monkeypatch.setenv("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc")
        monkeypatch.setenv("FLOCK_GAMESERVER_DIR", "/srv/shared/gameserver")
        monkeypatch.setenv("FLOCK_HF_CACHE_DIR", "/srv/cache/huggingface")
        monkeypatch.setenv("FLOCK_PORT_OFFSET", "10000")
        monkeypatch.setenv("FLOCK_STATE_URL", "redis://flockvsbx_ekv:6379/0")

    def test_format_container_name(self):
        driver = DockerDriver()
        assert driver.format_container_name("database") == "flockvsbx_database"
        assert driver.format_container_name("flockvsbx_database") == "flockvsbx_database"
        assert driver.format_container_name("engine0") == "flockvsbx_engine0"

    def test_spawn_container_rewrites_network_mounts_env_and_ports(self, monkeypatch):
        driver = DockerDriver()
        created_payloads = []

        async def mock_http_request(method, path, body=None, query_params=None):
            if path.startswith("/containers/") and path.endswith("/json"):
                return 404, {"message": "no such container"}
            if path == "/containers/create":
                created_payloads.append(body)
                return 201, {"Id": "abc123mockid"}
            if "/start" in path:
                return 204, {}
            return 200, {}

        driver._http_request = mock_http_request
        import asyncio

        # Test spawning a container using explicit host-root, gameserver, and HF cache placeholders
        container_id = asyncio.run(driver.spawn_container(
            image="flock-core-python:latest",
            name="household_gateway",
            command=["python3", "/apps/_gateway.py"],
            mounts=[
                {"source": "${ROOT}/domains/household/www", "target": "/apps", "mode": "ro"},
                {"source": "${ROOT}/data/rooms/room_test", "target": "/room", "mode": "rw"},
                {"source": "${ROOT}/data/database", "target": "/data", "mode": "rw"},
                {"source": "${FLOCK_GAMESERVER_DIR}/games/7dtd-ul", "target": "/server", "mode": "rw"},
                {"source": "${FLOCK_HF_CACHE_DIR}/hub", "target": "/root/.cache/huggingface/hub", "mode": "ro"},
            ],
            env={
                "FLOCK_STATE_URL": "redis://flock_ekv:6379/0",
                "FLOCK_DATABASE_URL": "postgresql://flock:flock_pass@flock_postgres:5432/flock",
                "REPO_DIR": "${ROOT}",
            },
            ports={"8090/tcp": 8090, "8443": 8443},
            net_profile="flock_net",
            _trusted_locked_spec=True,
        ))

        assert container_id == "abc123mockid"
        assert len(created_payloads) == 1
        payload = created_payloads[0]

        # 1. Network rewritten to instance net
        assert payload["HostConfig"]["NetworkMode"] == "flockvsbx_net"

        # 2. Mounts expanded from explicit placeholders with zero hardcoded /home/flock leakage
        binds = payload["HostConfig"]["Binds"]
        assert "/srv/flock/sandbox/domains/household/www:/apps:ro" in binds
        assert "/srv/flock/sandbox/data/rooms/room_test:/room:rw" in binds
        assert "/srv/flock/sandbox/data/database:/data:rw" in binds
        assert "/srv/shared/gameserver/games/7dtd-ul:/server:rw" in binds
        assert "/srv/cache/huggingface/hub:/root/.cache/huggingface/hub:ro" in binds
        assert not any("/home/flock" in b for b in binds)

        # Legacy hardcoded /home/flock/flockvos rewrite shim is removed (must fail closed [1003])
        with pytest.raises(DriverError, match="not in trusted allowlist"):
            asyncio.run(driver.spawn_container(
                image="flock-core-python:latest",
                name="legacy_path_blocked",
                mounts=[{"source": "/home/flock/flockvos/domains/household/www", "target": "/apps", "mode": "ro"}],
                _trusted_locked_spec=True,
            ))

        # Unresolved placeholder fails closed [1004]
        with pytest.raises(InvalidParamsError, match="Unresolved placeholder"):
            asyncio.run(driver.spawn_container(
                image="flock-core-python:latest",
                name="unknown_placeholder",
                mounts=[{"source": "${UNKNOWN_VAR}/data", "target": "/data", "mode": "ro"}],
                _trusted_locked_spec=True,
            ))

        # Referencing ${FLOCK_GAMESERVER_DIR} or ${FLOCK_HF_CACHE_DIR} while unset fails closed [1004]
        with monkeypatch.context() as mp:
            mp.delenv("FLOCK_GAMESERVER_DIR", raising=False)
            with pytest.raises(InvalidParamsError, match="FLOCK_GAMESERVER_DIR"):
                asyncio.run(driver.spawn_container(
                    image="flock-core-python:latest",
                    name="missing_gs_env",
                    mounts=[{"source": "${FLOCK_GAMESERVER_DIR}/games/7dtd-ul", "target": "/server", "mode": "rw"}],
                    _trusted_locked_spec=True,
                ))
        with monkeypatch.context() as mp:
            mp.delenv("FLOCK_HF_CACHE_DIR", raising=False)
            with pytest.raises(InvalidParamsError, match="FLOCK_HF_CACHE_DIR"):
                asyncio.run(driver.spawn_container(
                    image="flock-core-python:latest",
                    name="missing_hf_env",
                    mounts=[{"source": "${FLOCK_HF_CACHE_DIR}/hub", "target": "/cache", "mode": "ro"}],
                    _trusted_locked_spec=True,
                ))

        # SEC-08: Host IPC socket directory must remain blocked even with _trusted_locked_spec=True
        with pytest.raises(DriverError, match="Forbidden host mount path"):
            asyncio.run(driver.spawn_container(
                image="flock-core-python:latest",
                name="bad_ipc",
                mounts=[{"source": "/tmp/flock_ipc", "target": "/tmp/flock_ipc", "mode": "rw"}],
                _trusted_locked_spec=True,
            ))

        # 3. Environment rewritten (flock_ekv -> flockvsbx_ekv, flock_postgres -> flockvsbx_postgres, ${ROOT} -> FLOCK_HOST_ROOT)
        env_vars = payload["Env"]
        assert "FLOCK_STATE_URL=redis://flockvsbx_ekv:6379/0" in env_vars
        assert "FLOCK_DATABASE_URL=postgresql://flock:flock_pass@flockvsbx_postgres:5432/flock" in env_vars
        assert "REPO_DIR=/srv/flock/sandbox" in env_vars
        assert not any("flock_ekv" in e for e in env_vars)
        assert not any("flock_postgres" in e for e in env_vars)
        assert not any("/home/flock" in e for e in env_vars)

        # 4. Host ports offset by 10000 (8090 -> 18090, 8443 -> 18443)
        port_bindings = payload["HostConfig"]["PortBindings"]
        assert port_bindings["8090/tcp"] == [{"HostPort": "18090"}]
        assert port_bindings["8443/tcp"] == [{"HostPort": "18443"}]


class TestVllmDriverSandboxSafety:
    """Verifies that vllm_driver never calls hypervisor to spawn/destroy GPU containers when MANAGE_CONTAINERS=false."""

    @pytest.fixture(autouse=True)
    def setup_env(self, monkeypatch):
        monkeypatch.setenv("FLOCK_INSTANCE", "flockvsbx")
        monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")

    def test_vllm_driver_skips_spawn_when_manage_containers_false(self):
        driver = VllmDriver(
            hypervisor_socket_path="/nonexistent/hypervisor.sock",
            db_socket_path="/nonexistent/db.sock",
        )
        assert driver.manage_containers is False
        import asyncio

        # Mock resolve_profile
        async def mock_resolve(p):
            return {
                "profile_id": "default",
                "backend": "vllm",
                "model_name": "Qwen/Qwen2.5-14B-Instruct-AWQ",
                "image": "vllm/vllm-openai:latest",
                "device_id": "1",
                "port": 8001,
                "timeout_sec": 180,
            }
        driver.resolve_profile = mock_resolve

        worker = asyncio.run(driver.ensure_worker("default"))
        assert worker["profile"] == "default"
        assert worker["endpoint"] in ("http://127.0.0.1:8001/v1", "http://172.17.0.1:8001/v1")
        assert "default" in driver._active_workers

        # close() clears active workers without calling destroy_container
        asyncio.run(driver.close())
        assert len(driver._active_workers) == 0


class TestLauncherConfigLoading:
    """Verifies cli/launcher.py logic for port calculation, network aliases, and environment expansion."""

    def test_launcher_validation_missing_env(self):
        # Setting a required variable to empty string prevents flock.env fallback and triggers abort
        for var in [
            "FLOCK_INSTANCE",
            "FLOCK_HOST_ROOT",
            "FLOCK_IPC_DIR",
            "FLOCK_PORT_OFFSET",
            "FLOCK_HF_CACHE_DIR",
        ]:
            env = dict(os.environ)
            env[var] = ""
            cmd = [sys.executable, "cli/launcher.py", "status"]
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
            assert proc.returncode != 0
            assert f"Required configuration variable '{var}' is missing or empty" in proc.stderr

        # FLOCK_GAMESERVER_DIR is optional (#101): Core launcher commands succeed cleanly when unset/empty
        env_no_gs = {k: v for k, v in os.environ.items() if k != "FLOCK_GAMESERVER_DIR"}
        env_no_gs.setdefault("FLOCK_INSTANCE", "flockvsbx")
        env_no_gs.setdefault("FLOCK_HOST_ROOT", "/home/flock/flockvsbx")
        env_no_gs.setdefault("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc")
        env_no_gs.setdefault("FLOCK_PORT_OFFSET", "10000")
        env_no_gs.setdefault("FLOCK_HF_CACHE_DIR", "/home/flock/.cache/huggingface")
        env_no_gs["FLOCK_GAMESERVER_DIR"] = ""
        proc_ok = subprocess.run([sys.executable, "cli/launcher.py", "tunnel"], env=env_no_gs, capture_output=True, text=True)
        assert proc_ok.returncode == 0, proc_ok.stderr
