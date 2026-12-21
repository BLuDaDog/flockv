# CBAC/RBAC Audit — `dag_engine_driver.py` (workflow engine)

**Summary:** The workflow engine checks capabilities in exactly **one place**, the edge ingress gate. That check is a single "may this principal trigger anything?" test, and it ignores which workflow is being triggered. Once a run starts, no step checks capabilities. Every node calls other substrates with the engine's own full authority. Child workflows also lose the caller's identity and surface.

## 1. Why a guest reaches agent/inference

Guest role (`init.sql:569`): `["dispatch:workflow:trigger:public", "state:read:room:*"]`, `require_approval_for: ["*"]`

```mermaid
flowchart TD
    A["edge_gateway: POST /api/edge/room/turn<br/>body becomes context verbatim"] --> B["_handle_edge_ingress gate L4455"]
    B -->|"'dispatch:workflow:trigger:public' is in the<br/>exact-match tuple, so any target is authorized"| C["trigger_run(caller='edge:public')<br/>room_turn allows 'edge'"]
    C --> D["service_dispatch inference.embed<br/>NO CBAC CHECK"]
    C --> E["service_dispatch database.query / INSERT messages<br/>NO CBAC CHECK"]
    C --> F["service_dispatch workflow.trigger_run agent.cognitive_core<br/>caller='workflow:run_x', classified as surface 'uds'"]
    F --> G["cognitive_core allowed_surfaces=['uds'], so it passes"]
    G --> H["cognitive_turn: principal = persona from context.persona_id<br/>(the agent, not the guest)"]
    H --> I["inference.generate + persona's tool catalog"]
```

### Root causes (in order)

| # | Location | Defect |
|---|---|---|
| R1 | [L4455-4462](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L4455-L4462) | `dispatch:workflow:trigger:public` sits in the **unconditional** match tuple next to `*`, so it grants a trigger on **any** edge-surfaced workflow. Nothing defines a workflow as "public". The `fnmatch` branch below it would only match a target literally named `public`. |
| R2 | [L4442](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L4442), [L4473-4474](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L4473-L4474) | The verified caps and principal go into `_edge_capabilities` / `_edge_principal_id`, and **nothing in the repo reads them** (confirmed with grep). The authorization result is computed and then thrown away. |
| R3 | [`_node_service_dispatch` L3073-3160](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L3073-L3160), [`_execute_node` L2953](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L2953-L3016) | Steps get **no per-step CBAC**. Every `service_dispatch` calls `UdsClient(...).call()` with the engine's ambient authority. |
| R4 | [L3119-3121](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L3119-L3121), [L3188](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L3188), [L3785-3791](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L3785-L3791) | **Surface laundering.** Child runs use `caller=workflow:<run_id>`, which is classified as `uds`. An edge run can therefore call any `uds`-only workflow (e.g. `agent.cognitive_core`). The originating principal and surface are not passed to the child. |
| R5 | [L2441-2448](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L2441-L2448) | `cognitive_turn` builds `principal_info` from `context.persona_id`/`sender`, which is the **agent persona**, not the caller. The caller controls the context, so they can choose the persona and inherit its tool catalog. Guest's `require_approval_for: ["*"]` is never applied. |

## 2. Other gaps found (by severity)

### Critical
- **C1. Arbitrary DAG injection from the edge.** [`_resolve_dag` L2141-2155](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L2141-L2155) uses an inline definition from the context (`dag`, `workflow`, `definition`, `workflows[...]`, or a top-level `steps`/`steps_json`) **before** looking up the registry. The edge gateway passes the HTTP body through as the context (`edge_gateway.py:90`). Combined with R1, a guest can POST `{"dag": {"allowed_surfaces": ["edge"], "steps": [{"type": "service_dispatch", "action": "database.execute", ...}]}}` and run arbitrary RPCs against any substrate. Because the attacker writes `allowed_surfaces` themselves, the surface check gives no protection.
- **C2. Edge authentication is identification only.** `npub` is a *public* key taken from the `X-Flock-Npub` header (`edge_gateway.py:75`). It is never checked with a signature or challenge. Anyone who knows an admin's npub can act as that admin.
- **C3. Tool-as-workflow skips CBAC.** In [L1200-1228](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L1200-L1228), if a tool's substrate has no socket (e.g. `cognition.*`, `room.*`), the matching workflow runs via `trigger_run` **before** the `has_cap` check at L1252. It may also be run as `edge:room`.

