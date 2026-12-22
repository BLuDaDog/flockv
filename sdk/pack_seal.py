# SPDX-License-Identifier: Apache-2.0
"""
FlockV OS — Tamper-Evident Signed Commercial Pack Sealing (Batch 9A).

Provides:
  - RFC 8785 JCS canonicalization (rejecting non-integer JSON floats at seal/verify)
  - 14-field Postgres read-back node digest (`SHA-512("flockv-pack-node-v1\\x00" || JCS(proj))`)
  - Scoped publisher trust loader (`/run/secrets/pack_publishers.json`, read-only)
    with core-domain deny rules (`identity.*`, `system.*`, etc.) and expiration/revocation checks
  - ML-DSA-87 manifest signing & verification (`cnsa2-mldsa87-sha512`, `flockv/pack-manifest/v1`)
  - Process-local in-memory manifest verification cache keyed by `(trust_path, trust_sha, pack_id, digest, sig_sha384)`
  - `./fos pack {keygen,seal,verify}` CLI helper
"""

from __future__ import annotations

import argparse
import base64
import copy
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys
import threading
import urllib.parse
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from sdk.crypto_pqc import (
    CTX_LICENSE_V1,
    CTX_PACK_MANIFEST_V1,
    MLDSA87_SIG_BYTES,
    MLDSA87_SPKI_BYTES,
    SUITE_MLDSA87,
    PqcCryptoError,
    PqcVerificationError,
    get_default_provider,
    hkdf_sha512,
    save_private_key_file,
)
from sdk.exceptions import CapabilityDeniedException, InvalidParamsError, SealedPackIntegrityError

NODE_DIGEST_PREFIX = b"flockv-pack-node-v1\x00"
MANIFEST_DIGEST_PREFIX = b"flockv-pack-manifest-v1\x00"
ASSET_DIGEST_PREFIX = b"flockv-pack-asset-v1\x00"
MANIFEST_VERSION = "1.0"
FLOCK_CORE_VERSION = "0.15.6"

MAX_PACK_UI_ASSET_FILES = 25
MAX_PACK_UI_ASSET_BYTES = 512 * 1024
MAX_PACK_UI_ASSETS_TOTAL_BYTES = 2 * 1024 * 1024
UI_ASSET_CONTENT_TYPES: dict[str, str] = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
}
CORE_14_DOMAINS = frozenset(
    {
        "cognition",
        "database",
        "docs",
        "ekv",
        "http",
        "hypervisor",
        "identity",
        "inference",
        "room",
        "sdlc",
        "system",
        "tracker",
        "web",
        "workflow",
    }
)

CORE_DENIED_DOMAINS = frozenset(
    {
        "identity",
        "system",
        "cognition",
        "room",
        "workflow",
        "http",
        "database",
        "ekv",
        "hypervisor",
        "inference",
    }
)

BUNDLE_NODE_SECTIONS = (
    "nodes",
    "settings",
    "modes",
    "workpools",
    "engines",
    "profiles",
    "seed_skills",
    "auth_providers",
)

PROJECTION_FIELDS = (
    "class_path",
    "parent_class_path",
    "node_id",
    "kind",
    "domain",
    "tier",
    "title",
    "description",
    "owner_principal_id",
    "is_locked",
    "allowed_surfaces",
    "input_schema",
    "output_schema",
    "data",
)

DEFAULT_PACK_PUBLISHERS_PATH = "/run/secrets/pack_publishers.json"
PINNED_PUBLISHERS_PATH = Path(__file__).resolve().parent / "pinned_publishers.json"
DEFAULT_INSTANCE_ID_PATH = "/run/secrets/instance_id"
DEFAULT_LICENSE_LEASE_KEY_PATH = "/run/secrets/license_lease.priv.der"
VALID_KEY_USAGES = frozenset({"pack_seal", "license_lease"})
LEASE_PREFIX = "FLK1"
GRACE_DAYS_MAX = 90
LEASE_DAYS_MAX = 365
LICENSE_KEY_ENC_PREFIX = "gcm1:"
_LICENSE_KEY_HKDF_SALT = b"flockv-pack-license-key-v1"
_PREFIX_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_-]+)*\.$")
_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_PUBLISHER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_EXT_HOOK_SEGMENT_RE = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_-]+)*$")
_UI_ASSET_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(js|css|svg)$")
_DOMAIN_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_INSTANCE_ID_RE = re.compile(r"^flk_inst_[0-9a-f]{24}$")
_LICENSE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def validate_ui_assets(raw_assets: Any) -> dict[str, str]:
    """
    Validate optional bundle['ui_assets'] mapping (filename -> utf8_content).
    Strictly allowlists flat .js/.css/.svg filenames, rejects NUL bytes, non-UTF8,
    and enforces max 25 files, 512 KB/file, 2 MB total (fail closed [1004]).
    """
    if raw_assets is None:
        return {}
    if not isinstance(raw_assets, dict):
        raise InvalidParamsError("[1004] Bundle field 'ui_assets' must be a JSON object mapping filename -> UTF-8 string.")
    if len(raw_assets) > MAX_PACK_UI_ASSET_FILES:
        raise InvalidParamsError(
            f"[1004] Pack ui_assets exceeds max file count ({len(raw_assets)} > {MAX_PACK_UI_ASSET_FILES})."
        )
    out: dict[str, str] = {}
    total_bytes = 0
    for fn in sorted(raw_assets.keys(), key=lambda x: str(x)):
        val = raw_assets[fn]
        if not isinstance(fn, str) or not _UI_ASSET_FILENAME_RE.fullmatch(fn) or ".." in fn:
            raise InvalidParamsError(
                f"[1004] Invalid ui_assets filename {fn!r} (expected flat .js/.css/.svg matching {_UI_ASSET_FILENAME_RE.pattern})."
            )
        if not isinstance(val, str):
            raise InvalidParamsError(f"[1004] ui_assets['{fn}'] must be a UTF-8 string.")
        if "\x00" in val:
            raise InvalidParamsError(f"[1004] ui_assets['{fn}'] must not contain NUL bytes.")
        try:
            raw_b = val.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise InvalidParamsError(f"[1004] ui_assets['{fn}'] contains invalid UTF-8: {exc}") from exc
        file_bytes = len(raw_b)
        if file_bytes > MAX_PACK_UI_ASSET_BYTES:
            raise InvalidParamsError(
                f"[1004] ui_assets['{fn}'] exceeds max file size ({file_bytes} > {MAX_PACK_UI_ASSET_BYTES} bytes)."
            )
        total_bytes += file_bytes
        if total_bytes > MAX_PACK_UI_ASSETS_TOTAL_BYTES:
            raise InvalidParamsError(
                f"[1004] Pack ui_assets exceeds max total size ({total_bytes} > {MAX_PACK_UI_ASSETS_TOTAL_BYTES} bytes)."
            )
        out[fn] = val
    return out


def compute_ui_asset_digest(filename: str, content: str) -> str:
    """Compute domain-separated SHA-512('flockv-pack-asset-v1\\x00' || filename || '\\x00' || content)."""
    return hashlib.sha512(
        ASSET_DIGEST_PREFIX + filename.encode("utf-8") + b"\x00" + content.encode("utf-8")
    ).hexdigest()


def ui_asset_content_type(filename: str) -> str:
    ext = os.path.splitext(str(filename or ""))[1].lower()
    ctype = UI_ASSET_CONTENT_TYPES.get(ext)
    if not ctype:
        raise InvalidParamsError(f"[1004] Unsupported ui_assets extension for '{filename}'.")
    return ctype


def load_ui_assets_from_dir(www_dir: str | Path) -> dict[str, str]:
    """
    Strictly read flat .js/.css/.svg assets from a directory for embedding into ui_assets.
    Rejects missing directories, subdirectories, symlinks escaping the dir, and disallowed files ([1004]).
    """
    base = Path(www_dir)
    if not base.is_dir():
        raise InvalidParamsError(f"[1004] --www-dir is not an existing directory: {base}")
    base_real = os.path.realpath(str(base))
    raw: dict[str, str] = {}
    entries = sorted(os.listdir(base_real))
    for name in entries:
        full_path = os.path.join(base_real, name)
        real_path = os.path.realpath(full_path)
        if os.path.commonpath([base_real, real_path]) != base_real:
            raise InvalidParamsError(f"[1004] --www-dir entry '{name}' escapes directory boundary.")
        if os.path.isdir(real_path):
            raise InvalidParamsError(
                f"[1004] Subdirectory '{name}' is forbidden inside pack --www-dir (only flat .js/.css/.svg files allowed)."
            )
        if not _UI_ASSET_FILENAME_RE.fullmatch(name) or ".." in name:
            raise InvalidParamsError(
                f"[1004] Disallowed file '{name}' in pack --www-dir (only flat .js/.css/.svg allowed)."
            )
        if not os.path.isfile(real_path):
            raise InvalidParamsError(f"[1004] Unsupported non-regular file '{name}' in pack --www-dir.")
        try:
            raw[name] = Path(real_path).read_bytes().decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise InvalidParamsError(f"[1004] Non-UTF-8 file '{name}' in pack --www-dir: {exc}") from exc
    return validate_ui_assets(raw)


def _enforce_pack_id_scope(entry: dict[str, Any], pack_id: str) -> None:
    """Enforce that pack_id itself belongs to the publisher's allowed_prefixes and outside CORE_DENIED_DOMAINS."""
    pub_id = str(entry.get("publisher_id") or "")
    prefixes = list(entry.get("allowed_prefixes") or [])
    clean_pid = str(pack_id or "").strip()
    if not clean_pid or clean_pid == "identity.user" or clean_pid.startswith("identity.user."):
        raise CapabilityDeniedException(
            f"[1003] Publisher '{pub_id}' cannot claim reserved pack_id '{clean_pid}'."
        )
    root_dom = clean_pid.split(".", 1)[0]
    if root_dom in CORE_DENIED_DOMAINS:
        raise CapabilityDeniedException(
            f"[1003] Core FlockV domain pack_id '{clean_pid}' cannot be claimed by third-party publisher '{pub_id}'."
        )
    if f"{clean_pid}." in prefixes or any(clean_pid.startswith(pref) or clean_pid == pref[:-1] for pref in prefixes):
        return
    raise CapabilityDeniedException(
        f"[1003] pack_id '{clean_pid}' falls outside publisher '{pub_id}' allowed_prefixes ({prefixes})."
    )

_VERIFY_CACHE_LOCK = threading.Lock()
_MANIFEST_VERIFY_CACHE: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}


def validate_extension_hook_pattern(pattern: Any) -> str:
    """
    Validate a sealed pack extension_hooks pattern.
    Allows exact class paths (e.g. 'system.data.upsert', 'identity.user.alice.hook')
    and explicit trailing-wildcard prefixes outside CORE_DENIED_DOMAINS (plus 'identity.user.*').
    Rejects bare '*', mid-string wildcards, and core-domain wildcards ('system.*', 'identity.*', ...).
    """
    pat = str(pattern or "").strip()
    if not pat:
        raise InvalidParamsError("[1004] extension_hooks entries must be non-empty strings.")
    if "*" not in pat:
        if not _EXT_HOOK_SEGMENT_RE.fullmatch(pat) or "." not in pat:
            raise InvalidParamsError(
                f"[1004] Invalid extension_hooks class_path '{pat}' (expected lowercase dot-stem identifier)."
            )
        return pat
    if not pat.endswith(".*") or "*" in pat[:-2]:
        raise InvalidParamsError(
            f"[1004] Invalid wildcard extension_hooks pattern '{pat}' (only explicit '<prefix>.*' trailing wildcards are allowed)."
        )
    prefix = pat[:-2]
    if not _EXT_HOOK_SEGMENT_RE.fullmatch(prefix):
        raise InvalidParamsError(
            f"[1004] Invalid wildcard prefix in extension_hooks pattern '{pat}'."
        )
    root_dom = prefix.split(".", 1)[0]
    if root_dom in CORE_DENIED_DOMAINS and prefix != "identity.user" and not prefix.startswith("identity.user."):
        raise CapabilityDeniedException(
            f"[1003] Core domain wildcard '{pat}' is forbidden in extension_hooks (use exact paths or 'identity.user.*')."
        )
    return pat


def matches_extension_hook(callee_cp: str, allowed_hooks: Any) -> bool:
    """Return True iff `callee_cp` matches a validated exact or scoped-wildcard extension_hooks entry."""
    target = str(callee_cp or "").strip()
    if not target or not isinstance(allowed_hooks, (list, tuple, set, frozenset)):
        return False
    for raw_pat in allowed_hooks:
        try:
            pat = validate_extension_hook_pattern(raw_pat)
        except (InvalidParamsError, CapabilityDeniedException):
            continue
        if "*" not in pat:
            if target == pat:
                return True
        else:
            prefix = pat[:-2]
            if target.startswith(prefix + ".") and len(target) > len(prefix) + 1:
                return True
    return False


def clear_manifest_verify_cache(pack_id: Optional[str] = None) -> None:
    """Evict process-memory verified manifest cache (optionally scoped to one pack_id)."""
    with _VERIFY_CACHE_LOCK:
        if pack_id is None:
            _MANIFEST_VERIFY_CACHE.clear()
            return
        for key in [k for k in _MANIFEST_VERIFY_CACHE if k[2] == pack_id]:
            _MANIFEST_VERIFY_CACHE.pop(key, None)


def _jcs_encode_string(val: str) -> str:
    return json.dumps(val, ensure_ascii=False, separators=(",", ":"))


def _jcs_walk(val: Any, *, allow_floats: bool, path: str) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, (float, Decimal)):
        if not allow_floats:
            raise InvalidParamsError(
                f"[1004] Non-integer JSON numbers are forbidden in sealed pack payloads (at {path})."
            )
        if isinstance(val, Decimal):
            val = float(val)
        return json.dumps(val, allow_nan=False)
    if isinstance(val, str):
        return _jcs_encode_string(val)
    if isinstance(val, list):
        return "[" + ",".join(_jcs_walk(item, allow_floats=allow_floats, path=f"{path}[{idx}]") for idx, item in enumerate(val)) + "]"
    if isinstance(val, dict):
        items: list[tuple[bytes, str, Any]] = []
        for k, v in val.items():
            if not isinstance(k, str):
                raise InvalidParamsError(f"[1004] Object keys must be strings in JCS payload (at {path}).")
            items.append((k.encode("utf-16-be"), k, v))
        items.sort(key=lambda t: t[0])
        parts = [
            f"{_jcs_encode_string(k)}:{_jcs_walk(v, allow_floats=allow_floats, path=f'{path}.{k}')}"
            for _, k, v in items
        ]
        return "{" + ",".join(parts) + "}"
    raise InvalidParamsError(f"[1004] Unsupported type {type(val).__name__} in JCS payload (at {path}).")


def jcs_canonicalize(obj: Any, *, allow_floats: bool = False) -> str:
    """RFC 8785 JSON Canonicalization Scheme serializer (rejecting floats by default)."""
    return _jcs_walk(obj, allow_floats=allow_floats, path="$")


def _coerce_json_field(val: Any, expected: str) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("{") or s.startswith("["):
            try:
                val = json.loads(s)
            except Exception:
                pass
    if expected == "dict":
        return copy.deepcopy(val) if isinstance(val, dict) else {}
    if expected == "list":
        return [str(x) for x in val] if isinstance(val, list) else []
    return val


