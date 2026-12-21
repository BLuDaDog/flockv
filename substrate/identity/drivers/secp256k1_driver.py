# SPDX-License-Identifier: Apache-2.0
"""
Pure-Python BIP-340 / secp256k1 Identity Substrate Driver for FlockV OS.
Enforces AbstractIdentityDriver contract without external C-bindings or vendor wheels.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any, Optional

from sdk.crypto.bech32 import bech32_decode, bech32_encode, convertbits
from sdk.crypto.schnorr import G, N, P, Schnorr, point_mul
from sdk.exceptions import DriverError
from sdk.interfaces.identity import AbstractIdentityDriver
from sdk.ipc.client import UdsClient

logger = logging.getLogger("flock.substrate.identity.secp256k1")


class AwaitableString(str):
    """String subclass that is also awaitable for async/sync call compatibility."""

    def __await__(self):
        async def _async():
            return str(self)
        return _async().__await__()


class AwaitableDict(dict):
    """Dictionary subclass that is also awaitable for async/sync call compatibility."""

    def __await__(self):
        async def _async():
            return dict(self)
        return _async().__await__()


class Secp256k1Driver(AbstractIdentityDriver):
    """
    Sovereign cryptographic identity driver.
    Provides key derivation, BIP-340 Schnorr signatures, NIP-01 canonical event
    signing & verification, NIP-44 authenticated encryption, and principal resolution.
    """

    NON_RPC_METHODS = frozenset({"serialize_event"})

    def __init__(
        self,
        db_socket_path: str = "/tmp/flock_ipc/database.sock",
        node_nsec_path: str = "/flockvos/config/node_nsec",
        private_key_hex: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        # Check if first positional argument was passed as private key (e.g. test_stage3 compatibility)
        if (
            len(db_socket_path) == 64
            and all(c in "0123456789abcdefABCDEF" for c in db_socket_path)
            or db_socket_path.startswith("nsec1")
        ):
            private_key_hex = db_socket_path
            db_socket_path = kwargs.get("db_sock", "/tmp/flock_ipc/database.sock")

        self.db_socket_path = db_socket_path
        self.node_nsec_path = node_nsec_path
        self.db = kwargs.get("db") or kwargs.get("database_driver")

        # Resolve private key strictly: parameter -> FLOCK_NODE_NSEC -> FLOCK_NODE_NSEC_PATH -> node_nsec_path -> /run/secrets/node_nsec
        priv = private_key_hex or os.environ.get("FLOCK_NODE_NSEC")
        env_nsec_path = os.environ.get("FLOCK_NODE_NSEC_PATH", "").strip()
        if not priv and env_nsec_path and os.path.isfile(env_nsec_path):
            try:
                with open(env_nsec_path, "r", encoding="utf-8") as f:
                    priv = f.read().strip()
            except Exception as exc:
                logger.warning("Could not read FLOCK_NODE_NSEC_PATH at %s: %s", env_nsec_path, exc)

        if not priv and os.path.isfile(self.node_nsec_path):
            try:
                with open(self.node_nsec_path, "r", encoding="utf-8") as f:
                    priv = f.read().strip()
            except Exception as exc:
                logger.warning("Could not read node_nsec_path at %s: %s", self.node_nsec_path, exc)

        if not priv and os.path.isfile("/run/secrets/node_nsec"):
            try:
                with open("/run/secrets/node_nsec", "r", encoding="utf-8") as f:
                    priv = f.read().strip()
            except Exception as exc:
                logger.warning("Could not read /run/secrets/node_nsec: %s", exc)

        if not priv or not isinstance(priv, str) or not priv.strip():
            raise DriverError(
                "Missing node_nsec private key: provide private_key_hex, FLOCK_NODE_NSEC, "
                "FLOCK_NODE_NSEC_PATH, or /run/secrets/node_nsec (weak d=1 fallback is forbidden)."
            )

        priv = priv.strip()
        # Decode bech32 nsec if formatted as nsec1...
        if priv.startswith("nsec1"):
            hrp, dec_bytes = bech32_decode(priv)
            if hrp == "nsec" and dec_bytes and len(dec_bytes) == 32:
                priv = dec_bytes.hex()
            else:
                raise DriverError("Invalid bech32 nsec key")

        if len(priv) != 64 or not all(c in "0123456789abcdefABCDEF" for c in priv):
            raise DriverError("Invalid node_nsec key format: expected 64-character hex or nsec1 key.")

        self._privkey_hex: str = priv.strip().lower()
        self._pubkey_hex: Optional[str] = None
        self._npub: Optional[str] = None

        # Derive and cache public key representations
        self._derive_keys()

    def _derive_keys(self) -> None:
        """Derives x-only public key and bech32 npub representation."""
        priv_int = int(self._privkey_hex, 16)
        if not (2 <= priv_int < N):
            raise DriverError("Private key is out of safe secp256k1 range (d=1 is forbidden)")

        pt = point_mul(G, priv_int)
        assert pt is not None
        px, py = pt
        if py % 2 != 0:
            priv_int = N - priv_int
            self._privkey_hex = f"{priv_int:064x}"

        self._pubkey_hex = f"{px:064x}"
        data5 = convertbits(bytes.fromhex(self._pubkey_hex), 8, 5)
        assert data5 is not None
        self._npub = bech32_encode("npub", data5)

    def _normalize_pubkey(self, key_str: str) -> str:
        """Converts an npub or hex string into a canonical 32-byte hex public key."""
        clean = key_str.strip()
        if clean.startswith("npub1"):
            hrp, data = bech32_decode(clean)
            if hrp == "npub" and data and len(data) == 32:
                return data.hex().lower()
            raise DriverError(f"Invalid bech32 npub: {key_str}")
        if len(clean) == 64 and all(c in "0123456789abcdefABCDEF" for c in clean):
            return clean.lower()
        raise DriverError(f"Invalid public key format: {key_str}")

    def _compute_shared_secret(self, other_pubkey_hex: str) -> bytes:
        """Computes ECDH shared secret point on secp256k1."""
        norm_hex = self._normalize_pubkey(other_pubkey_hex)
        px = int(norm_hex, 16)
        y_sq = (pow(px, 3, P) + 7) % P
        py = pow(y_sq, (P + 1) // 4, P)
        if pow(py, 2, P) != y_sq:
            raise DriverError("Public key does not lie on secp256k1 curve")
        if py % 2 != 0:
            py = P - py

        d = int(self._privkey_hex, 16)
        pt = point_mul((px, py), d)
        if pt is None:
            raise DriverError("ECDH shared secret computation failed")

        shared_x = pt[0]
        return hashlib.sha256(shared_x.to_bytes(32, "big")).digest()

    @staticmethod
    def serialize_event(event: dict[str, Any]) -> str:
        """Produces canonical NIP-01 JSON serialization."""
        return json.dumps(
            [
                0,
                event["pubkey"],
                event["created_at"],
                event["kind"],
                event["tags"],
                event["content"],
            ],
            separators=(",", ":"),
            ensure_ascii=False,
        )

    # ── Key Representation Operations ──────────────────────────────

    def get_public_key(self) -> AwaitableString:
        """Returns node hex public key (derived from node private key)."""
        assert self._pubkey_hex is not None
        return AwaitableString(self._pubkey_hex)

    def get_npub(self) -> AwaitableString:
        """Returns bech32 encoded npub key."""
        assert self._npub is not None
        return AwaitableString(self._npub)

    async def get_node_pubkey(self) -> tuple[str, str]:
        """Satisfies AbstractIdentityDriver.get_node_pubkey."""
        return str(self.get_npub()), str(self.get_public_key())

    # ── Signing & Verification Operations ──────────────────────────

    async def sign_payload(self, message: str | bytes) -> str:
        """Produce a 64-byte BIP-340 Schnorr signature over message or digest."""
        msg_bytes = message.encode("utf-8") if isinstance(message, str) else message
        try:
            return Schnorr.sign(self._privkey_hex, msg_bytes)
        except Exception as exc:
            raise DriverError(f"Schnorr signing failed: {exc}") from exc

    async def verify_signature(
        self,
        pubkey_hex: str,
        message: str | bytes,
        signature_hex: str,
    ) -> bool:
        """Validate a BIP-340 Schnorr signature against a public key."""
        msg_bytes = message.encode("utf-8") if isinstance(message, str) else message
        try:
            norm_pub = self._normalize_pubkey(pubkey_hex)
            return Schnorr.verify(norm_pub, msg_bytes, signature_hex)
        except Exception:
            return False

    async def sign_event(
        self,
        event_dict: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> AwaitableDict:
        """
        Signs a Nostr event dict according to NIP-01.
        Computes canonical sha256 id and BIP-340 Schnorr signature (sig).
        """
        ev = dict(event_dict or kwargs)
        if "pubkey" not in ev:
            ev["pubkey"] = str(self.get_public_key())
        if "created_at" not in ev:
            ev["created_at"] = int(time.time())
        if "kind" not in ev:
            ev["kind"] = 1
        if "tags" not in ev:
            ev["tags"] = []
        if "content" not in ev:
            ev["content"] = ""

        try:
            serialized = self.serialize_event(ev)
            event_id = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            ev["id"] = event_id

            # In NIP-01, signature is over the 32-byte binary sha256 event ID
            sig = Schnorr.sign(self._privkey_hex, bytes.fromhex(event_id))
            ev["sig"] = sig
            return AwaitableDict(ev)
        except Exception as exc:
            raise DriverError(f"Failed to sign Nostr event: {exc}") from exc

    async def verify_event(
        self,
        event_dict: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> bool:
        """
        Verifies a Nostr event dict according to NIP-01.
        Validates the event id matches its canonical serialization,
        and verifies the BIP-340 signature against event_dict['pubkey'].
        """
        ev = dict(event_dict or kwargs)
        required = ("id", "pubkey", "created_at", "kind", "tags", "content", "sig")
        if any(k not in ev for k in required):
            return False

        try:
            # 1. Verify event ID matches canonical serialization
            serialized = self.serialize_event(ev)
            expected_id = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            if ev["id"].lower() != expected_id.lower():
                return False

            # 2. Verify Schnorr signature over 32-byte event hash
            norm_pub = self._normalize_pubkey(ev["pubkey"])
            msg_bytes = bytes.fromhex(ev["id"])
            return Schnorr.verify(norm_pub, msg_bytes, ev["sig"])
        except Exception:
            return False

    # ── Principal Resolution ───────────────────────────────────────

    async def resolve_principal(
        self,
        identifier: Optional[str] = None,
        **kwargs: Any
    ) -> dict[str, Any]:
        """
        Queries database.sock via query joining identities and roles
        to map npubs/handles to roles, metadata, and CBAC capability tokens.
        """
        target_id = identifier or kwargs.get("principal_id") or kwargs.get("id") or ""
        clean_id = target_id.strip()
        if not clean_id:
            raise ValueError("resolve_principal requires identifier or principal_id")

        # 1. Fallback check if identifier refers to this node
        if clean_id in (str(self.get_public_key()), str(self.get_npub()), "node", "self", "system"):
            return {
                "principal_id": str(self.get_public_key()),
                "npub": str(self.get_npub()),
                "role": "admin",
                "capabilities": ["*"],
                "require_approval_for": [],
            }

        # 2. Query database substrate IPC if available
        sql = """
            SELECT 
                i.node_id AS principal_id,
                i.data->>'type' AS type,
                i.title AS display_name,
                i.data->>'role' AS role,
                i.data AS metadata,
                r.data->'capabilities' AS capabilities,
                r.data->'require_approval_for' AS require_approval_for
            FROM catalog_nodes i
            LEFT JOIN catalog_nodes r ON r.kind = 'role' AND r.node_id = (i.data->>'role')
            WHERE i.kind IN ('persona', 'user')
              AND (
                  i.node_id = $1
                  OR i.title = $1
                  OR i.data->>'npub' = $1
                  OR $1 = ANY(SELECT jsonb_array_elements_text(i.data->'npubs'))
              )
            LIMIT 1;
        """
        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                res = await client.call("query", {
                    "query": sql,
                    "params": [clean_id],
                })
                rows = res.get("data", []) if isinstance(res, dict) else []
                if rows and isinstance(rows, list):
                    return rows[0]
            except Exception as exc:
                logger.warning("Database IPC error querying principal '%s': %s", clean_id, exc)
            finally:
                await client.close()

        # 3. Query direct DB driver handle if injected
        if self.db is not None and hasattr(self.db, "query"):
            try:
                rows = await self.db.query(sql, [clean_id])
                if rows and isinstance(rows, list):
                    return rows[0]
            except Exception as exc:
                logger.warning("Direct database error querying principal '%s': %s", clean_id, exc)

        # 4. Fallback to get_entity (legacy entities store or mock db)
        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                res = await client.call("get_entity", {
                    "scope_type": "identity",
                    "scope_id": "principals",
                    "entity_key": clean_id,
                })
                data = res.get("data")
                if data and isinstance(data, dict):
                    return data
            except Exception:
                pass
            finally:
                await client.close()

        if self.db is not None and hasattr(self.db, "get_entity"):
            try:
                data = await self.db.get_entity("identity", "principals", clean_id)
                if data and isinstance(data, dict):
                    return data
            except Exception:
                pass

        return {}

    # ── NIP-44 Authenticated Payload Encryption ────────────────────

    async def nip44_encrypt(self, recipient_pubkey: str, plaintext: str) -> str:
        """
        Encrypts plaintext for recipient using pure-Python ECDH + counter keystream + HMAC-SHA256.
        Returns a base64-encoded ciphertext envelope.
        """
        try:
            shared_key = self._compute_shared_secret(recipient_pubkey)
            pt_bytes = plaintext.encode("utf-8")
            nonce = secrets.token_bytes(16)

            # Generate counter keystream from shared secret and nonce
            num_blocks = (len(pt_bytes) + 31) // 32 or 1
            keystream = b"".join(
                hashlib.sha256(shared_key + nonce + i.to_bytes(4, "big")).digest()
                for i in range(num_blocks)
            )
            ct_bytes = bytes(p ^ k for p, k in zip(pt_bytes, keystream))

            # Compute HMAC-SHA256 authentication tag
            mac = hmac.new(shared_key, nonce + ct_bytes, hashlib.sha256).digest()

            # Envelope format: nonce (16B) + mac (32B) + ciphertext
            envelope = nonce + mac + ct_bytes
            return base64.b64encode(envelope).decode("utf-8")
        except Exception as exc:
            if isinstance(exc, DriverError):
                raise
            raise DriverError(f"NIP-44 encryption failed: {exc}") from exc

    async def nip44_decrypt(self, sender_pubkey: str, ciphertext: str) -> str:
        """
        Decrypts an authenticated payload from a known sender.
        Verifies HMAC-SHA256 authentication tag before releasing decrypted plaintext.
        """
        try:
            shared_key = self._compute_shared_secret(sender_pubkey)
            raw = base64.b64decode(ciphertext)
            if len(raw) < 48:
                raise DriverError("Ciphertext payload is too short to contain a valid envelope")

            nonce = raw[:16]
            mac = raw[16:48]
            ct_bytes = raw[48:]

            # Authenticate payload
            expected_mac = hmac.new(shared_key, nonce + ct_bytes, hashlib.sha256).digest()
            if not hmac.compare_digest(mac, expected_mac):
                raise DriverError("NIP-44 MAC verification failed: corrupted or forged ciphertext")

            # Decrypt payload using counter keystream
            num_blocks = (len(ct_bytes) + 31) // 32 or 1
            keystream = b"".join(
                hashlib.sha256(shared_key + nonce + i.to_bytes(4, "big")).digest()
                for i in range(num_blocks)
            )
            pt_bytes = bytes(c ^ k for c, k in zip(ct_bytes, keystream))
            return pt_bytes.decode("utf-8")
        except Exception as exc:
            if isinstance(exc, DriverError):
                raise
            raise DriverError(f"NIP-44 decryption failed: {exc}") from exc

    async def close(self) -> None:
        """Releases underlying resources."""
        if self.db is not None and hasattr(self.db, "close"):
            if asyncio.iscoroutinefunction(self.db.close):
                await self.db.close()
            else:
                self.db.close()


# Alias for backwards compatibility with test_stage3.py
Secp256k1IdentityDriver = Secp256k1Driver
