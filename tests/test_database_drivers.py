# SPDX-License-Identifier: Apache-2.0
"""
Comprehensive test suite for FlockV OS Database Substrate and Drivers.

Verifies SqliteDriver and PostgresDriver conformance to AbstractDatabaseDriver,
including connect, execute, query, put_entity, get_entity, transactions,
concurrency serialization, parameter translation, and clean close.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.database import AbstractDatabaseDriver
from substrate.database import create_database_driver, get_database_config
from substrate.database.drivers.postgres_driver import PostgresDriver
from substrate.database.drivers.sqlite_driver import SqliteDriver


@pytest.mark.asyncio
async def test_sqlite_driver_memory_lifecycle():
    """Verify in-memory SQLite driver lifecycle, table creation, CRUD, and close."""
    driver = SqliteDriver(":memory:")
    assert isinstance(driver, AbstractDatabaseDriver)

    # 1. Connect
    await driver.connect()
    assert driver._conn is not None

    # 2. Table creation via execute()
    affected = await driver.execute(
        """
        CREATE TABLE test_users (
            user_id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            score INTEGER DEFAULT 0
        );
        """
    )
    assert affected >= 0

    # Insert records
    ins1 = await driver.execute(
        "INSERT INTO test_users (user_id, username, score) VALUES (?, ?, ?);",
        ["u1", "alice", 100],
    )
    assert ins1 == 1

    ins2 = await driver.execute(
        "INSERT INTO test_users (user_id, username, score) VALUES (?, ?, ?);",
        ["u2", "bob", 200],
    )
    assert ins2 == 1

    # Query multiple rows
    rows = await driver.query("SELECT * FROM test_users ORDER BY score ASC;")
    assert len(rows) == 2
    assert rows[0]["username"] == "alice"
    assert rows[1]["username"] == "bob"

    # Query single row
    one = await driver.query_one("SELECT * FROM test_users WHERE user_id = ?;", ["u1"])
    assert one is not None
    assert one["username"] == "alice"
    assert one["score"] == 100

    none_row = await driver.query_one("SELECT * FROM test_users WHERE user_id = ?;", ["nonexistent"])
    assert none_row is None

    # 3. put_entity() and get_entity()
    entity_data = {
        "allocated_ram_gb": 32,
        "features": ["ai_cache", "rag"],
        "nested": {"status": "active", "code": 7},
    }
    ok = await driver.put_entity("workspace", "ws_alpha", "profile_config", entity_data)
    assert ok is True

    retrieved = await driver.get_entity("workspace", "ws_alpha", "profile_config")
    assert retrieved == entity_data

    # Update existing entity
    updated_data = {
        "allocated_ram_gb": 64,
        "features": ["ai_cache", "rag", "gpu_accel"],
        "nested": {"status": "supercharged", "code": 9},
    }
    ok_up = await driver.put_entity("workspace", "ws_alpha", "profile_config", updated_data)
    assert ok_up is True

    retrieved_up = await driver.get_entity("workspace", "ws_alpha", "profile_config")
    assert retrieved_up == updated_data

    # Non-existent entity returns None
    missing = await driver.get_entity("workspace", "ws_alpha", "does_not_exist")
    assert missing is None

    # 4. Clean close()
    await driver.close()
    assert driver._conn is None


@pytest.mark.asyncio
async def test_sqlite_driver_file_and_concurrency(tmp_path):
    """Verify file-backed SQLite operations, query translation, and concurrency locking."""
    db_file = str(tmp_path / "subdir" / "test_flock.db")
    driver = SqliteDriver(db_file)

    await driver.connect()
    assert os.path.exists(db_file)

    # Table creation via execute()
    await driver.execute(
        """
        CREATE TABLE items (
            id TEXT PRIMARY KEY,
            val INT NOT NULL
        );
        """
    )

    # Parameter translation test: Postgres-style $1, $2 with SQLite driver
    await driver.execute("INSERT INTO items (id, val) VALUES ($1, $2);", ["item_1", 42])
    row = await driver.query_one("SELECT * FROM items WHERE id = $1;", ["item_1"])
    assert row is not None
    assert row["val"] == 42

    # Concurrency test: execute concurrent writes without SQLite file lock contention
    async def write_worker(worker_id: int):
        for i in range(10):
            key = f"worker_{worker_id}_key_{i}"
            payload = {"worker": worker_id, "seq": i}
            success = await driver.put_entity("concurrency", f"node_{worker_id}", key, payload)
            assert success is True

    await asyncio.gather(*(write_worker(w) for w in range(5)))

    # Verify entities written
    sample = await driver.get_entity("concurrency", "node_2", "worker_2_key_5")
    assert sample == {"worker": 2, "seq": 5}

    # Transaction test: commit and rollback
    async with await driver.transaction():
        await driver.execute("INSERT INTO items (id, val) VALUES (?, ?);", ["tx_commit", 100])

    tx_row = await driver.query_one("SELECT * FROM items WHERE id = ?;", ["tx_commit"])
    assert tx_row is not None

    try:
        async with await driver.transaction():
            await driver.execute("INSERT INTO items (id, val) VALUES (?, ?);", ["tx_fail", 999])
            raise RuntimeError("Rollback Trigger")
    except RuntimeError:
        pass

    tx_fail_row = await driver.query_one("SELECT * FROM items WHERE id = ?;", ["tx_fail"])
    assert tx_fail_row is None

    # Clean close()
    await driver.close()
    assert driver._conn is None


@pytest.mark.asyncio
async def test_postgres_driver_lifecycle():
    """Verify PostgresDriver lifecycle, least-privilege DDL block, parameter translation, and entity CRUD."""
    dsn = os.environ.get("FLOCK_DATABASE_URL") or PostgresDriver._resolve_dsn_from_env_files()
    assert dsn, "FLOCK_DATABASE_URL or secrets/postgres_runtime.env is required"
    driver = PostgresDriver(dsn)
    assert isinstance(driver, AbstractDatabaseDriver)

    def _resolve_owner_dsn() -> str | None:
        from pathlib import Path as _Path
        import socket as _sock
        import urllib.parse as _urlparse

        for cand in (
            _Path("/run/secrets/postgres.env"),
            _Path(__file__).resolve().parents[1] / "secrets" / "postgres.env",
            _Path("secrets/postgres.env"),
        ):
            if cand.is_file():
                vals = PostgresDriver._parse_env_file(str(cand))
                inst = os.environ.get("FLOCK_INSTANCE", "").strip() or "flockvsbx"
                offset = int(os.environ.get("FLOCK_PORT_OFFSET", "").strip() or "0")
                host = os.environ.get("FLOCK_DATABASE_HOST", "").strip()
                port = 5432
                if not host:
                    try:
                        with _sock.create_connection(("127.0.0.1", 5432 + offset), timeout=0.5):
                            host = "127.0.0.1"
                            port = 5432 + offset
                    except OSError:
                        host = f"{inst}_postgres"
                        port = 5432
                elif host in ("127.0.0.1", "localhost", "::1"):
                    port = 5432 + offset
                return (
                    f"postgresql://{_urlparse.quote(vals['POSTGRES_USER'], safe='')}:{_urlparse.quote(vals['POSTGRES_PASSWORD'], safe='')}"
                    f"@{host}:{port}/{_urlparse.quote(vals['POSTGRES_DB'], safe='')}"
                )
        return None

    owner_dsn = _resolve_owner_dsn()

    try:
        # 1. Connect as least-privilege runtime role (`flock_app`)
        await driver.connect()
        assert driver._pool is not None

        # 2. Verify permanent schema DDL is denied to `flock_app` at kernel level,
        #    while owner provisions the scratch table and grants DML for parameter translation tests
        with pytest.raises(DriverError, match=r"(?i)permission denied"):
            await driver.execute(
                """
                CREATE TABLE IF NOT EXISTS test_pg_items (
                    item_id VARCHAR(64) PRIMARY KEY,
                    name VARCHAR(128) NOT NULL,
                    tags JSONB DEFAULT '[]'::jsonb
                );
                """
            )

        assert owner_dsn, "secrets/postgres.env is required for scratch DDL table setup"
        import asyncpg as _asyncpg

        owner_conn = await _asyncpg.connect(owner_dsn)
        try:
            await owner_conn.execute(
                """
                CREATE TABLE IF NOT EXISTS public.test_pg_items (
                    item_id VARCHAR(64) PRIMARY KEY,
                    name VARCHAR(128) NOT NULL,
                    tags JSONB DEFAULT '[]'::jsonb
                );
                """
            )
            await owner_conn.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.test_pg_items TO flock_app;"
            )
        finally:
            await owner_conn.close()

        # 3. Parameterized query translation: agnostic '?' translated to '$1, $2'
        ins_affected = await driver.execute(
            "INSERT INTO test_pg_items (item_id, name) VALUES (?, ?) ON CONFLICT (item_id) DO NOTHING;",
            ["pg_item_1", "PostgreSQL Agnostic Item"],
        )
        assert ins_affected >= 0

        # Query using ? placeholder
        q_row = await driver.query_one("SELECT * FROM test_pg_items WHERE item_id = ?;", ["pg_item_1"])
        assert q_row is not None
        assert q_row["name"] == "PostgreSQL Agnostic Item"

        # Query using native $1 placeholder
        q_row_native = await driver.query_one(
            "SELECT * FROM test_pg_items WHERE item_id = $1;",
            ["pg_item_1"],
        )
        assert q_row_native is not None
        assert q_row_native["name"] == "PostgreSQL Agnostic Item"

        # 4. put_entity() and get_entity()
        pg_entity = {
            "cluster_mode": "active-active",
            "shards": 4,
            "replica_lag_ms": 1.25,
        }
        ok = await driver.put_entity("system", "cluster_main", "topology_state", pg_entity)
        assert ok is True

        retrieved = await driver.get_entity("system", "cluster_main", "topology_state")
        assert {
            k: v
            for k, v in retrieved.items()
            if k not in ("entity_id", "scope", "entity_type")
        } == pg_entity
        assert retrieved["entity_id"] == "topology_state"
        assert retrieved["scope"] == "system:cluster_main"

        # Update entity via upsert
        pg_entity_up = {
            "cluster_mode": "active-passive",
            "shards": 8,
            "replica_lag_ms": 0.5,
        }
        ok_up = await driver.put_entity("system", "cluster_main", "topology_state", pg_entity_up)
        assert ok_up is True

        retrieved_up = await driver.get_entity("system", "cluster_main", "topology_state")
        assert {
            k: v
            for k, v in retrieved_up.items()
            if k not in ("entity_id", "scope", "entity_type")
        } == pg_entity_up
        assert retrieved_up["entity_id"] == "topology_state"
        assert retrieved_up["scope"] == "system:cluster_main"

        missing = await driver.get_entity("system", "cluster_main", "non_existent")
        assert missing is None

        # 5. introspect() documents data_records and data_edges
        intro = await driver.introspect()
        assert "data_records" in intro.get("objects", {})
        assert "data_edges" in intro.get("objects", {})

    except (DriverConnectionError, OSError) as exc:
        pytest.skip(f"Live PostgreSQL unavailable on 5432: {exc}")
    finally:
        if owner_dsn:
            try:
                import asyncpg as _asyncpg

                owner_conn = await _asyncpg.connect(owner_dsn)
                try:
                    await owner_conn.execute("DROP TABLE IF EXISTS public.test_pg_items;")
                finally:
                    await owner_conn.close()
            except Exception:
                pass
        if driver._pool is not None:
            try:
                await driver.execute(
                    "DELETE FROM catalog_nodes WHERE class_path = 'system.cluster.topology_state' AND node_id = 'topology_state';"
                )
                await driver.execute(
                    "DELETE FROM catalog_revisions WHERE class_path = 'system.cluster.topology_state';"
                )
            except Exception:
                pass
            await driver.close()
        assert driver._pool is None


def test_database_configuration_and_factory():
    """Verify database configuration structure and dynamic factory defaults."""
    cfg = get_database_config()
    assert cfg["active_driver"] == "postgres"
    assert "postgres" in cfg["drivers"]

    # Factory creates PostgresDriver by default
    driver = create_database_driver()
    assert isinstance(driver, PostgresDriver)

    # Factory creates SqliteDriver when explicitly requested
    sqlite_driver = create_database_driver("sqlite")
    assert isinstance(sqlite_driver, SqliteDriver)
    assert isinstance(sqlite_driver.db_path, str) and len(sqlite_driver.db_path) > 0


@pytest.mark.asyncio
async def test_substrate_host_dynamic_bootstrapping_and_teardown(tmp_path):
    """Verify SubstrateHost dynamic bootstrapping, introspect/health, RPC dispatch, and teardown."""
    from sdk.ipc.client import UdsClient
    from substrate.daemon import SubstrateHost

    ipc_dir = str(tmp_path / "ipc")
    host = SubstrateHost("database", ipc_dir=ipc_dir)
    task = asyncio.create_task(host.run())
    await asyncio.sleep(0.1)

    client = UdsClient(host.socket_path, timeout=5.0)
    try:
        # Introspect
        intro = await client.call("introspect")
        assert intro["status"] == "healthy"
        assert intro["substrate"] == "database"

        # Health
        health = await client.call("health")
        assert health["status"] == "healthy"

        # Dynamic RPC dispatch
        put_res = await client.call(
            "put_entity",
            {
                "scope_type": "node",
                "scope_id": "test_node_dynamic",
                "entity_key": "status_card",
                "entity_value": {"uptime_s": 7200, "state": "operational"},
            },
        )
        assert put_res["data"] is True

        get_res = await client.call(
            "get_entity",
            {
                "scope_type": "node",
                "scope_id": "test_node_dynamic",
                "entity_key": "status_card",
            },
        )
        assert get_res["data"]["state"] == "operational"
    finally:
        cleanup_error = None
        try:
            await client.call(
                "execute",
                {
                    "query": (
                        "DELETE FROM catalog_edges "
                        "WHERE source_class_path = 'node' OR target_class_path = 'node' "
                        "OR source_class_path LIKE 'node.test_node_dynamic%' OR target_class_path LIKE 'node.test_node_dynamic%';"
                    )
                },
            )
            await client.call(
                "execute",
                {"query": "DELETE FROM catalog_nodes WHERE class_path = 'node.test_node_dynamic.status_card';"},
            )
            await client.call(
                "execute",
                {"query": "DELETE FROM catalog_nodes WHERE class_path = 'node.test_node_dynamic';"},
            )
            await client.call(
                "execute",
                {
                    "query": (
                        "DELETE FROM catalog_nodes "
                        "WHERE class_path = 'node' "
                        "AND (data->>'auto_created') = 'true' "
                        "AND NOT EXISTS ("
                        "  SELECT 1 FROM catalog_nodes c "
                        "  WHERE c.parent_class_path = 'node' OR c.class_path LIKE 'node.%'"
                        ");"
                    )
                },
            )
            await client.call(
                "execute",
                {"query": "DELETE FROM catalog_revisions WHERE class_path = 'node' OR class_path LIKE 'node.test_node_dynamic%';"},
            )
            rem = await client.call(
                "query",
                {"query": "SELECT class_path FROM catalog_nodes WHERE class_path = 'node' OR class_path LIKE 'node.test_node_dynamic%';"},
            )
            assert rem.get("data") == [], f"Ghost node rows remained after cleanup: {rem}"
        except Exception as exc:
            cleanup_error = exc
        finally:
            await client.close()
            host._stop_event.set()
            await task
            assert not os.path.exists(host.socket_path)
        if cleanup_error is not None:
            raise cleanup_error