def build_node_projection(
    node: dict[str, Any],
    *,
    instance_root: Optional[str] = None,
) -> dict[str, Any]:
    """
    Build the exact 14-field Postgres read-back projection for M1 digesting.
    Excludes version_num, created_at, updated_at, enabled, and pack_seal.
    """
    if not isinstance(node, dict):
        raise InvalidParamsError("[1004] Node payload must be a JSON object.")

    cp = str(node.get("class_path") or "").strip()
    if not cp:
        raise InvalidParamsError("[1004] Node projection missing class_path.")

    raw_parent = node.get("parent_class_path")
    parent_cp: Optional[str]
    if raw_parent is None or str(raw_parent).strip() == "":
        parent_cp = None
    else:
        p_str = str(raw_parent).strip()
        if instance_root and p_str == instance_root.strip():
            parent_cp = "$INSTANCE"
        else:
            parent_cp = p_str

    kind = str(node.get("kind") or "").strip()
    surfaces_raw = (
        _coerce_json_field(node.get("allowed_surfaces"), "list")
        if kind == "workflow"
        else []
    )
    allowed_surfaces = [str(s) for s in surfaces_raw]

    if kind == "instance":
        parent_cp = None
    elif "." not in cp:
        parent_cp = "$INSTANCE"
    elif parent_cp is None:
        parent_cp = cp.rsplit(".", 1)[0]

    return {
        "class_path": cp,
        "parent_class_path": parent_cp,
        "node_id": str(node.get("node_id") or "").strip(),
        "kind": kind,
        "domain": str(node.get("domain") or "").strip(),
        "tier": str(node.get("tier") or "").strip(),
        "title": str(node.get("title") or ""),
        "description": str(node.get("description") or ""),
        "owner_principal_id": str(node.get("owner_principal_id") or "").strip(),
        "is_locked": bool(node.get("is_locked")),
        "allowed_surfaces": allowed_surfaces,
        "input_schema": _coerce_json_field(node.get("input_schema"), "dict"),
        "output_schema": _coerce_json_field(node.get("output_schema"), "dict"),
        "data": _coerce_json_field(node.get("data"), "dict"),
    }


def compute_node_digest(
    node: dict[str, Any],
    *,
    instance_root: Optional[str] = None,
) -> str:
    """Compute SHA-512('flockv-pack-node-v1\\x00' || JCS(14-field projection))."""
    proj = build_node_projection(node, instance_root=instance_root)
    canon = jcs_canonicalize(proj, allow_floats=False).encode("utf-8")
    return hashlib.sha512(NODE_DIGEST_PREFIX + canon).hexdigest()


def _strip_manifest_signature(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        k: copy.deepcopy(v)
        for k, v in manifest.items()
        if k not in ("signature_b64", "manifest_digest")
    }


def compute_manifest_digest(manifest: dict[str, Any]) -> str:
    """Compute SHA-512('flockv-pack-manifest-v1\\x00' || JCS(unsigned manifest))."""
    unsigned = _strip_manifest_signature(manifest)
    canon = jcs_canonicalize(unsigned, allow_floats=False).encode("utf-8")
    return hashlib.sha512(MANIFEST_DIGEST_PREFIX + canon).hexdigest()


def resolve_pack_publishers_path(explicit_path: Optional[str | Path] = None) -> Path:
    if explicit_path is not None and str(explicit_path).strip():
        return Path(str(explicit_path).strip())
    env_p = os.environ.get("FLOCK_PACK_PUBLISHERS_FILE", "").strip()
    if env_p:
        return Path(env_p)
    p_run = Path(DEFAULT_PACK_PUBLISHERS_PATH)
    if p_run.exists():
        return p_run
    # CLI helper convenience inside flockvos tooling container when /run/secrets mount is absent
    for cand in (
        Path("/flockvos/secrets/pack_publishers.json"),
        Path(__file__).resolve().parent.parent / "secrets" / "pack_publishers.json",
    ):
        if cand.exists():
            return cand
    return p_run


def resolve_pack_ipc_token(explicit_path: Optional[str | Path] = None) -> str:
    """Resolve internal workflow <-> database pack UDS authorization token from 0600 secret vault."""
    candidates: list[Path] = []
    if explicit_path is not None and str(explicit_path).strip():
        p = Path(str(explicit_path).strip())
        if not p.is_file():
            raise CapabilityDeniedException(f"[1003] Internal pack IPC token file does not exist: {p}")
        candidates = [p]
    else:
        env_p = os.environ.get("FLOCK_PACK_IPC_TOKEN_FILE", "").strip()
        if env_p:
            p = Path(env_p)
            if not p.is_file():
                raise CapabilityDeniedException(f"[1003] FLOCK_PACK_IPC_TOKEN_FILE does not exist: {p}")
            candidates = [p]
        else:
            candidates = [
                Path("/run/secrets/pack_ipc_token.env"),
                Path("/flockvos/secrets/pack_ipc_token.env"),
                Path(__file__).resolve().parent.parent / "secrets" / "pack_ipc_token.env",
                Path("secrets/pack_ipc_token.env"),
            ]
    for cand in candidates:
        if not cand.is_file():
            continue
        for raw in cand.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            if k.strip() == "FLOCK_PACK_IPC_TOKEN":
                tok = v.strip().strip('"').strip("'")
                if tok:
                    return tok
    raise CapabilityDeniedException("[1003] Missing or unconfigured FLOCK_PACK_IPC_TOKEN secret.")


