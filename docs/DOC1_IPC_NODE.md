# DOC 1: CORE IPC WIRE PROTOCOL, NODE PROVENANCE & ENVELOPE SPECS

---

### 1. Unix Domain Socket (UDS) Transport & Byte-Framing

Local inter-process communication between substrate boundaries utilizes streaming Unix Domain Sockets[cite: 1, 11]. Every substrate hosting inbound RPC listeners binds an atomic domain socket file at a standardized path[cite: 1, 11]:

```text
~/{instance}/ipc/{substrate_slug}.sock

```

*(e.g., `/home/flock/flock-os/ipc/workflow.sock`, `/home/flock/flock-os/ipc/database.sock`)*

#### 1.1 Filesystem Invariants & Permissions

* **Permission Mask**: Sockets MUST initialize with POSIX file mode `0o666` (`rw-rw-rw-`) upon creation. This permits non-root unprivileged worker containers, host drivers, and sandbox sub-processes to connect across container boundary bind-mounts without privilege escalation.


* **Atomic Socket Unlink**: During process startup and shutdown lifecycles, the binding substrate MUST cleanly unlink any stale `.sock` file remaining from previous process crashes before calling `bind()`:
```python
import os

if os.path.exists(socket_path):
    os.unlink(socket_path)
server = await asyncio.start_unix_server(client_connected_cb, path=socket_path)
os.chmod(socket_path, 0o666)

```


* **Directory Mount Invariant**: The host socket directory `~/{instance}/ipc/` is mounted into all substrate containers at `/ipc`[cite: 1, 11].

#### 1.2 Wire Protocol Byte-Framing

* **Framing Convention**: Communication strictly follows **Newline-Delimited JSON (NDJSON)**.
* **Stream Termination**: Every JSON-RPC request and response envelope MUST terminate with a single newline character (`\n`, ASCII `0x0A`).
* **Encoding**: UTF-8 encoded text stream.


* **Payload Invariant**: Sockets MUST NOT use raw byte-length binary headers or chunked transfer encoding. A single line is evaluated as a single, isolated RPC frame. Lines exceeding maximum system payload lengths (default: 32MB) abort with JSON-RPC error `-32600` (`INVALID_REQUEST`).

---

### 2. Universal IPC Request & Response Envelopes

Every substrate invocation—whether executing locally over UDS or serialized across Nostr to a remote node—shares an identical JSON-RPC 2.0 schema structure.

#### 2.1 Inbound RPC Request Envelope

```json
{
  "jsonrpc": "2.0",
  "id": "req_01j8m4n2k8v6d9e0f1g2h3j4k5",
  "action": "database.query",
  "params": {
    "query_name": "workflow.get_active_version",
    "params": {
      "tag": "arc"
    }
  },
  "meta": {
    "trace_id": "trc_99a8b7c6d5e4f3a2",
    "run_id": "run_01j8m4n1a2b3c4d5e6f7g8h9j0",
    "step_id": "s1_fetch_definition",
    "source_node": "node_server_primary",
    "source_substrate": "workflow",
    "source_principal_id": "usr_operator",
    "source_npub": "npub180cvv07tjdrrgpa0j7j7t8q2p9n8m7k6v5l4u3y2w1z0a9b8c7d6e5f4g3",
    "dest_node": "node_server_primary",
    "dest_substrate": "database",
    "timestamp": 1788128800.125,
    "capability_token": "dispatch:database:query"
  }
}

```

##### Field Specifications

* `jsonrpc` *(string, required)*: Exactly `"2.0"`.
* `id` *(string, required)*: Unique request identifier (`req_{uuid4|ulid}`).
* `action` *(string, required)*: Dot-delimited target contract invocation: `{substrate_slug}.{method_name}`.


* `params` *(object, required)*: Key-value arguments passed directly to the target substrate method[cite: 1, 3].
* `meta` *(object, required)*: Complete routing and authorization envelope.


* `trace_id` *(string, required)*: Distributed correlation ID spanning all hops in an execution tree.
* `run_id` *(string, optional)*: Active workflow run ID (if dispatched from a workflow execution)[cite: 1, 6].
* `step_id` *(string, optional)*: Active step identifier in the workflow DAG[cite: 1, 6].
* `source_node` *(string, required)*: Identifying slug or node ID of the calling machine.


