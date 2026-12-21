# SPDX-License-Identifier: Apache-2.0
"""
Production SQLite Tier 2 Storage Driver for FlockV OS.

Enforces AbstractDatabaseDriver contract using aiosqlite for asynchronous
file and memory operations with write serialization locking and generic entity storage.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any, Optional

import aiosqlite

from sdk.exceptions import DriverConnectionError, DriverError
from sdk.interfaces.database import AbstractDatabaseDriver

logger = logging.getLogger("flock.driver.database.sqlite")


class AsyncReentrantLock:
    """
    Reentrant asyncio lock wrapper.

    Allows the same asyncio Task to re-enter locked blocks (such as calling
    execute() or put_entity() inside an active transaction) while enforcing strict
    mutual exclusion across concurrent tasks to avoid SQLite file lock contention.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._owner: Optional[asyncio.Task[Any]] = None
        self._count = 0

    async def acquire(self) -> None:
        curr = asyncio.current_task()
        if self._owner is not None and self._owner == curr:
            self._count += 1
            return
        await self._lock.acquire()
        self._owner = curr
        self._count = 1

    def release(self) -> None:
        curr = asyncio.current_task()
        if self._owner != curr:
            raise RuntimeError("Cannot release un-acquired lock")
        self._count -= 1
        if self._count == 0:
            self._owner = None
            self._lock.release()

    async def __aenter__(self) -> AsyncReentrantLock:
        await self.acquire()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.release()


class SqliteTransactionContext:
    """
    Asynchronous transaction context manager for SqliteDriver.

    Supports both:
        async with await driver.transaction():
    and:
        async with driver.transaction():
    """

    def __init__(self, driver: SqliteDriver) -> None:
        self._driver = driver
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock_held = False

    def __await__(self) -> Any:
        async def _resolve() -> SqliteTransactionContext:
            return self

        return _resolve().__await__()

    async def __aenter__(self) -> aiosqlite.Connection:
        await self._driver._lock.acquire()
        self._lock_held = True
        self._conn = await self._driver._ensure_conn()
        self._driver._in_transaction = True
        await self._conn.execute("BEGIN")
        return self._conn

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if self._conn is not None:
                if exc_type is not None:
                    await self._conn.execute("ROLLBACK")
                else:
                    await self._conn.execute("COMMIT")
        finally:
            self._driver._in_transaction = False
            if self._lock_held:
                self._driver._lock.release()
                self._lock_held = False


