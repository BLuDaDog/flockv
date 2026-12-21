# SPDX-License-Identifier: Apache-2.0
"""Asynchronous Unix Domain Socket NDJSON client for FlockV OS."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any, Optional

DEFAULT_MAX_MESSAGE_BYTES = int(os.environ.get("FLOCK_IPC_MAX_MESSAGE_BYTES", str(32 * 1024 * 1024)))

from sdk.exceptions import (
    ApprovalRequiredException,
    CapabilityDeniedException,
    FlockError,
    InternalError,
    InvalidParamsError,
    SealedPackIntegrityError,
    SubstrateNotFoundError,
    SubstrateUnavailableError,
    TimeoutError,
    UnknownActionError,
)

_ERROR_MAP: dict[int, type[FlockError]] = {
    1000: UnknownActionError,
    1001: InvalidParamsError,
    1002: InternalError,
    1005: SealedPackIntegrityError,
    2000: CapabilityDeniedException,
    2001: ApprovalRequiredException,
    3000: SubstrateNotFoundError,
    4000: TimeoutError,
    5001: SubstrateUnavailableError,
}


class UdsClient:
    """Client for synchronous request-reply IPC calls over a Unix domain socket."""

    def __init__(
        self,
        socket_path: str,
        *,
        timeout: float = 30.0,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    ) -> None:
        self.socket_path = socket_path
        self.timeout = timeout
        self.max_message_bytes = max_message_bytes
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._lock = asyncio.Lock()

    async def _ensure_connection(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._writer is not None and not self._writer.is_closing():
            assert self._reader is not None
            return self._reader, self._writer

        try:
            self._reader, self._writer = await asyncio.open_unix_connection(
                self.socket_path,
                limit=self.max_message_bytes,
            )
            return self._reader, self._writer
        except (FileNotFoundError, ConnectionRefusedError, OSError) as exc:
            raise SubstrateUnavailableError(
                f"Cannot connect to socket {self.socket_path}: {exc}"
            ) from exc

    async def call(
        self,
        action: str,
        params: Optional[dict[str, Any]] = None,
        *,
        meta: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        req_id = f"req_{uuid.uuid4().hex}"
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "action": action,
            "params": params or {},
            "meta": meta or {},
        }
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
        effective_timeout = timeout or self.timeout

        async with self._lock:
            reader, writer = await self._ensure_connection()
            try:
                writer.write(encoded)
                await writer.drain()

                line = await asyncio.wait_for(reader.readline(), timeout=effective_timeout)
                if not line:
                    raise SubstrateUnavailableError("Socket closed while awaiting response")

                res = json.loads(line.decode("utf-8"))
            except asyncio.TimeoutError as exc:
                await self.close()
                raise TimeoutError(f"IPC call to {action} timed out after {effective_timeout}s") from exc
            except (ConnectionResetError, BrokenPipeError) as exc:
                await self.close()
                raise SubstrateUnavailableError(f"Connection lost during call to {action}: {exc}") from exc

        if "error" in res:
            err = res["error"]
            code = err.get("code", 1002)
            msg = err.get("message", "Unknown error")
            exc_cls = _ERROR_MAP.get(code, FlockError)
            raise exc_cls(f"[{code}] {msg}")

        return res.get("result", {})

    async def close(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
            self._writer = None
            self._reader = None


IpcClient = UdsClient