### High
- **H1. Fail-open on resume.** [L3929](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L3929): `principal_info=run_state.get("principal_info") or {"capabilities": ["*"]}`. Runs loaded from persistence may not have `principal_info`, so they resume with `*`.
- **H2. `caller` is a self-asserted string.** UDS sockets are created `0o666` ([server.py L26](file:///home/flock/flockvos/sdk/ipc/server.py#L26)), `caller` comes from RPC params, and there is no `SO_PEERCRED` or token check. Any process with the socket mounted can claim `uds`/`system`. Workflow authors can also set `params.caller` (only defaulted with `setdefault` at L3121).
- **H3. Context key injection.** The edge body is merged into the run context unfiltered. Examples in `room_turn`: `message.author_principal_id` controls who a persisted message is attributed to, `room_ids[]` reads transcripts and anchors from any room, and `persona_id`, `background`, and `substrates` can also be set. The trusted `_edge_*` keys are overwritten, but nothing else is reserved.

### Medium
- **M1. Inconsistent second CBAC block.** [L1357-1395](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L1357-L1395) duplicates and loosens L1252. Examples: `cap.startswith("workflow:")` grants every workflow action, and `introspect` is always allowed. It can only narrow L1252, so it adds confusion without adding protection.
- **M2. Ban check fails open.** [L4377](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L4377) uses `except Exception: pass`. If EKV errors, banned npubs and IPs get through. The banned-IP check also trusts `X-Forwarded-For`, which the client can spoof.
- **M3. Hardcoded DMZ Redis credential.** `flock_edge_dmz_pass` appears in [L4225](file:///home/flock/flockvos/substrate/workflow/drivers/dag_engine_driver.py#L4225) and `edge_gateway.py:22`. The engine re-provisions the ACL with this password every sync (every 5s).
- **M4. `room_turn` also allows `bus`** on `room:*:events`. Echo protection relies on the self-reported `sender` field.

## 3. Actual state of access control

| Layer | Enforced? |
|---|---|
| Edge authN (npub) | ⚠️ Registry lookup only, no proof of key ownership |
| Edge "may trigger" gate | ⚠️ Yes, but not scoped to the target (R1) |
| `allowed_surfaces` | ⚠️ Top level only; bypassed by inline DAGs (C1) and child-run laundering (R4) |
| Per-step CBAC (`service_dispatch`, `workflow_call`, `bus_publish`, `ephemeral_state`, `file_op`) | ❌ None |
| Caller principal propagated to child runs | ❌ No |
| `cognitive_turn` tool CBAC | ⚠️ Enforced against the **persona's** caps, not the caller's (R5, C3) |
| Approval gating (`require_approval_for`) | ⚠️ Persona only; fails open on resume (H1) |

In effect, whoever can start a run gets the engine's full authority.

## 4. Recommended remediation (priority order)

1. **Stop accepting inline DAGs from untrusted surfaces.** In `trigger_run`, call `_resolve_dag` with context lookup turned off unless `incoming_surface == "uds"` and the caller is trusted. Always remove `dag/workflow/definition/workflows/dags/steps*` from edge and bus contexts.
2. **Scope the trigger capability to the target.** Take `dispatch:workflow:trigger:public` out of the unconditional tuple. Either (a) add a `visibility`/`required_capability` column to `workflows` and require that value, or (b) match `dispatch:workflow:trigger:<domain.tag>` globs only.
3. **Make the run principal a first-class, immutable field.** Store `run_state["principal"] = {id, role, caps, require_approval_for, origin_surface}` (not in user-writable context) and persist it.
4. **Enforce CBAC in `_execute_node`** for every node that touches a substrate, using one shared `_authorize(principal, substrate, action)` helper (merge L1252 and L1357). Fail closed.
5. **Propagate principal and origin surface to child runs.** Child runs inherit the parent principal, and `allowed_surfaces` is checked against the *origin* surface, or children require an explicit `callable_from_edge`.
6. **`cognitive_turn`:** authorize tools against the **intersection** of the caller's and persona's caps, and apply the caller's `require_approval_for`. Move the workflow-tool path (C3) after the CBAC check.
7. **Remove the `["*"]` default in `resume_run`.** Load the persisted principal or deny.
8. **Edge authN:** require a signed NIP-98-style challenge (sig over method + url + body hash + timestamp) and verify it in the engine, not the gateway.
9. Reserve and strip `_`-prefixed and identity keys from edge context. Make the ban check fail closed. Move the DMZ password to secrets. Add `SO_PEERCRED` or token auth on UDS.
