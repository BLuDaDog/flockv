# SPDX-License-Identifier: Apache-2.0
"""
Production PostgreSQL Tier 2 Storage Driver for FlockV OS.

Enforces AbstractDatabaseDriver contract using asyncpg connection pooling,
parameterized $1, $2 query translation, and PostgreSQL upsert entities persistence.
"""

from __future__ import annotations

import asyncio
import datetime
from decimal import Decimal
import hashlib
import hmac
import json
import logging
import os
import re
import time
from typing import Any, Optional
import urllib.parse

import asyncpg

from sdk.exceptions import (
    CapabilityDeniedException,
    DriverConnectionError,
    DriverError,
    InvalidParamsError,
    SealedPackIntegrityError,
)
from sdk.interfaces.database import AbstractDatabaseDriver

logger = logging.getLogger("flock.driver.database.postgres")


class PostgresTransactionContext:
    """
    Asynchronous transaction context manager for PostgresDriver.

    Supports both:
        async with await driver.transaction() as conn:
    and:
        async with driver.transaction() as conn:
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool
        self._conn_ctx: Optional[Any] = None
        self._conn: Optional[asyncpg.Connection] = None
        self._tx: Optional[Any] = None

    def __await__(self) -> Any:
        async def _resolve() -> PostgresTransactionContext:
            return self

        return _resolve().__await__()

    async def __aenter__(self) -> asyncpg.Connection:
        self._conn_ctx = self._pool.acquire()
        self._conn = await self._conn_ctx.__aenter__()
        self._tx = self._conn.transaction()
        await self._tx.__aenter__()
        return self._conn

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if self._tx is not None:
                await self._tx.__aexit__(exc_type, exc_val, exc_tb)
        finally:
            if self._conn_ctx is not None:
                await self._conn_ctx.__aexit__(exc_type, exc_val, exc_tb)


class PostgresDriver(AbstractDatabaseDriver):
    """
    PostgreSQL driver handling relational queries and the generic entities table.

    Translates agnostic parameterized queries (?, %s) into native PostgreSQL ($1, $2, ...)
    and manages asyncpg connection pools.
    """

    NON_RPC_METHODS = frozenset({"apply_verified_pack", "uninstall_verified_pack"})

    @staticmethod
    def _parse_env_file(path: str) -> dict[str, str]:
        vals: dict[str, str] = {}
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                raw = line.strip()
                if not raw or raw.startswith("#") or "=" not in raw:
                    continue
                k, v = raw.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
        return vals

    @staticmethod
    def _resolve_dsn_from_env_files(role: str = "app") -> Optional[str]:
        """Resolve least-privilege PostgreSQL DSN (`flock_app` or `flock_pack_installer`) from runtime secrets."""
        if role not in ("app", "pack_installer"):
            raise ValueError(f"[1003] Unsupported PostgreSQL runtime role {role!r}.")
        explicit_file = os.environ.get("FLOCK_POSTGRES_RUNTIME_ENV_FILE", "").strip()
        if explicit_file:
            if not os.path.isfile(explicit_file):
                raise ValueError(
                    f"[1003] FLOCK_POSTGRES_RUNTIME_ENV_FILE does not exist: {explicit_file}"
                )
            candidates = [explicit_file]
        else:
            repo_env = os.path.abspath(
                os.path.join(os.path.dirname(__file__), "..", "..", "..", "secrets", "postgres_runtime.env")
            )
            candidates = [
                "/run/secrets/postgres_runtime.env",
                repo_env,
                "secrets/postgres_runtime.env",
            ]

        for secret_path in candidates:
            if not secret_path or not os.path.isfile(secret_path):
                continue
            vals = PostgresDriver._parse_env_file(secret_path)
            db = vals.get("POSTGRES_DB", "").strip()
            if role == "app":
                user = vals.get("FLOCK_DB_APP_USER", "").strip()
                pw = vals.get("FLOCK_DB_APP_PASSWORD", "").strip()
            else:
                user = vals.get("FLOCK_DB_PACK_INSTALLER_USER", "").strip()
                pw = vals.get("FLOCK_DB_PACK_INSTALLER_PASSWORD", "").strip()
            if not (user and db and pw) or user in ("flock", "postgres"):
                raise ValueError(
                    f"[1003] Postgres runtime secret file {secret_path} is missing valid role '{role}' credentials."
                )
            host = os.environ.get("FLOCK_DATABASE_HOST", "").strip()
            if not host:
                if os.path.exists("/.dockerenv") or secret_path.startswith("/run/secrets/"):
                    inst = os.environ.get("FLOCK_INSTANCE", "").strip()
                    if not inst:
                        raise ValueError("FLOCK_DATABASE_HOST or FLOCK_INSTANCE is required with postgres_runtime.env")
                    host = f"{inst}_postgres"
                else:
                    host = "127.0.0.1"
            raw_port = os.environ.get("FLOCK_DATABASE_PORT", "").strip()
            if raw_port:
                port = int(raw_port)
            elif host in ("127.0.0.1", "localhost", "::1"):
                raw_offset = os.environ.get("FLOCK_PORT_OFFSET", "").strip()
                offset = int(raw_offset) if raw_offset else 0
                port = 5432 + offset
            else:
                port = 5432
            return (
                f"postgresql://{urllib.parse.quote(user, safe='')}:{urllib.parse.quote(pw, safe='')}"
                f"@{host}:{port}/{urllib.parse.quote(db, safe='')}"
            )
        return None

    @staticmethod
    def _resolve_pack_ipc_token() -> str:
        from sdk.pack_seal import resolve_pack_ipc_token
        return resolve_pack_ipc_token()

    def __init__(
        self,
        dsn: Optional[str] = None,
        min_pool_size: int = 2,
        max_pool_size: int = 10,
    ) -> None:
        env_dsn = os.environ.get("FLOCK_DATABASE_URL")
        if env_dsn:
            self.dsn = env_dsn
        elif dsn and not dsn.startswith("$") and not dsn.startswith("env:"):
            self.dsn = dsn
        else:
            file_dsn = self._resolve_dsn_from_env_files(role="app")
            if not file_dsn:
                raise ValueError(
                    "FLOCK_DATABASE_URL or postgres_runtime.env secret file is required for PostgresDriver (zero-default policy)"
                )
            self.dsn = file_dsn

        self.min_pool_size = min_pool_size
        self.max_pool_size = max_pool_size
        self._pool: Optional[asyncpg.Pool] = None
        self._pack_installer_pool: Optional[asyncpg.Pool] = None
        self._pack_installer_lock: Optional[asyncio.Lock] = None

    def _translate_query(self, query: str) -> str:
        """
        Translates positional parameter placeholders (?, %s) into PostgreSQL
        numbered parameters ($1, $2, ...) while strictly preserving string literals
        and SQL comments.
        """
        if "?" not in query and "%s" not in query:
            return query

        pattern = re.compile(
            r"('(?:\'\'|[^'])*')|"
            r"(\"(?:\"\"|[^\"])*\")|"
            r"(--[^\n]*)|"
            r"(/\*.*?\*/)|"
            r"(\?)|"
            r"(%s)",
            re.DOTALL,
        )

        idx = 1

        def replace(match: re.Match[str]) -> str:
            nonlocal idx
            if match.group(5) or match.group(6):
                token = f"${idx}"
                idx += 1
                return token
            return match.group(0)

        return pattern.sub(replace, query)

    async def connect(self) -> None:
        """Initialize asyncpg connection pool, verify connectivity, and reconcile the instance root node."""
        if self._pool is None:
            instance = str(os.environ.get("FLOCK_INSTANCE") or "").strip()
            if not instance:
                raise DriverConnectionError(
                    "FLOCK_INSTANCE environment variable is required for PostgresDriver (instance root reconciliation)"
                )
            host_root = str(os.environ.get("FLOCK_HOST_ROOT") or "").strip()
            if not host_root:
                raise DriverConnectionError(
                    "FLOCK_HOST_ROOT environment variable is required for PostgresDriver (instance root reconciliation)"
                )
            ipc_dir = str(os.environ.get("FLOCK_IPC_DIR") or "").strip()
            if not ipc_dir:
                raise DriverConnectionError(
                    "FLOCK_IPC_DIR environment variable is required for PostgresDriver (instance root reconciliation)"
                )
            try:
                self._pool = await asyncpg.create_pool(
                    dsn=self.dsn,
                    min_size=self.min_pool_size,
                    max_size=self.max_pool_size,
                    timeout=5.0,
                )
                await self._init_entities_schema()
                await self._reconcile_instance_root(instance, host_root, ipc_dir)
            except Exception as exc:
                self._pool = None
                raise DriverConnectionError(f"PostgreSQL connection failed: {exc}") from exc

    async def _reconcile_instance_root(self, instance: str, host_root: str, ipc_dir: str) -> None:
        """
        Reconciles the catalog_nodes instance root (kind = 'instance') to FLOCK_INSTANCE, FLOCK_HOST_ROOT,
        and FLOCK_IPC_DIR on connect. ON UPDATE CASCADE (parent_class_path, catalog_edges.source_class_path)
        and sync_catalog_edges_fn (target_class_path) move the whole graph under the new root atomically.
        No-op when root identity and host/IPC paths already match.
        """
        if self._pool is None:
            return
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                status = await conn.execute(
                    """
                    UPDATE public.catalog_nodes
                    SET class_path = $1::text,
                        node_id = 'instance_' || $1::text,
                        title = CASE WHEN class_path <> $1::text THEN $1::text ELSE title END,
                        data = COALESCE(data, '{}'::jsonb)
                               || jsonb_build_object(
                                   'instance', to_jsonb($1::text),
                                   'host_path', to_jsonb($2::text),
                                   'ipc_dir', to_jsonb($3::text)
                               )
                    WHERE kind = 'instance'
                      AND (
                          class_path <> $1::text
                          OR COALESCE(data->>'host_path', '') <> $2::text
                          OR COALESCE(data->>'ipc_dir', '') <> $3::text
                      );
                    """,
                    instance,
                    host_root,
                    ipc_dir,
                )
        if status and status != "UPDATE 0":
            logger.warning(
                "Reconciled catalog_nodes instance root to FLOCK_INSTANCE=%s host_path=%s ipc_dir=%s (%s)",
                instance,
                host_root,
                ipc_dir,
                status,
            )

    async def _init_entities_schema(self) -> None:
        """Verify unified catalog graph tables exist."""
        if self._pool is None:
            return
        try:
            async with self._pool.acquire() as conn:
                await conn.fetchval("SELECT count(*) FROM public.catalog_nodes;")
        except Exception as exc:
            logger.warning("Could not verify catalog_nodes schema on connect: %s", exc)

    async def close(self) -> None:
        """Close the active connection pools and release resources."""
        if self._pack_installer_pool is not None:
            try:
                await self._pack_installer_pool.close()
            except Exception:
                pass
            finally:
                self._pack_installer_pool = None
        if self._pool is not None:
            try:
                await self._pool.close()
            except Exception:
                pass
            finally:
                self._pool = None

    async def _ensure_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            await self.connect()
        assert self._pool is not None
        return self._pool

    async def _ensure_pack_installer_pool(self) -> asyncpg.Pool:
        if self._pack_installer_pool is not None:
            return self._pack_installer_pool
        if self._pack_installer_lock is None:
            self._pack_installer_lock = asyncio.Lock()
        async with self._pack_installer_lock:
            if self._pack_installer_pool is None:
                inst_dsn = self._resolve_dsn_from_env_files(role="pack_installer")
                if not inst_dsn:
                    raise CapabilityDeniedException(
                        "[1003] pack_installer runtime database credentials are unavailable."
                    )
                self._pack_installer_pool = await asyncpg.create_pool(
                    dsn=inst_dsn,
                    min_size=0,
                    max_size=2,
                    timeout=5.0,
                )
        assert self._pack_installer_pool is not None
        return self._pack_installer_pool

    @staticmethod
    def _coerce_params_for_statement(stmt: Any, params: list[Any]) -> list[Any]:
        """Coerces Python parameter values to match the prepared statement's expected PostgreSQL wire types."""
        if not params:
            return []
        try:
            pg_types = [p.name for p in stmt.get_parameters()]
        except Exception:
            return params
        coerced: list[Any] = []
        for idx, val in enumerate(params):
            if val is None or idx >= len(pg_types):
                coerced.append(val)
                continue
            ptype = pg_types[idx]
            if ptype in ("text", "varchar", "bpchar"):
                if isinstance(val, str):
                    coerced.append(val)
                elif isinstance(val, bool):
                    coerced.append("true" if val else "false")
                elif isinstance(val, (dict, list)):
                    coerced.append(json.dumps(val))
                else:
                    coerced.append(str(val))
            elif ptype in ("json", "jsonb"):
                if isinstance(val, str):
                    coerced.append(val)
                else:
                    coerced.append(json.dumps(val))
            elif ptype in ("int2", "int4", "int8"):
                if isinstance(val, int) and not isinstance(val, bool):
                    coerced.append(val)
                elif isinstance(val, float):
                    coerced.append(int(val))
                elif isinstance(val, str):
                    s = val.strip()
                    coerced.append(int(float(s)) if s else 0)
                else:
                    coerced.append(int(val))
            elif ptype in ("float4", "float8", "numeric"):
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    coerced.append(float(val))
                elif isinstance(val, str):
                    s = val.strip()
                    coerced.append(float(s) if s else 0.0)
                else:
                    coerced.append(float(val))
            elif ptype == "bool":
                if isinstance(val, bool):
                    coerced.append(val)
                elif isinstance(val, str):
                    coerced.append(val.strip().lower() in ("true", "1", "yes", "t"))
                else:
                    coerced.append(bool(val))
            elif ptype == "text[]":
                if isinstance(val, list):
                    coerced.append([str(x) for x in val])
                elif isinstance(val, str):
                    s = val.strip()
                    if s.startswith("JSON:"):
                        s = s[5:].strip()
                    if s.startswith("["):
                        try:
                            parsed = json.loads(s)
                            coerced.append([str(x) for x in parsed] if isinstance(parsed, list) else [s])
                        except Exception:
                            coerced.append([s])
                    else:
                        coerced.append([x.strip() for x in s.split(",") if x.strip()] if s else [])
                else:
                    coerced.append(val)
            else:
                coerced.append(val)
        return coerced

    async def execute(self, query: str, params: Optional[list[Any]] = None) -> int:
        """
        Execute a modifying single-statement SQL command via Extended Query Protocol (`conn.prepare`).
        Translates parameter placeholders, rejects multi-statement smuggling, and returns affected row count.
        """
        pool = await self._ensure_pool()
        params = params or []
        translated = self._translate_query(query)
        try:
            async with pool.acquire() as conn:
                stmt = await conn.prepare(translated)
                bound_params = self._coerce_params_for_statement(stmt, params) if params else []
                await stmt.fetch(*bound_params)
                status = stmt.get_statusmsg() or ""
                parts = status.split()
                if parts and parts[-1].isdigit():
                    return int(parts[-1])
                return 0
        except Exception as exc:
            raise DriverError(f"PostgreSQL execute failed: {exc}") from exc

    @staticmethod
    def _serialize_records(records: Any) -> list[dict[str, Any]]:
        """Normalizes asyncpg Record rows into JSON-serializable dictionaries."""
        results: list[dict[str, Any]] = []
        for record in records:
            row = dict(record)
            for k, v in row.items():
                if isinstance(v, Decimal):
                    row[k] = float(v)
                elif isinstance(v, (datetime.date, datetime.datetime)):
                    row[k] = v.isoformat()
                elif isinstance(v, str) and (v.startswith("{") or v.startswith("[")):
                    try:
                        row[k] = json.loads(v)
                    except Exception:
                        pass
            results.append(row)
        return results

    async def execute_returning(self, query: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
        """
        Execute a single-statement modifying SQL query with RETURNING via Extended Query Protocol (`conn.prepare`).
        """
        pool = await self._ensure_pool()
        params = params or []
        translated = self._translate_query(query)
        try:
            async with pool.acquire() as conn:
                async with conn.transaction():
                    stmt = await conn.prepare(translated)
                    bound_params = self._coerce_params_for_statement(stmt, params) if params else []
                    records = await stmt.fetch(*bound_params)
                    return self._serialize_records(records)
        except Exception as exc:
            raise DriverError(f"PostgreSQL execute_returning failed: {exc}") from exc

    async def query(self, query: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
        """Execute a strictly read-only single-statement query via Extended Query Protocol (`conn.prepare`)."""
        pool = await self._ensure_pool()
        params = params or []
        translated = self._translate_query(query)
        try:
            async with pool.acquire() as conn:
                async with conn.transaction(readonly=True):
                    stmt = await conn.prepare(translated)
                    bound_params = self._coerce_params_for_statement(stmt, params) if params else []
                    records = await stmt.fetch(*bound_params)
                    return self._serialize_records(records)
        except Exception as exc:
            raise DriverError(f"PostgreSQL query failed: {exc}") from exc

    @staticmethod
    def _raise_pack_sql_error(exc: Exception, action_label: str) -> None:
        msg = str(exc)
        if "[1005]" in msg:
            raise SealedPackIntegrityError(msg) from exc
        if "[1003]" in msg:
            raise CapabilityDeniedException(msg) from exc
        if "[1004]" in msg:
            raise InvalidParamsError(msg) from exc
        raise DriverError(f"PostgreSQL {action_label} failed: {msg}") from exc

    async def apply_verified_pack(self, bundle: dict[str, Any], ipc_token: str) -> dict[str, Any]:
        """
        Internal UDS-only trusted pack installer entrypoint:
          1. Constant-time validate `ipc_token` against FLOCK_PACK_IPC_TOKEN.
          2. Independently re-verify exact ML-DSA-87 manifest signature, publisher scope,
             node JCS digests, anti-downgrade, and foreign pack isolation in-process.
          3. Execute `fn_package_import_sealed_pack` over `flock_pack_installer` using ONLY
             the verified `manifest_json` and `stamped_nodes` produced in step 2 (zero TOCTOU).
        """
        expected_tok = self._resolve_pack_ipc_token()
        if not isinstance(ipc_token, str) or not ipc_token or not hmac.compare_digest(ipc_token, expected_tok):
            raise CapabilityDeniedException("[1003] Forbidden: invalid internal pack IPC token.")

        if not isinstance(bundle, dict) or not isinstance(bundle.get("pack_manifest"), dict):
            raise SealedPackIntegrityError("[1005] Sealed pack bundle requires a valid 'pack_manifest' object.")

        from sdk.pack_seal import compute_ui_asset_digest, extract_bundle_nodes, ui_asset_content_type, verify_sealed_bundle

        manifest = bundle["pack_manifest"]
        pack_id = str(manifest.get("pack_id") or "").strip()
        bundle_nodes = extract_bundle_nodes(bundle)
        incoming_cps = [
            str(n.get("class_path") or "").strip()
            for n in bundle_nodes
            if isinstance(n, dict) and n.get("class_path")
        ]

        inst_row = await self.query_one(
            "SELECT pack_id, publisher_id, key_id, pack_version, pack_seq, manifest_digest, node_list "
            "FROM public.pack_installs WHERE pack_id = $1::text LIMIT 1;",
            [pack_id],
        )
        existing_install = dict(inst_row) if isinstance(inst_row, dict) else None
        if existing_install and isinstance(existing_install.get("node_list"), str):
            try:
                existing_install["node_list"] = json.loads(existing_install["node_list"])
            except Exception:
                pass

        existing_owners: dict[str, dict[str, Any]] = {}
        if incoming_cps:
            owner_rows = await self.query(
                "SELECT cn.class_path, cn.pack_seal, pi.pack_id AS pi_pack_id, pi.publisher_id AS pi_publisher_id "
                "FROM public.catalog_nodes cn "
                "LEFT JOIN public.pack_installs pi ON (pi.pack_id = cn.pack_seal->>'pack_id' OR jsonb_exists(pi.node_list, cn.class_path)) "
                "WHERE cn.class_path = ANY($1::text[]) "
                "  AND (cn.pack_seal IS NOT NULL OR pi.pack_id IS NOT NULL);",
                [incoming_cps],
            )
            for orow in owner_rows:
                ocp = str(orow.get("class_path") or "").strip()
                oseal = orow.get("pack_seal")
                if isinstance(oseal, str) and oseal.strip().startswith("{"):
                    try:
                        oseal = json.loads(oseal)
                    except Exception:
                        oseal = {}
                existing_owners[ocp] = {
                    "pack_id": str((oseal or {}).get("pack_id") or orow.get("pi_pack_id") or "").strip(),
                    "publisher_id": str((oseal or {}).get("publisher_id") or orow.get("pi_publisher_id") or "").strip(),
                }

        root_row = await self.query_one("SELECT class_path FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;")
        inst_root = str((root_row or {}).get("class_path") or "").strip() or None

        ver = verify_sealed_bundle(
            bundle,
            existing_install=existing_install,
            existing_sealed_owners=existing_owners,
            instance_root=inst_root,
            use_cache=False,
        )

        verified_assets = ver.get("ui_assets") or {}
        asset_digests = ver.get("asset_digests") or {}
        pg_ui_assets: dict[str, dict[str, Any]] = {}
        for fn, content in sorted(verified_assets.items()):
            raw_b = content.encode("utf-8")
            pg_ui_assets[fn] = {
                "content": content,
                "content_type": ui_asset_content_type(fn),
                "sha512": str(asset_digests.get(fn) or compute_ui_asset_digest(fn, content)),
                "sha256": hashlib.sha256(raw_b).hexdigest(),
                "byte_size": len(raw_b),
            }

        inst_pool = await self._ensure_pack_installer_pool()
        try:
            async with inst_pool.acquire() as conn:
                async with conn.transaction():
                    rec = await conn.fetchrow(
                        "SELECT public.fn_package_import_sealed_pack($1::jsonb, $2::jsonb, $3::double precision, $4::jsonb) AS result;",
                        json.dumps(ver["manifest_json"]),
                        json.dumps(ver["stamped_nodes"]),
                        time.time(),
                        json.dumps(pg_ui_assets),
                    )
        except Exception as exc:
            self._raise_pack_sql_error(exc, "apply_verified_pack")
        out = rec["result"] if rec is not None else None
        if isinstance(out, str):
            out = json.loads(out)
        return out if isinstance(out, dict) else {"status": "applied", "sealed_pack": True}

    async def uninstall_verified_pack(self, pack_id: str, actor_pid: str, ipc_token: str) -> dict[str, Any]:
        """Internal UDS-only trusted pack uninstaller executing via `flock_pack_installer`."""
        expected_tok = self._resolve_pack_ipc_token()
        if not isinstance(ipc_token, str) or not ipc_token or not hmac.compare_digest(ipc_token, expected_tok):
            raise CapabilityDeniedException("[1003] Forbidden: invalid internal pack IPC token.")

        clean_pack_id = str(pack_id or "").strip()
        clean_actor = str(actor_pid or "").strip()
        if not clean_pack_id or not clean_actor:
            raise InvalidParamsError("[1004] Non-empty pack_id and actor_pid are required.")

        inst_pool = await self._ensure_pack_installer_pool()
        try:
            async with inst_pool.acquire() as conn:
                async with conn.transaction():
                    rec = await conn.fetchrow(
                        "SELECT public.fn_package_uninstall_pack($1::text, $2::text) AS result;",
                        clean_pack_id,
                        clean_actor,
                    )
        except Exception as exc:
            self._raise_pack_sql_error(exc, "uninstall_verified_pack")
        out = rec["result"] if rec is not None else None
        if isinstance(out, str):
            out = json.loads(out)
        return out if isinstance(out, dict) else {"status": "uninstalled", "pack_id": clean_pack_id}

    async def query_one(self, query: str, params: Optional[list[Any]] = None) -> Optional[dict[str, Any]]:
        """Execute a read query returning a single row as a dictionary, or None."""
        rows = await self.query(query, params)
        return rows[0] if rows else None

    async def prepare_sql(self, query: str) -> dict[str, Any]:
        """Parse and type-check a single SQL statement via PostgreSQL PREPARE without executing it."""
        if not isinstance(query, str) or not query.strip():
            return {
                "valid": False,
                "param_count": 0,
                "param_types": [],
                "error": "Query must be a non-empty SQL string.",
            }
        pool = await self._ensure_pool()
        async with pool.acquire() as conn:
            try:
                stmt = await conn.prepare(query)
                params = stmt.get_parameters()
                return {
                    "valid": True,
                    "param_count": len(params),
                    "param_types": [str(getattr(p, "name", "") or "unknown") for p in params],
                }
            except asyncpg.PostgresError as exc:
                return {
                    "valid": False,
                    "param_count": 0,
                    "param_types": [],
                    "error": str(exc),
                }

    async def transaction(self) -> Any:
        """Acquire an asynchronous transaction context manager."""
        pool = await self._ensure_pool()
        return PostgresTransactionContext(pool)

    # ── High-Level Generic Entity CRUD (Backed by catalog_nodes & catalog_edges) ──

    async def get_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
    ) -> Optional[dict[str, Any]]:
        """Retrieve a scoped user domain entity from catalog_nodes by composite scope and key."""
        full_scope = f"{scope_type}:{scope_id}"
        query = (
            "SELECT data FROM catalog_nodes "
            "WHERE (node_id = $2::text OR class_path = $2::text) "
            "  AND (data->>'scope' = $1::text OR domain = $3::text) "
            "LIMIT 1;"
        )
        row = await self.query_one(query, [full_scope, entity_key, scope_type])
        if not row:
            return None
        data = row.get("data")
        return json.loads(data) if isinstance(data, str) else data

    async def put_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
        entity_value: dict[str, Any],
    ) -> bool:
        """
        Upsert a domain entity node into catalog_nodes (and semantic edges into catalog_edges)
        using Least Common Ancestor (LCA) scoping.
        """
        full_scope = f"{scope_type}:{scope_id}"
        doc = dict(entity_value) if isinstance(entity_value, dict) else {"value": entity_value}
        doc.update({
            "entity_id": entity_key,
            "scope": full_scope,
            "entity_type": scope_type,
        })
        is_chore = False
        if scope_type == "household" and scope_id == "calendar":
            if entity_key == "config:board":
                parent_cp = "household.calendar"
                cp = "household.calendar.config_board"
                title = "Household Calendar Board Configuration"
            else:
                ev_slug = entity_key.replace("event:", "")
                is_chore = int(doc.get("credit_delta") or 0) != 0
                parent_cp = "household" if is_chore else "household.calendar"
                cp = f"household.{ev_slug}" if is_chore else f"household.calendar.{ev_slug}"
                title = str(doc.get("title") or ev_slug)
        elif scope_type == "household" and scope_id == "credits":
            if entity_key == "catalog:presets":
                parent_cp = "household.credits"
                cp = "household.credits.catalog_presets"
                title = "House Credit Action Presets"
            else:
                card_slug = entity_key.replace("card:", "").replace(":", "_")
                parent_cp = "household.credits"
                cp = f"household.credits.card_{card_slug}"
                title = f"NFC Card: {doc.get('holder_name', entity_key)}"
        else:
            safe_scope = re.sub(r"[^a-zA-Z0-9_.]", "_", f"{scope_type}.{scope_id}")
            safe_key = re.sub(r"[^a-zA-Z0-9_]", "_", entity_key)
            parent_cp = safe_scope
            cp = f"{safe_scope}.{safe_key}"
            title = str(doc.get("title") or doc.get("name") or entity_key)

        query = """
        INSERT INTO catalog_nodes (
            class_path, parent_class_path, node_id, kind, domain, tier,
            title, description, owner_principal_id, version_num, enabled,
            is_locked, allowed_surfaces, input_schema, output_schema, data,
            created_at, updated_at
        ) VALUES (
            $1::text, $2::text, $3::text, 'entity', $4::text, 'user',
            $5::text, $6::text, 'principal_operator', 1, true,
            false, ARRAY['http', 'edge', 'uds']::text[], '{}'::jsonb, '{}'::jsonb, $7::jsonb,
            EXTRACT(EPOCH FROM clock_timestamp()), EXTRACT(EPOCH FROM clock_timestamp())
        )
        ON CONFLICT (node_id) DO UPDATE SET
            class_path = EXCLUDED.class_path,
            parent_class_path = EXCLUDED.parent_class_path,
            title = EXCLUDED.title,
            data = EXCLUDED.data,
            updated_at = EXCLUDED.updated_at;
        """
        payload = json.dumps(doc)
        rows_affected = await self.execute(
            query,
            [cp, parent_cp, entity_key, scope_type, title, f"Entity {entity_key} ({full_scope})", payload],
        )
        if is_chore:
            await self.execute(
                """
                INSERT INTO catalog_edges (source_class_path, rel_type, target_class_path, metadata)
                VALUES ('household', 'chore', $1::text, $2::jsonb)
                ON CONFLICT (source_class_path, rel_type, target_class_path) DO UPDATE
                SET metadata = EXCLUDED.metadata;
                """,
                [cp, json.dumps({"credit_delta": int(doc.get("credit_delta") or 0), "shared_by": ["household.calendar", "household.credits"]})],
            )
        return rows_affected > 0

    # ── Progressive Hierarchical Introspection ────────────────────────────────

    async def introspect(self, target: Optional[str] = None) -> dict[str, Any]:
        """
        Two-tier progressive introspection for PostgreSQL database substrate.
        target=None returns exposed actions and managed public tables.
        target="<table_name>" returns detailed column types, nullability, and a sample row.
        """
        pool = await self._ensure_pool()

        if not target or target == "summary":
            async with pool.acquire() as conn:
                records = await conn.fetch(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' ORDER BY table_name ASC;"
                )
                tables = [r["table_name"] for r in records]
                kind_records = await conn.fetch(
                    "SELECT kind, count(*)::int AS node_count FROM public.catalog_nodes GROUP BY kind ORDER BY kind ASC;"
                )
                graph_kinds = {r["kind"]: r["node_count"] for r in kind_records}

            table_descriptions = {
                "catalog_nodes": "Unified hierarchical graph table for all declarative OS & domain objects (workflows, personas, roles, profiles, rooms, portals, ui_modules, skills, context_anchors, entities).",
                "catalog_edges": "Explicit typed structural, dependency, and Least Common Ancestor (LCA) semantic edges connecting catalog_nodes.",
                "catalog_revisions": "Universal shadow audit and version rollback snapshots for catalog_nodes.",
                "workflow_runs": "Execution checkpoints, status, and runtime context snapshots.",
                "workflow_approvals": "Human-in-the-loop security approval requests.",
                "messages": "Conversational room and sanctuary transcripts with pgvector embeddings.",
                "artifacts": "Sovereign room and personal artifact storage metadata.",
                "data_records": "Schema-backed long-term domain & user data records with JSONB payloads, tags, observed_at time-series, and 384-dim pgvector embeddings.",
                "data_edges": "Directed weighted semantic edges connecting data_records with cascading deletes.",
                "audit_ledger": "Immutable security and execution audit log.",
                "pubkey_authorizations": "Authorized cryptographic public keys for principals.",
            }

            return {
                "substrate": "database",
                "engine": "PostgreSQL 16",
                "actions": {
                    "query": "Execute read query returning rows as list of dicts. Use $1, $2 placeholders.",
                    "query_one": "Execute read query returning a single row dict, or None.",
                    "prepare_sql": "Parse and type-check a single SQL statement via PostgreSQL PREPARE without executing it.",
                    "execute": "Execute write/DDL statement returning affected row count.",
                    "execute_returning": "Execute write statement with RETURNING clause returning rows as list of dicts. Use $1, $2 placeholders.",
                    "get_entity": "Retrieve scoped JSON document (scope_type, scope_id, entity_key).",
                    "put_entity": "Upsert scoped JSON document (scope_type, scope_id, entity_key, entity_value).",
                },
                "objects": {t: table_descriptions.get(t, "Database relational table.") for t in tables},
                "graph_kinds": graph_kinds,
                "graph_schema_hint": (
                    "catalog_nodes stores declarative objects as virtual schemas keyed by kind. "
                    "Call introspect(target='kind:<kind>') for one kind's data keys/types, or run workflow "
                    "system.database.schema for all virtual schemas and catalog_edges rel_type counts."
                ),
            }

        # Drill-down into a catalog_nodes virtual schema (kind:<kind>)
        if target.strip().lower().startswith("kind:"):
            kind = target.strip()[5:].strip()
            async with pool.acquire() as conn:
                field_records = await conn.fetch(
                    "SELECT e.key, array_agg(DISTINCT jsonb_typeof(e.value)) AS json_types, count(*)::int AS present_in "
                    "FROM public.catalog_nodes n CROSS JOIN LATERAL jsonb_each(n.data) e "
                    "WHERE n.kind = $1::text AND jsonb_typeof(n.data) = 'object' "
                    "GROUP BY e.key ORDER BY e.key ASC;",
                    kind,
                )
                node_count = await conn.fetchval(
                    "SELECT count(*)::int FROM public.catalog_nodes WHERE kind = $1::text;",
                    kind,
                )
            if not node_count:
                return {"error": f"No catalog_nodes rows found for kind '{kind}'."}
            return {
                "substrate": "database",
                "object": f"kind:{kind}",
                "type": "virtual_schema",
                "node_count": node_count,
                "fields": [
                    {"key": r["key"], "types": list(r["json_types"]), "present_in": r["present_in"]}
                    for r in field_records
                ],
            }

        # Drill-down into specific table
        clean_target = target.strip().lower()
        async with pool.acquire() as conn:
            col_records = await conn.fetch(
                "SELECT column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = $1 "
                "ORDER BY ordinal_position ASC;",
                clean_target,
            )
            if not col_records:
                return {"error": f"Table '{clean_target}' not found in database."}

            columns = [
                {
                    "name": r["column_name"],
                    "type": r["data_type"],
                    "nullable": r["is_nullable"] == "YES",
                    "default": r["column_default"],
                    "note": (
                        "Numeric Unix epoch"
                        if r["data_type"] == "double precision" and "_at" in r["column_name"]
                        else ""
                    ),
                }
                for r in col_records
            ]

            return {
                "substrate": "database",
                "object": clean_target,
                "type": "table",
                "columns": columns,
            }
