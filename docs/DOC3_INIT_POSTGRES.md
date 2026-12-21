# DOC 3: CANONICAL INIT.SQL & POSTGRESQL TIER 1/2 DATABASE ARCHITECTURE

---

### 1. Storage Tiering Invariant: EKV (Tier 1) vs. Database (Tier 2)

Flock OS enforces a strict separation of concerns across physical storage media to eliminate process bloat and prevent lock contention:

* **Tier 1 (Volatile / In-Memory RAM Membrane — `ekv`)**:
* Ephemeral key-value storage, temporary step scratchpads, presence tracking, and local Pub/Sub messaging.


* Latency requirement: $< 0.5\text{ms}$.
* Zero cross-node replication; strictly local to each machine's physical memory membrane.
* Stored data can be purged on reboot without corrupting system invariants.




* **Tier 2 (Durable / Relational System of Record — `database`)**:
* PostgreSQL (or SQLite for embedded nodes).


* Platform definitions: immutable workflow DAGs, schema manifests, model profiles, identity rosters, and ecosystem routing catalogs.
* Execution state of record: workflow run headers, committed step outcomes, approval resolutions, and structured audit ledgers.


* User domain entities: scoped key-value entities, structured metadata, and persistent state.



---

### 2. Transactional Commit Boundaries

In contrast to heavyweight process engines that persist every boolean check, loop step, or evaluation branch, the `workflow` engine writes to Tier 2 database storage **exclusively at step commit boundaries**:

1. **Step In-Flight**:
* Prompts, generated token buffers, and intermediate AST calculations live in volatile RAM (`ekv`) or `tmpfs`.




2. **Step Completion**:
* The worker returns its execution payload to the initiating `workflow` orchestrator.
* In a single atomic ACID transaction, the orchestrator:
* Inserts the completed step record into `workflow_step_runs`.
* Updates `current_step_index` and `status` in `workflow_runs`.
* Appends an audit ledger event into `audit_ledger`.




3. **Yielding into Suspension**:
* If a step hits an approval gate (`ApprovalRequiredException`), the run status transitions to `suspended` in `workflow_runs`, persisting the checkpoint until an authorized signature arrives.





---

### 3. Canonical `init.sql` Schema Specification

The following DDL establishes the canonical Tier 2 database schema for Flock OS. It is designed for PostgreSQL 15+ (with native JSONB, foreign key cascades, and indexing).

