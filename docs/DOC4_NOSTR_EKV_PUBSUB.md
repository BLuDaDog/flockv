# DOC 4: NOSTR MESH INGRESS, EPHEMERAL EKV PUB/SUB & SECURITY LAYERS

> **Status Note (Batch 12A):** The `nostr` relay mesh substrate (`substrate/nostr/`, `/ipc/nostr.sock`, port `7777`) has been retired. This document is retained for historical context on BIP-340 Schnorr signatures and EKV pub/sub channels; local BIP-340 device pairing remains active in `identity` and `sdk/edge_gateway.py`.

---

### 1. Nostr Mesh Ingress/Egress Wire Protocol

The `nostr` substrate serves as the authenticated network perimeter and inter-node routing boundary for Flock OS. External WAN network packets never enter the internal substrate IPC socket ring directly.

#### 1.1 Ingress Event Taxonomy & Kinds

Cross-node mesh traffic and edge interactions map strictly to standard and custom Nostr event kinds:

* **Kind 20001 (Universal IPC Remote Dispatch — Ephemeral)**: High-speed, stateless inter-node RPC execution envelopes. Relays broadcast ephemeral events immediately and **MUST NOT** commit them to persistent relay storage.


* **Kind 20002 (Decentralized Capability Task Claim — Ephemeral)**: Broadcast from an initiating orchestrator to announce unassigned compute tasks across an ecosystem cluster, followed by worker `CLAIM` frames.


* **Kind 30078 (Parameterized Replaceable Application Data)**: Authenticated cluster state synchronization (e.g., shared workflow templates, identity roster updates, model catalog advertisements).


* **Kind 24133 (NIP-46 Remote Signer / RPC)**: Nostr Connect remote signing and administrative capability grants.


* **Kind 1 & Kind 42 / NIP-28 (Channel & Room Chat Messages)**: Multi-party collaboration, operator chat streams, and public relay collaboration channels.



#### 1.2 The Kind 20001 Remote Execution Envelope

When an execution hop targets a remote node (`dest_node != source_node`), the local `nostr` substrate packages the call into a Kind 20001 event:

```json
{
  "id": "4f9d2a8b7c6e5d4a3b2c1e0f9a8b7c6e5d4a3b2c1e0f9a8b7c6e5d4a3b2c1e0f",
  "pubkey": "180cvv07tjdrrgpa0j7j7t8q2p9n8m7k6v5l4u3y2w1z0a9b8c7d6e5f4g321a",
  "created_at": 1788128801,
  "kind": 20001,
  "tags": [
    ["d", "flock:ipc:dispatch"],
    ["t", "eco_home_cluster"],
    ["p", "c4d5e6f7g8h9j0180cvv07tjdrrgpa0j7j7t8q2p9n8m7k6v5l4u3y2w1z0a9b8c"],
    ["substrate", "inference"],
    ["action", "inference.generate"],
    ["trace_id", "trc_99a8b7c6d5e4f3a2"]
  ],
  "content": "<NIP-44 Encrypted Ciphertext Payload>",
  "sig": "e907831f4790223163346c071661320aec84b395fb03a6dc725230a10f2d8426227f2ca504cde397347b1e02941514b20790d826215d16985140026366b288dc"
}

```

##### Tag Definitions

* `d`: Unique dispatch identifier or routing topic.
* `t`: Ecosystem identifier (`eco_*`) to scope relay listening filters.
* `p`: Target node hex public key (`dest_npub` decoded).
* `substrate`: Target substrate on the remote node (`inference`, `database`, etc.).


* `action`: Contract action being invoked.
* `trace_id`: Distributed execution trace identifier passed through for provenance logging.
* `content`: UTF-8 JSON parameter dictionary encrypted via NIP-44 versioned XChaCha20-Poly1305.

---

### 2. Multi-Layer Security Architecture

Every inbound and outbound message passes through a three-tier defense perimeter:

```text
┌────────────────────────────────────────────────────────────────────────┐
│                        FLOCK OS PERIMETER SECURITY                     │
├───────────────────┬────────────────────────────────────────────────────┤
│ 1. Transport      │ Authenticated Private Relays (NIP-42 Auth) or      │
│    Isolation      │ Direct Encrypted WebSockets on Port 7777[cite: 1, 2].          │
├───────────────────┼────────────────────────────────────────────────────┤
│ 2. Point-to-Point │ NIP-44 (Versioned XChaCha20-Poly1305 AEAD).        │
│    Encryption     │ Payloads sealed using recipient npub. Decryptable  │
│                   │ only by destination node's private nsec in identity│
├───────────────────┼────────────────────────────────────────────────────┤
│ 3. Sovereign      │ BIP-340 Schnorr signature verification over SHA-256│
│    Authentication │ payload hash. Inbound keys policed against local   │
│                   │ whitelist; unknown keys quarantined immediately[cite: 1, 2].   │
└───────────────────┴────────────────────────────────────────────────────┘

```