* `source_substrate` *(string, required)*: Substrate initiating the request.


* `source_principal_id` *(string, required)*: Identity principal ID of the initiator (`usr_*` or `ident_*`).


* `source_npub` *(string, required)*: Bech32-encoded public key used by the calling device[cite: 1, 3].
* `dest_node` *(string, required)*: Target machine identifier.


* `dest_substrate` *(string, required)*: Target receiving substrate.


* `timestamp` *(float, required)*: High-resolution UNIX epoch timestamp (`time.time()`).
* `capability_token` *(string, required)*: Exact CBAC authorization token claimed by the caller.





#### 2.2 Standard Success Response Envelope

```json
{
  "jsonrpc": "2.0",
  "id": "req_01j8m4n2k8v6d9e0f1g2h3j4k5",
  "status": "success",
  "result": {
    "workflow_id": "wf_arc",
    "version": 1,
    "render_mode": "standard"
  },
  "telemetry": {
    "trace_id": "trc_99a8b7c6d5e4f3a2",
    "duration_ms": 1.42,
    "completed_at": 1788128800.12642
  }
}

```

---

### 3. Dual-Node Provenance & Telemetry Envelope

Execution provenance must explicitly identify **where an operation was orchestrated** versus **where it physically executed**, without introducing redundant boolean flags.

#### 3.1 Telemetry Emission Schema

Published to `telemetry:events` (EKV PubSub) and persisted in execution records:

```json
{
  "event": "telemetry_step_completed",
  "trace_id": "trc_99a8b7c6d5e4f3a2",
  "run_id": "run_01j8m4n1a2b3c4d5e6f7g8h9j0",
  "step_id": "s2_generate_reasoning",
  
  "orchestrator_node": "node_server_primary",
  "executor_node": "node_desktop_3070",
  
  "substrate": "inference",
  "action": "inference.generate",
  "status": "success",
  "duration_ms": 1842.15,
  "timestamp": 1788128802.968
}

```

#### 3.2 Evaluation Rules & Data Flow

1. **Implicit Locality Rule**:
* No `is_remote` or `execution_locality` string fields are stored in the database or transmitted over the wire.


* The consuming client (UI, CLI, or Portal view composer) evaluates locality dynamically:

$$\text{is\_remote} = (\text{orchestrator\_node} \neq \text{executor\_node})$$




2. **Worker Node Obligation**:
* A remote worker node (`node_desktop_3070`) receives a payload, completes the step, and emits a telemetry envelope to its *local* event bus and telemetry log containing `executor_node: "node_desktop_3070"`.
* The worker has no awareness of other steps in the orchestrator's DAG.


3. **Orchestrator Node Obligation**:
* The orchestrating node (`node_server_primary`) retains ownership of the run.


* Upon receiving the completed payload back from the worker, the orchestrator appends the remote execution data into the global audit trace and advances the step index in PostgreSQL[cite: 1, 6].



---

### 4. Standard Error Registry & Failure Envelope

When an operation fails, the receiving substrate halts execution, constructs an explicit JSON-RPC error response, and returns it over the stream.

#### 4.1 Error Response Envelope

```json
{
  "jsonrpc": "2.0",
  "id": "req_01j8m4n2k8v6d9e0f1g2h3j4k5",
  "status": "error",
  "error": {
    "code": 2000,
    "name": "CAPABILITY_DENIED",
    "message": "CAPABILITY_DENIED: caller='portal' action='dispatch.call' resource='database.query'",
    "data": {
      "caller": "portal",
      "action": "database.query",
      "resource": "database.query",
      "required_capability": "dispatch:database:query"
    }
  }
}

```

#### 4.2 Standardized JSON-RPC Error Taxonomy

Mismatches between string names and integer codes cause serialization failures. All substrates MUST map exceptions to this exact numeric registry:

| Code | Name | Exception Class | Description |
| --- | --- | --- | --- |
| **`1000`** | `UNKNOWN_ACTION` | `UnknownActionError` | The method or contract action is not registered on the target substrate.

 |
| **`1001`** | `INVALID_PARAMS` | `InvalidParamsError` | Payload failed structural or JSON-schema parameter validation.

 |
| **`1002`** | `TASK_EXECUTION_ERROR` | `TaskExecutionError` | Unclassified runtime failure during task execution.

 |