```sql
-- ============================================================================
-- FLOCK OS V — CANONICAL DATABASE SYSTEM OF RECORD (TIER 2)
-- Architecture: 9-Substrate Microkernel
-- ============================================================================

-- Extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- ----------------------------------------------------------------------------
-- 0. DYNAMIC ROLE & CAPABILITY REGISTRY
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS roles (
    role_id VARCHAR(64) PRIMARY KEY,                  -- e.g. 'admin', 'developer', 'family_guest'
    display_name VARCHAR(128) NOT NULL,
    description TEXT,
    is_immutable BOOLEAN NOT NULL DEFAULT FALSE,      -- TRUE for factory defaults ('admin', 'member')
    capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,  -- Array of granted CBAC tokens e.g. ["dispatch:database:*"]
    require_approval_for JSONB NOT NULL DEFAULT '[]', -- Actions triggering HITL gates e.g. ["hypervisor.*"]
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Seed Minimal Factory Defaults (Modifiable by Admin)
INSERT INTO roles (role_id, display_name, description, is_immutable, capabilities, require_approval_for)
VALUES
  ('admin', 'System Administrator', 'Full root execution authority across all local and remote substrates.', TRUE,
   '["*"]'::jsonb, '[]'::jsonb),
  ('member', 'Standard Member', 'General workflow execution, local inference, and chat collaboration.', FALSE,
   '["dispatch:inference:*", "dispatch:workflow:trigger", "state:read:*", "state:write:room:*"]'::jsonb,
   '["hypervisor.*", "database.execute"]'::jsonb),
  ('guest', 'Restricted Guest', 'Read-only room participant.', FALSE,
   '["dispatch:workflow:trigger:public", "state:read:room:*"]'::jsonb,
   '["*"]'::jsonb)
ON CONFLICT (role_id) DO UPDATE SET
  description = EXCLUDED.description;

-- ----------------------------------------------------------------------------
-- 1. IDENTITIES & PRINCIPALS
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS identities (
    principal_id VARCHAR(64) PRIMARY KEY,
    type VARCHAR(32) NOT NULL,                          -- 'user', 'persona', 'agent', 'node'
    display_name VARCHAR(128) NOT NULL,
    npub VARCHAR(64) UNIQUE,
    pubkey_hex CHAR(64) UNIQUE,
    role VARCHAR(64) NOT NULL REFERENCES roles(role_id) DEFAULT 'member',
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_identities_type ON identities(type);
CREATE INDEX IF NOT EXISTS idx_identities_pubkey ON identities(pubkey_hex);

-- ----------------------------------------------------------------------------
-- 2. ECOSYSTEM & NODE REGISTRY
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS nodes (
    node_id VARCHAR(64) PRIMARY KEY,                    -- e.g. 'node_server_primary', 'node_desktop_3070'
    label VARCHAR(128) NOT NULL,
    npub VARCHAR(64) NOT NULL,
    pubkey_hex CHAR(64) NOT NULL,
    endpoint VARCHAR(255) NOT NULL,                     -- e.g. 'https://127.0.0.1:8443', 'https://192.0.2.50:8443'
    status VARCHAR(32) NOT NULL DEFAULT 'offline',      -- 'online', 'offline', 'degraded'
    exposed_substrates TEXT[] NOT NULL DEFAULT '{}',    -- ['inference', 'database', 'portal']
    capabilities JSONB NOT NULL DEFAULT '{}'::jsonb,    -- GPU models, VRAM capacity, storage quotas
    last_seen_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ecosystems (
    ecosystem_id VARCHAR(64) PRIMARY KEY,              -- e.g. 'eco_home_cluster'
    name VARCHAR(128) NOT NULL,
    routing_policy JSONB NOT NULL DEFAULT '{}'::jsonb,  -- capability-to-node priority maps
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ----------------------------------------------------------------------------
-- 3. WORKFLOW DEFINITIONS & SCHEMAS (IMMUTABLE DAG REGISTRY)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS workflows (
    workflow_id VARCHAR(64) NOT NULL,                  -- e.g. 'wf_arc', 'wf_sdlc_build'[cite: 5, 10]
    version INTEGER NOT NULL DEFAULT 1,
    tag VARCHAR(64) NOT NULL,                           -- Trigger tag e.g. 'arc', 'sdlc'[cite: 5, 10]
    name VARCHAR(128) NOT NULL,
    description TEXT,
    render_mode VARCHAR(32) NOT NULL DEFAULT 'standard',-- 'standard', 'output_only', 'card'[cite: 10]
    default_role VARCHAR(32),
    personality_override JSONB,                         -- optional linked persona context[cite: 10]
    dag_steps JSONB NOT NULL,                           -- Array of declarative step objects[cite: 10]
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(64) REFERENCES identities(principal_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (workflow_id, version)
);

CREATE INDEX IF NOT EXISTS idx_workflows_tag ON workflows(tag) WHERE is_active = TRUE;

-- ----------------------------------------------------------------------------
-- 4. WORKFLOW EXECUTION ENGINE (RUNS & STEP CHECKPOINTS)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS workflow_runs (
    run_id VARCHAR(64) PRIMARY KEY,                     -- 'run_{ulid}'[cite: 10]
    workflow_id VARCHAR(64) NOT NULL,
    workflow_version INTEGER NOT NULL,
    orchestrator_node VARCHAR(64) NOT NULL REFERENCES nodes(node_id),
    initiator_principal_id VARCHAR(64) NOT NULL REFERENCES identities(principal_id),
    status VARCHAR(32) NOT NULL DEFAULT 'queued',       -- 'queued', 'running', 'suspended', 'completed', 'failed', 'cancelled'[cite: 5, 10]
    current_step_index INTEGER NOT NULL DEFAULT 0,
    context_state JSONB NOT NULL DEFAULT '{}'::jsonb,   -- Run-level variable bag (run.context.*)[cite: 10]
    error_payload JSONB,                                -- Error envelope on failure
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (workflow_id, workflow_version) REFERENCES workflows(workflow_id, workflow_version)
);

CREATE INDEX IF NOT EXISTS idx_workflow_runs_status ON workflow_runs(status);
CREATE INDEX IF NOT EXISTS idx_workflow_runs_orchestrator ON workflow_runs(orchestrator_node);

CREATE TABLE IF NOT EXISTS workflow_step_runs (
    step_run_id VARCHAR(64) PRIMARY KEY,                -- 'srun_{ulid}'
    run_id VARCHAR(64) NOT NULL REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    step_id VARCHAR(64) NOT NULL,                       -- Step key declared in DAG (e.g. 'infer', 'build')[cite: 10]
    step_index INTEGER NOT NULL,
    executor_node VARCHAR(64) NOT NULL REFERENCES nodes(node_id),
    substrate VARCHAR(32) NOT NULL,                     -- 'inference', 'hypervisor', 'database'
    action VARCHAR(64) NOT NULL,                        -- Substrate method invoked
    status VARCHAR(32) NOT NULL,                        -- 'success', 'failed', 'timed_out'
    input_payload JSONB NOT NULL,                       -- Exact parameters dispatched to step
    output_payload JSONB,                               -- Raw return result envelope
    duration_ms NUMERIC(10, 2) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_step_runs_run_id ON workflow_step_runs(run_id);
CREATE INDEX IF NOT EXISTS idx_step_runs_executor ON workflow_step_runs(executor_node);

-- ----------------------------------------------------------------------------
-- 5. HUMAN-IN-THE-LOOP (HITL) APPROVALS
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS approvals (
    approval_id VARCHAR(64) PRIMARY KEY,                -- 'apr_{uuid4}'
    run_id VARCHAR(64) REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
    step_id VARCHAR(64) NOT NULL,
    action VARCHAR(64) NOT NULL,
    params_hash CHAR(64) NOT NULL,                      -- SHA-256 digest of execution parameters
    required_role VARCHAR(32) NOT NULL DEFAULT 'admin', -- 'admin', 'member'
    status VARCHAR(32) NOT NULL DEFAULT 'pending',      -- 'pending', 'approved', 'rejected', 'expired'
    summary TEXT NOT NULL,
    resolved_by VARCHAR(64) REFERENCES identities(principal_id),
    signature CHAR(128),                                -- BIP-340 Schnorr signature over approval digest
    resolved_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status) WHERE status = 'pending';

-- ----------------------------------------------------------------------------
-- 6. AUDIT LEDGER & PROVENANCE TRACING
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_ledger (
    audit_id BIGSERIAL PRIMARY KEY,
    trace_id VARCHAR(64) NOT NULL,
    run_id VARCHAR(64) REFERENCES workflow_runs(run_id) ON DELETE SET NULL,
    step_id VARCHAR(64),
    orchestrator_node VARCHAR(64) NOT NULL REFERENCES nodes(node_id),
    executor_node VARCHAR(64) NOT NULL REFERENCES nodes(node_id),
    substrate VARCHAR(32) NOT NULL,
    action VARCHAR(64) NOT NULL,
    principal_id VARCHAR(64) NOT NULL REFERENCES identities(principal_id),
    status VARCHAR(32) NOT NULL,
    duration_ms NUMERIC(10, 2),
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_trace ON audit_ledger(trace_id);
CREATE INDEX IF NOT EXISTS idx_audit_recorded_at ON audit_ledger(recorded_at);

-- ----------------------------------------------------------------------------
-- 7. SCOPED USER ENTITIES (TIER 2 DOMAIN STORE)
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS entities (
    entity_id VARCHAR(64) PRIMARY KEY,                  -- 'ent_{ulid}'
    scope_type VARCHAR(32) NOT NULL,                    -- 'global', 'room', 'user', 'session'[cite: 1, 21]
    scope_id VARCHAR(64) NOT NULL,                      -- e.g. 'room_lobby', 'usr_operator'[cite: 1, 21]
    entity_key VARCHAR(128) NOT NULL,                   -- Scoped attribute key
    entity_value JSONB NOT NULL,                        -- Structured JSON entity data
    version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_entity_scope_key UNIQUE (scope_type, scope_id, entity_key)
);

CREATE INDEX IF NOT EXISTS idx_entities_lookup ON entities(scope_type, scope_id);

```