#### 2.1 Perimeter Ingress Pipeline

1. **WebSocket Framing**: Connection arrives at `nostr` edge listener (host port `7777`).


2. **Timestamp Skew Check**: Inbound events with `abs(event.created_at - now) > 30.0` seconds are dropped unconditionally to prevent replay attacks.


3. **BIP-340 Signature Verification**: The `nostr` substrate verifies `event.sig` against `event.pubkey` using pure-Python elliptic curve math (`sdk/crypto/schnorr.py`):

$$\text{schnorr\_verify}(msg=\text{event.id}, pubkey=\text{event.pubkey}, sig=\text{event.sig}) == \text{True}$$


4. **Key Whitelist Gate**: The recovered `event.pubkey` is queried against the local `auth:pubkeys` table in `ekv` or `database`. If unapproved:


* Event is dropped or logged to quarantine audit.
* Internal substrates receive zero notification.


5. **Decryption via `identity**`: If encrypted (Kind 20001 / NIP-44), `nostr` calls `/ipc/identity.sock` to decrypt the ciphertext using the host's private `nsec`.
6. **Local Dispatch**: The decrypted JSON-RPC envelope is written to `/ipc/{target_substrate}.sock` as a standard newline-delimited frame.



---

### 3. Ephemeral EKV Pub/Sub Mesh Bridging

Local volatile event pub/sub (handled inside `ekv` via the RESP driver) bridges seamlessly across nodes without broadcasting high-frequency internal memory traffic to the wider network.

```text
┌──────────────────────────────────────┐       ┌──────────────────────────────────────┐
│           NODE A (Server)            │       │          NODE B (Desktop)            │
│                                      │       │                                      │
│  Local Channels (Loopback Only):     │       │  Local Channels (Loopback Only):     │
│  • http:ingress:*                    │       │  • http:ingress:*                    │
│  • step:internal:buffers             │       │  • step:internal:buffers             │
│                                      │       │                                      │
│  Federated Channels:                 │       │  Federated Channels:                 │
│  • telemetry:events                  │       │  • telemetry:events                  │
│  • approvals:requests                │       │  • approvals:requests                │
│                 │                    │       │                 ▲                    │
│                 ▼                    │       │                 │                    │
│       /ipc/nostr.sock                │       │       /ipc/nostr.sock                │
└─────────────────┬────────────────────┘       └─────────────────┬────────────────────┘
                  │                                              │
                  ▼                                              │
         Kind 20001 Broadcast                                    │
       Tag: ["#t", "telemetry:events"]                           │
                  │                                              │
                  └──────────────► Nostr Relay Pool ─────────────┘
                                  (Port 7777 / LAN)[cite: 2]

```

#### 3.1 Channel Federation Invariants

* **Strict Locality Invariant**: Internal step working buffers, low-level process heartbeats (`telemetry:heartbeat:*`), and volatile token streams **MUST NOT** leave the local machine's `ekv`.


* **Federated Channel Whitelist**: Only explicitly configured cross-node channels are bridged via `nostr`:
* `telemetry:events` (Dual-node provenance and audit events)
* `approvals:requests` / `approvals:resolved` (Human-in-the-Loop gates)


* `room:{room_id}:broadcast` (Multi-party chat streams)


* `eco:tasks:*` (Asynchronous capability task claim channels)



#### 3.2 Bridging Implementation Mechanics

1. **Subscribing to a Remote Channel**:
* A substrate calls `ekv.subscribe("federated:telemetry:events", callback)`.
* The local `nostr` substrate issues a standard Nostr subscription filter (`REQ`) to the relay pool:
```json
["REQ", "sub_telemetry", {"kinds": [20001], "#t": ["telemetry:events"]}]

```




2. **Publishing to a Federated Channel**:
* When an event is published to `telemetry:events` on Node A, the local `nostr` bridge intercepts the frame, wraps it in a Kind 20001 ephemeral event tagged with `["#t", "telemetry:events"]`, and pushes it to the relay pool.
* Node B's `nostr` listener catches the event, verifies the signature, and injects the payload directly into Node B's local `ekv` instance via `PUBLISH telemetry:events <payload>`.



---

### 4. Decentralized Asynchronous Task Claim Protocol

For offloading compute without hardcoded target node addresses, Flock OS implements a non-blocking **Task Offer / Claim / Award** protocol over Nostr ephemeral channels:

