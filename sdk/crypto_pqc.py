# SPDX-License-Identifier: Apache-2.0
"""
FlockV OS — Crypto-Agile NSA CNSA 2.0 Post-Quantum Cryptography SDK.

Provides an abstract `PqcProvider` interface and an OpenSSL 3.5+ `ctypes`
implementation (`OpenSSL35PqcProvider`) backed by `libcrypto.so.3` for:
  - Pure ML-DSA-87 (FIPS 204) detached signatures with explicit context domain strings
  - Hybrid ML-KEM-1024 (FIPS 203) + HKDF-SHA-512 + AES-256-GCM authenticated envelopes
  - Honest per-surface cryptographic posture inventory (`crypto_inventory`)

Security notes:
  - Every OpenSSL verification, decryption, and decapsulation return value is
    checked strictly via `_ok(rc, ...)` asserting `rc == 1`.
  - Temporary OpenSSL `ctypes` key/secret buffers are wiped with `OPENSSL_cleanse`
    in `finally` blocks. Note that immutable Python `bytes` objects returned at
    public API boundaries cannot be securely zeroed by the Python runtime; callers
    handling long-lived raw key material should restrict lifetime and disk perms (`0600`).
  - OpenSSL's default provider in stock images supplies CNSA 2.0 algorithms via a
    FIPS-swappable provider boundary, which is NOT FIPS 140-3 validated unless
    explicitly running with a validated FIPS provider module.
"""

from __future__ import annotations

import abc
import base64
import ctypes
import hashlib
import hmac
import json
import os
import tempfile
import threading
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_char_p,
    c_int,
    c_long,
    c_size_t,
    c_ubyte,
    c_uint,
    c_ulong,
    c_void_p,
    cast,
    create_string_buffer,
)
from pathlib import Path
from typing import Any, Optional

# Suite identifiers
SUITE_MLDSA87 = "cnsa2-mldsa87-sha512"
SUITE_MLKEM1024 = "cnsa2-mlkem1024-aes256gcm"

# Distinct domain separation labels (<= 255 bytes per FIPS 204 / OpenSSL 3.5)
CTX_SESSION_V1 = b"flockv/session/v1"
CTX_PACK_MANIFEST_V1 = b"flockv/pack-manifest/v1"
CTX_LICENSE_V1 = b"flockv/license/v1"

# Exact OpenSSL 3.5 / FIPS 203 & FIPS 204 expected byte lengths
MLDSA87_SIG_BYTES = 4627
MLDSA87_RAW_PUB_BYTES = 2592
MLDSA87_SPKI_BYTES = 2614
MLKEM1024_CT_BYTES = 1568
MLKEM1024_SS_BYTES = 32
AES256_KEY_BYTES = 32
GCM_NONCE_BYTES = 12
GCM_TAG_BYTES = 16
MAX_ENVELOPE_PLAINTEXT_BYTES = 16 * 1024 * 1024  # 16 MiB cap

# OpenSSL 3 C constants (verified on OpenSSL 3.5.6)
_OSSL_PARAM_OCTET_STRING = 5
_EVP_CTRL_AEAD_SET_IVLEN = 0x9
_EVP_CTRL_AEAD_GET_TAG = 0x10
_EVP_CTRL_AEAD_SET_TAG = 0x11

_ENVELOPE_VERSION = "1"
_TOKEN_VERSION = "1"

_LIB_LOAD_LOCK = threading.Lock()
_DEFAULT_PROVIDER_LOCK = threading.Lock()
_DEFAULT_PROVIDER: Optional["PqcProvider"] = None


class PqcCryptoError(RuntimeError):
    """Raised on any low-level OpenSSL PQC, AEAD, or parameter error."""


class PqcVerificationError(PqcCryptoError):
    """Raised when a signature, GCM tag, or context verification fails."""


class _OSSL_PARAM(Structure):
    _fields_ = [
        ("key", c_char_p),
        ("data_type", c_uint),
        ("data", c_void_p),
        ("data_size", c_size_t),
        ("return_size", c_size_t),
    ]


def _validate_context(context: bytes) -> bytes:
    if not isinstance(context, (bytes, bytearray)) or len(context) == 0 or len(context) > 255:
        raise ValueError("ML-DSA-87 context string must be 1..255 non-empty bytes")
    return bytes(context)


def hkdf_sha512(
    ikm: bytes | bytearray,
    *,
    salt: bytes | bytearray = b"",
    info: bytes | bytearray = b"",
    length: int = 32,
) -> bytearray:
    """
    RFC 5869 HKDF-Extract and HKDF-Expand using HMAC-SHA-512.
    Returns a mutable bytearray so callers can wipe derived key material.
    """
    if length <= 0 or length > 255 * 64:
        raise ValueError(f"Invalid HKDF-SHA-512 output length: {length}")
    actual_salt = bytes(salt) if salt else (b"\x00" * 64)
    prk = bytearray(hmac.new(actual_salt, ikm, hashlib.sha512).digest())
    okm = bytearray()
    t = b""
    counter = 1
    try:
        info_bytes = bytes(info)
        while len(okm) < length:
            t = hmac.new(prk, t + info_bytes + bytes([counter]), hashlib.sha512).digest()
            okm.extend(t)
            counter += 1
        out = bytearray(okm[:length])
        return out
    finally:
        for i in range(len(prk)):
            prk[i] = 0
        for i in range(len(okm)):
            okm[i] = 0


def _b64_encode(raw: bytes | bytearray) -> str:
    return base64.b64encode(bytes(raw)).decode("ascii")


def _b64_decode(val: str, *, label: str) -> bytes:
    if not isinstance(val, str) or not val.strip():
        raise PqcVerificationError(f"Missing or invalid base64 field '{label}'")
    try:
        return base64.b64decode(val.strip(), validate=True)
    except Exception as exc:
        raise PqcVerificationError(f"Malformed base64 field '{label}': {exc}") from exc


