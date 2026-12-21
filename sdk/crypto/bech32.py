# SPDX-License-Identifier: Apache-2.0
"""
Pure-Python Bech32 Encoding & Decoding (BIP-173).
Zero external C-library dependencies.
"""

from __future__ import annotations

from typing import Optional

_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_polymod(values: list[int]) -> int:
    generator = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for value in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ value
        for i in range(5):
            chk ^= generator[i] if ((top >> i) & 1) else 0
    return chk


def _bech32_hrp_expand(hrp: str) -> list[int]:
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _bech32_create_checksum(hrp: str, data: list[int]) -> list[int]:
    values = _bech32_hrp_expand(hrp) + data
    polymod = _bech32_polymod(values + [0, 0, 0, 0, 0, 0]) ^ 1
    return [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]


def convertbits(data: bytes | list[int], frombits: int, tobits: int, pad: bool = True) -> Optional[list[int]]:
    acc = 0
    bits = 0
    ret = []
    maxv = (1 << tobits) - 1
    max_acc = (1 << (frombits + tobits - 1)) - 1
    for value in data:
        if value < 0 or (value >> frombits):
            return None
        acc = ((acc << frombits) | value) & max_acc
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if pad:
        if bits:
            ret.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return ret


_convertbits = convertbits


def bech32_encode(hrp: str, data: bytes | list[int]) -> str:
    if isinstance(data, (bytes, bytearray)):
        data5 = convertbits(data, 8, 5)
        if data5 is None:
            raise ValueError("Bech32 bit conversion failed")
    elif isinstance(data, list) and data and max(data) > 31:
        data5 = convertbits(data, 8, 5)
        if data5 is None:
            raise ValueError("Bech32 bit conversion failed")
    else:
        data5 = list(data)
    combined = data5 + _bech32_create_checksum(hrp, data5)
    return hrp + "1" + "".join([_BECH32_CHARSET[d] for d in combined])


def bech32_decode(bech: str) -> tuple[Optional[str], Optional[bytes]]:
    """Decode a BIP-173 Bech32 string into (hrp, payload_bytes), enforcing length and case rules."""
    if not isinstance(bech, str) or not bech or len(bech) > 90:
        return None, None
    if any(ord(x) < 33 or ord(x) > 126 for x in bech):
        return None, None
    if bech.lower() != bech and bech.upper() != bech:
        return None, None
    bech = bech.lower()
    pos = bech.rfind("1")
    if pos < 1 or pos + 7 > len(bech):
        return None, None
    hrp = bech[:pos]
    data = [_BECH32_CHARSET.find(x) for x in bech[pos + 1 :]]
    if any(x == -1 for x in data):
        return None, None
    if _bech32_polymod(_bech32_hrp_expand(hrp) + data) != 1:
        return None, None
    decoded = convertbits(data[:-6], 5, 8, False)
    return hrp, bytes(decoded) if decoded else None
