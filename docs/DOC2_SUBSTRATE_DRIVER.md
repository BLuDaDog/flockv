# DOC 2: SUBSTRATE DOMAIN CARDS & DRIVER MODULARITY SPECIFICATIONS

---

### 1. Architectural Invariants

Flock OS is strictly decoupled into 9 sovereign, non-prefixed microkernel substrates.

1. **Zero-Prefix Naming Invariant**: Substrates MUST NOT use legacy prefixes (`sys-`, `flock_`, `app-`). The canonical slug identifiers are: `database`, `ekv`, `http`, `hypervisor`, `identity`, `inference`, `nostr`, `portal`, and `workflow`.
2. **Substrate Isolation Invariant**: Each substrate directory lives at `~/{instance}/substrate/{substrate_slug}/`.
3. **Driver Locality Invariant**: Drivers are not packaged inside the global SDK. Drivers MUST reside strictly inside the substrate directory that owns the domain contract: `~/{instance}/substrate/{substrate_slug}/drivers/`.
4. **Driver Contract Invariant**: All drivers implement the abstract interfaces declared in `sdk/interfaces/`. Drivers MUST NOT import other drivers.


5. **Drop-in Plugability**: Users can add or replace drivers by dropping a single Python file into `substrate/{substrate_slug}/drivers/` and updating the substrate configuration. Zero monorepo file merging is permitted.

---

### 2. The 9 Substrate Domain Cards

#### 2.1 `database` Substrate

* **Primary Role**: The system of record for platform configuration, immutable workflow definitions, execution run states, audit ledgers, and user domain entities.
* **Bound Socket**: `/ipc/database.sock` (mode `0o666`).


* **Locality**: **Can Proxy**. May run locally or point out-of-band to a remote PostgreSQL instance over standard network connection pools.
* **Driver Location**: `substrate/database/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/database.py` (`AbstractDatabaseDriver`).


* **Exposed Actions**:
* `database.query`: Execute a parameterized SQL query or named platform query template.
* `database.execute`: Execute transactional SQL statements (insert, update, delete).


* `database.get_entity`: Retrieve a scoped user entity by scope type and key.
* `database.put_entity`: Store or upsert a scoped user entity.


* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "postgres",
  "drivers": {
    "postgres": {
      "class": "substrate.database.drivers.postgres_driver.PostgresDriver",
      "dsn": "postgresql://flock:secret@127.0.0.1:5432/flock_db",
      "min_pool_size": 5,
      "max_pool_size": 20
    },
    "sqlite": {
      "class": "substrate.database.drivers.sqlite_driver.SqliteDriver",
      "db_path": "/data/database/flock.db"
    }
  }
}

```



---

#### 2.2 `ekv` Substrate

* **Primary Role**: High-speed, in-memory ephemeral key-value storage, temporary step scratchpads, and volatile pub/sub event broadcasting.
* **Bound Socket**: `/ipc/ekv.sock` (mode `0o666`).


* **Locality**: **Local Only**. Hard memory latency requirement ($< 0.5\text{ms}$). Must sit on loopback or host `tmpfs`. No cross-node memory bleeding or synchronization.
* **Driver Location**: `substrate/ekv/drivers/`.
* **Abstract Interfaces Implemented**:
* `sdk/interfaces/state.py` (`AbstractStateDriver`).


* `sdk/interfaces/bus.py` (`AbstractBusDriver`).




* **Exposed Actions**:
* `ekv.get`: Retrieve string/JSON value by key.
* `ekv.set`: Set key-value pair with optional TTL (`ex`) and condition (`nx`).
* `ekv.del`: Remove a key.
* `ekv.publish`: Broadcast message payload to a local Pub/Sub channel.
* `ekv.subscribe`: Register subscriber to a channel or glob pattern.


* **Configuration Schema (`config.json`)**:
```json
{
  "state_driver": "substrate.ekv.drivers.redis_state_driver.RedisStateDriver",
  "bus_driver": "substrate.ekv.drivers.redis_bus_driver.RedisBusDriver",
  "endpoint": "redis://127.0.0.1:6379/0"
}

