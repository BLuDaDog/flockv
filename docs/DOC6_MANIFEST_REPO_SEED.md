---

# DOC 6: MASTER MANIFEST, REPOSITORY LAYOUT & SEED SCAFFOLDING SPECIFICATION

---

### 1. Unified Directory Scaffolding

The target repository structure eliminates all monolithic top-level appendage trees (`env/`, `appendages/`, `hyb/`, `svc/`, `dmn/`, `prc/`). Every substrate is self-contained with its own configuration, drivers, and local tests:

```text
flock-os/
├── sdk/                                # Pure, Zero-Dependency Platform Core
│   ├── __init__.py
│   ├── bootstrap.py                    # Dynamic Driver Factory & Class Resolver
│   ├── exceptions.py                   # Canonical Error Taxonomy (Codes 1000–5001)
│   ├── crypto/                         # Pure-Python Elliptic Curve Arithmetic
│   │   ├── __init__.py
│   │   ├── schnorr.py                  # BIP-340 Schnorr Verification & Signing
│   │   └── bech32.py                   # BIP-173 npub / nsec Encoders & Decoders
│   └── interfaces/                     # Formal Abstract Base Classes (ABCs)
│       ├── __init__.py
│       ├── database.py                 # AbstractDatabaseDriver
│       ├── state.py                    # AbstractStateDriver
│       ├── bus.py                      # AbstractBusDriver
│       ├── http.py                     # AbstractHttpDriver
│       ├── hypervisor.py               # AbstractHypervisorDriver
│       ├── identity.py                 # AbstractIdentityDriver
│       ├── inference.py                # AbstractInferenceDriver
│       ├── nostr.py                    # AbstractNostrDriver
│       ├── portal.py                   # AbstractPortalDriver
│       └── workflow.py                 # AbstractWorkflowDriver
│
├── substrate/                          # The 9 Sovereign Substrates
│   ├── database/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/database.sock)
│   │   ├── schema/
│   │   │   └── init.sql                # Tier 2 DDL (PostgreSQL / SQLite)
│   │   └── drivers/                    # Substrate-Owned Driver Implementations
│   │       ├── postgres_driver.py      # asyncpg Production Driver
│   │       └── sqlite_driver.py        # aiosqlite Edge / Standalone Driver
│   │
│   ├── ekv/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/ekv.sock)
│   │   └── drivers/
│   │       ├── redis_state_driver.py   # RESP Key-Value State Driver
│   │       └── redis_bus_driver.py     # RESP Pub/Sub Bus Driver
│   │
│   ├── http/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/http.sock)
│   │   └── drivers/
│   │       └── aiohttp_driver.py
│   │
│   ├── hypervisor/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/hypervisor.sock)
│   │   └── drivers/
│   │       ├── docker_driver.py        # /var/run/docker.sock Manager
│   │       └── podman_driver.py
│   │
│   ├── identity/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/identity.sock)
│   │   └── drivers/
│   │       └── secp256k1_driver.py     # Vaults /run/secrets/node_nsec
│   │
│   ├── inference/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/inference.sock)
│   │   └── drivers/
│   │       ├── vllm_driver.py          # OpenAI / vLLM HTTP Gateway
│   │       ├── ollama_driver.py
│   │       └── proxy_driver.py         # Remote Mesh Inference Offload
│   │
│   ├── nostr/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/nostr.sock) & Edge Listener (7777)
│   │   └── drivers/
│   │       └── relay_mesh_driver.py    # NIP-44 / BIP-340 Mesh Transport
│   │
│   ├── portal/
│   │   ├── config.json
│   │   ├── server.py                   # UDS Listener (/ipc/portal.sock) & Web HTTP (8888)
│   │   ├── static/                     # Canvas UI, WebSocket Cockpit, Flight Radar
│   │   └── drivers/
│   │       └── aiohttp_portal_driver.py
│   │
│   └── workflow/
│       ├── config.json
│       ├── server.py                   # UDS Listener (/ipc/workflow.sock)
│       └── drivers/
│           └── dag_engine_driver.py    # Asynchronous DAG Orchestrator
│
├── tests/                              # Verification Test Suite
│   ├── conftest.py                     # Mock fixtures & tmpfs socket directory
│   ├── test_crypto.py                  # secp256k1 & Bech32 test vectors
│   ├── test_ipc_framing.py             # UDS NDJSON framing & envelope tests
│   ├── test_drivers_resp.py            # KeyDB / Redis state & bus tests
│   ├── test_database_schema.py         # init.sql execution & entity tests
│   └── test_workflow_engine.py         # Multi-step DAG state transitions
│
└── config/
    └── node_manifest.json              # Physical Node Identity & Ecosystem Mapping

```

---

### 2. Physical Node Configuration (`config/node_manifest.json`)

Every physical machine running Flock OS requires a declarative configuration file at `config/node_manifest.json` defining its sovereign identity and active substrates:

```json
{
  "node_id": "node_server_primary",
  "label": "Primary Headless Rig (Dual RTX 3090)",
  "ecosystem_id": "eco_home_cluster",
  "storage_root": "/var/lib/flock",
  "ipc_socket_dir": "/ipc",
  "active_substrates": [
    "database",
    "ekv",
    "http",
    "hypervisor",
    "identity",
    "inference",
    "nostr",
    "portal",
    "workflow"
  ],
  "mesh": {
    "listen_port": 7777,
    "relay_pool": [
      "ws://127.0.0.1:7777",
      "ws://192.0.2.50:7777"
    ]
  },
  "_note": "Historical example; the nostr relay substrate was retired in Batch 12A (local BIP-340 Schnorr auth preserved).",
  "capabilities": {
    "inference": {
      "hardware": "dual_rtx_3090",
      "vram_total_mb": 49152,
      "supported_profiles": ["heavy_reasoning", "fast_orchestrator"]
    },
    "hypervisor": {
      "runtime": "docker",
      "socket_path": "/var/run/docker.sock"
    }
  }
}

```

---

### 3. Step-by-Step Opus Implementation Sequence

When handing this specification package over to Opus, instruct the agent to execute in this strict dependency order:

```text
Stage 1: Foundation (Zero Dependencies)
  1. Seed sdk/exceptions.py (Codes 1000–5001)
  2. Seed sdk/crypto/schnorr.py & bech32.py
  3. Implement sdk/interfaces/ (10 ABC files)
  4. Implement sdk/bootstrap.py (load_driver dynamic loader)
  5. Run test_crypto.py -> PASS

Stage 2: Core Transport & Memory (Loopback Membrane)
  6. Implement substrate/ekv/ & drivers/ (redis_state_driver, redis_bus_driver)
  7. Implement UDS IPC NDJSON server & client primitives (/ipc/*.sock)
  8. Run test_ipc_framing.py & test_drivers_resp.py -> PASS

Stage 3: Durable Storage & Identity
  9. Implement substrate/database/ & drivers/postgres_driver.py (init.sql schema)
  10. Implement substrate/identity/ & drivers/secp256k1_driver.py
  11. Run test_database_schema.py -> PASS

Stage 4: Execution Engine & Compute
  12. Implement substrate/hypervisor/ & drivers/docker_driver.py
  13. Implement substrate/inference/ & drivers/vllm_driver.py
  14. Implement substrate/workflow/ & drivers/dag_engine_driver.py
  15. Run test_workflow_engine.py -> PASS

Stage 5: Mesh Ingress & Presentation
  16. Implement substrate/nostr/ & drivers/relay_mesh_driver.py (Port 7777)
  17. Implement substrate/portal/ & static web cockpit (Port 8888)
  18. Multi-node remote step dispatch integration test -> PASS

```

---


