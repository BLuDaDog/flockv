# SPDX-License-Identifier: Apache-2.0
"""Asynchronous Unix Domain Socket NDJSON server for FlockV OS."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Callable, Coroutine, Optional

from sdk.exceptions import FlockError

logger = logging.getLogger("flock.ipc.server")

DEFAULT_MAX_MESSAGE_BYTES = int(os.environ.get("FLOCK_IPC_MAX_MESSAGE_BYTES", str(32 * 1024 * 1024)))


class UdsServer:
    """Newline-delimited JSON-RPC 2.0 listener over Unix Domain Sockets."""

    def __init__(
        self,
        socket_path: str,
        dispatch_fn: Callable[[dict[str, Any]], Coroutine[Any, Any, dict[str, Any]]],
        *,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
        socket_mode: int = 0o660,
    ) -> None:
        self.socket_path = socket_path
        self.dispatch_fn = dispatch_fn
        self.max_message_bytes = max_message_bytes
        self.socket_mode = socket_mode
        self._server: Optional[asyncio.AbstractServer] = None

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        while True:
            try:
                line = await reader.readline()
                if not line:
                    break  # Client disconnected

                raw_line = line.strip()
                if not raw_line:
                    continue

                response = await self._process_frame(raw_line)
                writer.write(json.dumps(response, default=str, separators=(",", ":")).encode("utf-8") + b"\n")
                await writer.drain()

            except (ConnectionResetError, BrokenPipeError):
                break
            except (asyncio.LimitOverrunError, ValueError) as exc:
                msg_str = str(exc)
                if isinstance(exc, ValueError) and "limit" not in msg_str.lower() and "separator" not in msg_str.lower():
                    logger.exception("Error processing client connection: %s", exc)
                    break
                logger.warning(
                    "IPC frame exceeded max_message_bytes=%d on %s: %s",
                    self.max_message_bytes,
                    self.socket_path,
                    exc,
                )
                if not writer.is_closing():
                    try:
                        err_resp = {
                            "jsonrpc": "2.0",
                            "id": "req_unknown",
                            "error": {
                                "code": 1002,
                                "message": f"IPC frame exceeds max_message_bytes limit ({self.max_message_bytes} bytes)",
                            },
                        }
                        writer.write(json.dumps(err_resp, separators=(",", ":")).encode("utf-8") + b"\n")
                        await writer.drain()
                    except Exception:
                        pass
                break
            except Exception as exc:
                logger.exception("Error processing client connection: %s", exc)
                break

        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

    async def _process_frame(self, raw: bytes) -> dict[str, Any]:
        req_id = "req_unknown"
        try:
            payload = json.loads(raw.decode("utf-8"))
            req_id = payload.get("id", req_id)
            result = await self.dispatch_fn(payload)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except json.JSONDecodeError:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": 1001, "message": "Malformed JSON payload"},
            }
        except FlockError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": exc.code, "message": str(exc)},
            }
        except PermissionError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": 2000, "message": str(exc)},
            }
        except Exception as exc:
            logger.exception("Internal execution failure for req %s", req_id)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": 1002, "message": f"Internal execution failure: {exc}"},
            }

    async def serve(self) -> None:
        """Bind socket, set permissions, and run server."""
        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass

        os.makedirs(os.path.dirname(self.socket_path), exist_ok=True)
        old_umask = os.umask(0o117)
        try:
            self._server = await asyncio.start_unix_server(
                self._handle_connection,
                path=self.socket_path,
                limit=self.max_message_bytes,
            )
            os.chmod(self.socket_path, self.socket_mode)
        finally:
            os.umask(old_umask)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if os.path.exists(self.socket_path):
            try:
                os.unlink(self.socket_path)
            except OSError:
                pass