---

### 4. Database Driver Interface (`sdk/interfaces/database.py`)

Every database driver implemented in `substrate/database/drivers/` must adhere strictly to this contract:

```python
# SPDX-License-Identifier: Apache-2.0
"""
Abstract Database Driver Interface for Flock OS.
Governs relational Tier 2 persistence, queries, and entity management.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional


class AbstractDatabaseDriver(ABC):
    """Canonical Tier 2 Relational System of Record Contract."""

    @abstractmethod
    async def connect(self) -> None:
        """Initialize connection pool or open SQLite file handle."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Drain and close all active database connections."""
        ...

    @abstractmethod
    async def execute(
        self,
        query: str,
        params: Optional[List[Any]] = None,
    ) -> int:
        """
        Execute an INSERT, UPDATE, or DELETE query.
        Returns the count of rows affected.
        """
        ...

    @abstractmethod
    async def query(
        self,
        query: str,
        params: Optional[List[Any]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Execute a SELECT query and return rows as a list of dictionaries.
        """
        ...

    @abstractmethod
    async def query_one(
        self,
        query: str,
        params: Optional[List[Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Execute a SELECT query and return the first matching row, or None.
        """
        ...

    @abstractmethod
    async def transaction(self) -> Any:
        """
        Acquire an asynchronous transaction context manager.
        Usage:
            async with driver.transaction():
                await driver.execute(...)
        """
        ...

    # ── High-Level Entity Operations ─────────────────────────────────────────

    @abstractmethod
    async def get_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
    ) -> Optional[Dict[str, Any]]:
        """Retrieve a single scoped entity value from the entities table."""
        ...

    @abstractmethod
    async def put_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
        entity_value: Dict[str, Any],
    ) -> bool:
        """Upsert a scoped entity value into the entities table."""
        ...

```