class SqliteDriver(AbstractDatabaseDriver):
    """
    Agnostic SQLite database driver for FlockV OS.

    Implements AbstractDatabaseDriver using aiosqlite, with serialization locking
    to prevent file lock contention, parameter translation, and generic entities persistence.
    """

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or os.environ.get(
            "FLOCK_SQLITE_PATH",
            "/flockvos/data/database/flock.db",
        )
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = AsyncReentrantLock()
        self._in_transaction = False

    def _translate_query(self, query: str) -> str:
        """
        Translates Postgres-style positional parameters ($1, $2, ...) into
        SQLite indexed parameters (?1, ?2, ...) and strips Postgres type casts (::jsonb).
        Standard ? parameters and strings/comments are safely preserved.
        """
        pattern = re.compile(
            r"('(?:\'\'|[^'])*')|"
            r"(\"(?:\"\"|[^\"])*\")|"
            r"(--[^\n]*)|"
            r"(/\*.*?\*/)|"
            r"(\$(\d+))|"
            r"(::[a-zA-Z0-9_]+)",
            re.DOTALL,
        )

        def replace(match: re.Match[str]) -> str:
            if match.group(5):
                return f"?{match.group(6)}"
            if match.group(7):
                return ""
            return match.group(0)

        return pattern.sub(replace, query)

    async def connect(self) -> None:
        """Open aiosqlite connection and initialize the entities schema."""
        if self._conn is None:
            try:
                if self.db_path != ":memory:":
                    parent_dir = os.path.dirname(os.path.abspath(self.db_path))
                    if parent_dir:
                        os.makedirs(parent_dir, exist_ok=True)

                self._conn = await aiosqlite.connect(self.db_path)
                self._conn.row_factory = aiosqlite.Row

                # Register compatible scalar functions
                try:
                    await self._conn.create_function(
                        "now", 0, lambda: time.strftime("%Y-%m-%d %H:%M:%S")
                    )
                    await self._conn.create_function("clock_timestamp", 0, time.time)
                except Exception:
                    pass

                # Performance and integrity pragmas
                await self._conn.execute("PRAGMA foreign_keys = ON;")
                if self.db_path != ":memory:":
                    try:
                        await self._conn.execute("PRAGMA journal_mode = WAL;")
                    except Exception:
                        pass

                # Create the generic entities table if it does not exist
                await self._init_entities_schema()
            except Exception as exc:
                self._conn = None
                raise DriverConnectionError(f"Failed to connect to SQLite ({self.db_path}): {exc}") from exc

    async def _init_entities_schema(self) -> None:
        """Initializes the generic entities table conforming to the Tier 2 document store schema."""
        assert self._conn is not None
        schema_ddl = """
        CREATE TABLE IF NOT EXISTS entities (
            entity_id   TEXT PRIMARY KEY,
            scope       TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            schema_ver  INTEGER NOT NULL DEFAULT 1,
            data        TEXT NOT NULL,
            created_at  REAL NOT NULL DEFAULT 0.0,
            updated_at  REAL NOT NULL DEFAULT 0.0
        );
        CREATE INDEX IF NOT EXISTS idx_entities_lookup ON entities(scope, entity_type);
        """
        async with self._lock:
            await self._conn.executescript(schema_ddl)
            await self._conn.commit()

    async def close(self) -> None:
        """Close the active SQLite connection handle."""
        if self._conn is not None:
            try:
                await self._conn.close()
            except Exception:
                pass
            finally:
                self._conn = None

    async def _ensure_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            await self.connect()
        assert self._conn is not None
        return self._conn

    async def execute(self, query: str, params: Optional[list[Any]] = None) -> int:
        """
        Execute a modifying SQL statement (INSERT, UPDATE, DELETE, DDL).
        Protected by an internal serialization lock to prevent lock contention.
        """
        conn = await self._ensure_conn()
        params = params or []
        translated = self._translate_query(query)
        async with self._lock:
            try:
                cursor = await conn.execute(translated, params)
                if not self._in_transaction:
                    await conn.commit()
                rowcount = cursor.rowcount
                return max(0, rowcount) if rowcount is not None else 0
            except Exception as exc:
                raise DriverError(f"SQLite execute error: {exc}") from exc

    async def query(self, query: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
        """Execute a read query returning multiple rows formatted as dictionaries."""
        conn = await self._ensure_conn()
        params = params or []
        translated = self._translate_query(query)
        try:
            async with conn.execute(translated, params) as cursor:
                records = await cursor.fetchall()
                results = []
                for record in records:
                    row = dict(record)
                    # Decode JSON strings to dicts for clean consumption
                    for k, v in row.items():
                        if isinstance(v, str) and (v.startswith("{") or v.startswith("[")):
                            try:
                                row[k] = json.loads(v)
                            except Exception:
                                pass
                    results.append(row)
                return results
        except Exception as exc:
            raise DriverError(f"SQLite query error: {exc}") from exc

    async def query_one(self, query: str, params: Optional[list[Any]] = None) -> Optional[dict[str, Any]]:
        """Execute a read query returning a single row as a dictionary, or None."""
        rows = await self.query(query, params)
        return rows[0] if rows else None

    async def transaction(self) -> Any:
        """Acquire an asynchronous transaction context manager."""
        await self._ensure_conn()
        return SqliteTransactionContext(self)

    # ── High-Level Generic Entity CRUD ────────────────────────────────────────

    async def get_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
    ) -> Optional[dict[str, Any]]:
        """Retrieve a scoped user domain entity by composite scope and key."""
        full_scope = f"{scope_type}:{scope_id}"
        query = "SELECT data FROM entities WHERE scope = ? AND entity_id = ?;"
        row = await self.query_one(query, [full_scope, entity_key])
        if not row:
            return None
        data = row.get("data")
        if isinstance(data, str):
            try:
                return json.loads(data)
            except Exception:
                return data
        return data

    async def put_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
        entity_value: dict[str, Any],
    ) -> bool:
        """
        Upsert arbitrary JSON document into the generic entities table.
        Protected by the write serialization lock.
        """
        conn = await self._ensure_conn()
        full_scope = f"{scope_type}:{scope_id}"
        payload = json.dumps(entity_value)
        now = time.time()
        upsert_query = """
        INSERT INTO entities (entity_id, scope, entity_type, schema_ver, data, created_at, updated_at)
        VALUES (?, ?, ?, 1, ?, ?, ?)
        ON CONFLICT (entity_id) DO UPDATE SET
            data = excluded.data,
            scope = excluded.scope,
            entity_type = excluded.entity_type,
            updated_at = excluded.updated_at;
        """
        async with self._lock:
            try:
                cursor = await conn.execute(
                    upsert_query,
                    [entity_key, full_scope, scope_type, payload, now, now],
                )
                if not self._in_transaction:
                    await conn.commit()
                rowcount = cursor.rowcount
                return (rowcount is not None and rowcount > 0)
            except Exception as exc:
                raise DriverError(f"SQLite put_entity error: {exc}") from exc