class PqcProvider(abc.ABC):
    """Crypto-agile provider interface for CNSA 2.0 primitives."""

    @property
    @abc.abstractmethod
    def provider_name(self) -> str: ...

    @property
    @abc.abstractmethod
    def openssl_version_str(self) -> str: ...

    @abc.abstractmethod
    def generate_signing_keypair(self) -> tuple[bytes, bytes]:
        """Returns (private_pkcs8_der, public_spki_der) for ML-DSA-87."""

    @abc.abstractmethod
    def derive_signing_public_spki(self, private_pkcs8_der: bytes) -> bytes:
        """Derives ML-DSA-87 SPKI DER public key from a PKCS#8 DER private key."""

    @abc.abstractmethod
    def sign_mldsa87(self, private_pkcs8_der: bytes, message: bytes, *, context: bytes) -> bytes:
        """Pure ML-DSA-87 one-shot signature with domain-separated context string."""

    @abc.abstractmethod
    def verify_mldsa87(
        self, public_spki_der: bytes, message: bytes, signature: bytes, *, context: bytes
    ) -> bool:
        """Returns True iff signature verifies cleanly (`rc == 1`), False otherwise."""

    @abc.abstractmethod
    def generate_kem_keypair(self) -> tuple[bytes, bytes]:
        """Returns (private_pkcs8_der, public_spki_der) for ML-KEM-1024."""

    @abc.abstractmethod
    def encapsulate_mlkem1024(self, public_spki_der: bytes) -> tuple[bytes, bytearray]:
        """Returns (ciphertext, shared_secret_bytearray) using ML-KEM-1024."""

    @abc.abstractmethod
    def decapsulate_mlkem1024(self, private_pkcs8_der: bytes, ciphertext: bytes) -> bytearray:
        """Returns shared_secret_bytearray using ML-KEM-1024."""

    @abc.abstractmethod
    def aead_encrypt_aes256_gcm(
        self, key: bytes | bytearray, nonce: bytes, plaintext: bytes, *, aad: bytes = b""
    ) -> tuple[bytes, bytes]:
        """Returns (ciphertext, tag_16B) using AES-256-GCM."""

    @abc.abstractmethod
    def aead_decrypt_aes256_gcm(
        self,
        key: bytes | bytearray,
        nonce: bytes,
        ciphertext: bytes,
        tag: bytes,
        *,
        aad: bytes = b"",
    ) -> bytes:
        """Verifies GCM tag strictly before returning plaintext bytes."""