```



---

#### 2.3 `http` Substrate

* **Primary Role**: The isolated external egress HTTP client and inbound webhook gateway. Prevents arbitrary external networking across other internal substrates. Vaults egress API tokens in memory.


* **Bound Socket**: `/ipc/http.sock` (mode `0o666`).


* **Locality**: **Local Only**. Binds host ingress ports (e.g., `8443`) and secures local credential secrets.
* **Driver Location**: `substrate/http/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/http.py` (`AbstractHttpDriver`).
* **Exposed Actions**:
* `http.request`: Execute outbound HTTP/HTTPS request with optional credential injection.
* `http.set_credential`: Store provider bearer token/API key in memory.


* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "aiohttp",
  "drivers": {
    "aiohttp": {
      "class": "substrate.http.drivers.aiohttp_driver.AioHttpDriver",
      "timeout_seconds": 30.0
    },
    "httpx": {
      "class": "substrate.http.drivers.httpx_driver.HttpxDriver"
    }
  }
}

```



---

#### 2.4 `hypervisor` Substrate

* **Primary Role**: Physical and containerized process manager. Controls Docker, Podman, or native OS sub-processes, sandboxes, and orphan process reaping.


* **Bound Socket**: `/ipc/hypervisor.sock` (mode `0o666`).


* **Locality**: **Local Only**. Mounts host `/var/run/docker.sock` or process control APIs directly to govern host execution.
* **Driver Location**: `substrate/hypervisor/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/hypervisor.py` (`AbstractHypervisorDriver`).
* **Exposed Actions**:
* `hypervisor.spawn_container`: Instantiate containerized sandbox or process worker.


* `hypervisor.stop_container`: Terminate active container.


* `hypervisor.list_active`: Inspect currently running sandbox instances.
* `hypervisor.reap_orphans`: Clean dangling containers or volumes.


* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "docker",
  "drivers": {
    "docker": {
      "class": "substrate.hypervisor.drivers.docker_driver.DockerDriver",
      "socket_path": "/var/run/docker.sock"
    },
    "podman": {
      "class": "substrate.hypervisor.drivers.podman_driver.PodmanDriver",
      "socket_path": "/run/user/1000/podman/podman.sock"
    }
  }
}

```



---

#### 2.5 `identity` Substrate

* **Primary Role**: Cryptographic key management, BIP-340 Schnorr signature derivation, and Bech32 address management. Protects the node's sovereign private key.


* **Bound Socket**: `/ipc/identity.sock` (mode `0o666`).


* **Locality**: **Local Only**. Vaults `/run/secrets/node_nsec`. A sovereign node never exposes or proxies its private key.


* **Driver Location**: `substrate/identity/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/identity.py` (`AbstractIdentityDriver`).
* **Exposed Actions**:
* `identity.get_node_pubkey`: Return node's `npub` and hex public key.
* `identity.sign_payload`: Produce 64-byte BIP-340 Schnorr signature over message digest.


* `identity.verify_signature`: Validate BIP-340 signature against public key.


* `identity.resolve_principal`: Map Nostr public key to canonical identity principal.




* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "secp256k1",
  "drivers": {
    "secp256k1": {
      "class": "substrate.identity.drivers.secp256k1_driver.Secp256k1Driver",
      "key_path": "/run/secrets/node_nsec"
    }
  }
}

```



---

#### 2.6 `inference` Substrate

* **Primary Role**: Stateless matrix multiplication, LLM token generation, embeddings, and Model Profile execution.
* **Bound Socket**: `/ipc/inference.sock` (mode `0o666`).


* **Locality**: **Can Proxy**. Nodes without hardware compute (GPUs) offload requests transparently across Nostr/HTTP to worker nodes.
* **Driver Location**: `substrate/inference/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/inference.py` (`AbstractInferenceDriver`).
* **Exposed Actions**:
* `inference.generate`: Execute generation with model profile, prompt, sampling parameters, and optional thinking mode.


* `inference.embed`: Generate dense vector embeddings for input strings.
* `inference.list_models`: Inspect resident models, VRAM usage, and active backends.


* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "vllm",
  "drivers": {
    "vllm": {
      "class": "substrate.inference.drivers.vllm_driver.VllmDriver",
      "endpoint": "http://127.0.0.1:8000/v1"
    },
    "ollama": {
      "class": "substrate.inference.drivers.ollama_driver.OllamaDriver",
      "endpoint": "http://127.0.0.1:11434"
    },
    "proxy": {
      "class": "substrate.inference.drivers.proxy_driver.RemoteProxyDriver",
      "remote_node_id": "node_desktop_3090"
    }
  }
}

```



---

#### 2.7 `nostr` Substrate

> **Retired in Batch 12A:** The `nostr` relay substrate and container (`substrate/nostr/`, `nostr.sock`) have been retired. Local BIP-340 Schnorr signing and device-pairing verification remain active in the `identity` substrate and `sdk/edge_gateway.py`.

* **Primary Role**: Secure mesh network bridge, WebSocket wire adapter, and inter-node routing. Enforces Nostr relay synchronization and validates incoming BIP-340 signatures.


* **Bound Socket**: `/ipc/nostr.sock` (mode `0o666`).


* **Locality**: **Local Only**. Binds host mesh port `7777` and interfaces with host network interfaces.


* **Driver Location**: `substrate/nostr/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/nostr.py` (`AbstractNostrDriver`).
* **Exposed Actions**:
* `nostr.send_event`: Sign and broadcast a Nostr event envelope (Kinds 20001, 30078, etc.) to the mesh.
* `nostr.subscribe_relay`: Establish subscription filter over configured relay pool.


* `nostr.dispatch_remote`: Package a universal IPC envelope and transmit to destination node.


* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "relay_mesh",
  "drivers": {
    "relay_mesh": {
      "class": "substrate.nostr.drivers.relay_mesh_driver.RelayMeshDriver",
      "relays": ["ws://127.0.0.1:7777", "wss://relay.damus.io"],
      "listen_port": 7777
    }
  }
}

```



---

#### 2.8 `portal` Substrate

* **Primary Role**: Presentation shell, Web UI serving (HTTP port `8888`), WebSocket connection router, and visual canvas renderer.


* **Bound Socket**: `/ipc/portal.sock` (mode `0o666`).


* **Locality**: **Can Proxy**. Headless satellite nodes run without `portal`; operators access UI hosted on any portal-enabled node.
* **Driver Location**: `substrate/portal/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/portal.py` (`AbstractPortalDriver`).
* **Exposed Actions**:
* `portal.broadcast`: Push real-time event updates to active web browser sessions.
* `portal.register_view`: Mount modular pane or composite dashboard layout.




* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "aiohttp_portal",
  "drivers": {
    "aiohttp_portal": {
      "class": "substrate.portal.drivers.aiohttp_portal_driver.AioHttpPortalDriver",
      "host": "0.0.0.0",
      "port": 8888,
      "static_dir": "static"
    }
  }
}

```



---

#### 2.9 `workflow` Substrate

* **Primary Role**: The nervous system of Flock OS. The sovereign orchestrator of execution runs, DAG evaluation, step state machine transitions, and HITL approval checkpoints.
* **Bound Socket**: `/ipc/workflow.sock` (mode `0o666`).


* **Locality**: **Local Only**. Every node must run its own local `workflow` engine to resolve triggers, evaluate local capability matrices, and coordinate outbound task dispatches.
* **Driver Location**: `substrate/workflow/drivers/`.
* **Abstract Interfaces Implemented**: `sdk/interfaces/workflow.py` (`AbstractWorkflowDriver`).
* **Exposed Actions**:
* `workflow.trigger_run`: Initialize and execute an immutable DAG workflow run by tag or workflow ID.


* `workflow.resume_run`: Advance a suspended workflow following approval resolution.
* `workflow.cancel_run`: Abort in-flight DAG execution.
* `workflow.get_run_state`: Inspect active execution context, completed step checkpoints, and runtime telemetry.


* **Configuration Schema (`config.json`)**:
```json
{
  "active_driver": "dag_engine",
  "drivers": {
    "dag_engine": {
      "class": "substrate.workflow.drivers.dag_engine_driver.DagEngineDriver",
      "max_concurrent_runs": 100,
      "step_timeout_seconds": 300
    }
  }
}

