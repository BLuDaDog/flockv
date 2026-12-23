# FlockV

**A self-hosted, deterministic workflow OS and enterprise AI control plane.**

FlockV combines a declarative Directed Cyclic Graph (DCG) workflow engine, a PostgreSQL + `pgvector` governed catalog, local/hybrid LLM routing, and a zero-build Enterprise Portal into a single self-hosted stack. Every workflow, skill, entity contract, endpoint, and UI module lives as a versioned, policy-governed catalog node—giving you auditable automation with human-in-the-loop (HITL) approval gates and cryptographic pack distribution.

[![License: ELv2](https://img.shields.io/badge/License-Elastic%202.0-blue.svg)](./LICENSE)
[![Release](https://img.shields.io/badge/Core-v0.15.9-teal.svg)](https://github.com/BLuDaDog/flockv)
[![Architecture](https://img.shields.io/badge/Domains-14%20Core-slate.svg)](#architecture--core-14-domains)

> **Demo Video & Screenshots:** *(Coming soon — clean-install walkthrough + live sealed-pack import)*

---

## Why FlockV?

* **Deterministic Workflows Over Black-Box Agents:** Orchestrate multi-step, bounded cyclic workflows (`switch`, loops, transforms, SQL, HTTP, hypervisor, and HITL approval gates) stored as inspectable, revisioned catalog records—never hidden prompts or arbitrary shell execution.
* **Local-First & Hybrid Inference:** Route workloads across local vLLM GPU engines, CPU ONNX embeddings, or cloud APIs via configurable **Workpools**, **Cognitive Profiles**, and **Inference Engines**.
* **Enterprise Security by Default:** Capability-Based Access Control (CBAC), PostgreSQL `FORCE ROW LEVEL SECURITY` with least-privilege runtime roles (`flock_app` / `flock_pack_installer`), zero `SECURITY DEFINER` functions, BIP-340 Schnorr local device pairing, and OIDC SSO.
* **Modular Pack Ecosystem (ML-DSA-87 Sealed & Community):** Extend Core dynamically with unsealed community packs (`.flock.json`) or post-quantum **ML-DSA-87 (CNSA 2.0)** cryptographically sealed commercial packs—installed, upgraded, and uninstalled atomically through the UI without touching Core.
* **Zero-Build Enterprise Portal:** Pure-DOM, strict-CSP web console with Light/Dark themes, live Catalog Browser, visual Workflow Studio, System Topology, Run Monitor, Rooms & Wingman, and dynamic pack UI loading.

---

## Architecture

```mermaid
flowchart TB
    Browser["Enterprise Portal & Webhooks\n(Pure-DOM SPA · Strict CSP)"]
    Gateway["HTTP Edge Gateway\n(BIP-340 Schnorr / OIDC SSO · Optional Caddy TLS)"]

    subgraph Core["FlockV Core Substrates (UDS IPC)"]
        WF["Workflow Engine\n(DCG · HITL Approval Gates)"]
        ID["Identity & CBAC\n(Roles · Sessions · Capabilities)"]
        DB["Database Substrate\n(PostgreSQL + pgvector · FORCE RLS)"]
        EKV["EKV Substrate\n(Ephemeral State & Event Bus)"]
        HV["Hypervisor Substrate\n(Container & Worker Lifecycle)"]
        INF["Inference Router\n(Workpools · Profiles · Local vLLM / Cloud)"]
    end

    Packs["Modular Packs (.flock.json)\nCommunity (Unsealed) · Commercial (ML-DSA-87 Sealed)"]

    Browser <--> Gateway
    Gateway <--> WF
    Gateway <--> ID
    WF <--> DB
    WF <--> EKV
    WF <--> HV
    WF <--> INF
    Packs -. "Atomic Import / Scoped Sync" .-> DB
```

---

## Quick Start (Clean Local Install)

### Prerequisites
* Linux host (or WSL2) with **Docker** and **Python 3.11+**
* Optional: NVIDIA GPU + Container Toolkit for local vLLM inference (runs CPU-only / cloud-API mode out of the box with `FLOCK_INFERENCE_MANAGE_CONTAINERS=false`)

### 1. Clone and Configure
```bash
git clone [https://github.com/BLuDaDog/flockv.git](https://github.com/BLuDaDog/flockv.git)
cd flockv
cp flock.env.example flock.env
```

Edit `flock.env` to match your host path and topology:
```env
FLOCK_INSTANCE=flock
FLOCK_HOST_ROOT=/path/to/flockv
FLOCK_IPC_DIR=/tmp/flock_ipc
FLOCK_PORT_OFFSET=0
FLOCK_INFERENCE_MANAGE_CONTAINERS=false   # Set true on a dedicated GPU host
```

*(Running multiple isolated instances on one host? Set a unique `FLOCK_INSTANCE`, `FLOCK_IPC_DIR`, and `FLOCK_PORT_OFFSET`, e.g. `20000`, to bind the portal at `http://localhost:28085`.)*

### 2. Boot the Stack
```bash
./fos up
```

On first boot, `./fos up` automatically initializes PostgreSQL from `substrate/database/schema/init.sql`, provisions least-privilege runtime credentials under `secrets/`, reconciles the instance root, and launches the Enterprise Portal on `http://localhost:<8085 + FLOCK_PORT_OFFSET>` (`http.caddy` is disabled by default so local installs never conflict on ports 80/443).

### 3. Pair Your Admin Device
1. Open **`http://localhost:8085`** (or `http://localhost:<8085 + offset>`) in your browser.
2. Click **Pair Device** to generate a short pairing code.
3. Authorize your browser as the instance administrator from the host CLI:
   ```bash
   ./fos pair-admin <CODE>
   ```

To tear down the stack cleanly:
```bash
./fos down
```

---

## Core-14 Domains vs. Packs

FlockV Core scopes releases and deploys strictly to **14 Core domains**, so community and commercial packs coexist cleanly and are never overwritten during Core upgrades.

| Layer | Domains | Description |
| :--- | :--- | :--- |
| **Core Kernel (9)** | `cognition`, `database`, `ekv`, `http`, `hypervisor`, `identity`, `inference`, `system`, `workflow` | DCG workflow execution, governed catalog, event bus, edge gateways, container orchestration, CBAC/OIDC identity, and LLM/embedding routing. |
| **Core Workspace & Built-Ins (5)** | `docs`, `room`, `sdlc`, `tracker`, `web` | Collaborative rooms & Wingman assistant, built-in documentation, issue tracker, workflow SDLC studio, and self-hosted web research. |
| **Optional Community Packs** | `gameserver`, `household`, `news` *(distributed separately)* | Unsealed, editable `.flock.json` domain bundles importable via **Administration → Packs & Backups**. |
| **Commercial Sealed Packs** | `triage` *(Automated Incident Triage & RCA)* | Post-quantum **ML-DSA-87** sealed turnkey operations suites with deterministic log reduction, bounded cyclic RCA, HITL remediation gates, and SaaS connectors. |

---

## Core CLI Commands

| Command | Purpose |
| :--- | :--- |
| `./fos up` | Provision directories/secrets, seed fresh DB if empty, and launch all substrates & workers. |
| `./fos down` | Gracefully stop and remove instance containers. |
| `./fos pair-admin <CODE>` | Bind a browser device pairing code to the instance administrator identity. |
| `./fos deploy --dry-run --no-pull` | Preview Core-14 catalog diff and run live gateway smoke checks with zero writes. |
| `./fos pack verify <bundle.flock.json>` | Verify an ML-DSA-87 sealed pack signature and publisher trust chain. |

---

## Security & Governance Model

* **Fail-Closed Validation (`[1004]`):** Workflows enforce explicit typed SQL binds (`$N::type`) and reject missing/malformed inputs rather than falling back to unsafe defaults.
* **Catalog Immutability & FORCE RLS:** Core and sealed pack nodes are protected at the PostgreSQL row level; runtime services connect strictly as non-superuser `flock_app`.
* **Human-in-the-Loop Gates:** High-impact workflows pause at declarative `approval_gate` steps until an authorized operator approves or rejects them in the Portal.
* **No Telemetry / Air-Gap Ready:** Virgin installs make zero external network calls until you configure cloud inference providers, OIDC, or outbound endpoints.

---

## License

FlockV Core is **source-available** under the **[Elastic License 2.0 (ELv2)](./LICENSE)**.

* **You may** self-host, evaluate, modify, and use FlockV freely for personal or internal business use.
* **You may not** provide FlockV to third parties as a hosted or managed service, or circumvent license/pack-seal enforcement.

For commercial sealed packs, managed-service licensing, or enterprise support inquiries, open an issue or reach out via GitHub.