| **`2000`** | `CAPABILITY_DENIED` | `SecurityCapabilityError` | Inbound request lacks the required CBAC capability grant.

 |
| **`2001`** | `APPROVAL_REQUIRED` | `ApprovalRequiredException` | Action intercepted by a Human-in-the-Loop (HITL) gate.

 |
| **`2002`** | `APPROVAL_REJECTED` | `ApprovalRejectedException` | An authorized principal explicitly rejected this action's approval.

 |
| **`2003`** | `APPROVAL_EXPIRED` | `ApprovalExpiredException` | Approval window elapsed without receiving a valid signature.

 |
| **`5000`** | `DRIVER_ERROR` | `DriverError` | Underlying vendor driver (PostgreSQL, Docker, vLLM) failed.

 |
| **`5001`** | `DRIVER_UNAVAILABLE` | `DriverConnectionError` | Target substrate or backing engine socket connection lost/unreachable.

 |

#### 4.3 Interactive Approval Protocol (`2001 APPROVAL_REQUIRED`)

When an action matches a gate configured in the capability matrix:

1. The target substrate aborts immediate execution and generates a unique `approval_id` (`apr_{uuid4}`).


2. It calculates the SHA-256 digest of the invocation parameters (`params_hash`).


3. It publishes the approval request to `approvals:requests` on the local bus[cite: 1, 3].
4. It raises `ApprovalRequiredException` (Code `2001`), transmitting the following `data` dictionary back over IPC:
```json
{
  "approval_id": "apr_f8b7c6d5e4a3",
  "action": "hypervisor.spawn_container",
  "params_hash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "required_role": "admin"
}

```



[cite: 1, 3]
5. The calling workflow suspends its state machine until an authenticated signature arrives on `approvals:resolved`[cite: 1, 3, 20].

---

### 5. Intra-Node vs. Inter-Node Routing Protocol

The caller substrate delegates transport selection based strictly on node address evaluation:

```text
                                Caller Invokes Action
                                          │
                         Inspect: dest_node == local_node?
                                          │
                   ┌──────────────────────┴──────────────────────┐
                   ▼                                             ▼
                 YES                                             NO
        (Intra-Node Dispatch)                         (Inter-Node Dispatch)
                   │                                             │
                   ▼                                             ▼
         Open Unix Domain Socket                       Package Nostr Envelope
        /ipc/{dest_substrate}.sock                    Wrap in Kind 20001 Ephemeral
                   │                                             │
                   ▼                                             ▼
          Verify Socket Permissions                   Sign via local identity substrate
           Send Raw JSON Frame                         Transmit to Ecosystem Relay Pool
                   │                                             │
                   ▼                                             ▼
            Direct Execution                             Remote Node nostr Substrate
          Receive Direct Return                         Receives, Verifies BIP-340 Sig
                                                        Routes to its local /ipc/{dest}.sock

```

#### 5.1 Intra-Node Evaluation (`source_node == dest_node`)

* **Transport**: Direct Unix Domain Socket stream.


* **Security Model**: OS-level kernel file ownership and socket permissions guarantee origin authenticity. No signature validation overhead is incurred.


* **Latency Guarantee**: Sub-millisecond execution ($< 1.0\text{ms}$ dispatch overhead).



#### 5.2 Inter-Node Evaluation (`source_node != dest_node`)

* **Transport**: Nostr Mesh Network using Kind 20001 (Ephemeral Event) or NIP-44 encrypted unicast.


* **Security Model**:
1. The calling substrate forwards the packet to `/ipc/nostr.sock`.


2. The local `nostr` substrate queries `/ipc/identity.sock` to sign the payload using the host's 32-byte private key (`nsec`) using pure BIP-340 Schnorr math.


3. The signed frame transmits to the Ecosystem relay.


4. The remote node's `nostr` substrate verifies the signature against its authorized `auth:pubkeys` whitelist in memory.


5. Upon verification, the remote `nostr` substrate strips the transport envelope and pipes the inner JSON-RPC payload directly to `/ipc/{dest_substrate}.sock` on its own machine.




* **Failure Handling**: If the remote node fails to acknowledge within the step's configured timeout window, the initiating workflow marks the step as timed out and dispatches to an Ecosystem fallback node if defined.