def _parse_utc_iso(ts: str, *, field_name: str) -> datetime.datetime:
    if not isinstance(ts, str) or not ts.strip():
        raise SealedPackIntegrityError(f"[1005] Missing publisher trust timestamp '{field_name}'.")
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(raw)
    except Exception as exc:
        raise SealedPackIntegrityError(f"[1005] Invalid ISO timestamp for '{field_name}': {exc}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def resolve_instance_id(explicit_path: Optional[str | Path] = None) -> str:
    """Resolve and validate the persistent node instance_id ('flk_inst_<24-hex>')."""
    candidates: list[Path] = []
    if explicit_path is not None and str(explicit_path).strip():
        candidates = [Path(str(explicit_path).strip())]
    else:
        env_p = os.environ.get("FLOCK_INSTANCE_ID_FILE", "").strip()
        if env_p:
            candidates.append(Path(env_p))
        candidates.extend([
            Path(DEFAULT_INSTANCE_ID_PATH),
            Path("/flockvos/secrets/instance_id"),
            Path(__file__).resolve().parent.parent / "secrets" / "instance_id",
        ])
    for cand in candidates:
        if not cand.is_file():
            continue
        val = cand.read_text(encoding="utf-8").strip()
        if not _INSTANCE_ID_RE.fullmatch(val):
            raise InvalidParamsError(
                f"[1004] Invalid node instance_id in '{cand}' (expected flk_inst_<24-hex>)."
            )
        return val
    raise InvalidParamsError(
        "[1004] Node instance_id secret not found (expected /run/secrets/instance_id). Run './fos up' to provision it."
    )


def resolve_license_lease_private_key(
    *,
    pack_id: str,
    publisher_id: str,
    key_id: str,
    key_file_path: Optional[str | Path] = None,
    trust_file_path: Optional[str | Path] = None,
    include_pinned: Optional[bool] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> bytes:
    """
    Strictly resolve and validate the optional license_lease ML-DSA-87 private key
    (/run/secrets/license_lease.priv.der:ro). Verifies the file exists as a non-empty
    regular file ([1004] if absent), derives its SPKI, confirms it matches an active
    non-revoked key_usage='license_lease' entry in the trust store, and enforces
    allowed_prefixes scoping for pack_id ([1003]).
    """
    clean_pid = str(pack_id or "").strip()
    clean_pub = str(publisher_id or "").strip()
    clean_kid = str(key_id or "").strip()
    if not _PACK_ID_RE.fullmatch(clean_pid):
        raise InvalidParamsError(f"[1004] Invalid pack_id '{clean_pid}'.")
    if not _PUBLISHER_ID_RE.fullmatch(clean_pub) or not clean_kid:
        raise InvalidParamsError("[1004] Valid publisher_id and key_id are required to resolve license_lease key.")

    if key_file_path is not None and str(key_file_path).strip():
        target = Path(str(key_file_path).strip())
    else:
        env_p = os.environ.get("FLOCK_LICENSE_LEASE_KEY_FILE", "").strip()
        target = Path(env_p) if env_p else Path(DEFAULT_LICENSE_LEASE_KEY_PATH)

    if not target.exists() or target.is_dir() or not target.is_file():
        raise InvalidParamsError(
            f"[1004] License-signing key not provisioned at '{target}' (distributor nodes must mount license_lease.priv.der:ro)."
        )
    priv_der = target.read_bytes()
    if not priv_der:
        raise InvalidParamsError(f"[1004] License-signing key file '{target}' is empty.")

    try:
        derived_spki = get_default_provider().derive_signing_public_spki(priv_der)
    except Exception as exc:
        raise SealedPackIntegrityError(f"[1005] Invalid ML-DSA-87 PKCS#8 DER license_lease key: {exc}") from exc

    _, _, publishers = load_publisher_trust_store(trust_file_path, include_pinned=include_pinned)
    matched_entry = next(
        (
            p
            for p in publishers
            if isinstance(p, dict)
            and str(p.get("publisher_id") or "").strip() == clean_pub
            and str(p.get("key_id") or "").strip() == clean_kid
        ),
        None,
    )
    if matched_entry is None:
        raise CapabilityDeniedException(
            f"[1003] Untrusted license publisher/key '{clean_pub}/{clean_kid}'."
        )
    trusted_spki = validate_publisher_entry(
        matched_entry,
        now_utc=now_utc,
        expected_key_usage="license_lease",
    )
    if not hmac.compare_digest(derived_spki, trusted_spki):
        raise CapabilityDeniedException(
            f"[1003] Mounted license_lease private key does not match trusted public key '{clean_pub}/{clean_kid}'."
        )
    _enforce_pack_id_scope(matched_entry, clean_pid)
    return priv_der


def _load_trust_store_with_sources(
    trust_file_path: Optional[str | Path] = None,
    *,
    include_pinned: Optional[bool] = None,
) -> tuple[Path, str, list[dict[str, Any]], list[str]]:
    use_pinned = (trust_file_path is None) if include_pinned is None else bool(include_pinned)
    p = resolve_pack_publishers_path(trust_file_path)
    if not p.is_file():
        raise SealedPackIntegrityError(
            f"[1005] Trusted pack publishers registry not found at '{p}'."
        )
    local_raw = p.read_bytes()
    try:
        local_parsed = json.loads(local_raw.decode("utf-8"))
    except Exception as exc:
        raise SealedPackIntegrityError(f"[1005] Malformed pack_publishers.json: {exc}") from exc
    if not isinstance(local_parsed, dict) or not isinstance(local_parsed.get("publishers"), list):
        raise SealedPackIntegrityError("[1005] pack_publishers.json must contain a 'publishers' list.")

    pinned_raw = b""
    pinned_list: list[dict[str, Any]] = []
    if use_pinned and PINNED_PUBLISHERS_PATH.is_file():
        pinned_raw = PINNED_PUBLISHERS_PATH.read_bytes()
        try:
            pinned_parsed = json.loads(pinned_raw.decode("utf-8"))
        except Exception as exc:
            raise SealedPackIntegrityError(f"[1005] Malformed pinned_publishers.json: {exc}") from exc
        if not isinstance(pinned_parsed, dict) or not isinstance(pinned_parsed.get("publishers"), list):
            raise SealedPackIntegrityError("[1005] pinned_publishers.json must contain a 'publishers' list.")
        pinned_list = pinned_parsed["publishers"]

    if use_pinned:
        trust_sha = hashlib.sha256(local_raw + b"\x00" + pinned_raw).hexdigest()
    else:
        trust_sha = hashlib.sha256(local_raw).hexdigest()

    merged: list[dict[str, Any]] = []
    sources: list[str] = []
    index_by_key: dict[tuple[str, str], int] = {}

    for entry in pinned_list:
        if not isinstance(entry, dict):
            continue
        pub_id = str(entry.get("publisher_id") or "").strip()
        key_id = str(entry.get("key_id") or "").strip()
        if not pub_id or not key_id:
            continue
        k = (pub_id, key_id)
        if k in index_by_key:
            continue
        index_by_key[k] = len(merged)
        merged.append(entry)
        sources.append("pinned")

    for entry in local_parsed["publishers"]:
        if not isinstance(entry, dict):
            merged.append(entry)
            sources.append("local")
            continue
        pub_id = str(entry.get("publisher_id") or "").strip()
        key_id = str(entry.get("key_id") or "").strip()
        k = (pub_id, key_id)
        if pub_id and key_id and k in index_by_key:
            # Local revocation always overrides a pinned publisher key; non-revoked
            # local entries cannot silently widen/alter a pinned key definition.
            if entry.get("revoked") is True:
                idx = index_by_key[k]
                revoked_copy = copy.deepcopy(merged[idx])
                revoked_copy["revoked"] = True
                merged[idx] = revoked_copy
                sources[idx] = "local_override"
            continue
        if pub_id and key_id:
            index_by_key[k] = len(merged)
        merged.append(entry)
        sources.append("local")

    return p, trust_sha, merged, sources


def load_publisher_trust_store(
    trust_file_path: Optional[str | Path] = None,
    *,
    include_pinned: Optional[bool] = None,
) -> tuple[Path, str, list[dict[str, Any]]]:
    p, trust_sha, entries, _ = _load_trust_store_with_sources(
        trust_file_path,
        include_pinned=include_pinned,
    )
    return p, trust_sha, entries


def validate_publisher_entry(
    entry: dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    expected_key_usage: Optional[str] = None,
) -> bytes:
    """
    Validate a single trust entry in pack_publishers.json / pinned_publishers.json
    and return decoded ML-DSA-87 SPKI DER.
    Missing/empty key_usage defaults strictly to 'pack_seal' (never 'license_lease').
    Rejects revoked keys, expired keys, wrong suite, wrong key_usage, and malformed allowed_prefixes with [1003].
    """
    if not isinstance(entry, dict):
        raise CapabilityDeniedException("[1003] Publisher trust entry must be a JSON object.")
    pub_id = str(entry.get("publisher_id") or "").strip()
    key_id = str(entry.get("key_id") or "").strip()
    if not pub_id or not key_id:
        raise CapabilityDeniedException("[1003] Publisher trust entry missing publisher_id or key_id.")
    if entry.get("suite") != SUITE_MLDSA87:
        raise CapabilityDeniedException(
            f"[1003] Publisher '{pub_id}/{key_id}' uses unsupported suite '{entry.get('suite')}' (expected '{SUITE_MLDSA87}')."
        )
    raw_usage = entry.get("key_usage")
    if raw_usage is None or (isinstance(raw_usage, str) and not raw_usage.strip()):
        key_usage = "pack_seal"
    elif isinstance(raw_usage, str):
        key_usage = raw_usage.strip()
    else:
        raise CapabilityDeniedException(
            f"[1003] Publisher '{pub_id}/{key_id}' has non-string key_usage."
        )
    if key_usage not in VALID_KEY_USAGES:
        raise CapabilityDeniedException(
            f"[1003] Publisher '{pub_id}/{key_id}' has unsupported key_usage '{key_usage}' (expected one of {sorted(VALID_KEY_USAGES)})."
        )
    if expected_key_usage is not None and key_usage != expected_key_usage:
        raise CapabilityDeniedException(
            f"[1003] Publisher key '{pub_id}/{key_id}' has key_usage '{key_usage}', expected '{expected_key_usage}'."
        )
    if entry.get("revoked") is not False:
        raise CapabilityDeniedException(
            f"[1003] Publisher key '{pub_id}/{key_id}' has been revoked."
        )
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    not_after = _parse_utc_iso(str(entry.get("not_after") or ""), field_name="not_after")
    if not_after <= now:
        raise CapabilityDeniedException(
            f"[1003] Publisher key '{pub_id}/{key_id}' expired at {not_after.isoformat()}."
        )
    prefixes = entry.get("allowed_prefixes")
    if not isinstance(prefixes, list) or len(prefixes) == 0:
        raise CapabilityDeniedException(
            f"[1003] Publisher '{pub_id}/{key_id}' has no allowed_prefixes."
        )
    for pref in prefixes:
        if not isinstance(pref, str) or not _PREFIX_RE.fullmatch(pref):
            raise CapabilityDeniedException(
                f"[1003] Publisher '{pub_id}/{key_id}' has malformed prefix '{pref}' (expected dot-terminated lowercase prefix)."
            )
        root_dom = pref.split(".", 1)[0]
        if root_dom in CORE_DENIED_DOMAINS:
            raise CapabilityDeniedException(
                f"[1003] Publisher '{pub_id}/{key_id}' cannot be granted core domain prefix '{pref}'."
            )
    b64 = str(entry.get("public_key_spki_b64") or "").strip()
    try:
        spki_der = base64.b64decode(b64, validate=True)
    except Exception as exc:
        raise CapabilityDeniedException(
            f"[1003] Publisher '{pub_id}/{key_id}' has invalid base64 SPKI public key: {exc}"
        ) from exc
    if len(spki_der) != MLDSA87_SPKI_BYTES:
        raise CapabilityDeniedException(
            f"[1003] Publisher '{pub_id}/{key_id}' SPKI length invalid ({len(spki_der)} != {MLDSA87_SPKI_BYTES})."
        )
    return spki_der


def _format_spki_fingerprint(spki_der: bytes) -> tuple[str, str]:
    sha = hashlib.sha256(spki_der).hexdigest()
    short = sha[:16]
    return ":".join(short[i:i + 4] for i in range(0, 16, 4)), short


def inspect_publisher_trust_store(
    trust_file_path: Optional[str | Path] = None,
    *,
    now_utc: Optional[datetime.datetime] = None,
    include_pinned: Optional[bool] = None,
) -> dict[str, Any]:
    """
    Read-only inspection of pack_publishers.json (merged with pinned_publishers.json
    when trust_file_path is None) with per-entry validity evaluation, key_usage,
    source provenance, and truncated SHA-256 SPKI fingerprints.
    """
    p, trust_sha, entries, sources = _load_trust_store_with_sources(
        trust_file_path,
        include_pinned=include_pinned,
    )
    items: list[dict[str, Any]] = []
    for entry, source in zip(entries, sources):
        if not isinstance(entry, dict):
            items.append({
                "publisher_id": "",
                "key_id": "",
                "suite": "",
                "key_usage": "pack_seal",
                "source": source,
                "allowed_prefixes": [],
                "not_after": "",
                "revoked": False,
                "spki_fingerprint": "",
                "spki_sha256_prefix": "",
                "spki_bytes": 0,
                "status": "invalid",
                "status_reason": "[1003] Publisher trust entry must be a JSON object.",
            })
            continue
        pub_id = str(entry.get("publisher_id") or "").strip()
        key_id = str(entry.get("key_id") or "").strip()
        suite = str(entry.get("suite") or "").strip()
        raw_usage = entry.get("key_usage")
        key_usage = str(raw_usage).strip() if isinstance(raw_usage, str) and raw_usage.strip() else "pack_seal"
        raw_prefixes = entry.get("allowed_prefixes")
        allowed_prefixes = [str(x).strip() for x in raw_prefixes if str(x or "").strip()] if isinstance(raw_prefixes, list) else []
        not_after = str(entry.get("not_after") or "").strip()
        revoked = entry.get("revoked") is True
        spki_fp = ""
        spki_prefix = ""
        spki_bytes = 0
        b64 = str(entry.get("public_key_spki_b64") or "").strip()
        if b64:
            try:
                spki_der = base64.b64decode(b64, validate=True)
                spki_bytes = len(spki_der)
                spki_fp, spki_prefix = _format_spki_fingerprint(spki_der)
            except Exception:
                spki_fp = ""
                spki_prefix = ""
                spki_bytes = 0

        if revoked:
            status = "revoked"
            status_reason = "Key is revoked."
        else:
            try:
                validate_publisher_entry(entry, now_utc=now_utc)
                status = "active"
                status_reason = ""
            except Exception as exc:
                reason = str(exc)
                status = "expired" if "expired" in reason.lower() else "invalid"
                status_reason = reason

        items.append({
            "publisher_id": pub_id,
            "key_id": key_id,
            "suite": suite,
            "key_usage": key_usage,
            "source": source,
            "allowed_prefixes": allowed_prefixes,
            "not_after": not_after,
            "revoked": revoked,
            "spki_fingerprint": spki_fp,
            "spki_sha256_prefix": spki_prefix,
            "spki_bytes": spki_bytes,
            "status": status,
            "status_reason": status_reason,
        })

    return {
        "trust_path": str(p),
        "trust_sha256": trust_sha,
        "read_only_enforced": True,
        "publisher_count": len(items),
        "pinned_count": sum(1 for x in items if x["source"] == "pinned"),
        "active_count": sum(1 for x in items if x["status"] == "active"),
        "publishers": items,
    }


def _write_trust_store_in_place(path: Path, payload: dict[str, Any]) -> str:
    """
    Validate and write pack_publishers.json strictly in-place (preserving inode) so
    single-file :ro bind mounts inside running containers observe updates immediately.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("publishers"), list):
        raise InvalidParamsError("[1004] Trust store payload must be an object containing a 'publishers' list.")
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    reparsed = json.loads(serialized)
    if not isinstance(reparsed, dict) or not isinstance(reparsed.get("publishers"), list):
        raise InvalidParamsError("[1004] Serialized trust store failed round-trip validation.")
    raw = serialized.encode("utf-8")

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.is_dir():
        raise InvalidParamsError(f"[1004] Trust store path is a directory: {path}")
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.lseek(fd, 0, os.SEEK_SET)
        written = 0
        while written < len(raw):
            written += os.write(fd, raw[written:])
        os.ftruncate(fd, len(raw))
        os.fsync(fd)
    finally:
        os.close(fd)
    return hashlib.sha256(raw).hexdigest()


def _read_spki_b64_from_file(pub_file: Path) -> str:
    if not pub_file.is_file():
        raise InvalidParamsError(f"[1004] Publisher SPKI file not found: {pub_file}")
    raw = pub_file.read_bytes()
    if pub_file.suffix.lower() == ".b64":
        text = raw.decode("ascii").strip()
        spki_der = base64.b64decode(text, validate=True)
        return base64.b64encode(spki_der).decode("ascii")
    if len(raw) == MLDSA87_SPKI_BYTES:
        return base64.b64encode(raw).decode("ascii")
    try:
        text = raw.decode("ascii").strip()
        spki_der = base64.b64decode(text, validate=True)
        if len(spki_der) == MLDSA87_SPKI_BYTES:
            return base64.b64encode(spki_der).decode("ascii")
    except Exception:
        pass
    raise CapabilityDeniedException(
        f"[1003] Publisher SPKI file '{pub_file}' must contain a {MLDSA87_SPKI_BYTES}-byte ML-DSA-87 SPKI DER or base64 encoding."
    )


def _class_path_allowed_for_prefixes(cp: str, kind: str, prefixes: list[str]) -> bool:
    if cp == "identity.user" or cp.startswith("identity.user."):
        return False
    root_dom = cp.split(".", 1)[0]
    if root_dom in CORE_DENIED_DOMAINS:
        return False
    if kind == "domain":
        return "." not in cp and f"{cp}." in prefixes
    for pref in prefixes:
        if cp.startswith(pref) or cp == pref[:-1]:
            return True
    return False


def enforce_publisher_scope(
    entry: dict[str, Any],
    nodes: list[dict[str, Any]],
    *,
    instance_root: Optional[str] = None,
) -> None:
    """Enforce C2 namespace, domain, and parent_class_path scoping for every node in a sealed bundle."""
    pub_id = str(entry.get("publisher_id") or "")
    prefixes = list(entry.get("allowed_prefixes") or [])
    inst_str = str(instance_root or "").strip()
    allowed_domain_parents = {"", "$INSTANCE"}
    if inst_str:
        allowed_domain_parents.add(inst_str)

    for node in nodes:
        cp = str(node.get("class_path") or "").strip()
        kind = str(node.get("kind") or "").strip()
        dom = str(node.get("domain") or "").strip()
        parent = str(node.get("parent_class_path") or "").strip()
        if not cp:
            raise CapabilityDeniedException("[1003] Sealed node missing class_path.")
        if kind == "instance":
            raise CapabilityDeniedException(
                f"[1003] Sealed packs cannot define 'instance' root node '{cp}'."
            )
        if cp == "identity.user" or cp.startswith("identity.user."):
            raise CapabilityDeniedException(
                f"[1003] Sealed packs cannot contain customer namespace node '{cp}'."
            )
        root_dom = cp.split(".", 1)[0]
        if dom != root_dom:
            raise CapabilityDeniedException(
                f"[1003] Sealed node '{cp}' has mismatched domain '{dom}' (expected '{root_dom}')."
            )
        if root_dom in CORE_DENIED_DOMAINS or dom in CORE_DENIED_DOMAINS:
            raise CapabilityDeniedException(
                f"[1003] Core FlockV domain node '{cp}' cannot be claimed by third-party publisher '{pub_id}'."
            )
        if not _class_path_allowed_for_prefixes(cp, kind, prefixes):
            if kind == "domain":
                raise CapabilityDeniedException(
                    f"[1003] Publisher '{pub_id}' does not own domain root '{cp}' (allowed_prefixes={prefixes})."
                )
            raise CapabilityDeniedException(
                f"[1003] Node '{cp}' falls outside publisher '{pub_id}' allowed_prefixes ({prefixes})."
            )
        if kind == "domain":
            if parent not in allowed_domain_parents:
                raise CapabilityDeniedException(
                    f"[1003] Domain node '{cp}' has invalid parent_class_path '{parent}' (must match instance root)."
                )
        else:
            if (
                not parent
                or parent == "$INSTANCE"
                or (inst_str and parent == inst_str)
                or parent == "identity.user"
                or parent.startswith("identity.user.")
            ):
                raise CapabilityDeniedException(
                    f"[1003] Node '{cp}' has forbidden parent_class_path '{parent}'."
                )
            parent_root = parent.split(".", 1)[0]
            if parent_root != root_dom or parent_root in CORE_DENIED_DOMAINS:
                raise CapabilityDeniedException(
                    f"[1003] Node '{cp}' parent_class_path '{parent}' crosses out of domain '{root_dom}'."
                )
            if not _class_path_allowed_for_prefixes(parent, "member", prefixes):
                raise CapabilityDeniedException(
                    f"[1003] Node '{cp}' parent_class_path '{parent}' falls outside publisher '{pub_id}' allowed_prefixes ({prefixes})."
                )


def extract_bundle_nodes(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect all catalog nodes across bundle sections, preserving order and banning duplicates."""
    if not isinstance(bundle, dict):
        raise InvalidParamsError("[1004] Bundle must be a JSON object.")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sec in BUNDLE_NODE_SECTIONS:
        arr = bundle.get(sec)
        if arr is None:
            continue
        if not isinstance(arr, list):
            raise InvalidParamsError(f"[1004] Bundle section '{sec}' must be a list.")
        for item in arr:
            if not isinstance(item, dict):
                raise InvalidParamsError(f"[1004] Entries in bundle section '{sec}' must be objects.")
            cp = str(item.get("class_path") or "").strip()
            if not cp:
                raise InvalidParamsError(f"[1004] Entry in '{sec}' missing class_path.")
            if cp in seen:
                raise InvalidParamsError(f"[1004] Duplicate class_path '{cp}' across bundle sections.")
            seen.add(cp)
            out.append(item)
    return out


def validate_manifest_licensing(
    raw_licensing: Any,
    *,
    manifest_node_keys: Optional[set[str]] = None,
) -> Optional[dict[str, Any]]:
    """
    Validate optional manifest['licensing'] contract.
    Returns normalized dict when requires_license is True, or None when unlicensed/absent.
    """
    if raw_licensing is None:
        return None
    if not isinstance(raw_licensing, dict):
        raise InvalidParamsError("[1004] pack_manifest.licensing must be a JSON object.")
    req_lic = raw_licensing.get("requires_license")
    if not isinstance(req_lic, bool):
        raise InvalidParamsError("[1004] pack_manifest.licensing.requires_license must be a boolean.")
    if not req_lic:
        if raw_licensing.get("license_server_url") or raw_licensing.get("read_only_workflows"):
            raise InvalidParamsError(
                "[1004] license_server_url and read_only_workflows may only be set when requires_license=true."
            )
        return None

    out: dict[str, Any] = {"requires_license": True}
    raw_url = raw_licensing.get("license_server_url")
    if raw_url is not None and str(raw_url).strip() != "":
        url_str = str(raw_url).strip()
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url_str):
            raise InvalidParamsError("[1004] licensing.license_server_url contains whitespace or control chars.")
        parsed = urllib.parse.urlparse(url_str)
        if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise InvalidParamsError(
                "[1004] licensing.license_server_url must be a strict https:// URL without userinfo."
            )
        if parsed.query or parsed.fragment:
            raise InvalidParamsError(
                "[1004] licensing.license_server_url must not contain query parameters or fragments."
            )
        out["license_server_url"] = url_str

    raw_ro = raw_licensing.get("read_only_workflows")
    if raw_ro is not None:
        if not isinstance(raw_ro, list):
            raise InvalidParamsError("[1004] licensing.read_only_workflows must be a list of class_paths.")
        ro_clean: list[str] = []
        for item in raw_ro:
            cp = str(item or "").strip()
            if not cp or "." not in cp or not _EXT_HOOK_SEGMENT_RE.fullmatch(cp):
                raise InvalidParamsError(f"[1004] Invalid read_only_workflows class_path '{cp}'.")
            if manifest_node_keys is not None and cp not in manifest_node_keys:
                raise SealedPackIntegrityError(
                    f"[1005] licensing.read_only_workflows entry '{cp}' is not present in pack_manifest.nodes."
                )
            ro_clean.append(cp)
        ro_sorted = sorted(set(ro_clean))
        if ro_sorted:
            out["read_only_workflows"] = ro_sorted
    return out


def seal_bundle(
    bundle: dict[str, Any],
    *,
    pack_id: str,
    publisher_id: str,
    key_id: str,
    pack_version: str,
    pack_seq: int,
    private_key_pkcs8_der: bytes,
    extension_hooks: Optional[list[str]] = None,
    allow_downgrade_to_seq: Optional[int] = None,
    allow_downgrade_from_seq: Optional[int] = None,
    allow_downgrade_expires_at: Optional[str] = None,
    requires_license: bool = False,
    license_server_url: Optional[str] = None,
    read_only_workflows: Optional[list[str]] = None,
    instance_root: Optional[str] = None,
    issued_at: Optional[str] = None,
) -> dict[str, Any]:
    """
    Seal a FlockV domain bundle JSON object using a publisher's ML-DSA-87 private key.
    Returns a deep copy containing `pack_manifest` and per-node `pack_seal` metadata.
    """
    if not _PACK_ID_RE.fullmatch(str(pack_id or "")):
        raise InvalidParamsError(f"[1004] Invalid pack_id '{pack_id}'.")
    if not _PUBLISHER_ID_RE.fullmatch(str(publisher_id or "")):
        raise InvalidParamsError(f"[1004] Invalid publisher_id '{publisher_id}'.")
    if not isinstance(key_id, str) or not key_id.strip():
        raise InvalidParamsError("[1004] key_id must be a non-empty string.")
    if not isinstance(pack_version, str) or not pack_version.strip():
        raise InvalidParamsError("[1004] pack_version must be a non-empty string.")
    if isinstance(pack_seq, bool) or not isinstance(pack_seq, int) or pack_seq <= 0:
        raise InvalidParamsError("[1004] pack_seq must be a positive integer.")

    hooks = sorted({validate_extension_hook_pattern(h) for h in (extension_hooks or []) if str(h).strip()})
    sealed = copy.deepcopy(bundle)
    all_nodes = extract_bundle_nodes(sealed)
    if not all_nodes:
        raise InvalidParamsError("[1004] Cannot seal an empty bundle.")

    node_digests: dict[str, str] = {}
    for node in all_nodes:
        cp = str(node["class_path"]).strip()
        root_dom = cp.split(".", 1)[0]
        if cp == "identity.user" or cp.startswith("identity.user.") or root_dom in CORE_DENIED_DOMAINS:
            raise CapabilityDeniedException(
                f"[1003] Refusing to seal protected namespace node '{cp}'."
            )
        # Operator-editable seed settings keep is_locked = False while still digested in pack_manifest;
        # all other sealed commercial pack nodes are always locked.
        node_kind = str(node.get("kind") or "").strip().lower()
        node["is_locked"] = (node_kind != "setting")
        node_digests[cp] = compute_node_digest(node, instance_root=instance_root)

    clean_assets = validate_ui_assets(sealed.get("ui_assets"))
    if clean_assets:
        pack_root = pack_id.split(".", 1)[0]
        if pack_id == "identity.user" or pack_id.startswith("identity.user.") or pack_root in CORE_DENIED_DOMAINS:
            raise CapabilityDeniedException(
                f"[1003] Refusing to seal UI assets under protected pack_id '{pack_id}'."
            )
    asset_digests: dict[str, str] = {
        fn: compute_ui_asset_digest(fn, content)
        for fn, content in sorted(clean_assets.items())
    }

    ts_iso = issued_at or datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    manifest_unsigned: dict[str, Any] = {
        "manifest_version": MANIFEST_VERSION,
        "suite": SUITE_MLDSA87,
        "pack_id": pack_id,
        "publisher_id": publisher_id,
        "key_id": key_id.strip(),
        "pack_version": pack_version.strip(),
        "pack_seq": int(pack_seq),
        "issued_at": ts_iso,
        "extension_hooks": hooks,
        "nodes": node_digests,
    }
    if asset_digests:
        manifest_unsigned["asset_digests"] = asset_digests
        sealed["ui_assets"] = clean_assets
        if isinstance(sealed.get("counts"), dict):
            sealed["counts"]["ui_assets"] = len(clean_assets)
    elif "ui_assets" in sealed and sealed.get("ui_assets") is None:
        sealed.pop("ui_assets", None)
    if requires_license:
        lic_input: dict[str, Any] = {"requires_license": True}
        if license_server_url is not None and str(license_server_url).strip():
            lic_input["license_server_url"] = str(license_server_url).strip()
        if read_only_workflows:
            lic_input["read_only_workflows"] = list(read_only_workflows)
        lic_clean = validate_manifest_licensing(lic_input, manifest_node_keys=set(node_digests.keys()))
        if lic_clean is not None:
            manifest_unsigned["licensing"] = lic_clean
    elif (license_server_url is not None and str(license_server_url).strip()) or read_only_workflows:
        raise InvalidParamsError(
            "[1004] --license-server-url and --read-only-workflow require --requires-license."
        )
    rollback_args = (allow_downgrade_to_seq, allow_downgrade_from_seq, allow_downgrade_expires_at)
    if any(v is not None for v in rollback_args):
        if any(v is None for v in rollback_args):
            raise InvalidParamsError(
                "[1004] Rollback authorization requires allow_downgrade_to_seq, allow_downgrade_from_seq, and allow_downgrade_expires_at together."
            )
        if isinstance(allow_downgrade_to_seq, bool) or not isinstance(allow_downgrade_to_seq, int) or allow_downgrade_to_seq <= 0:
            raise InvalidParamsError("[1004] allow_downgrade_to_seq must be a positive integer.")
        if int(allow_downgrade_to_seq) != int(pack_seq):
            raise InvalidParamsError("[1004] allow_downgrade_to_seq must equal pack_seq.")
        if isinstance(allow_downgrade_from_seq, bool) or not isinstance(allow_downgrade_from_seq, int) or allow_downgrade_from_seq <= 0:
            raise InvalidParamsError("[1004] allow_downgrade_from_seq must be a positive integer.")
        if int(allow_downgrade_from_seq) < int(pack_seq):
            raise InvalidParamsError("[1004] allow_downgrade_from_seq must be >= pack_seq.")
        exp_dt = _parse_utc_iso(str(allow_downgrade_expires_at), field_name="allow_downgrade_expires_at")
        manifest_unsigned["allow_downgrade_to_seq"] = int(allow_downgrade_to_seq)
        manifest_unsigned["allow_downgrade_from_seq"] = int(allow_downgrade_from_seq)
        manifest_unsigned["allow_downgrade_expires_at"] = exp_dt.isoformat().replace("+00:00", "Z")

    canon_manifest = jcs_canonicalize(manifest_unsigned, allow_floats=False).encode("utf-8")
    manifest_digest = compute_manifest_digest(manifest_unsigned)
    prov = get_default_provider()
    sig_bytes = prov.sign_mldsa87(private_key_pkcs8_der, canon_manifest, context=CTX_PACK_MANIFEST_V1)
    sig_b64 = base64.b64encode(sig_bytes).decode("ascii")

    pack_manifest = dict(manifest_unsigned)
    pack_manifest["manifest_digest"] = manifest_digest
    pack_manifest["signature_b64"] = sig_b64

    seal_meta = {
        "suite": SUITE_MLDSA87,
        "pack_id": pack_id,
        "publisher_id": publisher_id,
        "key_id": key_id.strip(),
        "pack_version": pack_version.strip(),
        "pack_seq": int(pack_seq),
        "manifest_digest": manifest_digest,
    }
    for node in all_nodes:
        node["pack_seal"] = dict(seal_meta)

    sealed["pack_manifest"] = pack_manifest
    return sealed


def verify_manifest_signature(
    manifest_json: dict[str, Any],
    *,
    trust_file_path: Optional[str | Path] = None,
    use_cache: bool = True,
    now_utc: Optional[datetime.datetime] = None,
) -> dict[str, Any]:
    """
    Verify ML-DSA-87 signature and trust entry for a pack manifest against
    the read-only `/run/secrets/pack_publishers.json` trust store.
    Caches verified manifests in process memory keyed by `(trust_path, trust_sha, pack_id, digest, sig_sha384)`.
    """
    if not isinstance(manifest_json, dict):
        raise SealedPackIntegrityError("[1005] Missing or invalid pack_manifest object.")
    if manifest_json.get("manifest_version") != MANIFEST_VERSION:
        raise SealedPackIntegrityError(
            f"[1005] Unsupported pack_manifest version: {manifest_json.get('manifest_version')!r}"
        )
    if manifest_json.get("suite") != SUITE_MLDSA87:
        raise SealedPackIntegrityError(
            f"[1005] Unsupported pack_manifest suite: {manifest_json.get('suite')!r}"
        )

    pack_id = str(manifest_json.get("pack_id") or "").strip()
    publisher_id = str(manifest_json.get("publisher_id") or "").strip()
    key_id = str(manifest_json.get("key_id") or "").strip()
    pack_seq = manifest_json.get("pack_seq")
    sig_b64 = str(manifest_json.get("signature_b64") or "").strip()
    if (
        not _PACK_ID_RE.fullmatch(pack_id)
        or not _PUBLISHER_ID_RE.fullmatch(publisher_id)
        or not key_id
        or isinstance(pack_seq, bool)
        or not isinstance(pack_seq, int)
        or pack_seq <= 0
        or not sig_b64
    ):
        raise SealedPackIntegrityError("[1005] Malformed pack_manifest identity/sequence/signature fields.")

    resolved_path, trust_sha, publishers = load_publisher_trust_store(trust_file_path)

    unsigned = _strip_manifest_signature(manifest_json)
    expected_digest = compute_manifest_digest(unsigned)
    declared_digest = str(manifest_json.get("manifest_digest") or "").strip()
    if declared_digest and not hmac.compare_digest(declared_digest, expected_digest):
        raise SealedPackIntegrityError(
            f"[1005] Pack '{pack_id}' manifest_digest mismatch."
        )

    matched_entry = next(
        (
            p
            for p in publishers
            if isinstance(p, dict)
            and str(p.get("publisher_id") or "").strip() == publisher_id
            and str(p.get("key_id") or "").strip() == key_id
        ),
        None,
    )
    if matched_entry is None:
        raise CapabilityDeniedException(
            f"[1003] Untrusted publisher/key '{publisher_id}/{key_id}' for pack '{pack_id}'."
        )

    # Always validate key status, usage, & expiration against current UTC clock (even on cache hit).
    spki_der = validate_publisher_entry(matched_entry, now_utc=now_utc, expected_key_usage="pack_seal")
    sig_sha384 = hashlib.sha384(sig_b64.encode("utf-8")).hexdigest()
    cache_key = (str(resolved_path), trust_sha, pack_id, expected_digest, sig_sha384)

    if use_cache:
        with _VERIFY_CACHE_LOCK:
            cached = _MANIFEST_VERIFY_CACHE.get(cache_key)
        if cached is not None:
            return {
                "publisher": copy.deepcopy(matched_entry),
                "manifest": copy.deepcopy(cached["manifest"]),
                "manifest_digest": expected_digest,
                "manifest_sig": str(cached["manifest_sig"]),
            }

    try:
        sig_bytes = base64.b64decode(sig_b64, validate=True)
    except Exception as exc:
        raise SealedPackIntegrityError(f"[1005] Malformed base64 signature on pack '{pack_id}': {exc}") from exc

    canon_manifest = jcs_canonicalize(unsigned, allow_floats=False).encode("utf-8")
    prov = get_default_provider()
    try:
        verified = prov.verify_mldsa87(spki_der, canon_manifest, sig_bytes, context=CTX_PACK_MANIFEST_V1)
    except PqcCryptoError as exc:
        raise SealedPackIntegrityError(f"[1005] ML-DSA-87 verify error for pack '{pack_id}': {exc}") from exc
    if not verified:
        raise SealedPackIntegrityError(
            f"[1005] Invalid ML-DSA-87 signature on manifest for pack '{pack_id}'."
        )

    if use_cache:
        with _VERIFY_CACHE_LOCK:
            _MANIFEST_VERIFY_CACHE[cache_key] = {
                "manifest": copy.deepcopy(manifest_json),
                "manifest_sig": sig_b64,
            }

    return {
        "publisher": copy.deepcopy(matched_entry),
        "manifest": copy.deepcopy(manifest_json),
        "manifest_digest": expected_digest,
        "manifest_sig": sig_b64,
    }


def verify_sealed_bundle(
    bundle: dict[str, Any],
    *,
    trust_file_path: Optional[str | Path] = None,
    existing_install: Optional[dict[str, Any]] = None,
    existing_sealed_owners: Optional[dict[str, dict[str, Any]]] = None,
    instance_root: Optional[str] = None,
    use_cache: bool = True,
    now_utc: Optional[datetime.datetime] = None,
) -> dict[str, Any]:
    """
    Full pre-import verification of exact in-memory bundle bytes (zero TOCTOU):
      1. Verify ML-DSA-87 signature & publisher key validity (not revoked / not expired).
      2. Enforce C2 allowed_prefixes + hard-denied core domains.
      3. Enforce M2 manifest completeness (bundle node set == manifest.nodes keys) & float rejection.
      4. Recompute JCS SHA-512 digest of every node and constant-time compare to manifest.nodes[cp].
      5. Enforce M2 anti-downgrade pack_seq & publisher immutability + zero foreign pack collisions.
    """
    if not isinstance(bundle, dict):
        raise SealedPackIntegrityError("[1005] Sealed bundle must be a JSON object.")
    manifest = bundle.get("pack_manifest")
    if not isinstance(manifest, dict):
        raise SealedPackIntegrityError("[1005] Sealed pack nodes require a valid 'pack_manifest' object.")

    ver_res = verify_manifest_signature(
        manifest,
        trust_file_path=trust_file_path,
        use_cache=use_cache,
        now_utc=now_utc,
    )
    pub_entry = ver_res["publisher"]
    manifest_digest = ver_res["manifest_digest"]
    pack_id = str(manifest["pack_id"]).strip()
    publisher_id = str(manifest["publisher_id"]).strip()
    key_id = str(manifest["key_id"]).strip()
    pack_version = str(manifest.get("pack_version") or "").strip()
    pack_seq = int(manifest["pack_seq"])

    all_nodes = extract_bundle_nodes(bundle)
    if not all_nodes:
        raise SealedPackIntegrityError(f"[1005] Sealed pack '{pack_id}' contains no nodes.")

    # C2 namespace scoping
    enforce_publisher_scope(pub_entry, all_nodes, instance_root=instance_root)

    # UI asset integrity & pack_id prefix scoping (prevents cross-pack /packs/<pack_id>/ hijack)
    raw_manifest_assets = manifest.get("asset_digests")
    raw_bundle_assets = bundle.get("ui_assets")
    has_bundle_assets = raw_bundle_assets is not None and raw_bundle_assets != {}
    if raw_manifest_assets is not None or has_bundle_assets:
        _enforce_pack_id_scope(pub_entry, pack_id)

    verified_assets: dict[str, str] = {}
    verified_asset_digests: dict[str, str] = {}
    if raw_manifest_assets is None:
        if has_bundle_assets:
            raise SealedPackIntegrityError(
                f"[1005] Tampered pack '{pack_id}': bundle contains unsigned ui_assets not covered by pack_manifest."
            )
    else:
        if not isinstance(raw_manifest_assets, dict):
            raise SealedPackIntegrityError(
                f"[1005] Malformed asset_digests object in manifest for pack '{pack_id}'."
            )
        try:
            bundle_assets = validate_ui_assets(raw_bundle_assets)
        except InvalidParamsError as exc:
            raise SealedPackIntegrityError(
                f"[1005] Invalid ui_assets in sealed pack '{pack_id}': {exc}"
            ) from exc
        manifest_asset_keys = {str(k) for k in raw_manifest_assets.keys()}
        bundle_asset_keys = set(bundle_assets.keys())
        if bundle_asset_keys != manifest_asset_keys:
            missing_assets = sorted(manifest_asset_keys - bundle_asset_keys)
            extra_assets = sorted(bundle_asset_keys - manifest_asset_keys)
            raise SealedPackIntegrityError(
                f"[1005] Sealed pack '{pack_id}' ui_assets mismatch "
                f"(missing={missing_assets}, extra={extra_assets})."
            )
        for fn, content in sorted(bundle_assets.items()):
            expected_ad = str(raw_manifest_assets.get(fn) or "").strip()
            actual_ad = compute_ui_asset_digest(fn, content)
            if not expected_ad or not hmac.compare_digest(actual_ad, expected_ad):
                raise SealedPackIntegrityError(
                    f"[1005] Sealed pack '{pack_id}' UI asset digest mismatch on '{fn}'."
                )
        verified_assets = bundle_assets
        verified_asset_digests = {fn: str(raw_manifest_assets[fn]).strip() for fn in sorted(manifest_asset_keys)}

    # M2 manifest completeness & exact digest matching
    manifest_nodes = manifest.get("nodes")
    if not isinstance(manifest_nodes, dict) or not manifest_nodes:
        raise SealedPackIntegrityError(f"[1005] Manifest for pack '{pack_id}' has empty or invalid 'nodes'.")

    bundle_cps = {str(n["class_path"]).strip() for n in all_nodes}
    manifest_cps = {str(k).strip() for k in manifest_nodes.keys()}
    if bundle_cps != manifest_cps:
        missing_in_bundle = sorted(manifest_cps - bundle_cps)
        extra_in_bundle = sorted(bundle_cps - manifest_cps)
        raise SealedPackIntegrityError(
            f"[1005] Partial or tampered pack '{pack_id}': bundle nodes != manifest nodes "
            f"(missing={missing_in_bundle}, extra={extra_in_bundle})."
        )

    rollback_keys_present = [
        k
        for k in ("allow_downgrade_to_seq", "allow_downgrade_from_seq", "allow_downgrade_expires_at")
        if k in manifest and manifest.get(k) is not None
    ]
    if rollback_keys_present and len(rollback_keys_present) != 3:
        raise SealedPackIntegrityError(
            f"[1005] Partial rollback authorization on pack '{pack_id}'; must include allow_downgrade_to_seq, "
            "allow_downgrade_from_seq, and allow_downgrade_expires_at."
        )

    if isinstance(existing_install, dict) and existing_install:
        prev_pub = str(existing_install.get("publisher_id") or "").strip()
        if prev_pub and prev_pub != publisher_id:
            raise SealedPackIntegrityError(
                f"[1005] Publisher mismatch for pack '{pack_id}': installed by '{prev_pub}', attempted '{publisher_id}'."
            )
        prev_seq = int(existing_install.get("pack_seq") or 0)
        if pack_seq <= prev_seq:
            allow_down = manifest.get("allow_downgrade_to_seq")
            allow_from = manifest.get("allow_downgrade_from_seq")
            allow_exp_raw = manifest.get("allow_downgrade_expires_at")
            if (
                not isinstance(allow_down, int)
                or isinstance(allow_down, bool)
                or allow_down != pack_seq
                or not isinstance(allow_from, int)
                or isinstance(allow_from, bool)
                or allow_from != prev_seq
                or not isinstance(allow_exp_raw, str)
                or not allow_exp_raw.strip()
            ):
                raise SealedPackIntegrityError(
                    f"[1005] Anti-downgrade/replay rejection for pack '{pack_id}': "
                    f"incoming pack_seq={pack_seq} <= installed pack_seq={prev_seq}."
                )
            exp_dt = _parse_utc_iso(allow_exp_raw, field_name="allow_downgrade_expires_at")
            now = now_utc or datetime.datetime.now(datetime.timezone.utc)
            if exp_dt <= now:
                raise SealedPackIntegrityError(
                    f"[1005] Rollback authorization for pack '{pack_id}' expired at {exp_dt.isoformat()}."
                )

    owners_map = existing_sealed_owners or {}
    stamped_nodes: list[dict[str, Any]] = []
    expected_seal_meta = {
        "suite": SUITE_MLDSA87,
        "pack_id": pack_id,
        "publisher_id": publisher_id,
        "key_id": key_id,
        "pack_version": pack_version,
        "pack_seq": pack_seq,
        "manifest_digest": manifest_digest,
    }

    raw_hooks = manifest.get("extension_hooks")
    if raw_hooks is not None and not isinstance(raw_hooks, list):
        raise SealedPackIntegrityError(
            f"[1005] Malformed extension_hooks list in manifest for pack '{pack_id}'."
        )
    extension_hooks: list[str] = []
    for raw_h in (raw_hooks or []):
        try:
            extension_hooks.append(validate_extension_hook_pattern(raw_h))
        except (InvalidParamsError, CapabilityDeniedException) as exc:
            raise SealedPackIntegrityError(
                f"[1005] Invalid extension_hooks pattern '{raw_h}' in pack '{pack_id}': {exc}"
            ) from exc

    for raw_node in all_nodes:
        cp = str(raw_node["class_path"]).strip()
        if cp in owners_map:
            owner_pack = str(owners_map[cp].get("pack_id") or "").strip()
            owner_pub = str(owners_map[cp].get("publisher_id") or "").strip()
            if owner_pack and owner_pack != pack_id:
                raise SealedPackIntegrityError(
                    f"[1005] Node '{cp}' is already owned by sealed pack '{owner_pack}' (foreign pack collision)."
                )
            if owner_pub and owner_pub != publisher_id:
                raise SealedPackIntegrityError(
                    f"[1005] Node '{cp}' is sealed by publisher '{owner_pub}' and cannot be overwritten by '{publisher_id}'."
                )

        raw_kind = str(raw_node.get("kind") or "").strip().lower()
        if raw_kind == "setting":
            if raw_node.get("is_locked") is not False:
                raise SealedPackIntegrityError(
                    f"[1005] Sealed pack setting '{cp}' must have is_locked = false."
                )
        elif raw_node.get("is_locked") is not True:
            raise SealedPackIntegrityError(
                f"[1005] Sealed pack node '{cp}' must have is_locked = true."
            )

        declared_seal = raw_node.get("pack_seal")
        if isinstance(declared_seal, dict):
            if str(declared_seal.get("pack_id") or "").strip() not in ("", pack_id):
                raise SealedPackIntegrityError(f"[1005] Node '{cp}' pack_seal.pack_id disagrees with manifest.")
            if str(declared_seal.get("publisher_id") or "").strip() not in ("", publisher_id):
                raise SealedPackIntegrityError(f"[1005] Node '{cp}' pack_seal.publisher_id disagrees with manifest.")

        expected_node_digest = str(manifest_nodes.get(cp) or "").strip()
        actual_node_digest = compute_node_digest(raw_node, instance_root=instance_root)
        if not expected_node_digest or not hmac.compare_digest(actual_node_digest, expected_node_digest):
            raise SealedPackIntegrityError(
                f"[1005] Sealed pack node digest mismatch on '{cp}'."
            )

        node_copy = copy.deepcopy(raw_node)
        node_copy["is_locked"] = (raw_kind != "setting")
        node_copy["pack_seal"] = dict(expected_seal_meta)
        stamped_nodes.append(node_copy)

    raw_licensing = manifest.get("licensing")
    verified_licensing: Optional[dict[str, Any]] = None
    if raw_licensing is not None:
        try:
            verified_licensing = validate_manifest_licensing(raw_licensing, manifest_node_keys=manifest_cps)
        except InvalidParamsError as exc:
            raise SealedPackIntegrityError(
                f"[1005] Invalid licensing metadata in manifest for pack '{pack_id}': {exc}"
            ) from exc

    return {
        "pack_id": pack_id,
        "publisher_id": publisher_id,
        "key_id": key_id,
        "pack_version": pack_version,
        "pack_seq": pack_seq,
        "manifest_digest": manifest_digest,
        "manifest_sig": ver_res["manifest_sig"],
        "manifest_json": copy.deepcopy(ver_res["manifest"]),
        "node_list": sorted(bundle_cps),
        "extension_hooks": extension_hooks,
        "stamped_nodes": stamped_nodes,
        "ui_assets": verified_assets,
        "asset_digests": verified_asset_digests,
        "licensing": verified_licensing,
    }


# ---------------------------------------------------------------------------
# Commercial Pack Signed Lease Engine (FLK1 / ML-DSA-87 / CTX_LICENSE_V1)
# ---------------------------------------------------------------------------

def _b64url_encode(raw: bytes | bytearray) -> str:
    return base64.urlsafe_b64encode(bytes(raw)).decode("ascii").rstrip("=")


def _b64url_decode(val: str, *, label: str) -> bytes:
    if not isinstance(val, str) or not val or not _B64URL_RE.fullmatch(val):
        raise SealedPackIntegrityError(f"[1005] Malformed base64url segment for '{label}'.")
    pad = "=" * ((4 - len(val) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(val + pad)
    except Exception as exc:
        raise SealedPackIntegrityError(f"[1005] Invalid base64url encoding for '{label}': {exc}") from exc


def _reject_json_float(token: str) -> Any:
    raise InvalidParamsError(f"[1004] Non-integer JSON number '{token}' forbidden in signed license lease.")


def _format_utc_z(dt: datetime.datetime) -> str:
    return dt.astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def mint_license_lease(
    *,
    license_id: str,
    pack_id: str,
    publisher_id: str,
    key_id: str,
    instance_id: str,
    customer: str,
    tier: str,
    expires_at: str,
    lease_valid_until: str,
    grace_days: int,
    private_key_pkcs8_der: bytes,
    seats: Optional[int] = None,
    features: Optional[list[str]] = None,
    issued_at: Optional[str] = None,
) -> dict[str, Any]:
    """Mint an ML-DSA-87 signed FLK1 license lease under CTX_LICENSE_V1 (zero JSON floats)."""
    clean_lid = str(license_id or "").strip()
    clean_pid = str(pack_id or "").strip()
    clean_pub = str(publisher_id or "").strip()
    clean_kid = str(key_id or "").strip()
    clean_inst = str(instance_id or "").strip()
    clean_cust = str(customer or "").strip()
    clean_tier = str(tier or "").strip()
    if not _LICENSE_ID_RE.fullmatch(clean_lid):
        raise InvalidParamsError(f"[1004] Invalid license_id '{clean_lid}'.")
    if not _PACK_ID_RE.fullmatch(clean_pid):
        raise InvalidParamsError(f"[1004] Invalid pack_id '{clean_pid}'.")
    if not _PUBLISHER_ID_RE.fullmatch(clean_pub):
        raise InvalidParamsError(f"[1004] Invalid publisher_id '{clean_pub}'.")
    if not clean_kid:
        raise InvalidParamsError("[1004] key_id must be non-empty.")
    if not _INSTANCE_ID_RE.fullmatch(clean_inst):
        raise InvalidParamsError(f"[1004] Invalid instance_id '{clean_inst}' (expected flk_inst_<24-hex>).")
    if not clean_cust or len(clean_cust) > 160:
        raise InvalidParamsError("[1004] customer must be 1..160 characters.")
    if not clean_tier or len(clean_tier) > 64:
        raise InvalidParamsError("[1004] tier must be 1..64 characters.")
    if isinstance(grace_days, bool) or not isinstance(grace_days, int) or not (0 <= grace_days <= GRACE_DAYS_MAX):
        raise InvalidParamsError(f"[1004] grace_days must be an integer in 0..{GRACE_DAYS_MAX}.")
    if seats is not None and (isinstance(seats, bool) or not isinstance(seats, int) or seats <= 0):
        raise InvalidParamsError("[1004] seats must be a positive integer.")

    issued_dt = (
        _parse_utc_iso(issued_at, field_name="issued_at")
        if issued_at is not None
        else datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    )
    exp_dt = _parse_utc_iso(expires_at, field_name="expires_at")
    lvu_dt = _parse_utc_iso(lease_valid_until, field_name="lease_valid_until")
    if exp_dt <= issued_dt:
        raise InvalidParamsError("[1004] expires_at must be strictly after issued_at.")
    if lvu_dt <= issued_dt:
        raise InvalidParamsError("[1004] lease_valid_until must be strictly after issued_at.")

    payload: dict[str, Any] = {
        "version": 1,
        "suite": SUITE_MLDSA87,
        "license_id": clean_lid,
        "pack_id": clean_pid,
        "publisher_id": clean_pub,
        "key_id": clean_kid,
        "instance_id": clean_inst,
        "customer": clean_cust,
        "tier": clean_tier,
        "issued_at": _format_utc_z(issued_dt),
        "expires_at": _format_utc_z(exp_dt),
        "lease_valid_until": _format_utc_z(lvu_dt),
        "grace_days": int(grace_days),
    }
    if seats is not None:
        payload["seats"] = int(seats)
    if features is not None:
        clean_feats = sorted({str(f).strip() for f in features if str(f or "").strip()})
        payload["features"] = clean_feats

    canon = jcs_canonicalize(payload, allow_floats=False).encode("utf-8")
    prov = get_default_provider()
    sig_bytes = prov.sign_mldsa87(private_key_pkcs8_der, canon, context=CTX_LICENSE_V1)
    token = f"{LEASE_PREFIX}.{_b64url_encode(canon)}.{_b64url_encode(sig_bytes)}"
    return {"lease_token": token, "payload": payload}


def parse_license_lease(lease_token: str) -> tuple[dict[str, Any], bytes, bytes]:
    """Decode and strictly validate wire structure of an FLK1 license lease without trusting it."""
    if not isinstance(lease_token, str):
        raise SealedPackIntegrityError("[1005] License lease must be a string.")
    raw = lease_token.strip()
    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != LEASE_PREFIX:
        raise SealedPackIntegrityError("[1005] Malformed license lease token (expected FLK1.<payload>.<sig>).")
    payload_bytes = _b64url_decode(parts[1], label="lease_payload")
    sig_bytes = _b64url_decode(parts[2], label="lease_sig")
    if len(sig_bytes) != MLDSA87_SIG_BYTES:
        raise SealedPackIntegrityError(
            f"[1005] Invalid ML-DSA-87 signature byte length ({len(sig_bytes)} != {MLDSA87_SIG_BYTES})."
        )
    try:
        payload = json.loads(payload_bytes.decode("utf-8"), parse_float=_reject_json_float)
    except InvalidParamsError as exc:
        raise SealedPackIntegrityError(f"[1005] {exc}") from exc
    except Exception as exc:
        raise SealedPackIntegrityError(f"[1005] Malformed license lease JSON payload: {exc}") from exc
    if not isinstance(payload, dict):
        raise SealedPackIntegrityError("[1005] License lease payload must be a JSON object.")
    re_canon = jcs_canonicalize(payload, allow_floats=False).encode("utf-8")
    if payload_bytes != re_canon:
        raise SealedPackIntegrityError("[1005] License lease payload is not canonical RFC 8785 JCS.")
    return payload, payload_bytes, sig_bytes


def evaluate_lease_entitlement(
    payload: dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> dict[str, Any]:
    """
    Compute exact entitlement state from a verified FLK1 payload:
      - active      : now <= min(expires_at, lease_valid_until)
      - grace_amber : in grace window with > 7 days remaining
      - grace_red   : in grace window with <= 7 days remaining
      - expired     : past min(expires_at, lease_valid_until) + grace_days
    """
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    now = now.astimezone(datetime.timezone.utc)

    exp_dt = _parse_utc_iso(str(payload.get("expires_at") or ""), field_name="expires_at")
    lvu_dt = _parse_utc_iso(str(payload.get("lease_valid_until") or ""), field_name="lease_valid_until")
    raw_grace = payload.get("grace_days")
    if isinstance(raw_grace, bool) or not isinstance(raw_grace, int) or not (0 <= raw_grace <= GRACE_DAYS_MAX):
        raise SealedPackIntegrityError(f"[1005] Invalid license lease grace_days: {raw_grace!r}")
    grace_days = int(raw_grace)
    effective_end = min(exp_dt, lvu_dt)
    grace_ends_at = effective_end + datetime.timedelta(days=grace_days)

    if now <= effective_end:
        rem_secs = max(0.0, (effective_end - now).total_seconds())
        return {
            "state": "active",
            "operational_allowed": True,
            "in_grace": False,
            "effective_end": _format_utc_z(effective_end),
            "grace_ends_at": _format_utc_z(grace_ends_at),
            "grace_days": grace_days,
            "grace_days_left": grace_days,
            "days_until_renewal": int(math.ceil(rem_secs / 86400.0)) if rem_secs > 0 else 0,
            "expires_at": _format_utc_z(exp_dt),
            "lease_valid_until": _format_utc_z(lvu_dt),
        }
    if now <= grace_ends_at:
        rem_secs = max(0.0, (grace_ends_at - now).total_seconds())
        grace_days_left = int(math.ceil(rem_secs / 86400.0)) if rem_secs > 0 else 0
        state = "grace_amber" if rem_secs > (7 * 86400.0) else "grace_red"
        return {
            "state": state,
            "operational_allowed": True,
            "in_grace": True,
            "effective_end": _format_utc_z(effective_end),
            "grace_ends_at": _format_utc_z(grace_ends_at),
            "grace_days": grace_days,
            "grace_days_left": grace_days_left,
            "days_until_renewal": 0,
            "expires_at": _format_utc_z(exp_dt),
            "lease_valid_until": _format_utc_z(lvu_dt),
        }
    return {
        "state": "expired",
        "operational_allowed": False,
        "in_grace": False,
        "effective_end": _format_utc_z(effective_end),
        "grace_ends_at": _format_utc_z(grace_ends_at),
        "grace_days": grace_days,
        "grace_days_left": 0,
        "days_until_renewal": 0,
        "expires_at": _format_utc_z(exp_dt),
        "lease_valid_until": _format_utc_z(lvu_dt),
    }


def verify_license_lease(
    lease_token: str,
    *,
    expected_pack_id: Optional[str] = None,
    expected_publisher_id: Optional[str] = None,
    expected_instance_id: Optional[str] = None,
    trust_file_path: Optional[str | Path] = None,
    include_pinned: Optional[bool] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> dict[str, Any]:
    """
    Verify an FLK1 ML-DSA-87 license lease strictly against a key_usage='license_lease'
    publisher key in the trust store (pinned + local when trust_file_path is None),
    under CTX_LICENSE_V1, checking pack_id, publisher_id, and instance_id bindings.
    """
    payload, payload_bytes, sig_bytes = parse_license_lease(lease_token)
    if payload.get("version") != 1:
        raise SealedPackIntegrityError(f"[1005] Unsupported license lease version: {payload.get('version')!r}")
    if payload.get("suite") != SUITE_MLDSA87:
        raise SealedPackIntegrityError(f"[1005] Unsupported license lease suite: {payload.get('suite')!r}")

    license_id = str(payload.get("license_id") or "").strip()
    pack_id = str(payload.get("pack_id") or "").strip()
    publisher_id = str(payload.get("publisher_id") or "").strip()
    key_id = str(payload.get("key_id") or "").strip()
    instance_id = str(payload.get("instance_id") or "").strip()
    if (
        not _LICENSE_ID_RE.fullmatch(license_id)
        or not _PACK_ID_RE.fullmatch(pack_id)
        or not _PUBLISHER_ID_RE.fullmatch(publisher_id)
        or not key_id
        or not _INSTANCE_ID_RE.fullmatch(instance_id)
    ):
        raise SealedPackIntegrityError("[1005] Malformed license lease identity fields.")

    if expected_pack_id is not None and not hmac.compare_digest(pack_id, str(expected_pack_id).strip()):
        raise CapabilityDeniedException(
            f"[1003] License lease pack_id '{pack_id}' does not match '{expected_pack_id}'."
        )
    if expected_publisher_id is not None and not hmac.compare_digest(publisher_id, str(expected_publisher_id).strip()):
        raise CapabilityDeniedException(
            f"[1003] License lease publisher_id '{publisher_id}' does not match '{expected_publisher_id}'."
        )
    if expected_instance_id is not None and not hmac.compare_digest(instance_id, str(expected_instance_id).strip()):
        raise CapabilityDeniedException(
            f"[1003] License lease instance_id '{instance_id}' does not match this node '{expected_instance_id}'."
        )

    _, _, publishers = load_publisher_trust_store(trust_file_path, include_pinned=include_pinned)
    matched_entry = next(
        (
            p
            for p in publishers
            if isinstance(p, dict)
            and str(p.get("publisher_id") or "").strip() == publisher_id
            and str(p.get("key_id") or "").strip() == key_id
        ),
        None,
    )
    if matched_entry is None:
        raise CapabilityDeniedException(
            f"[1003] Untrusted license publisher/key '{publisher_id}/{key_id}' for pack '{pack_id}'."
        )
    spki_der = validate_publisher_entry(matched_entry, now_utc=now_utc, expected_key_usage="license_lease")
    _enforce_pack_id_scope(matched_entry, pack_id)

    prov = get_default_provider()
    try:
        verified = prov.verify_mldsa87(spki_der, payload_bytes, sig_bytes, context=CTX_LICENSE_V1)
    except PqcCryptoError as exc:
        raise SealedPackIntegrityError(f"[1005] ML-DSA-87 license verify error for '{pack_id}': {exc}") from exc
    if not verified:
        raise SealedPackIntegrityError(f"[1005] Invalid ML-DSA-87 signature on license lease for '{pack_id}'.")

    entitlement = evaluate_lease_entitlement(payload, now_utc=now_utc)
    return {
        "valid": True,
        "payload": payload,
        "publisher": copy.deepcopy(matched_entry),
        "entitlement": entitlement,
    }


def encrypt_license_key(license_key: str, *, pack_id: str, master_key_bytes: bytes) -> str:
    """Encrypt a pack license_key at rest using AES-256-GCM + HKDF-SHA-512 + AAD bound to pack_id."""
    clean_key = str(license_key or "").strip()
    clean_pid = str(pack_id or "").strip()
    if not clean_key:
        raise InvalidParamsError("[1004] Cannot encrypt empty license_key.")
    if not clean_pid:
        raise InvalidParamsError("[1004] pack_id is required for license_key AAD binding.")
    if not master_key_bytes:
        raise InvalidParamsError("[1004] Missing master key bytes for license_key encryption.")
    aad = f"pack_license:{clean_pid}".encode("utf-8")
    aes_key = hkdf_sha512(master_key_bytes, salt=_LICENSE_KEY_HKDF_SALT, info=aad, length=32)
    try:
        nonce = os.urandom(12)
        ct, tag = get_default_provider().aead_encrypt_aes256_gcm(
            aes_key,
            nonce,
            clean_key.encode("utf-8"),
            aad=aad,
        )
        return f"{LICENSE_KEY_ENC_PREFIX}{_b64url_encode(nonce)}.{_b64url_encode(ct)}.{_b64url_encode(tag)}"
    finally:
        for i in range(len(aes_key)):
            aes_key[i] = 0


def decrypt_license_key(encoded: str, *, pack_id: str, master_key_bytes: bytes) -> str:
    """Decrypt a stored AES-256-GCM encrypted license_key verifying tag and pack_id AAD."""
    raw = str(encoded or "").strip()
    clean_pid = str(pack_id or "").strip()
    if not raw.startswith(LICENSE_KEY_ENC_PREFIX):
        raise SealedPackIntegrityError("[1005] Malformed encrypted license_key prefix.")
    parts = raw[len(LICENSE_KEY_ENC_PREFIX):].split(".")
    if len(parts) != 3:
        raise SealedPackIntegrityError("[1005] Malformed encrypted license_key envelope.")
    nonce = _b64url_decode(parts[0], label="license_key_nonce")
    ct = _b64url_decode(parts[1], label="license_key_ct")
    tag = _b64url_decode(parts[2], label="license_key_tag")
    aad = f"pack_license:{clean_pid}".encode("utf-8")
    aes_key = hkdf_sha512(master_key_bytes, salt=_LICENSE_KEY_HKDF_SALT, info=aad, length=32)
    try:
        pt = get_default_provider().aead_decrypt_aes256_gcm(aes_key, nonce, ct, tag, aad=aad)
        return pt.decode("utf-8")
    except PqcVerificationError as exc:
        raise SealedPackIntegrityError(f"[1005] Failed to decrypt license_key for '{clean_pid}': {exc}") from exc
    finally:
        for i in range(len(aes_key)):
            aes_key[i] = 0


def _cmd_keygen(args: argparse.Namespace) -> None:
    prov = get_default_provider()
    priv_der, pub_der = prov.generate_signing_keypair()
    priv_path = save_private_key_file(args.out_priv, priv_der)
    pub_path = Path(args.out_pub)
    pub_path.parent.mkdir(parents=True, exist_ok=True)
    pub_path.write_bytes(pub_der)
    pub_b64_path = Path(str(pub_path) + ".b64")
    pub_b64 = base64.b64encode(pub_der).decode("ascii")
    pub_b64_path.write_text(pub_b64 + "\n", encoding="utf-8")
    print(f"[+] Generated ML-DSA-87 publisher keypair:")
    print(f"    Private PKCS#8 DER (0600): {priv_path}")
    print(f"    Public SPKI DER          : {pub_path}")
    print(f"    Public SPKI base64       : {pub_b64_path}")


def _cmd_seal(args: argparse.Namespace) -> None:
    in_path = Path(args.in_file)
    out_path = Path(args.out_file)
    key_path = Path(args.key_file)
    bundle = json.loads(in_path.read_text(encoding="utf-8"))
    if args.www_dir:
        bundle["ui_assets"] = load_ui_assets_from_dir(args.www_dir)
    priv_der = key_path.read_bytes()
    sealed = seal_bundle(
        bundle,
        pack_id=args.pack_id,
        publisher_id=args.publisher_id,
        key_id=args.key_id,
        pack_version=args.pack_version,
        pack_seq=args.pack_seq,
        private_key_pkcs8_der=priv_der,
        extension_hooks=args.extension_hook or [],
        allow_downgrade_to_seq=args.allow_downgrade_to_seq,
        allow_downgrade_from_seq=args.allow_downgrade_from_seq,
        allow_downgrade_expires_at=args.allow_downgrade_expires_at,
        requires_license=bool(args.requires_license),
        license_server_url=args.license_server_url,
        read_only_workflows=args.read_only_workflow or [],
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(sealed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    m = sealed["pack_manifest"]
    asset_cnt = len(m.get("asset_digests") or {})
    print(
        f"[✓] Sealed pack '{m['pack_id']}' v{m['pack_version']} (seq={m['pack_seq']}, "
        f"nodes={len(m['nodes'])}, ui_assets={asset_cnt}, digest={m['manifest_digest'][:16]}...) -> {out_path}"
    )


def _export_domain_via_uds(domain: str, include_settings: bool, ipc_dir: Optional[str] = None) -> dict[str, Any]:
    import asyncio
    from sdk.ipc.client import UdsClient

    eff_ipc = str(ipc_dir or os.environ.get("FLOCK_IPC_DIR") or "").strip()
    if not eff_ipc:
        raise InvalidParamsError("[1004] FLOCK_IPC_DIR must be set (or pass --ipc-dir) to run 'fos pack export'.")
    wf_sock = os.path.join(eff_ipc, "workflow.sock")

    async def _call() -> dict[str, Any]:
        cli = UdsClient(wf_sock, timeout=60.0)
        try:
            res = await cli.call(
                "trigger_run",
                {
                    "tag_or_id": "system.package.export_bundle",
                    "context": {
                        "scope_mode": "domains",
                        "domains": [domain],
                        "include_settings": bool(include_settings),
                    },
                    "caller": "uds",
                    "principal_id": "principal_operator",
                    "sync": True,
                },
            )
        finally:
            await cli.close()
        if not isinstance(res, dict) or res.get("status") != "ok":
            raise RuntimeError(f"system.package.export_bundle UDS call failed: {res}")
        data = res.get("data", res)
        if not isinstance(data, dict) or data.get("status") != "completed":
            raise RuntimeError(f"system.package.export_bundle failed: {(data or {}).get('error') or data}")
        out = (data.get("output") or {}).get("result")
        if isinstance(out, str):
            out = json.loads(out)
        if not isinstance(out, dict):
            raise RuntimeError(f"Unexpected export_bundle output: {out!r}")
        bundle = out.get("bundle") if isinstance(out.get("bundle"), dict) else out
        return bundle

    return asyncio.run(_call())


def _strip_bundle_seal_metadata(bundle: dict[str, Any]) -> dict[str, Any]:
    cleaned = copy.deepcopy(bundle)
    cleaned.pop("pack_manifest", None)
    cleaned.pop("pack_manifests", None)
    for sec in BUNDLE_NODE_SECTIONS:
        arr = cleaned.get(sec)
        if not isinstance(arr, list):
            continue
        for node in arr:
            if isinstance(node, dict):
                node.pop("pack_seal", None)
    return cleaned


def _export_sealed_domain_via_db(domain: str, include_settings: bool, ipc_dir: Optional[str] = None) -> dict[str, Any]:
    """Fallback read-only export for an already-installed sealed domain (used only by './fos pack export')."""
    import asyncio
    from sdk.ipc.client import UdsClient

    eff_ipc = str(ipc_dir or os.environ.get("FLOCK_IPC_DIR") or "").strip()
    if not eff_ipc:
        raise InvalidParamsError("[1004] FLOCK_IPC_DIR must be set (or pass --ipc-dir) to run 'fos pack export'.")
    db_sock = os.path.join(eff_ipc, "database.sock")

    sql = """
    WITH params AS (
        SELECT
            $1::text AS dom,
            ($2::boolean) AS inc_settings,
            (SELECT class_path FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1) AS inst_root
    ),
    dom_nodes AS (
        SELECT
            c.class_path,
            CASE WHEN c.parent_class_path = p.inst_root THEN '$INSTANCE' ELSE c.parent_class_path END AS parent_class_path,
            c.node_id, c.kind, c.domain, c.tier, c.title, c.description, c.owner_principal_id,
            c.enabled, c.is_locked,
            CASE WHEN c.kind = 'workflow' THEN to_jsonb(c.allowed_surfaces) ELSE '[]'::jsonb END AS allowed_surfaces,
            c.input_schema, c.output_schema, c.data, c.pack_seal,
            COALESCE(array_length(string_to_array(c.class_path, '.'), 1), 1) AS path_depth,
            CASE c.kind
                WHEN 'domain' THEN 1 WHEN 'class' THEN 2 WHEN 'substrate' THEN 3
                WHEN 'surface' THEN 4 WHEN 'portal' THEN 5 WHEN 'worker' THEN 6
                WHEN 'report' THEN 8 ELSE 7
            END AS kind_rank
        FROM public.catalog_nodes c
        CROSS JOIN params p
        WHERE c.domain = p.dom
          AND c.kind <> 'setting'
          AND public.fn_is_managed_catalog_node(c.class_path, c.kind, c.tier, c.parent_class_path)
    ),
    dom_settings AS (
        SELECT
            c.class_path,
            CASE WHEN c.parent_class_path = p.inst_root THEN '$INSTANCE' ELSE c.parent_class_path END AS parent_class_path,
            c.node_id, c.kind, c.domain, c.tier, c.title, c.description, c.owner_principal_id,
            c.enabled, c.is_locked, c.input_schema, c.output_schema, c.data, c.pack_seal
        FROM public.catalog_nodes c
        CROSS JOIN params p
        WHERE p.inc_settings
          AND c.domain = p.dom
          AND c.kind = 'setting'
    ),
    nodes_agg AS (
        SELECT COALESCE(jsonb_agg(jsonb_build_object(
            'class_path', n.class_path, 'parent_class_path', n.parent_class_path, 'node_id', n.node_id,
            'kind', n.kind, 'domain', n.domain, 'tier', n.tier, 'title', n.title, 'description', n.description,
            'owner_principal_id', n.owner_principal_id, 'enabled', n.enabled, 'is_locked', n.is_locked,
            'allowed_surfaces', n.allowed_surfaces, 'input_schema', n.input_schema,
            'output_schema', n.output_schema, 'data', n.data
        ) || CASE WHEN n.pack_seal IS NOT NULL THEN jsonb_build_object('pack_seal', n.pack_seal) ELSE '{}'::jsonb END
        ORDER BY n.kind_rank ASC, n.path_depth ASC, n.class_path ASC), '[]'::jsonb) AS nodes_json
        FROM dom_nodes n
    ),
    settings_agg AS (
        SELECT COALESCE(jsonb_agg(jsonb_build_object(
            'class_path', s.class_path, 'parent_class_path', s.parent_class_path, 'node_id', s.node_id,
            'kind', s.kind, 'domain', s.domain, 'tier', s.tier, 'title', s.title, 'description', s.description,
            'owner_principal_id', s.owner_principal_id, 'enabled', s.enabled, 'is_locked', s.is_locked,
            'input_schema', s.input_schema, 'output_schema', s.output_schema, 'data', s.data
        ) || CASE WHEN s.pack_seal IS NOT NULL THEN jsonb_build_object('pack_seal', s.pack_seal) ELSE '{}'::jsonb END
        ORDER BY s.class_path ASC), '[]'::jsonb) AS settings_json
        FROM dom_settings s
    ),
    pack_ids AS (
        SELECT DISTINCT pack_seal->>'pack_id' AS pack_id FROM dom_nodes WHERE pack_seal IS NOT NULL
        UNION
        SELECT DISTINCT pi.pack_id
        FROM public.pack_installs pi, params p
        WHERE EXISTS (
            SELECT 1 FROM public.catalog_nodes cn
            WHERE cn.domain = p.dom AND jsonb_exists(pi.node_list, cn.class_path)
        )
    ),
    manifests_agg AS (
        SELECT
            COALESCE(jsonb_object_agg(pi.pack_id, pi.manifest_json ORDER BY pi.pack_id), '{}'::jsonb) AS manifests_map,
            COUNT(*)::int AS manifest_count,
            (array_agg(pi.manifest_json ORDER BY pi.pack_id))[1] AS first_manifest
        FROM public.pack_installs pi
        JOIN pack_ids pids ON pids.pack_id = pi.pack_id
    ),
    assets_agg AS (
        SELECT
            COALESCE(jsonb_object_agg(a.filename, a.content ORDER BY a.filename), '{}'::jsonb) AS assets_map,
            COUNT(*)::int AS asset_count
        FROM public.pack_ui_assets a
        CROSS JOIN params p
        WHERE a.domain = p.dom
           OR a.pack_id = p.dom
           OR a.pack_id IN (SELECT pack_id FROM pack_ids)
    )
    SELECT (
        jsonb_build_object(
            'bundle_version', '2.0',
            'scope_mode', 'domains',
            'domains', jsonb_build_array(p.dom),
            'include_settings', p.inc_settings,
            'counts', jsonb_build_object(
                'nodes', jsonb_array_length(na.nodes_json),
                'settings', jsonb_array_length(sa.settings_json),
                'modes', 0, 'workpools', 0, 'engines', 0, 'profiles', 0,
                'seed_skills', 0, 'auth_providers', 0
            ) || CASE WHEN aa.asset_count > 0 THEN jsonb_build_object('ui_assets', aa.asset_count) ELSE '{}'::jsonb END,
            'nodes', na.nodes_json,
            'settings', sa.settings_json,
            'modes', '[]'::jsonb,
            'workpools', '[]'::jsonb,
            'engines', '[]'::jsonb,
            'profiles', '[]'::jsonb,
            'seed_skills', '[]'::jsonb,
            'auth_providers', '[]'::jsonb
        )
        || CASE WHEN aa.asset_count > 0 THEN jsonb_build_object('ui_assets', aa.assets_map) ELSE '{}'::jsonb END
        || CASE
            WHEN ma.manifest_count = 1 THEN jsonb_build_object('pack_manifest', ma.first_manifest, 'pack_manifests', ma.manifests_map)
            WHEN ma.manifest_count > 1 THEN jsonb_build_object('pack_manifests', ma.manifests_map)
            ELSE '{}'::jsonb
        END
    ) AS bundle
    FROM params p
    CROSS JOIN nodes_agg na
    CROSS JOIN settings_agg sa
    CROSS JOIN manifests_agg ma
    CROSS JOIN assets_agg aa;
    """

    async def _call() -> dict[str, Any]:
        cli = UdsClient(db_sock, timeout=30.0)
        try:
            res = await cli.call("query", {"query": sql, "params": [domain, bool(include_settings)]})
        finally:
            await cli.close()
        if not isinstance(res, dict) or res.get("status") == "error":
            raise RuntimeError(f"database.sock query failed exporting sealed domain '{domain}': {res}")
        rows = res.get("data") or []
        if not rows:
            return {}
        b = rows[0].get("bundle")
        if isinstance(b, str):
            b = json.loads(b)
        return b if isinstance(b, dict) else {}

    return asyncio.run(_call())


def _cmd_export(args: argparse.Namespace) -> None:
    clean_dom = str(args.domain or "").strip().lower()
    if not _DOMAIN_SLUG_RE.fullmatch(clean_dom):
        raise InvalidParamsError(f"[1004] Invalid domain slug '{clean_dom}'.")
    if clean_dom in CORE_14_DOMAINS:
        raise SealedPackIntegrityError(
            f"[1005] Refusing to export Core-14 domain '{clean_dom}' via 'fos pack export' (use './fos release')."
        )

    bundle = _export_domain_via_uds(clean_dom, include_settings=(not args.no_settings), ipc_dir=args.ipc_dir)
    all_nodes = extract_bundle_nodes(bundle)
    if not all_nodes:
        # Already-installed sealed packs are intentionally excluded from system.package.export_bundle;
        # read them cleanly here for Q3=A backup/re-export or re-sealing.
        sealed_bundle = _export_sealed_domain_via_db(clean_dom, include_settings=(not args.no_settings), ipc_dir=args.ipc_dir)
        sealed_nodes = extract_bundle_nodes(sealed_bundle) if sealed_bundle else []
        if sealed_nodes:
            bundle = sealed_bundle
            all_nodes = sealed_nodes
    if not all_nodes:
        raise InvalidParamsError(f"[1004] Domain '{clean_dom}' exported zero catalog nodes.")

    if args.www_dir:
        assets = load_ui_assets_from_dir(args.www_dir)
        bundle["ui_assets"] = assets
        if isinstance(bundle.get("counts"), dict):
            bundle["counts"]["ui_assets"] = len(assets)

    if args.seal:
        missing = [
            flag
            for flag, val in (
                ("--key", args.key_file),
                ("--pack-id", args.pack_id),
                ("--publisher-id", args.publisher_id),
                ("--key-id", args.key_id),
                ("--pack-version", args.pack_version),
                ("--pack-seq", args.pack_seq),
            )
            if val is None or (isinstance(val, str) and not val.strip())
        ]
        if missing:
            raise InvalidParamsError(
                f"[1004] --seal requires explicit flags (zero-default policy): {', '.join(missing)}"
            )
        bundle = _strip_bundle_seal_metadata(bundle)
        jcs_canonicalize(bundle, allow_floats=False)
        priv_der = Path(args.key_file).read_bytes()
        bundle = seal_bundle(
            bundle,
            pack_id=args.pack_id,
            publisher_id=args.publisher_id,
            key_id=args.key_id,
            pack_version=args.pack_version,
            pack_seq=int(args.pack_seq),
            private_key_pkcs8_der=priv_der,
            extension_hooks=args.extension_hook or [],
            allow_downgrade_to_seq=args.allow_downgrade_to_seq,
            allow_downgrade_from_seq=args.allow_downgrade_from_seq,
            allow_downgrade_expires_at=args.allow_downgrade_expires_at,
            requires_license=bool(args.requires_license),
            license_server_url=args.license_server_url,
            read_only_workflows=args.read_only_workflow or [],
        )

    out_path = Path(args.out_file)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    asset_cnt = len(bundle.get("ui_assets") or {})
    sealed_flag = "sealed" if isinstance(bundle.get("pack_manifest"), dict) else "unsealed"
    print(
        f"[✓] Exported {sealed_flag} domain '{clean_dom}' "
        f"(nodes={len(bundle.get('nodes') or [])}, settings={len(bundle.get('settings') or [])}, "
        f"ui_assets={asset_cnt}) -> {out_path}"
    )


def _cmd_verify(args: argparse.Namespace) -> None:
    bundle = json.loads(Path(args.in_file).read_text(encoding="utf-8"))
    res = verify_sealed_bundle(
        bundle,
        trust_file_path=args.trust_file,
        use_cache=False,
    )
    print(
        f"[✓] Verified sealed pack '{res['pack_id']}' v{res['pack_version']} "
        f"(publisher={res['publisher_id']}/{res['key_id']}, seq={res['pack_seq']}, "
        f"nodes={len(res['node_list'])})"
    )


def _cmd_trust_list(args: argparse.Namespace) -> None:
    info = inspect_publisher_trust_store(trust_file_path=args.trust_file)
    if args.json_out:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return
    print(f"Trust store: {info['trust_path']} (sha256={info['trust_sha256'][:16]}..., active={info['active_count']}/{info['publisher_count']})")
    if not info["publishers"]:
        print("  (no trusted publishers configured)")
        return
    for item in info["publishers"]:
        prefixes = ", ".join(item["allowed_prefixes"]) or "-"
        fp = item["spki_fingerprint"] or "invalid"
        print(
            f"  - {item['publisher_id']}/{item['key_id']} "
            f"[{item['status']}] usage={item['key_usage']} src={item['source']} "
            f"prefixes=[{prefixes}] not_after={item['not_after']} fp={fp}"
        )


def _cmd_trust_add(args: argparse.Namespace) -> None:
    pub_id = str(args.publisher_id or "").strip()
    key_id = str(args.key_id or "").strip()
    key_usage = str(args.key_usage or "pack_seal").strip()
    if not _PUBLISHER_ID_RE.fullmatch(pub_id):
        raise InvalidParamsError(f"[1004] Invalid publisher_id '{pub_id}'.")
    if not key_id:
        raise InvalidParamsError("[1004] Non-empty --key-id is required.")
    if key_usage not in VALID_KEY_USAGES:
        raise InvalidParamsError(f"[1004] Invalid --key-usage '{key_usage}' (expected one of {sorted(VALID_KEY_USAGES)}).")
    prefixes = [str(p or "").strip() for p in (args.prefix or []) if str(p or "").strip()]
    if not prefixes:
        raise InvalidParamsError("[1004] At least one --prefix is required.")
    spki_b64 = _read_spki_b64_from_file(Path(args.pub_file))
    entry = {
        "publisher_id": pub_id,
        "key_id": key_id,
        "suite": SUITE_MLDSA87,
        "key_usage": key_usage,
        "public_key_spki_b64": spki_b64,
        "allowed_prefixes": prefixes,
        "not_after": str(args.not_after or "").strip(),
        "revoked": False,
    }
    spki_der = validate_publisher_entry(entry)
    trust_path = resolve_pack_publishers_path(args.trust_file)
    if trust_path.is_file():
        _, _, existing_entries = load_publisher_trust_store(trust_path, include_pinned=False)
        publishers = list(existing_entries)
    else:
        publishers = []
    for cur in publishers:
        if isinstance(cur, dict) and str(cur.get("publisher_id") or "").strip() == pub_id and str(cur.get("key_id") or "").strip() == key_id:
            raise InvalidParamsError(f"[1004] Publisher key '{pub_id}/{key_id}' already exists in trust store.")
    publishers.append(entry)
    new_sha = _write_trust_store_in_place(trust_path, {"publishers": publishers})
    fp, _ = _format_spki_fingerprint(spki_der)
    clear_manifest_verify_cache()
    print(f"[✓] Trusted publisher '{pub_id}/{key_id}' (usage={key_usage}, prefixes={prefixes}, fp={fp}, store_sha={new_sha[:16]}...) -> {trust_path}")


def _cmd_trust_revoke(args: argparse.Namespace) -> None:
    pub_id = str(args.publisher_id or "").strip()
    key_id = str(args.key_id or "").strip()
    if not pub_id or not key_id:
        raise InvalidParamsError("[1004] Both --publisher-id and --key-id are required.")
    trust_path, _, existing_entries = load_publisher_trust_store(args.trust_file, include_pinned=False)
    publishers = [copy.deepcopy(x) for x in existing_entries]
    found = False
    for cur in publishers:
        if isinstance(cur, dict) and str(cur.get("publisher_id") or "").strip() == pub_id and str(cur.get("key_id") or "").strip() == key_id:
            cur["revoked"] = True
            found = True
            break
    if not found and args.trust_file is None and PINNED_PUBLISHERS_PATH.is_file():
        pinned_parsed = json.loads(PINNED_PUBLISHERS_PATH.read_text(encoding="utf-8"))
        for p_cur in (pinned_parsed.get("publishers") or []):
            if isinstance(p_cur, dict) and str(p_cur.get("publisher_id") or "").strip() == pub_id and str(p_cur.get("key_id") or "").strip() == key_id:
                tomb = copy.deepcopy(p_cur)
                tomb["revoked"] = True
                publishers.append(tomb)
                found = True
                break
    if not found:
        raise InvalidParamsError(f"[1004] Publisher key '{pub_id}/{key_id}' not found in trust store '{trust_path}'.")
    new_sha = _write_trust_store_in_place(trust_path, {"publishers": publishers})
    clear_manifest_verify_cache()
    print(f"[✓] Revoked publisher key '{pub_id}/{key_id}' (store_sha={new_sha[:16]}...) -> {trust_path}")


def cli_main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="fos pack", description="FlockV Commercial Pack Sealing & Verification CLI")
    sub = parser.add_subparsers(dest="pack_cmd", required=True)

    p_kg = sub.add_parser("keygen", help="Generate ML-DSA-87 publisher signing keypair (PKCS#8 DER 0600 + SPKI DER)")
    p_kg.add_argument("--out-priv", required=True, help="Output private PKCS#8 DER path")
    p_kg.add_argument("--out-pub", required=True, help="Output public SPKI DER path")

    p_seal = sub.add_parser("seal", help="Sign and seal an exported domain bundle with ML-DSA-87")
    p_seal.add_argument("--in", dest="in_file", required=True, help="Input bundle JSON file")
    p_seal.add_argument("--out", dest="out_file", required=True, help="Output sealed bundle JSON file")
    p_seal.add_argument("--pack-id", required=True, help="Pack identifier (e.g. acme.billing)")
    p_seal.add_argument("--publisher-id", required=True, help="Publisher identifier matching pack_publishers.json")
    p_seal.add_argument("--key-id", required=True, help="Publisher key_id matching pack_publishers.json")
    p_seal.add_argument("--pack-version", required=True, help="Semver pack version string")
    p_seal.add_argument("--pack-seq", required=True, type=int, help="Monotonic positive integer pack sequence")
    p_seal.add_argument("--key", dest="key_file", required=True, help="Publisher ML-DSA-87 private PKCS#8 DER key file")
    p_seal.add_argument("--www-dir", dest="www_dir", default=None, help="Optional flat directory of .js/.css/.svg UI assets to embed and sign")
    p_seal.add_argument("--extension-hook", action="append", default=[], help="Allowlisted external callee class_path (repeatable)")
    p_seal.add_argument("--allow-downgrade-to-seq", type=int, default=None, help="Signed explicit rollback authorization target seq")
    p_seal.add_argument("--allow-downgrade-from-seq", type=int, default=None, help="Signed explicit rollback authorization installed source seq")
    p_seal.add_argument("--allow-downgrade-expires-at", default=None, help="Signed explicit rollback authorization UTC ISO expiration")
    p_seal.add_argument("--requires-license", action="store_true", help="Mark pack as requiring an ML-DSA-87 FLK1 license lease")
    p_seal.add_argument("--license-server-url", default=None, help="Optional HTTPS license server URL (requires --requires-license)")
    p_seal.add_argument("--read-only-workflow", action="append", default=[], help="Workflow class_path exempted when license is expired (repeatable)")

    p_exp = sub.add_parser("export", help="Export a non-Core domain bundle (with optional UI asset embedding & ML-DSA-87 sealing)")
    p_exp.add_argument("--domain", required=True, help="Non-Core domain slug to export")
    p_exp.add_argument("--out", dest="out_file", required=True, help="Output bundle JSON file")
    p_exp.add_argument("--www-dir", dest="www_dir", default=None, help="Optional flat directory of .js/.css/.svg UI assets to embed")
    p_exp.add_argument("--no-settings", action="store_true", help="Exclude domain settings from exported bundle")
    p_exp.add_argument("--ipc-dir", dest="ipc_dir", default=None, help="Override FLOCK_IPC_DIR containing workflow.sock")
    p_exp.add_argument("--seal", action="store_true", help="Strip prior seal metadata and sign exported bundle with ML-DSA-87")
    p_exp.add_argument("--key", dest="key_file", default=None, help="Publisher ML-DSA-87 private PKCS#8 DER key file (with --seal)")
    p_exp.add_argument("--pack-id", default=None, help="Pack identifier (required with --seal)")
    p_exp.add_argument("--publisher-id", default=None, help="Publisher identifier (required with --seal)")
    p_exp.add_argument("--key-id", default=None, help="Publisher key_id (required with --seal)")
    p_exp.add_argument("--pack-version", default=None, help="Semver pack version string (required with --seal)")
    p_exp.add_argument("--pack-seq", type=int, default=None, help="Monotonic positive integer pack sequence (required with --seal)")
    p_exp.add_argument("--extension-hook", action="append", default=[], help="Allowlisted external callee class_path (repeatable)")
    p_exp.add_argument("--allow-downgrade-to-seq", type=int, default=None, help="Signed explicit rollback authorization target seq")
    p_exp.add_argument("--allow-downgrade-from-seq", type=int, default=None, help="Signed explicit rollback authorization installed source seq")
    p_exp.add_argument("--allow-downgrade-expires-at", default=None, help="Signed explicit rollback authorization UTC ISO expiration")
    p_exp.add_argument("--requires-license", action="store_true", help="Mark sealed pack as requiring an ML-DSA-87 FLK1 license lease")
    p_exp.add_argument("--license-server-url", default=None, help="Optional HTTPS license server URL (requires --requires-license)")
    p_exp.add_argument("--read-only-workflow", action="append", default=[], help="Workflow class_path exempted when license is expired (repeatable)")

    p_ver = sub.add_parser("verify", help="Verify a sealed bundle against pack_publishers.json")
    p_ver.add_argument("--in", dest="in_file", required=True, help="Input sealed bundle JSON file")
    p_ver.add_argument("--trust-file", default=None, help="Override path to pack_publishers.json")

    p_trust = sub.add_parser("trust", help="Inspect or manage host-side publisher trust store (in-place 0600)")
    trust_sub = p_trust.add_subparsers(dest="trust_cmd", required=True)

    p_tlist = trust_sub.add_parser("list", help="List trusted publisher entries and SPKI fingerprints")
    p_tlist.add_argument("--trust-file", default=None, help="Override path to pack_publishers.json")
    p_tlist.add_argument("--json", dest="json_out", action="store_true", help="Emit JSON output")

    p_tadd = trust_sub.add_parser("add", help="Add an ML-DSA-87 publisher public key (in-place write)")
    p_tadd.add_argument("--publisher-id", required=True, help="Publisher identifier")
    p_tadd.add_argument("--key-id", required=True, help="Publisher key identifier")
    p_tadd.add_argument("--pub-file", required=True, help="Path to ML-DSA-87 SPKI DER or .b64 public key")
    p_tadd.add_argument("--prefix", action="append", required=True, help="Allowed dot-terminated namespace prefix (repeatable)")
    p_tadd.add_argument("--not-after", required=True, help="UTC ISO expiration timestamp (e.g. 2028-01-01T00:00:00Z)")
    p_tadd.add_argument("--key-usage", choices=sorted(VALID_KEY_USAGES), default="pack_seal", help="Key usage scope (pack_seal or license_lease)")
    p_tadd.add_argument("--trust-file", default=None, help="Override path to pack_publishers.json")

    p_trev = trust_sub.add_parser("revoke", help="Revoke a trusted publisher key (in-place write)")
    p_trev.add_argument("--publisher-id", required=True, help="Publisher identifier")
    p_trev.add_argument("--key-id", required=True, help="Publisher key identifier")
    p_trev.add_argument("--trust-file", default=None, help="Override path to pack_publishers.json")

    args = parser.parse_args(argv)
    if args.pack_cmd == "keygen":
        _cmd_keygen(args)
    elif args.pack_cmd == "seal":
        _cmd_seal(args)
    elif args.pack_cmd == "export":
        _cmd_export(args)
    elif args.pack_cmd == "verify":
        _cmd_verify(args)
    elif args.pack_cmd == "trust":
        if args.trust_cmd == "list":
            _cmd_trust_list(args)
        elif args.trust_cmd == "add":
            _cmd_trust_add(args)
        elif args.trust_cmd == "revoke":
            _cmd_trust_revoke(args)


def _read_lease_arg(raw: str) -> str:
    val = str(raw or "").strip()
    if not val:
        raise InvalidParamsError("[1004] Empty --lease value.")
    if val.startswith("@"):
        return Path(val[1:]).read_text(encoding="utf-8").strip()
    if not val.startswith(f"{LEASE_PREFIX}.") and Path(val).is_file():
        return Path(val).read_text(encoding="utf-8").strip()
    return val


def _append_ledger_entry(ledger_path: Path, entry: dict[str, Any]) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(ledger_path), os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def _cmd_license_mint(args: argparse.Namespace) -> None:
    now_dt = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    if bool(args.expires_at) == bool(args.expires_days is not None):
        raise InvalidParamsError("[1004] Specify exactly one of --expires-days or --expires-at.")
    if args.expires_at:
        exp_dt = _parse_utc_iso(args.expires_at, field_name="expires_at")
    else:
        if args.expires_days <= 0:
            raise InvalidParamsError("[1004] --expires-days must be a positive integer.")
        exp_dt = now_dt + datetime.timedelta(days=int(args.expires_days))
    if args.lease_valid_until:
        lvu_dt = _parse_utc_iso(args.lease_valid_until, field_name="lease_valid_until")
    elif args.lease_days is not None:
        if args.lease_days <= 0 or args.lease_days > LEASE_DAYS_MAX:
            raise InvalidParamsError(f"[1004] --lease-days must be in 1..{LEASE_DAYS_MAX}.")
        lvu_dt = min(exp_dt, now_dt + datetime.timedelta(days=int(args.lease_days)))
    else:
        lvu_dt = exp_dt
    lid = (args.license_id or "").strip() or f"lic_{secrets.token_hex(8)}"
    priv_der = Path(args.key_file).read_bytes()
    res = mint_license_lease(
        license_id=lid,
        pack_id=args.pack_id,
        publisher_id=args.publisher_id,
        key_id=args.key_id,
        instance_id=args.instance_id,
        customer=args.customer,
        tier=args.tier,
        expires_at=_format_utc_z(exp_dt),
        lease_valid_until=_format_utc_z(lvu_dt),
        grace_days=int(args.grace_days),
        private_key_pkcs8_der=priv_der,
        seats=args.seats,
        features=args.feature if args.feature else None,
        issued_at=_format_utc_z(now_dt),
    )
    token = res["lease_token"]
    payload = res["payload"]
    if args.out_file:
        out_p = Path(args.out_file)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(token + "\n", encoding="utf-8")
    if args.ledger_file:
        _append_ledger_entry(
            Path(args.ledger_file),
            {
                "license_id": payload["license_id"],
                "pack_id": payload["pack_id"],
                "publisher_id": payload["publisher_id"],
                "key_id": payload["key_id"],
                "instance_id": payload["instance_id"],
                "customer": payload["customer"],
                "tier": payload["tier"],
                "issued_at": payload["issued_at"],
                "expires_at": payload["expires_at"],
                "lease_valid_until": payload["lease_valid_until"],
                "grace_days": payload["grace_days"],
                "seats": payload.get("seats"),
                "features": payload.get("features"),
                "lease_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            },
        )
    if args.json_out:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(token)


def _cmd_license_verify(args: argparse.Namespace) -> None:
    token = _read_lease_arg(args.lease)
    res = verify_license_lease(
        token,
        expected_pack_id=args.pack_id,
        expected_publisher_id=args.publisher_id,
        expected_instance_id=args.instance_id,
        trust_file_path=args.trust_file,
    )
    if args.json_out:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return
    p = res["payload"]
    ent = res["entitlement"]
    print(
        f"[✓] Verified license '{p['license_id']}' pack={p['pack_id']} customer='{p['customer']}' "
        f"tier={p['tier']} state={ent['state']} effective_end={ent['effective_end']} "
        f"grace_ends_at={ent['grace_ends_at']} instance={p['instance_id']}"
    )


def _cmd_license_inspect(args: argparse.Namespace) -> None:
    token = _read_lease_arg(args.lease)
    payload, _, _ = parse_license_lease(token)
    ent = evaluate_lease_entitlement(payload)
    out = {"payload": payload, "entitlement": ent}
    if args.json_out:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return
    print(
        f"License '{payload.get('license_id')}' (UNVERIFIED inspect): pack={payload.get('pack_id')} "
        f"pub={payload.get('publisher_id')}/{payload.get('key_id')} customer='{payload.get('customer')}' "
        f"tier={payload.get('tier')} instance={payload.get('instance_id')} state={ent['state']} "
        f"expires_at={ent['expires_at']} lease_valid_until={ent['lease_valid_until']} grace_days={ent['grace_days']}"
    )


def _parse_expiring_days(raw: str) -> int:
    s = str(raw or "").strip().lower()
    m = re.fullmatch(r"(\d+)d", s)
    if not m:
        raise InvalidParamsError(f"[1004] Invalid --expiring value '{raw}' (expected e.g. '30d').")
    return int(m.group(1))


def _cmd_license_list(args: argparse.Namespace) -> None:
    ledger_path = Path(args.ledger_file)
    if not ledger_path.is_file():
        if args.json_out:
            print(json.dumps({"ledger": str(ledger_path), "count": 0, "licenses": []}, indent=2))
        else:
            print(f"Ledger: {ledger_path} (no licenses recorded)")
        return
    now = datetime.datetime.now(datetime.timezone.utc)
    max_exp_days = _parse_expiring_days(args.expiring) if args.expiring else None
    rows: list[dict[str, Any]] = []
    for raw_line in ledger_path.read_text(encoding="utf-8").splitlines():
        s = raw_line.strip()
        if not s:
            continue
        rec = json.loads(s)
        if not isinstance(rec, dict):
            continue
        if args.pack and str(rec.get("pack_id") or "") != str(args.pack).strip():
            continue
        if args.customer and str(args.customer).strip().lower() not in str(rec.get("customer") or "").lower():
            continue
        ent = evaluate_lease_entitlement(rec, now_utc=now)
        if not args.all_rows and ent["state"] == "expired" and max_exp_days is None:
            continue
        if max_exp_days is not None:
            eff_dt = _parse_utc_iso(ent["effective_end"], field_name="effective_end")
            rem_days = (eff_dt - now).total_seconds() / 86400.0
            if rem_days > max_exp_days:
                continue
        rec_out = dict(rec)
        rec_out["state"] = ent["state"]
        rec_out["effective_end"] = ent["effective_end"]
        rec_out["grace_ends_at"] = ent["grace_ends_at"]
        rows.append(rec_out)
    if args.json_out:
        print(json.dumps({"ledger": str(ledger_path), "count": len(rows), "licenses": rows}, indent=2, ensure_ascii=False))
        return
    print(f"Ledger: {ledger_path} ({len(rows)} matching)")
    for r in rows:
        print(
            f"  - {r.get('license_id')} [{r.get('state')}] pack={r.get('pack_id')} "
            f"customer='{r.get('customer')}' tier={r.get('tier')} inst={r.get('instance_id')} "
            f"exp={r.get('expires_at')} lease_end={r.get('lease_valid_until')}"
        )


def license_cli_main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="fos license", description="FlockV Commercial Pack Licensing CLI (FLK1 / ML-DSA-87)")
    sub = parser.add_subparsers(dest="lic_cmd", required=True)

    p_mint = sub.add_parser("mint", help="Mint an ML-DSA-87 signed FLK1 license lease")
    p_mint.add_argument("--license-id", default=None, help="Optional license_id (auto-generated if omitted)")
    p_mint.add_argument("--pack-id", required=True, help="Pack identifier")
    p_mint.add_argument("--publisher-id", required=True, help="Publisher identifier")
    p_mint.add_argument("--key-id", required=True, help="License signing key_id (key_usage=license_lease)")
    p_mint.add_argument("--instance-id", required=True, help="Target node instance_id (flk_inst_<24-hex>)")
    p_mint.add_argument("--customer", required=True, help="Customer name or org")
    p_mint.add_argument("--tier", required=True, help="License tier (e.g. standard, enterprise, trial)")
    p_mint.add_argument("--expires-days", type=int, default=None, help="Subscription duration in days from now")
    p_mint.add_argument("--expires-at", default=None, help="UTC ISO subscription expiry timestamp")
    p_mint.add_argument("--lease-days", type=int, default=None, help="Lease refresh window in days (capped by expires_at)")
    p_mint.add_argument("--lease-valid-until", default=None, help="UTC ISO lease validity timestamp")
    p_mint.add_argument("--grace-days", type=int, default=14, help="Grace window days after effective end (0..90)")
    p_mint.add_argument("--seats", type=int, default=None, help="Optional seat limit")
    p_mint.add_argument("--feature", action="append", default=[], help="Optional feature flag (repeatable)")
    p_mint.add_argument("--key", dest="key_file", required=True, help="License-signing ML-DSA-87 private PKCS#8 DER file")
    p_mint.add_argument("--ledger", dest="ledger_file", default=None, help="Optional append-only JSONL ledger path (0600)")
    p_mint.add_argument("--out", dest="out_file", default=None, help="Optional output file for FLK1 token")
    p_mint.add_argument("--json", dest="json_out", action="store_true", help="Emit JSON output")

    p_ver = sub.add_parser("verify", help="Verify an FLK1 lease token against trusted license_lease keys")
    p_ver.add_argument("--lease", required=True, help="FLK1 token string or @path/file path")
    p_ver.add_argument("--pack-id", default=None, help="Expected pack_id binding")
    p_ver.add_argument("--publisher-id", default=None, help="Expected publisher_id binding")
    p_ver.add_argument("--instance-id", default=None, help="Expected node instance_id binding")
    p_ver.add_argument("--trust-file", default=None, help="Override path to pack_publishers.json")
    p_ver.add_argument("--json", dest="json_out", action="store_true", help="Emit JSON output")

    p_ins = sub.add_parser("inspect", help="Decode an FLK1 lease payload without verifying signature")
    p_ins.add_argument("--lease", required=True, help="FLK1 token string or @path/file path")
    p_ins.add_argument("--json", dest="json_out", action="store_true", help="Emit JSON output")

    p_ls = sub.add_parser("list", help="List issued licenses from an append-only JSONL ledger")
    p_ls.add_argument("--ledger", dest="ledger_file", required=True, help="Path to issued_licenses.jsonl")
    p_ls.add_argument("--expiring", default=None, help="Filter to leases with effective_end within Nd (e.g. 30d)")
    p_ls.add_argument("--pack", default=None, help="Filter by exact pack_id")
    p_ls.add_argument("--customer", default=None, help="Case-insensitive customer substring filter")
    p_ls.add_argument("--all", dest="all_rows", action="store_true", help="Include expired entries")
    p_ls.add_argument("--json", dest="json_out", action="store_true", help="Emit JSON output")

    args = parser.parse_args(argv)
    if args.lic_cmd == "mint":
        _cmd_license_mint(args)
    elif args.lic_cmd == "verify":
        _cmd_license_verify(args)
    elif args.lic_cmd == "inspect":
        _cmd_license_inspect(args)
    elif args.lic_cmd == "list":
        _cmd_license_list(args)


if __name__ == "__main__":
    cli_main(sys.argv[1:])