```



---

### 3. Dynamic Driver Loading Architecture (`sdk/bootstrap.py`)

Substrates dynamically load their drivers using configuration reflection. Drivers are never hardcoded in core Python runtime files.

```text
       Substrate Startup
              │
              ▼
       Read config.json ──────► Extract `active_driver` & Driver Class Dotpath
              │
              ▼
   sdk.bootstrap.load_driver(class_dotpath, **kwargs)
              │
              ├──► importlib.import_module(module_path)
              └──► getattr(module, class_name)(**kwargs)
              │
              ▼
      Instantiated Driver Object (Conforms to Abstract Interface)

```

#### Canonical Bootstrap Resolver (`sdk/bootstrap.py`)

```python
# SPDX-License-Identifier: Apache-2.0
"""
Universal Dynamic Driver Bootstrapper for Flock OS Substrates.
Loads modular drivers by dotpath without static SDK coupling.
"""

from __future__ import annotations

import importlib
from typing import Any, Type, TypeVar

T = TypeVar("T")


def load_driver(driver_class_path: str, expected_interface: Type[T], **kwargs: Any) -> T:
    """
    Dynamically imports and instantiates a substrate driver.

    Args:
        driver_class_path: Full Python dotpath (e.g. 'substrate.ekv.drivers.redis_state_driver.RedisStateDriver').
        expected_interface: Abstract base class the driver must implement.
        **kwargs: Configuration arguments passed directly to the driver constructor.

    Returns:
        Instantiated driver conforming to expected_interface.

    Raises:
        TypeError: If the resolved driver does not implement expected_interface.
        ImportError: If the driver file or module cannot be resolved.
    """
    module_path, class_name = driver_class_path.rsplit(".", 1)
    module = importlib.import_module(module_path)
    driver_class = getattr(module, class_name)

    if not issubclass(driver_class, expected_interface):
        raise TypeError(
            f"Driver '{driver_class_path}' violates contract: does not implement {expected_interface.__name__}"
        )

    return driver_class(**kwargs)

```

---

### 4. Step-by-Step Custom Driver Development Guide

To add a custom driver without touching any core system code:

#### Step 1: Identify Contract Interface

Inspect the contract in `sdk/interfaces/{domain}.py`. For instance, a NATS JetStream bus driver must fulfill `AbstractBusDriver`:

```python
class AbstractBusDriver(ABC):
    @abstractmethod
    async def publish(self, channel: str, message: str) -> int: ...
    @abstractmethod
    async def subscribe(self, channel: str, callback: Callable[[str, str], Coroutine[Any, Any, None]]) -> str: ...
    @abstractmethod
    async def unsubscribe(self, subscription_id: str) -> bool: ...
    @abstractmethod
    async def listen(self, channel: str) -> AsyncIterator[tuple[str, str]]: ...
    @abstractmethod
    async def close(self) -> None: ...

```

#### Step 2: Implement Driver File

Create a single isolated file inside the owning substrate's drivers directory:
`substrate/ekv/drivers/nats_bus_driver.py`:

```python
# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations
from typing import Any, AsyncIterator, Callable, Coroutine, Optional
from sdk.interfaces.bus import AbstractBusDriver

class NatsBusDriver(AbstractBusDriver):
    def __init__(self, url: Optional[str] = None) -> None:
        self.url = url or "nats://127.0.0.1:4222"
        # driver client initialization

    async def publish(self, channel: str, message: str) -> int:
        # implementation
        return 1

    async def subscribe(self, channel: str, callback: Callable[[str, str], Coroutine[Any, Any, None]]) -> str:
        # implementation
        return "sub_id"

    async def unsubscribe(self, subscription_id: str) -> bool:
        return True

    async def listen(self, channel: str) -> AsyncIterator[tuple[str, str]]:
        # yield (channel, payload)
        ...

    async def close(self) -> None:
        pass

```

#### Step 3: Register in Substrate Configuration

Update `substrate/ekv/config.json`:

```json
{
  "bus_driver": "substrate.ekv.drivers.nats_bus_driver.NatsBusDriver",
  "bus_url": "nats://127.0.0.1:4222"
}

```

#### Step 4: Verification

Upon booting `ekv`, `sdk.bootstrap` loads `NatsBusDriver`, confirms `issubclass(..., AbstractBusDriver)`, and binds the channel router. No core SDK code, git merges, or edits to other driver files are required.