class OpenSSL35PqcProvider(PqcProvider):
    """
    Thread-safe OpenSSL 3.5.6 `ctypes` -> `libcrypto.so.3` provider.
    Creates ephemeral OpenSSL contexts per operation; never shares mutable
    EVP contexts across threads.
    """

    def __init__(self, library_path: Optional[str] = None) -> None:
        self._lib_path = library_path or "libcrypto.so.3"
        with _LIB_LOAD_LOCK:
            self._lib = self._bind_libcrypto(self._lib_path)

    @staticmethod
    def _bind_libcrypto(path: str) -> ctypes.CDLL:
        lib = ctypes.CDLL(path)

        lib.OpenSSL_version.argtypes = [c_int]
        lib.OpenSSL_version.restype = c_char_p

        lib.ERR_clear_error.argtypes = []
        lib.ERR_clear_error.restype = None

        lib.ERR_get_error.argtypes = []
        lib.ERR_get_error.restype = c_ulong

        lib.ERR_error_string_n.argtypes = [c_ulong, c_char_p, c_size_t]
        lib.ERR_error_string_n.restype = None

        lib.OPENSSL_cleanse.argtypes = [c_void_p, c_size_t]
        lib.OPENSSL_cleanse.restype = None

        lib.EVP_PKEY_Q_keygen.argtypes = [c_void_p, c_char_p, c_char_p]
        lib.EVP_PKEY_Q_keygen.restype = c_void_p

        lib.EVP_PKEY_free.argtypes = [c_void_p]
        lib.EVP_PKEY_free.restype = None

        lib.EVP_PKEY2PKCS8.argtypes = [c_void_p]
        lib.EVP_PKEY2PKCS8.restype = c_void_p

        lib.PKCS8_PRIV_KEY_INFO_free.argtypes = [c_void_p]
        lib.PKCS8_PRIV_KEY_INFO_free.restype = None

        lib.i2d_PKCS8_PRIV_KEY_INFO.argtypes = [c_void_p, POINTER(POINTER(c_ubyte))]
        lib.i2d_PKCS8_PRIV_KEY_INFO.restype = c_int

        lib.d2i_AutoPrivateKey.argtypes = [POINTER(c_void_p), POINTER(POINTER(c_ubyte)), c_long]
        lib.d2i_AutoPrivateKey.restype = c_void_p

        lib.i2d_PUBKEY.argtypes = [c_void_p, POINTER(POINTER(c_ubyte))]
        lib.i2d_PUBKEY.restype = c_int

        lib.d2i_PUBKEY.argtypes = [POINTER(c_void_p), POINTER(POINTER(c_ubyte)), c_long]
        lib.d2i_PUBKEY.restype = c_void_p

        lib.EVP_PKEY_is_a.argtypes = [c_void_p, c_char_p]
        lib.EVP_PKEY_is_a.restype = c_int

        lib.EVP_PKEY_get_raw_public_key.argtypes = [c_void_p, POINTER(c_ubyte), POINTER(c_size_t)]
        lib.EVP_PKEY_get_raw_public_key.restype = c_int

        lib.EVP_MD_CTX_new.argtypes = []
        lib.EVP_MD_CTX_new.restype = c_void_p

        lib.EVP_MD_CTX_free.argtypes = [c_void_p]
        lib.EVP_MD_CTX_free.restype = None

        lib.EVP_DigestSignInit_ex.argtypes = [
            c_void_p,
            POINTER(c_void_p),
            c_char_p,
            c_void_p,
            c_char_p,
            c_void_p,
            POINTER(_OSSL_PARAM),
        ]
        lib.EVP_DigestSignInit_ex.restype = c_int

        lib.EVP_DigestSign.argtypes = [
            c_void_p,
            POINTER(c_ubyte),
            POINTER(c_size_t),
            POINTER(c_ubyte),
            c_size_t,
        ]
        lib.EVP_DigestSign.restype = c_int

        lib.EVP_DigestVerifyInit_ex.argtypes = [
            c_void_p,
            POINTER(c_void_p),
            c_char_p,
            c_void_p,
            c_char_p,
            c_void_p,
            POINTER(_OSSL_PARAM),
        ]
        lib.EVP_DigestVerifyInit_ex.restype = c_int

        lib.EVP_DigestVerify.argtypes = [
            c_void_p,
            POINTER(c_ubyte),
            c_size_t,
            POINTER(c_ubyte),
            c_size_t,
        ]
        lib.EVP_DigestVerify.restype = c_int

        lib.EVP_PKEY_CTX_new_from_pkey.argtypes = [c_void_p, c_void_p, c_char_p]
        lib.EVP_PKEY_CTX_new_from_pkey.restype = c_void_p

        lib.EVP_PKEY_CTX_free.argtypes = [c_void_p]
        lib.EVP_PKEY_CTX_free.restype = None

        lib.EVP_PKEY_encapsulate_init.argtypes = [c_void_p, POINTER(_OSSL_PARAM)]
        lib.EVP_PKEY_encapsulate_init.restype = c_int

        lib.EVP_PKEY_encapsulate.argtypes = [
            c_void_p,
            POINTER(c_ubyte),
            POINTER(c_size_t),
            POINTER(c_ubyte),
            POINTER(c_size_t),
        ]
        lib.EVP_PKEY_encapsulate.restype = c_int

        lib.EVP_PKEY_decapsulate_init.argtypes = [c_void_p, POINTER(_OSSL_PARAM)]
        lib.EVP_PKEY_decapsulate_init.restype = c_int

        lib.EVP_PKEY_decapsulate.argtypes = [
            c_void_p,
            POINTER(c_ubyte),
            POINTER(c_size_t),
            POINTER(c_ubyte),
            c_size_t,
        ]
        lib.EVP_PKEY_decapsulate.restype = c_int

        lib.EVP_CIPHER_CTX_new.argtypes = []
        lib.EVP_CIPHER_CTX_new.restype = c_void_p

        lib.EVP_CIPHER_CTX_free.argtypes = [c_void_p]
        lib.EVP_CIPHER_CTX_free.restype = None

        lib.EVP_aes_256_gcm.argtypes = []
        lib.EVP_aes_256_gcm.restype = c_void_p

        lib.EVP_EncryptInit_ex.argtypes = [
            c_void_p,
            c_void_p,
            c_void_p,
            POINTER(c_ubyte),
            POINTER(c_ubyte),
        ]
        lib.EVP_EncryptInit_ex.restype = c_int

        lib.EVP_EncryptUpdate.argtypes = [
            c_void_p,
            POINTER(c_ubyte),
            POINTER(c_int),
            POINTER(c_ubyte),
            c_int,
        ]
        lib.EVP_EncryptUpdate.restype = c_int

        lib.EVP_EncryptFinal_ex.argtypes = [c_void_p, POINTER(c_ubyte), POINTER(c_int)]
        lib.EVP_EncryptFinal_ex.restype = c_int

        lib.EVP_DecryptInit_ex.argtypes = [
            c_void_p,
            c_void_p,
            c_void_p,
            POINTER(c_ubyte),
            POINTER(c_ubyte),
        ]
        lib.EVP_DecryptInit_ex.restype = c_int

        lib.EVP_DecryptUpdate.argtypes = [
            c_void_p,
            POINTER(c_ubyte),
            POINTER(c_int),
            POINTER(c_ubyte),
            c_int,
        ]
        lib.EVP_DecryptUpdate.restype = c_int

        lib.EVP_DecryptFinal_ex.argtypes = [c_void_p, POINTER(c_ubyte), POINTER(c_int)]
        lib.EVP_DecryptFinal_ex.restype = c_int

        lib.EVP_CIPHER_CTX_ctrl.argtypes = [c_void_p, c_int, c_int, c_void_p]
        lib.EVP_CIPHER_CTX_ctrl.restype = c_int

        return lib

    @property
    def provider_name(self) -> str:
        return "openssl35-ctypes-default"

    @property
    def openssl_version_str(self) -> str:
        raw = self._lib.OpenSSL_version(0)
        return raw.decode("utf-8", errors="replace") if raw else "OpenSSL unknown"

    def _drain_errors(self) -> list[str]:
        msgs: list[str] = []
        buf = create_string_buffer(256)
        while True:
            err = int(self._lib.ERR_get_error())
            if err == 0:
                break
            self._lib.ERR_error_string_n(err, buf, len(buf))
            msgs.append(buf.value.decode("utf-8", errors="replace"))
        return msgs

    def _ok(
        self,
        status_code: int,
        fn_name: str,
        *,
        error_cls: type[PqcCryptoError] = PqcCryptoError,
    ) -> None:
        # C4 guard: strictly compare OpenSSL status code against integer 1 (reject 0 and <= -1).
        if status_code != 1:
            errs = self._drain_errors()
            detail = "; ".join(errs) if errs else "no OpenSSL error string"
            raise error_cls(f"{fn_name} failed (rc={status_code}): {detail}")

    def _cleanse(self, buf: Any) -> None:
        if buf is None:
            return
        size = ctypes.sizeof(buf)
        if size > 0:
            self._lib.OPENSSL_cleanse(cast(buf, c_void_p), c_size_t(size))

    def _export_pkcs8_and_spki(self, pkey: int) -> tuple[bytes, bytes]:
        p8 = self._lib.EVP_PKEY2PKCS8(pkey)
        if not p8:
            self._ok(0, "EVP_PKEY2PKCS8")
        priv_buf = None
        try:
            priv_len = self._lib.i2d_PKCS8_PRIV_KEY_INFO(p8, None)
            if priv_len <= 0:
                self._ok(0, "i2d_PKCS8_PRIV_KEY_INFO(len)")
            priv_buf = (c_ubyte * priv_len)()
            priv_ptr = cast(priv_buf, POINTER(c_ubyte))
            written = self._lib.i2d_PKCS8_PRIV_KEY_INFO(p8, byref(priv_ptr))
            if written != priv_len:
                self._ok(0, "i2d_PKCS8_PRIV_KEY_INFO(write)")
            priv_der = bytes(priv_buf[:written])
        finally:
            self._cleanse(priv_buf)
            self._lib.PKCS8_PRIV_KEY_INFO_free(p8)

        pub_len = self._lib.i2d_PUBKEY(pkey, None)
        if pub_len <= 0:
            self._ok(0, "i2d_PUBKEY(len)")
        pub_buf = (c_ubyte * pub_len)()
        pub_ptr = cast(pub_buf, POINTER(c_ubyte))
        pub_written = self._lib.i2d_PUBKEY(pkey, byref(pub_ptr))
        if pub_written != pub_len:
            self._ok(0, "i2d_PUBKEY(write)")
        return priv_der, bytes(pub_buf[:pub_written])

    def _assert_key_alg(self, pkey: int, expected_alg: bytes) -> None:
        is_match = self._lib.EVP_PKEY_is_a(pkey, expected_alg)
        if is_match != 1:
            self._lib.EVP_PKEY_free(pkey)
            self._ok(is_match, f"EVP_PKEY_is_a({expected_alg.decode('ascii', errors='replace')})")

    def _load_private_key(self, private_pkcs8_der: bytes, *, expected_alg: Optional[bytes] = None) -> int:
        if not isinstance(private_pkcs8_der, (bytes, bytearray)) or len(private_pkcs8_der) == 0:
            raise PqcCryptoError("Private key PKCS#8 DER must be non-empty bytes")
        self._lib.ERR_clear_error()
        in_buf = (c_ubyte * len(private_pkcs8_der)).from_buffer_copy(private_pkcs8_der)
        try:
            in_ptr = cast(in_buf, POINTER(c_ubyte))
            pkey = self._lib.d2i_AutoPrivateKey(None, byref(in_ptr), c_long(len(private_pkcs8_der)))
            if not pkey:
                self._ok(0, "d2i_AutoPrivateKey")
            if expected_alg is not None:
                self._assert_key_alg(pkey, expected_alg)
            return pkey
        finally:
            self._cleanse(in_buf)

    def _load_public_key(self, public_spki_der: bytes, *, expected_alg: Optional[bytes] = None) -> int:
        if not isinstance(public_spki_der, (bytes, bytearray)) or len(public_spki_der) == 0:
            raise PqcCryptoError("Public key SPKI DER must be non-empty bytes")
        self._lib.ERR_clear_error()
        in_buf = (c_ubyte * len(public_spki_der)).from_buffer_copy(public_spki_der)
        in_ptr = cast(in_buf, POINTER(c_ubyte))
        pkey = self._lib.d2i_PUBKEY(None, byref(in_ptr), c_long(len(public_spki_der)))
        if not pkey:
            self._ok(0, "d2i_PUBKEY")
        if expected_alg is not None:
            self._assert_key_alg(pkey, expected_alg)
        return pkey

    @staticmethod
    def _build_context_params(context: bytes) -> tuple[Any, ctypes.Array]:
        ctx_cstr = create_string_buffer(context, len(context))
        params = (_OSSL_PARAM * 2)()
        params[0].key = b"context-string"
        params[0].data_type = _OSSL_PARAM_OCTET_STRING
        params[0].data = cast(ctx_cstr, c_void_p)
        params[0].data_size = len(context)
        params[0].return_size = 0
        params[1] = _OSSL_PARAM()
        return ctx_cstr, params

    def generate_signing_keypair(self) -> tuple[bytes, bytes]:
        self._lib.ERR_clear_error()
        pkey = self._lib.EVP_PKEY_Q_keygen(None, None, b"ML-DSA-87")
        if not pkey:
            self._ok(0, "EVP_PKEY_Q_keygen(ML-DSA-87)")
        try:
            priv_der, pub_der = self._export_pkcs8_and_spki(pkey)
            if len(pub_der) != MLDSA87_SPKI_BYTES:
                raise PqcCryptoError(f"Unexpected ML-DSA-87 SPKI length: {len(pub_der)}")
            raw_len = c_size_t(0)
            rc = self._lib.EVP_PKEY_get_raw_public_key(pkey, None, byref(raw_len))
            self._ok(rc, "EVP_PKEY_get_raw_public_key(ML-DSA-87)")
            if raw_len.value != MLDSA87_RAW_PUB_BYTES:
                raise PqcCryptoError(f"Unexpected ML-DSA-87 raw pub length: {raw_len.value}")
            return priv_der, pub_der
        finally:
            self._lib.EVP_PKEY_free(pkey)

    def derive_signing_public_spki(self, private_pkcs8_der: bytes) -> bytes:
        self._lib.ERR_clear_error()
        pkey = self._load_private_key(private_pkcs8_der, expected_alg=b"ML-DSA-87")
        try:
            pub_len = self._lib.i2d_PUBKEY(pkey, None)
            self._ok(1 if pub_len > 0 else 0, "i2d_PUBKEY(len)")
            pub_buf = (c_ubyte * pub_len)()
            pub_ptr = cast(pub_buf, POINTER(c_ubyte))
            pub_written = self._lib.i2d_PUBKEY(pkey, byref(pub_ptr))
            self._ok(1 if pub_written == pub_len else 0, "i2d_PUBKEY(write)")
            pub_der = bytes(pub_buf[:pub_written])
            if len(pub_der) != MLDSA87_SPKI_BYTES:
                raise PqcCryptoError(f"Unexpected ML-DSA-87 SPKI length: {len(pub_der)}")
            return pub_der
        finally:
            self._lib.EVP_PKEY_free(pkey)

    def sign_mldsa87(self, private_pkcs8_der: bytes, message: bytes, *, context: bytes) -> bytes:
        ctx_bytes = _validate_context(context)
        if not isinstance(message, (bytes, bytearray)):
            raise TypeError("message must be bytes")
        self._lib.ERR_clear_error()
        pkey = self._load_private_key(private_pkcs8_der, expected_alg=b"ML-DSA-87")
        mctx = self._lib.EVP_MD_CTX_new()
        if not mctx:
            self._lib.EVP_PKEY_free(pkey)
            self._ok(0, "EVP_MD_CTX_new")
        ctx_cstr, params = self._build_context_params(ctx_bytes)
        try:
            rc = self._lib.EVP_DigestSignInit_ex(mctx, None, None, None, None, pkey, params)
            self._ok(rc, "EVP_DigestSignInit_ex")
            msg_arr = (c_ubyte * max(1, len(message)))()
            if len(message) > 0:
                ctypes.memmove(msg_arr, bytes(message), len(message))
            msg_ptr = cast(msg_arr, POINTER(c_ubyte))
            sig_len = c_size_t(0)
            rc = self._lib.EVP_DigestSign(mctx, None, byref(sig_len), msg_ptr, c_size_t(len(message)))
            self._ok(rc, "EVP_DigestSign(size)")
            if sig_len.value != MLDSA87_SIG_BYTES:
                raise PqcCryptoError(f"Unexpected ML-DSA-87 signature buffer size: {sig_len.value}")
            sig_arr = (c_ubyte * sig_len.value)()
            rc = self._lib.EVP_DigestSign(mctx, sig_arr, byref(sig_len), msg_ptr, c_size_t(len(message)))
            self._ok(rc, "EVP_DigestSign(sign)")
            if sig_len.value != MLDSA87_SIG_BYTES:
                raise PqcCryptoError(f"Unexpected ML-DSA-87 output length: {sig_len.value}")
            return bytes(sig_arr[: sig_len.value])
        finally:
            _keep = (ctx_cstr, params)
            self._lib.EVP_MD_CTX_free(mctx)
            self._lib.EVP_PKEY_free(pkey)

    def _verify_mldsa87_strict(
        self, public_spki_der: bytes, message: bytes, signature: bytes, *, context: bytes
    ) -> None:
        ctx_bytes = _validate_context(context)
        if not isinstance(message, (bytes, bytearray)) or not isinstance(signature, (bytes, bytearray)):
            raise PqcVerificationError("message and signature must be bytes")
        if len(signature) != MLDSA87_SIG_BYTES:
            raise PqcVerificationError(f"Invalid ML-DSA-87 signature length: {len(signature)}")
        self._lib.ERR_clear_error()
        try:
            pkey = self._load_public_key(public_spki_der, expected_alg=b"ML-DSA-87")
        except PqcCryptoError as exc:
            raise PqcVerificationError(str(exc)) from exc
        mctx = self._lib.EVP_MD_CTX_new()
        if not mctx:
            self._lib.EVP_PKEY_free(pkey)
            self._ok(0, "EVP_MD_CTX_new", error_cls=PqcVerificationError)
        ctx_cstr, params = self._build_context_params(ctx_bytes)
        try:
            rc = self._lib.EVP_DigestVerifyInit_ex(mctx, None, None, None, None, pkey, params)
            self._ok(rc, "EVP_DigestVerifyInit_ex", error_cls=PqcVerificationError)
            sig_arr = (c_ubyte * len(signature)).from_buffer_copy(signature)
            msg_arr = (c_ubyte * max(1, len(message)))()
            if len(message) > 0:
                ctypes.memmove(msg_arr, bytes(message), len(message))
            rc = self._lib.EVP_DigestVerify(
                mctx,
                cast(sig_arr, POINTER(c_ubyte)),
                c_size_t(len(signature)),
                cast(msg_arr, POINTER(c_ubyte)),
                c_size_t(len(message)),
            )
            self._ok(rc, "EVP_DigestVerify", error_cls=PqcVerificationError)
        finally:
            _keep = (ctx_cstr, params)
            self._lib.EVP_MD_CTX_free(mctx)
            self._lib.EVP_PKEY_free(pkey)

    def verify_mldsa87(
        self, public_spki_der: bytes, message: bytes, signature: bytes, *, context: bytes
    ) -> bool:
        try:
            self._verify_mldsa87_strict(public_spki_der, message, signature, context=context)
            return True
        except PqcVerificationError:
            return False

    def generate_kem_keypair(self) -> tuple[bytes, bytes]:
        self._lib.ERR_clear_error()
        pkey = self._lib.EVP_PKEY_Q_keygen(None, None, b"ML-KEM-1024")
        if not pkey:
            self._ok(0, "EVP_PKEY_Q_keygen(ML-KEM-1024)")
        try:
            return self._export_pkcs8_and_spki(pkey)
        finally:
            self._lib.EVP_PKEY_free(pkey)

    def encapsulate_mlkem1024(self, public_spki_der: bytes) -> tuple[bytes, bytearray]:
        self._lib.ERR_clear_error()
        pkey = self._load_public_key(public_spki_der, expected_alg=b"ML-KEM-1024")
        pctx = self._lib.EVP_PKEY_CTX_new_from_pkey(None, pkey, None)
        if not pctx:
            self._lib.EVP_PKEY_free(pkey)
            self._ok(0, "EVP_PKEY_CTX_new_from_pkey")
        ct_arr = None
        ss_arr = None
        try:
            rc = self._lib.EVP_PKEY_encapsulate_init(pctx, None)
            self._ok(rc, "EVP_PKEY_encapsulate_init")
            ct_len = c_size_t(0)
            ss_len = c_size_t(0)
            rc = self._lib.EVP_PKEY_encapsulate(pctx, None, byref(ct_len), None, byref(ss_len))
            self._ok(rc, "EVP_PKEY_encapsulate(size)")
            if ct_len.value != MLKEM1024_CT_BYTES or ss_len.value != MLKEM1024_SS_BYTES:
                raise PqcCryptoError(
                    f"Unexpected ML-KEM-1024 lengths: ct={ct_len.value}, ss={ss_len.value}"
                )
            ct_arr = (c_ubyte * ct_len.value)()
            ss_arr = (c_ubyte * ss_len.value)()
            rc = self._lib.EVP_PKEY_encapsulate(pctx, ct_arr, byref(ct_len), ss_arr, byref(ss_len))
            self._ok(rc, "EVP_PKEY_encapsulate")
            return bytes(ct_arr[: ct_len.value]), bytearray(ss_arr[: ss_len.value])
        finally:
            self._cleanse(ss_arr)
            self._lib.EVP_PKEY_CTX_free(pctx)
            self._lib.EVP_PKEY_free(pkey)

    def decapsulate_mlkem1024(self, private_pkcs8_der: bytes, ciphertext: bytes) -> bytearray:
        if not isinstance(ciphertext, (bytes, bytearray)) or len(ciphertext) != MLKEM1024_CT_BYTES:
            raise PqcVerificationError(
                f"Invalid ML-KEM-1024 ciphertext length: {len(ciphertext) if isinstance(ciphertext, (bytes, bytearray)) else 'non-bytes'}"
            )
        self._lib.ERR_clear_error()
        pkey = self._load_private_key(private_pkcs8_der, expected_alg=b"ML-KEM-1024")
        pctx = self._lib.EVP_PKEY_CTX_new_from_pkey(None, pkey, None)
        if not pctx:
            self._lib.EVP_PKEY_free(pkey)
            self._ok(0, "EVP_PKEY_CTX_new_from_pkey")
        ss_arr = None
        try:
            rc = self._lib.EVP_PKEY_decapsulate_init(pctx, None)
            self._ok(rc, "EVP_PKEY_decapsulate_init")
            ct_arr = (c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext)
            ss_len = c_size_t(0)
            rc = self._lib.EVP_PKEY_decapsulate(
                pctx, None, byref(ss_len), cast(ct_arr, POINTER(c_ubyte)), c_size_t(len(ciphertext))
            )
            self._ok(rc, "EVP_PKEY_decapsulate(size)")
            if ss_len.value != MLKEM1024_SS_BYTES:
                raise PqcCryptoError(f"Unexpected ML-KEM-1024 shared secret size: {ss_len.value}")
            ss_arr = (c_ubyte * ss_len.value)()
            rc = self._lib.EVP_PKEY_decapsulate(
                pctx,
                ss_arr,
                byref(ss_len),
                cast(ct_arr, POINTER(c_ubyte)),
                c_size_t(len(ciphertext)),
            )
            self._ok(rc, "EVP_PKEY_decapsulate")
            return bytearray(ss_arr[: ss_len.value])
        finally:
            self._cleanse(ss_arr)
            self._lib.EVP_PKEY_CTX_free(pctx)
            self._lib.EVP_PKEY_free(pkey)

    def aead_encrypt_aes256_gcm(
        self, key: bytes | bytearray, nonce: bytes, plaintext: bytes, *, aad: bytes = b""
    ) -> tuple[bytes, bytes]:
        if len(key) != AES256_KEY_BYTES:
            raise ValueError("AES-256-GCM key must be 32 bytes")
        if len(nonce) != GCM_NONCE_BYTES:
            raise ValueError("AES-256-GCM nonce must be 12 bytes (96 bits)")
        if len(plaintext) > MAX_ENVELOPE_PLAINTEXT_BYTES:
            raise ValueError("Plaintext exceeds MAX_ENVELOPE_PLAINTEXT_BYTES")

        self._lib.ERR_clear_error()
        ctx = self._lib.EVP_CIPHER_CTX_new()
        if not ctx:
            self._ok(0, "EVP_CIPHER_CTX_new")
        key_arr = (c_ubyte * AES256_KEY_BYTES).from_buffer_copy(key)
        iv_arr = (c_ubyte * GCM_NONCE_BYTES).from_buffer_copy(nonce)
        tag_arr = (c_ubyte * GCM_TAG_BYTES)()
        try:
            cipher = self._lib.EVP_aes_256_gcm()
            rc = self._lib.EVP_EncryptInit_ex(ctx, cipher, None, None, None)
            self._ok(rc, "EVP_EncryptInit_ex(cipher)")
            rc = self._lib.EVP_CIPHER_CTX_ctrl(ctx, _EVP_CTRL_AEAD_SET_IVLEN, GCM_NONCE_BYTES, None)
            self._ok(rc, "EVP_CIPHER_CTX_ctrl(SET_IVLEN)")
            rc = self._lib.EVP_EncryptInit_ex(ctx, None, None, key_arr, iv_arr)
            self._ok(rc, "EVP_EncryptInit_ex(key,iv)")

            if aad:
                aad_arr = (c_ubyte * len(aad)).from_buffer_copy(aad)
                aad_out = c_int(0)
                rc = self._lib.EVP_EncryptUpdate(ctx, None, byref(aad_out), aad_arr, c_int(len(aad)))
                self._ok(rc, "EVP_EncryptUpdate(AAD)")

            ct_out = bytearray()
            if plaintext:
                pt_arr = (c_ubyte * len(plaintext)).from_buffer_copy(plaintext)
                ct_arr = (c_ubyte * (len(plaintext) + 16))()
                out_len = c_int(0)
                try:
                    rc = self._lib.EVP_EncryptUpdate(ctx, ct_arr, byref(out_len), pt_arr, c_int(len(plaintext)))
                    self._ok(rc, "EVP_EncryptUpdate(PT)")
                    ct_out.extend(ct_arr[: out_len.value])
                finally:
                    self._cleanse(pt_arr)

            fin_buf = (c_ubyte * 16)()
            fin_len = c_int(0)
            rc = self._lib.EVP_EncryptFinal_ex(ctx, fin_buf, byref(fin_len))
            self._ok(rc, "EVP_EncryptFinal_ex")
            if fin_len.value > 0:
                ct_out.extend(fin_buf[: fin_len.value])

            rc = self._lib.EVP_CIPHER_CTX_ctrl(ctx, _EVP_CTRL_AEAD_GET_TAG, GCM_TAG_BYTES, cast(tag_arr, c_void_p))
            self._ok(rc, "EVP_CIPHER_CTX_ctrl(GET_TAG)")
            return bytes(ct_out), bytes(tag_arr)
        finally:
            self._cleanse(key_arr)
            self._lib.EVP_CIPHER_CTX_free(ctx)

    def aead_decrypt_aes256_gcm(
        self,
        key: bytes | bytearray,
        nonce: bytes,
        ciphertext: bytes,
        tag: bytes,
        *,
        aad: bytes = b"",
    ) -> bytes:
        if len(key) != AES256_KEY_BYTES:
            raise ValueError("AES-256-GCM key must be 32 bytes")
        if len(nonce) != GCM_NONCE_BYTES:
            raise PqcVerificationError("AES-256-GCM nonce must be 12 bytes")
        if len(tag) != GCM_TAG_BYTES:
            raise PqcVerificationError("AES-256-GCM tag must be 16 bytes")
        if len(ciphertext) > MAX_ENVELOPE_PLAINTEXT_BYTES:
            raise PqcVerificationError("Ciphertext exceeds MAX_ENVELOPE_PLAINTEXT_BYTES")

        self._lib.ERR_clear_error()
        ctx = self._lib.EVP_CIPHER_CTX_new()
        if not ctx:
            self._ok(0, "EVP_CIPHER_CTX_new")
        key_arr = (c_ubyte * AES256_KEY_BYTES).from_buffer_copy(key)
        iv_arr = (c_ubyte * GCM_NONCE_BYTES).from_buffer_copy(nonce)
        tag_arr = (c_ubyte * GCM_TAG_BYTES).from_buffer_copy(tag)
        pt_arr = (c_ubyte * max(1, len(ciphertext) + 16))()
        fin_buf = (c_ubyte * 16)()
        verified_ok = False
        pt_len_val = 0
        fin_len_val = 0
        try:
            cipher = self._lib.EVP_aes_256_gcm()
            rc = self._lib.EVP_DecryptInit_ex(ctx, cipher, None, None, None)
            self._ok(rc, "EVP_DecryptInit_ex(cipher)")
            rc = self._lib.EVP_CIPHER_CTX_ctrl(ctx, _EVP_CTRL_AEAD_SET_IVLEN, GCM_NONCE_BYTES, None)
            self._ok(rc, "EVP_CIPHER_CTX_ctrl(SET_IVLEN)")
            rc = self._lib.EVP_DecryptInit_ex(ctx, None, None, key_arr, iv_arr)
            self._ok(rc, "EVP_DecryptInit_ex(key,iv)")

            if aad:
                aad_arr = (c_ubyte * len(aad)).from_buffer_copy(aad)
                aad_out = c_int(0)
                rc = self._lib.EVP_DecryptUpdate(ctx, None, byref(aad_out), aad_arr, c_int(len(aad)))
                self._ok(rc, "EVP_DecryptUpdate(AAD)")

            if ciphertext:
                ct_arr = (c_ubyte * len(ciphertext)).from_buffer_copy(ciphertext)
                out_len = c_int(0)
                rc = self._lib.EVP_DecryptUpdate(ctx, pt_arr, byref(out_len), ct_arr, c_int(len(ciphertext)))
                self._ok(rc, "EVP_DecryptUpdate(CT)")
                pt_len_val = int(out_len.value)

            # Must set expected tag BEFORE calling EVP_DecryptFinal_ex.
            rc = self._lib.EVP_CIPHER_CTX_ctrl(ctx, _EVP_CTRL_AEAD_SET_TAG, GCM_TAG_BYTES, cast(tag_arr, c_void_p))
            self._ok(rc, "EVP_CIPHER_CTX_ctrl(SET_TAG)")

            fin_len = c_int(0)
            rc = self._lib.EVP_DecryptFinal_ex(ctx, fin_buf, byref(fin_len))
            self._ok(rc, "EVP_DecryptFinal_ex", error_cls=PqcVerificationError)
            fin_len_val = int(fin_len.value)
            verified_ok = True

            # Only release unverified plaintext after EVP_DecryptFinal_ex == 1.
            out = bytearray()
            if pt_len_val > 0:
                out.extend(pt_arr[:pt_len_val])
            if fin_len_val > 0:
                out.extend(fin_buf[:fin_len_val])
            return bytes(out)
        finally:
            if not verified_ok:
                pt_len_val = 0
                fin_len_val = 0
            self._cleanse(key_arr)
            self._cleanse(pt_arr)
            self._cleanse(fin_buf)
            self._lib.EVP_CIPHER_CTX_free(ctx)