```text
Node A (Initiator)                   Node B (Worker 1)             Node C (Worker 2)
      │                                      │                             │
      ├───── 1. Broadcast TASK_OFFER ───────┼────────────────────────────►│
      │      Topic: eco:tasks:inference      │                             │
      │      Kind 20002                      │                             │
      │                                      │                             │
      │◄──── 2. CLAIM (Slot Free) ───────────┤                             │
      │◄──── 2. CLAIM (Slot Free) ───────────┼─────────────────────────────┤ (Arrived 8ms later)
      │                                      │                             │
      ├───── 3. TASK_AWARD ─────────────────►│ (Locks VRAM, starts compute)│
      │                                      │                             │
      ├───── 4. TASK_CANCEL ─────────────────┼────────────────────────────►│ (Releases reservation)
      │                                      │                             │
      │◄──── 5. RETURN_PAYLOAD ──────────────┤                             │
      │      (Encrypted Kind 20001)          │                             │

```

#### 4.1 Frame Definitions

##### 1. `TASK_OFFER` (Node A $\to$ Relay Pool)

```json
{
  "kind": 20002,
  "tags": [
    ["d", "task_offer"],
    ["#t", "eco:tasks:inference:heavy_reasoning"],
    ["task_id", "tsk_01j8m4n2k8v6d9e0f1g2"],
    ["timeout_ms", "15000"]
  ],
  "content": "{\"task_id\":\"tsk_01j8m4n2k8v6d9e0f1g2\",\"capability\":\"profile:heavy_reasoning\",\"prompt_tokens_est\":1200}"
}

```

##### 2. `TASK_CLAIM` (Worker Candidate $\to$ Node A)

Candidates with available hardware capacity publish a claim directed to the initiator's public key:

```json
{
  "kind": 20002,
  "tags": [
    ["d", "task_claim"],
    ["p", "<node_a_pubkey>"],
    ["task_id", "tsk_01j8m4n2k8v6d9e0f1g2"],
    ["worker_node", "node_desktop_3070"]
  ],
  "content": "{\"vram_free_mb\":18432,\"queue_depth\":0}"
}

```

##### 3. `TASK_AWARD` (Arbitration by Node A)

* **First-Valid-Signature Invariant**: Node A accepts the first claim from an authorized worker that meets the capability criteria.
* Node A publishes `TASK_AWARD` addressed specifically to the winning worker:
```json
{
  "kind": 20002,
  "tags": [
    ["d", "task_award"],
    ["p", "<winning_worker_pubkey>"],
    ["task_id", "tsk_01j8m4n2k8v6d9e0f1g2"]
  ],
  "content": "<NIP-44 Encrypted Full Step Execution Payload>"
}

```


* **Cancellation**: Node A broadcasts a lightweight `TASK_CANCEL` for that `task_id` so competing worker nodes release reserved hardware slots immediately.
* **Return of Work**: The winning worker executes the task locally, wraps the output in a Kind 20001 response envelope directed to Node A, and returns the result across the mesh.

---

### 5. Node Pairing & Handshake Protocol

When an operator adds a new physical node to an existing cluster:

#### Step 1: Bootstrap Key Generation

On initial boot, the new node's `identity` substrate checks `/run/secrets/node_nsec`. If absent, it generates a fresh secp256k1 keypair, stores the secret, and displays its public identifier in the console:

```text
FLOCK NODE INITIALIZED
Node ID: node_desktop_3070
Public Key: npub180cvv07tjdrrgpa0j7j7t8q2p9n8m7k6v5l4u3y2w1z0a9b8c7d6e5f4g3

```

#### Step 2: Administrative Authorization

The cluster operator opens the `portal` on their primary node and registers the new machine:

* Enters `node_id`: `node_desktop_3070`
* Enters `npub`: `npub180cvv...`
* Assigns Ecosystem: `eco_home_cluster`
* Grants Substrate Roles: `['inference']`

#### Step 3: Authenticated Handshake (NIP-44 Sealed Exchange)

1. The primary node sends a signed, NIP-44 encrypted pairing handshake to the new node containing:
* Cluster Ecosystem ID (`eco_home_cluster`)
* Relay connection endpoints (`ws://192.0.2.28:7777`)


* Shared cluster symmetric key (for multi-node encrypted group broadcasts)


2. The new node decrypts the packet, commits the parameters to its local `config.json`, and replies with its **Substrate Manifest**:
```json
{
  "node_id": "node_desktop_3070",
  "exposed_substrates": ["inference"],
  "capabilities": {
    "inference": {
      "models": ["Qwen/Qwen2.5-Coder-32B-Instruct-AWQ"],
      "vram_total_mb": 24576
    }
  }
}

```


3. Both nodes record the mutual relationship in their local `database` `nodes` table and cache the entry in `ekv`. The node is marked `online` on the cluster flight radar.