---

### 5. PostgreSQL Production Driver Implementation (`substrate/database/drivers/postgres_driver.py`)

This concrete driver implements `AbstractDatabaseDriver` using `asyncpg` connection pooling:

```python
# SPDX-License-Identifier: Apache-2.0
"""
Production PostgreSQL Tier 2 Storage Driver for Flock OS.
Speaks native binary PostgreSQL protocol via asyncpg connection pools.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional

import asyncpg

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.database import AbstractDatabaseDriver

logger = logging.getLogger("flock.driver.database.postgres")


class PostgresDriver(AbstractDatabaseDriver):
    """High-performance asyncpg implementation of AbstractDatabaseDriver."""

    def __init__(
        self,
        dsn: Optional[str] = None,
        min_pool_size: int = 5,
        max_pool_size: int = 20,
    ) -> None:
        self.dsn = dsn or os.environ.get(
            "FLOCK_DATABASE_URL",
            "postgresql://flock:secret@127.0.0.1:5432/flock_db",
        )
        self.min_pool_size = min_pool_size
        self.max_pool_size = max_pool_size
        self._pool: Optional[asyncpg.Pool] = None

    async def connect(self) -> None:
        if self._pool is None:
            try:
                self._pool = await asyncpg.create_pool(
                    dsn=self.dsn,
                    min_size=self.min_pool_size,
                    max_size=self.max_pool_size,
                    command_timeout=10.0,
                )
            except Exception as exc:
                raise DriverConnectionError(f"Failed to connect to PostgreSQL: {exc}") from exc

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _get_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise DriverConnectionError("Database pool is not initialized. Call connect() first.")
        return self._pool

    async def execute(
        self,
        query: str,
        params: Optional[List[Any]] = None,
    ) -> int:
        pool = self._get_pool()
        args = params or []
        try:
            async with pool.acquire() as conn:
                status = await conn.execute(query, *args)
                # status is e.g. "UPDATE 1", "INSERT 0 1", "DELETE 3"
                parts = status.split()
                return int(parts[-1]) if parts and parts[-1].isdigit() else 0
        except Exception as exc:
            raise DriverError(f"PostgreSQL execute error: {exc}") from exc

    async def query(
        self,
        query: str,
        params: Optional[List[Any]] = None,
    ) -> List[Dict[str, Any]]:
        pool = self._get_pool()
        args = params or []
        try:
            async with pool.acquire() as conn:
                records = await conn.fetch(query, *args)
                return [dict(r) for r in records]
        except Exception as exc:
            raise DriverError(f"PostgreSQL query error: {exc}") from exc

    async def query_one(
        self,
        query: str,
        params: Optional[List[Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        pool = self._get_pool()
        args = params or []
        try:
            async with pool.acquire() as conn:
                record = await conn.fetchrow(query, *args)
                return dict(record) if record else None
        except Exception as exc:
            raise DriverError(f"PostgreSQL query_one error: {exc}") from exc

    async def transaction(self) -> Any:
        pool = self._get_pool()
        return pool.acquire()

    async def get_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
    ) -> Optional[Dict[str, Any]]:
        stmt = """
            SELECT entity_value FROM entities
            WHERE scope_type = $1 AND scope_id = $2 AND entity_key = $3;
        """
        row = await self.query_one(stmt, [scope_type, scope_id, entity_key])
        if not row:
            return None
        val = row.get("entity_value")
        return json.loads(val) if isinstance(val, str) else val

    async def put_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
        entity_value: Dict[str, Any],
    ) -> bool:
        stmt = """
            INSERT INTO entities (entity_id, scope_type, scope_id, entity_key, entity_value, updated_at)
            VALUES ($1, $2, $3, $4, $5::jsonb, NOW())
            ON CONFLICT (scope_type, scope_id, entity_key)
            DO UPDATE SET
                entity_value = EXCLUDED.entity_value,
                version = entities.version + 1,
                updated_at = NOW();
        """
        entity_id = f"ent_{os.urandom(8).hex()}"
        payload_json = json.dumps(entity_value)
        affected = await self.execute(
            stmt,
            [entity_id, scope_type, scope_id, entity_key, payload_json],
        )
        return affected > 0

```
