# SPDX-License-Identifier: Apache-2.0
"""
Pure-Python BIP-340 Schnorr Signatures & secp256k1 Curve Arithmetic.
Zero external C-library dependencies.
"""
from __future__ import annotations

import hashlib
import secrets
from typing import Optional, Tuple

# ---------------------------------------------------------------------------
# secp256k1 curve constants
# ---------------------------------------------------------------------------
P: int = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
N: int = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
GX: int = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
GY: int = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8
G: Tuple[int, int] = (GX, GY)


def _modinv(a: int, m: int = P) -> int:
    return pow(a, m - 2, m)


def point_add(p1: Optional[Tuple[int, int]], p2: Optional[Tuple[int, int]]) -> Optional[Tuple[int, int]]:
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and y1 != y2:
        return None
    if x1 == x2:
        lam = (3 * x1 * x1 * _modinv(2 * y1, P)) % P
    else:
        lam = ((y2 - y1) * _modinv(x2 - x1, P)) % P
    x3 = (lam * lam - x1 - x2) % P
    y3 = (lam * (x1 - x3) - y1) % P
    return (x3, y3)


def point_mul(point: Optional[Tuple[int, int]], scalar: int) -> Optional[Tuple[int, int]]:
    result: Optional[Tuple[int, int]] = None
    addend = point
    n = scalar % N
    while n > 0:
        if n & 1:
            result = point_add(result, addend)
        addend = point_add(addend, addend)
        n >>= 1
    return result


def _tagged_hash(tag: str, data: bytes) -> bytes:
    tag_hash = hashlib.sha256(tag.encode("utf-8")).digest()
    return hashlib.sha256(tag_hash + tag_hash + data).digest()


class Schnorr:
    """Canonical BIP-340 Schnorr Engine."""

    @staticmethod
    def generate_keypair() -> tuple[str, str]:
        """Generate private key (hex) and x-only public key (hex)."""
        while True:
            d = secrets.randbelow(N)
            if 1 <= d < N:
                break
        pt = point_mul(G, d)
        assert pt is not None
        px, py = pt
        if py % 2 != 0:
            d = N - d
        return d.to_bytes(32, "big").hex(), px.to_bytes(32, "big").hex()

    @staticmethod
    def sign(privkey_hex: str, message: str | bytes) -> str:
        """Produce a 64-byte BIP-340 Schnorr signature (hex)."""
        d = int(privkey_hex, 16)
        pt = point_mul(G, d)
        assert pt is not None
        px, py = pt
        if py % 2 != 0:
            d = N - d

        msg_bytes = message.encode("utf-8") if isinstance(message, str) else message
        msg_hash = hashlib.sha256(msg_bytes).digest() if len(msg_bytes) != 32 else msg_bytes

        aux = secrets.token_bytes(32)
        t = d ^ int.from_bytes(_tagged_hash("BIP0340/aux", aux), "big")
        rand_bytes = _tagged_hash("BIP0340/nonce", t.to_bytes(32, "big") + px.to_bytes(32, "big") + msg_hash)
        k = int.from_bytes(rand_bytes, "big") % N
        if k == 0:
            raise RuntimeError("Failure in nonce generation")

        r_pt = point_mul(G, k)
        assert r_pt is not None
        rx, ry = r_pt
        if ry % 2 != 0:
            k = N - k

        e_bytes = _tagged_hash("BIP0340/challenge", rx.to_bytes(32, "big") + px.to_bytes(32, "big") + msg_hash)
        e = int.from_bytes(e_bytes, "big") % N
        s = (k + e * d) % N
        return (rx.to_bytes(32, "big") + s.to_bytes(32, "big")).hex()

    @staticmethod
    def verify(pubkey_hex: str, message: str | bytes, signature_hex: str) -> bool:
        """Verify a BIP-340 Schnorr signature over secp256k1."""
        if len(signature_hex) != 128 or len(pubkey_hex) != 64:
            return False
        try:
            px = int(pubkey_hex, 16)
            rx = int(signature_hex[:64], 16)
            s = int(signature_hex[64:], 16)
            if px >= P or rx >= P or s >= N:
                return False

            y_sq = (pow(px, 3, P) + 7) % P
            py = pow(y_sq, (P + 1) // 4, P)
            if pow(py, 2, P) != y_sq:
                return False
            if py % 2 != 0:
                py = P - py

            msg_bytes = message.encode("utf-8") if isinstance(message, str) else message
            msg_hash = hashlib.sha256(msg_bytes).digest() if len(msg_bytes) != 32 else msg_bytes

            e_bytes = _tagged_hash("BIP0340/challenge", rx.to_bytes(32, "big") + px.to_bytes(32, "big") + msg_hash)
            e = int.from_bytes(e_bytes, "big") % N

            sg = point_mul(G, s)
            ep = point_mul((px, py), e)
            if ep is None:
                return False
            neg_ep = (ep[0], (P - ep[1]) % P)
            r = point_add(sg, neg_ep)
            if r is None:
                return False
            return r[0] == rx and (r[1] % 2 == 0)
        except Exception:
            return False


# Canonical standalone functions with flexible parameter handling
def schnorr_sign(arg1: str | bytes, arg2: str | bytes) -> bytes:
    """
    Produce a 64-byte BIP-340 Schnorr signature (as bytes).
    Accepts (message, privkey) or (privkey, message).
    """
    if isinstance(arg2, bytes) and len(arg2) == 32:
        priv_hex = arg2.hex()
        msg = arg1
    elif isinstance(arg2, str) and len(arg2) == 64:
        priv_hex = arg2
        msg = arg1
    elif isinstance(arg1, bytes) and len(arg1) == 32:
        priv_hex = arg1.hex()
        msg = arg2
    elif isinstance(arg1, str) and len(arg1) == 64:
        priv_hex = arg1
        msg = arg2
    else:
        priv_hex = arg2.hex() if isinstance(arg2, bytes) else str(arg2)
        msg = arg1

    sig_hex = Schnorr.sign(priv_hex, msg)
    return bytes.fromhex(sig_hex)


def schnorr_verify(pubkey: str | bytes, msg: str | bytes, signature: str | bytes) -> bool:
    """
    Verify a BIP-340 Schnorr signature using strict positional arguments:
    (pubkey, msg, signature).

    - pubkey: 32-byte bytes or 64-char hex string (x-only secp256k1 public key)
    - msg: message string/bytes or 32-byte digest bytes
    - signature: 64-byte bytes or 128-char hex string
    """
    if isinstance(pubkey, (bytes, bytearray)):
        if len(pubkey) != 32:
            return False
        pub_hex = bytes(pubkey).hex().lower()
    elif isinstance(pubkey, str):
        pub_hex = pubkey.strip().lower()
        if len(pub_hex) != 64:
            return False
    else:
        return False

    if isinstance(signature, (bytes, bytearray)):
        if len(signature) != 64:
            return False
        sig_hex = bytes(signature).hex().lower()
    elif isinstance(signature, str):
        sig_hex = signature.strip().lower()
        if len(sig_hex) != 128:
            return False
    else:
        return False

    if not isinstance(msg, (str, bytes, bytearray)):
        return False
    msg_arg: str | bytes = bytes(msg) if isinstance(msg, bytearray) else msg
    return Schnorr.verify(pub_hex, msg_arg, sig_hex)

