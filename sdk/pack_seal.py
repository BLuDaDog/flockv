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
import os
import re
import sys
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from sdk.crypto_pqc import (
    CTX_PACK_MANIFEST_V1,
    MLDSA87_SPKI_BYTES,
    SUITE_MLDSA87,
    PqcCryptoError,
    PqcVerificationError,
    get_default_provider,
    save_private_key_file,
)
from sdk.exceptions import CapabilityDeniedException, InvalidParamsError, SealedPackIntegrityError

NODE_DIGEST_PREFIX = b"flockv-pack-node-v1\x00"
MANIFEST_DIGEST_PREFIX = b"flockv-pack-manifest-v1\x00"
MANIFEST_VERSION = "1.0"
FLOCK_CORE_VERSION = "0.13.0"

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
_PREFIX_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_-]+)*\.$")
_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_PUBLISHER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_EXT_HOOK_SEGMENT_RE = re.compile(r"^[a-z0-9_]+(?:\.[a-z0-9_-]+)*$")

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


def load_publisher_trust_store(
    trust_file_path: Optional[str | Path] = None,
) -> tuple[Path, str, list[dict[str, Any]]]:
    p = resolve_pack_publishers_path(trust_file_path)
    if not p.is_file():
        raise SealedPackIntegrityError(
            f"[1005] Trusted pack publishers registry not found at '{p}'."
        )
    raw_bytes = p.read_bytes()
    trust_sha = hashlib.sha256(raw_bytes).hexdigest()
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise SealedPackIntegrityError(f"[1005] Malformed pack_publishers.json: {exc}") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("publishers"), list):
        raise SealedPackIntegrityError("[1005] pack_publishers.json must contain a 'publishers' list.")
    return p, trust_sha, parsed["publishers"]


def validate_publisher_entry(
    entry: dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> bytes:
    """
    Validate a single trust entry in pack_publishers.json and return decoded ML-DSA-87 SPKI DER.
    Rejects revoked keys, expired keys, wrong suite, and malformed allowed_prefixes with [1003].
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
) -> dict[str, Any]:
    """
    Read-only inspection of pack_publishers.json with per-entry validity evaluation
    and truncated SHA-256 SPKI fingerprints (never mutates disk, safe under :ro mount).
    """
    p, trust_sha, entries = load_publisher_trust_store(trust_file_path)
    items: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            items.append({
                "publisher_id": "",
                "key_id": "",
                "suite": "",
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

    # Always validate key status & expiration against current UTC clock (even on cache hit).
    spki_der = validate_publisher_entry(matched_entry, now_utc=now_utc)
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
    }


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
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(sealed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    m = sealed["pack_manifest"]
    print(
        f"[✓] Sealed pack '{m['pack_id']}' v{m['pack_version']} (seq={m['pack_seq']}, "
        f"nodes={len(m['nodes'])}, digest={m['manifest_digest'][:16]}...) -> {out_path}"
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
            f"[{item['status']}] prefixes=[{prefixes}] not_after={item['not_after']} fp={fp}"
        )


def _cmd_trust_add(args: argparse.Namespace) -> None:
    pub_id = str(args.publisher_id or "").strip()
    key_id = str(args.key_id or "").strip()
    if not _PUBLISHER_ID_RE.fullmatch(pub_id):
        raise InvalidParamsError(f"[1004] Invalid publisher_id '{pub_id}'.")
    if not key_id:
        raise InvalidParamsError("[1004] Non-empty --key-id is required.")
    prefixes = [str(p or "").strip() for p in (args.prefix or []) if str(p or "").strip()]
    if not prefixes:
        raise InvalidParamsError("[1004] At least one --prefix is required.")
    spki_b64 = _read_spki_b64_from_file(Path(args.pub_file))
    entry = {
        "publisher_id": pub_id,
        "key_id": key_id,
        "suite": SUITE_MLDSA87,
        "public_key_spki_b64": spki_b64,
        "allowed_prefixes": prefixes,
        "not_after": str(args.not_after or "").strip(),
        "revoked": False,
    }
    spki_der = validate_publisher_entry(entry)
    trust_path = resolve_pack_publishers_path(args.trust_file)
    if trust_path.is_file():
        _, _, existing_entries = load_publisher_trust_store(trust_path)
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
    print(f"[✓] Trusted publisher '{pub_id}/{key_id}' (prefixes={prefixes}, fp={fp}, store_sha={new_sha[:16]}...) -> {trust_path}")


def _cmd_trust_revoke(args: argparse.Namespace) -> None:
    pub_id = str(args.publisher_id or "").strip()
    key_id = str(args.key_id or "").strip()
    if not pub_id or not key_id:
        raise InvalidParamsError("[1004] Both --publisher-id and --key-id are required.")
    trust_path, _, existing_entries = load_publisher_trust_store(args.trust_file)
    publishers = [copy.deepcopy(x) for x in existing_entries]
    found = False
    for cur in publishers:
        if isinstance(cur, dict) and str(cur.get("publisher_id") or "").strip() == pub_id and str(cur.get("key_id") or "").strip() == key_id:
            cur["revoked"] = True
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
    p_seal.add_argument("--extension-hook", action="append", default=[], help="Allowlisted external callee class_path (repeatable)")
    p_seal.add_argument("--allow-downgrade-to-seq", type=int, default=None, help="Signed explicit rollback authorization target seq")
    p_seal.add_argument("--allow-downgrade-from-seq", type=int, default=None, help="Signed explicit rollback authorization installed source seq")
    p_seal.add_argument("--allow-downgrade-expires-at", default=None, help="Signed explicit rollback authorization UTC ISO expiration")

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
    elif args.pack_cmd == "verify":
        _cmd_verify(args)
    elif args.pack_cmd == "trust":
        if args.trust_cmd == "list":
            _cmd_trust_list(args)
        elif args.trust_cmd == "add":
            _cmd_trust_add(args)
        elif args.trust_cmd == "revoke":
            _cmd_trust_revoke(args)


if __name__ == "__main__":
    cli_main(sys.argv[1:])