def get_default_provider() -> PqcProvider:
    global _DEFAULT_PROVIDER
    if _DEFAULT_PROVIDER is not None:
        return _DEFAULT_PROVIDER
    with _DEFAULT_PROVIDER_LOCK:
        if _DEFAULT_PROVIDER is None:
            _DEFAULT_PROVIDER = OpenSSL35PqcProvider()
    return _DEFAULT_PROVIDER


def save_private_key_file(path: str | Path, private_pkcs8_der: bytes) -> Path:
    """Atomically write PKCS#8 DER private key with mode 0600."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".key_", dir=str(target.parent))
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, private_pkcs8_der)
        os.fsync(fd)
        os.close(fd)
        os.replace(tmp_name, target)
        os.chmod(target, 0o600)
        return target
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _wipe_bytearray(buf: bytearray) -> None:
    for i in range(len(buf)):
        buf[i] = 0


def _envelope_hkdf_info(key_id: str, kem_ct: bytes, purpose: str) -> bytes:
    ct_hash = hashlib.sha384(kem_ct).digest()
    return b"|".join([SUITE_MLKEM1024.encode("utf-8"), key_id.encode("utf-8"), ct_hash, purpose.encode("utf-8")])


def _envelope_aad(key_id: str, kem_ct: bytes, purpose: str, version: str) -> bytes:
    return b"|".join(
        [
            SUITE_MLKEM1024.encode("utf-8"),
            key_id.encode("utf-8"),
            kem_ct,
            purpose.encode("utf-8"),
            version.encode("utf-8"),
        ]
    )


def seal_envelope(
    plaintext: bytes,
    recipient_public_spki_der: bytes,
    *,
    key_id: str,
    purpose: str,
    provider: Optional[PqcProvider] = None,
) -> dict[str, Any]:
    """
    Encrypt plaintext via ML-KEM-1024 + HKDF-SHA-512 + AES-256-GCM hybrid envelope.
    """
    if not isinstance(plaintext, (bytes, bytearray)):
        raise TypeError("plaintext must be bytes")
    if len(plaintext) > MAX_ENVELOPE_PLAINTEXT_BYTES:
        raise ValueError("plaintext exceeds MAX_ENVELOPE_PLAINTEXT_BYTES")
    if not key_id or not purpose:
        raise ValueError("key_id and purpose must be non-empty")

    prov = provider or get_default_provider()
    kem_ct, shared_secret = prov.encapsulate_mlkem1024(recipient_public_spki_der)
    aes_key = bytearray()
    try:
        info = _envelope_hkdf_info(key_id, kem_ct, purpose)
        aes_key = hkdf_sha512(shared_secret, salt=b"", info=info, length=AES256_KEY_BYTES)
        nonce = os.urandom(GCM_NONCE_BYTES)
        aad = _envelope_aad(key_id, kem_ct, purpose, _ENVELOPE_VERSION)
        ct, tag = prov.aead_encrypt_aes256_gcm(aes_key, nonce, bytes(plaintext), aad=aad)
        return {
            "v": _ENVELOPE_VERSION,
            "suite": SUITE_MLKEM1024,
            "key_id": key_id,
            "purpose": purpose,
            "kem_ct_b64": _b64_encode(kem_ct),
            "nonce_b64": _b64_encode(nonce),
            "ciphertext_b64": _b64_encode(ct),
            "tag_b64": _b64_encode(tag),
        }
    finally:
        _wipe_bytearray(shared_secret)
        _wipe_bytearray(aes_key)


def open_envelope(
    envelope: dict[str, Any],
    recipient_private_pkcs8_der: bytes,
    *,
    expected_purpose: str,
    provider: Optional[PqcProvider] = None,
) -> bytes:
    """
    Decrypt and authenticate a hybrid ML-KEM-1024 + AES-256-GCM envelope.
    ML-KEM implicit rejection yields a pseudorandom shared secret on tampered kem_ct,
    so authenticity is enforced exclusively by the AES-256-GCM tag over full AAD.
    """
    if not isinstance(envelope, dict):
        raise PqcVerificationError("Envelope must be a JSON object")
    if envelope.get("v") != _ENVELOPE_VERSION:
        raise PqcVerificationError(f"Unsupported envelope version: {envelope.get('v')!r}")
    if envelope.get("suite") != SUITE_MLKEM1024:
        raise PqcVerificationError(f"Unsupported envelope suite: {envelope.get('suite')!r}")
    purpose = str(envelope.get("purpose") or "")
    if not purpose or purpose != expected_purpose:
        raise PqcVerificationError(f"Envelope purpose mismatch: {purpose!r} != {expected_purpose!r}")
    key_id = str(envelope.get("key_id") or "")
    if not key_id:
        raise PqcVerificationError("Envelope missing key_id")

    kem_ct = _b64_decode(str(envelope.get("kem_ct_b64") or ""), label="kem_ct_b64")
    nonce = _b64_decode(str(envelope.get("nonce_b64") or ""), label="nonce_b64")
    ciphertext = (
        b""
        if envelope.get("ciphertext_b64") == ""
        else _b64_decode(str(envelope.get("ciphertext_b64") or ""), label="ciphertext_b64")
    )
    tag = _b64_decode(str(envelope.get("tag_b64") or ""), label="tag_b64")
    if len(ciphertext) > MAX_ENVELOPE_PLAINTEXT_BYTES:
        raise PqcVerificationError("Envelope ciphertext exceeds MAX_ENVELOPE_PLAINTEXT_BYTES")

    prov = provider or get_default_provider()
    shared_secret = prov.decapsulate_mlkem1024(recipient_private_pkcs8_der, kem_ct)
    aes_key = bytearray()
    try:
        info = _envelope_hkdf_info(key_id, kem_ct, purpose)
        aes_key = hkdf_sha512(shared_secret, salt=b"", info=info, length=AES256_KEY_BYTES)
        aad = _envelope_aad(key_id, kem_ct, purpose, _ENVELOPE_VERSION)
        return prov.aead_decrypt_aes256_gcm(aes_key, nonce, ciphertext, tag, aad=aad)
    finally:
        _wipe_bytearray(shared_secret)
        _wipe_bytearray(aes_key)


def sign_json_token(
    payload: dict[str, Any],
    private_pkcs8_der: bytes,
    *,
    key_id: str,
    context: bytes,
    provider: Optional[PqcProvider] = None,
) -> dict[str, Any]:
    """Sign a canonical JSON payload (detached ML-DSA-87 over UTF-8 canonical bytes)."""
    if not isinstance(payload, dict):
        raise TypeError("payload must be a dict")
    if not key_id:
        raise ValueError("key_id must be non-empty")
    ctx_bytes = _validate_context(context)
    prov = provider or get_default_provider()
    canon_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    sig = prov.sign_mldsa87(private_pkcs8_der, canon_bytes, context=ctx_bytes)
    return {
        "v": _TOKEN_VERSION,
        "suite": SUITE_MLDSA87,
        "key_id": key_id,
        "context": ctx_bytes.decode("ascii"),
        "payload_b64": _b64_encode(canon_bytes),
        "sig_b64": _b64_encode(sig),
    }


def verify_json_token(
    token: dict[str, Any],
    public_spki_der: bytes,
    *,
    context: bytes,
    provider: Optional[PqcProvider] = None,
) -> dict[str, Any]:
    """Verify ML-DSA-87 signed JSON token under exact domain context string."""
    ctx_bytes = _validate_context(context)
    if not isinstance(token, dict):
        raise PqcVerificationError("Signed token must be a JSON object")
    if token.get("v") != _TOKEN_VERSION:
        raise PqcVerificationError(f"Unsupported token version: {token.get('v')!r}")
    if token.get("suite") != SUITE_MLDSA87:
        raise PqcVerificationError(f"Unsupported token suite: {token.get('suite')!r}")
    if str(token.get("context") or "") != ctx_bytes.decode("ascii"):
        raise PqcVerificationError("Token context label mismatch")
    raw_payload = _b64_decode(str(token.get("payload_b64") or ""), label="payload_b64")
    sig = _b64_decode(str(token.get("sig_b64") or ""), label="sig_b64")
    prov = provider or get_default_provider()
    if not prov.verify_mldsa87(public_spki_der, raw_payload, sig, context=ctx_bytes):
        raise PqcVerificationError("Token ML-DSA-87 signature verification failed")
    try:
        parsed = json.loads(raw_payload.decode("utf-8"))
    except Exception as exc:
        raise PqcVerificationError(f"Invalid UTF-8 JSON inside signed token: {exc}") from exc
    if not isinstance(parsed, dict):
        raise PqcVerificationError("Signed token payload must decode to a JSON object")
    return parsed


def crypto_inventory(
    *,
    tls_profile: str,
    tls_key_type: str,
    tls_curves: str,
    port_offset: int,
    auth_mode: Optional[str] = None,
    oidc_cnsa2_strict: Optional[bool] = None,
    provider: Optional[PqcProvider] = None,
) -> dict[str, Any]:
    """
    H8 honest per-surface cryptographic posture report.
    Never labels non-CNSA2 algorithms or unvalidated providers as compliant/validated.
    """
    prov = provider or get_default_provider()
    tls_local_ca_note = (
        "; sandbox `tls internal` uses Caddy local P-256 CA" if int(port_offset) != 0 else ""
    )
    eff_auth_mode = str(auth_mode or "").strip().lower()
    schnorr_disabled = eff_auth_mode == "oidc"
    surfaces: dict[str, Any] = {
        "session_signing": {
            "suite": SUITE_MLDSA87,
            "cnsa2_compliant": True,
            "fips_validated": False,
            "notes": "CNSA 2.0 algorithms (ML-DSA-87 + SHA-512) via FIPS-swappable OpenSSL 3.5 provider.",
        },
        "pack_sealing": {
            "suite": SUITE_MLDSA87,
            "cnsa2_compliant": True,
            "fips_validated": False,
            "notes": "CNSA 2.0 algorithms (ML-DSA-87 + RFC 8785 JCS SHA-512) via FIPS-swappable OpenSSL 3.5 provider. Tamper-evident at runtime.",
        },
        "commercial_licenses": {
            "suite": SUITE_MLDSA87,
            "cnsa2_compliant": True,
            "fips_validated": False,
            "notes": "CNSA 2.0 algorithms (ML-DSA-87) via FIPS-swappable OpenSSL 3.5 provider.",
        },
        "hybrid_envelopes": {
            "suite": SUITE_MLKEM1024,
            "cnsa2_compliant": True,
            "fips_validated": False,
            "notes": "CNSA 2.0 algorithms (ML-KEM-1024 + HKDF-SHA-512 + AES-256-GCM) via FIPS-swappable OpenSSL 3.5 provider.",
        },
        "caddy_tls": {
            "suite": f"pq-hybrid ({tls_curves}) / {tls_key_type} leaf [{tls_profile}]",
            "cnsa2_compliant": False,
            "fips_validated": False,
            "profile": tls_profile,
            "key_type": tls_key_type,
            "curves": tls_curves,
            "notes": (
                f"Not CNSA 2.0: x25519mlkem768 is PQ-hybrid (X25519 + ML-KEM-768; "
                f"secp384r1mlkem1024 awaits Caddy/Go support); {tls_key_type} leaf"
                f"{' (CNSA 1.0)' if tls_key_type == 'p384' else ''}"
                f"{tls_local_ca_note}; "
                f"internal Caddy -> DMZ worker hop is plaintext inside Docker bridge networking."
            ),
        },
        "edge_schnorr": {
            "suite": "nostr-bip340-secp256k1-sha256",
            "cnsa2_compliant": False,
            "fips_validated": False,
            "enabled": not schnorr_disabled,
            "notes": (
                "Disabled (identity.auth_mode = 'oidc'); legacy Nostr edge pairing/signing uses 256-bit secp256k1."
                if schnorr_disabled
                else "Legacy Nostr edge pairing/signing uses 256-bit secp256k1 (non-quantum-resistant, non-CNSA)."
            ),
        },
    }
    if eff_auth_mode:
        oidc_enabled = eff_auth_mode in ("hybrid", "oidc")
        strict_flag = bool(oidc_cnsa2_strict) if oidc_cnsa2_strict is not None else True
        surfaces["oidc_sso"] = {
            "suite": "oidc-pkce-jwks-rs384-es384" if strict_flag else "oidc-pkce-jwks-compat",
            "auth_mode": eff_auth_mode,
            "enabled": oidc_enabled,
            "cnsa2_strict": strict_flag,
            "cnsa2_compliant": False,
            "fips_validated": False,
            "notes": (
                "IdP ID-token signatures use RSA>=3072 / ECDSA P-384+ (CNSA 1.0 / JOSE, not PQC); "
                "server-side session envelope uses ML-DSA-87 + SHA-384."
                if strict_flag
                else "IdP ID-token allows RS256/ES256 compatibility algs (`cnsa2_strict=false`); "
                     "server-side session envelope uses ML-DSA-87 + SHA-384."
            ),
        }
    return {
        "openssl_version": prov.openssl_version_str,
        "provider_name": prov.provider_name,
        "fips_validated": False,
        "surfaces": surfaces,
    }
