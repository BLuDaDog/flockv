# SPDX-License-Identifier: Apache-2.0
"""
FlockV OS — Enterprise OIDC/OAuth2 Authentication & ML-DSA-87 Session Store.

Security architecture:
  - Strict PyJWT[crypto] + cryptography ID-token verification (zero hand-rolled JOSE).
  - Pinned-DNS SSRF-hardened discovery, token exchange, and JWKS fetcher
    (no redirects, explicit host allowlist, 64 KiB cap, 1/60s unknown-kid refetch limit).
  - Strict (iss, sub) identity binding (never auto-links by email/username),
    multi-tenant issuer rejection, Entra groups overage fail-closed, explicit role mapping.
  - Opaque 384-bit CSPRNG __Host- cookies keyed in EKV by SHA-384(cookie) storing
    an ML-DSA-87 (CTX_SESSION_V1) signed envelope + synchronizer CSRF hash.
  - Absolute TTL + capped sliding idle TTL (refreshed only on active API/WS traffic,
    never on passive GET /auth/oidc/session probes).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import time
import urllib.parse
from typing import Any, Optional

import aiohttp
from cryptography.hazmat.primitives.asymmetric import ec, rsa
import jwt
from jwt import PyJWK

from sdk.crypto_pqc import (
    CTX_SESSION_V1,
    PqcCryptoError,
    PqcVerificationError,
    SUITE_MLDSA87,
    get_default_provider,
    sign_json_token,
    verify_json_token,
)
from sdk.exceptions import CapabilityDeniedException, FlockError, InvalidParamsError, SecurityCapabilityError
from substrate.workflow.drivers.http_client import resolve_secret_value
from substrate.workflow.drivers.public_web_fetch import (
    PinnedPublicResolver,
    _matches_host_allowlist,
)

logger = logging.getLogger("flock.substrate.workflow.oidc_auth")

SESSION_COOKIE_NAME = "__Host-flock_session"
TX_COOKIE_NAME = "__Host-flock_oidc_tx"

AUTH_MODES = frozenset({"schnorr", "hybrid", "oidc"})
_STRICT_OIDC_ALGS = frozenset({"RS384", "RS512", "PS384", "PS512", "ES384", "ES512"})
_COMPAT_OIDC_ALGS = _STRICT_OIDC_ALGS | frozenset({"RS256", "ES256"})
_IGNORED_JOSE_HEADERS = ("jku", "x5u", "jwk", "x5c")
_MULTI_TENANT_PATH_SEGMENTS = ("/common", "/organizations", "/consumers")
_FORBIDDEN_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".arpa", ".localdomain")

_RETURN_TO_RE = re.compile(r"^/(?![/\\])[^\x00-\x1f\x7f\\]*$")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_RFC1918_NETS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_ULA_V6_NET = ipaddress.IPv6Network("fc00::/7")

_MAX_HTTP_RESPONSE_BYTES = 65536
_HTTP_TIMEOUT_SEC = 10.0
_JWKS_UNKNOWN_KID_COOLDOWN_SEC = 60.0
_TX_TTL_SEC = 300
_LOGIN_RL_WINDOW_SEC = 60
_LOGIN_RL_MAX_PER_IP = 20
_TX_MAX_OUTSTANDING_PER_IP = 10
_BREAK_GLASS_MAX_TTL_SEC = 900

_INVITE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_INVITE_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_INVITE_ALLOWED_ROLES = frozenset({"member", "guest"})
_INVITE_MAX_ROOMS = 25
_INVITE_MAX_HOURS = 168
SAFE_REDIRECT_ERROR_CODES = frozenset({
    "invite_invalid",
    "invite_expired",
    "invite_revoked",
    "invite_redeemed",
    "invite_email_mismatch",
    "invite_email_unverified",
    "oidc_access_denied",
    "oidc_tx_expired",
    "oidc_auth_failed",
})


def _strip_invite_query_param(raw_path: str) -> str:
    """Remove any `invite` query parameter from a validated relative return_to path."""
    parts = urllib.parse.urlsplit(str(raw_path or "/"))
    if not parts.query:
        return raw_path
    kept = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k.lower() != "invite"]
    new_q = urllib.parse.urlencode(kept)
    return urllib.parse.urlunsplit(("", "", parts.path or "/", new_q, parts.fragment))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: Any) -> Optional[datetime]:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


class OidcAuthError(FlockError):
    """Structured fail-closed OIDC/Session authentication error with HTTP status."""

    def __init__(
        self,
        message: str,
        *,
        http_status: int = 401,
        code: int = 1003,
        redirect_error_code: str = "",
    ) -> None:
        self.http_status = int(http_status)
        self.code = int(code)
        rec = str(redirect_error_code or "").strip()
        self.redirect_error_code = rec if rec in SAFE_REDIRECT_ERROR_CODES else ""
        msg = str(message or "Authentication failed.")
        prefix = f"[{self.code}]"
        if not msg.startswith(prefix) and not msg.startswith("["):
            msg = f"{prefix} {msg}"
        super().__init__(msg)


@dataclass
class OidcRuntimeConfig:
    auth_mode: str
    oidc_enabled: bool
    disable_legacy_schnorr: bool
    active_auth_provider: str
    session_ttl_sec: int
    session_idle_ttl_sec: int
    provider_type: str
    cnsa2_strict: bool
    issuer_url: str
    client_id: str
    client_secret_ref: str
    redirect_base_url: str
    canonical_origin: str
    scopes: str
    groups_claim: str
    allowed_hosts: list[str]
    allowed_tenant_ids: list[str]
    allow_private_network: bool
    role_mapping: dict[str, str]
    unmapped_role_policy: str


def canonicalize_redirect_origin(raw_url: str) -> str:
    """
    Parse redirect_base_url into strict `scheme://host[:port]`.
    Requires https:// (or http:// strictly for loopback 127.0.0.1 / localhost sandbox testing).
    Rejects userinfo, paths other than `/` or ``, queries, and fragments.
    """
    clean = str(raw_url or "").strip()
    if not clean:
        return ""
    if any(ch in clean for ch in ("\r", "\n", "\x00", "\t")):
        raise InvalidParamsError("[1004] redirect_base_url contains forbidden control characters.")
    parts = urllib.parse.urlsplit(clean)
    scheme = (parts.scheme or "").lower()
    if parts.username is not None or parts.password is not None:
        raise InvalidParamsError("[1004] redirect_base_url must not contain userinfo.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise InvalidParamsError("[1004] redirect_base_url must be an origin only (no path, query, or fragment).")
    raw_host = (parts.hostname or "").strip().rstrip(".").lower()
    if not raw_host:
        raise InvalidParamsError("[1004] redirect_base_url is missing a valid hostname.")
    is_loopback = raw_host in ("localhost", "127.0.0.1", "::1")
    if scheme != "https" and not (scheme == "http" and is_loopback):
        raise InvalidParamsError(
            "[1004] redirect_base_url must use https:// (http:// is allowed only for loopback sandbox hosts)."
        )
    try:
        port = parts.port
    except ValueError as exc:
        raise InvalidParamsError(f"[1004] Invalid port in redirect_base_url: {exc}") from exc

    host_fmt = f"[{raw_host}]" if ":" in raw_host else raw_host
    if port is None or (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


def _validate_stored_return_to(raw_val: Any) -> str:
    """Validate a previously normalized `return_to` path without re-decoding percent escapes."""
    if raw_val is None:
        return "/"
    raw_str = str(raw_val).strip()
    if not raw_str:
        return "/"
    if len(raw_str) > 512 or not _RETURN_TO_RE.fullmatch(raw_str):
        raise OidcAuthError("[1004] Invalid return_to path.", http_status=400, code=1004)
    return raw_str


def validate_return_to(raw_val: Any) -> str:
    """
    Validate return_to ONCE at /auth/oidc/login against `^/(?![/\\\\])[^\\x00-\\x1f\\x7f\\\\]*$`.
    Checks raw, single-decoded, and double-decoded strings to block encoded traversal/control
    chars, while returning the raw validated relative URL verbatim so legitimate `%26`/`%2F`
    query params are never corrupted by double percent-decoding.
    """
    if raw_val is None:
        return "/"
    raw_str = str(raw_val).strip()
    if not raw_str:
        return "/"
    if len(raw_str) > 512 or not _RETURN_TO_RE.fullmatch(raw_str):
        raise OidcAuthError("[1004] Invalid return_to path.", http_status=400, code=1004)
    decoded = urllib.parse.unquote(raw_str)
    if len(decoded) > 512 or not _RETURN_TO_RE.fullmatch(decoded):
        raise OidcAuthError("[1004] Invalid return_to path.", http_status=400, code=1004)
    decoded_twice = urllib.parse.unquote(decoded)
    if not _RETURN_TO_RE.fullmatch(decoded_twice):
        raise OidcAuthError("[1004] Invalid return_to path.", http_status=400, code=1004)
    return raw_str


def validate_issuer_url(raw_issuer: str) -> str:
    """Validate tenant-pinned OIDC issuer URL (rejecting multi-tenant paths and userinfo)."""
    clean = str(raw_issuer or "").strip().rstrip("/")
    if not clean:
        raise OidcAuthError("[1004] OIDC provider issuer_url must be configured.", http_status=500, code=1004)
    if any(ch in clean for ch in ("\r", "\n", "\x00", "\t")):
        raise OidcAuthError("[1004] issuer_url contains control characters.", http_status=500, code=1004)
    parts = urllib.parse.urlsplit(clean)
    if (parts.scheme or "").lower() != "https":
        raise OidcAuthError("[1004] OIDC issuer_url must use https://.", http_status=500, code=1004)
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise OidcAuthError("[1004] OIDC issuer_url must not contain userinfo, query, or fragment.", http_status=500, code=1004)
    path_lower = (parts.path or "").lower()
    for seg in _MULTI_TENANT_PATH_SEGMENTS:
        if path_lower == seg or path_lower.endswith(seg) or f"{seg}/" in path_lower:
            raise OidcAuthError(
                f"[1003] Multi-tenant issuer segment '{seg}' is forbidden; configure a tenant-pinned issuer_url.",
                http_status=403,
                code=1003,
            )
    return clean


def _is_oidc_forbidden_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private_network: bool,
) -> bool:
    """
    Always deny loopback, link-local / cloud metadata, multicast, unspecified, reserved, CGNAT,
    and tunnelled equivalents. Permit RFC1918/ULA ONLY when `allow_private_network=True`.
    """
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            return _is_oidc_forbidden_ip(ip_obj.ipv4_mapped, allow_private_network=allow_private_network)
        if ip_obj.sixtofour is not None and _is_oidc_forbidden_ip(
            ip_obj.sixtofour, allow_private_network=allow_private_network
        ):
            return True
        if ip_obj.teredo is not None:
            c_ip, s_ip = ip_obj.teredo
            if _is_oidc_forbidden_ip(c_ip, allow_private_network=allow_private_network) or _is_oidc_forbidden_ip(
                s_ip, allow_private_network=allow_private_network
            ):
                return True
    elif isinstance(ip_obj, ipaddress.IPv4Address):
        if ip_obj in _CGNAT_NET:
            return True

    if (
        ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or ip_obj.is_reserved
    ):
        return True

    if isinstance(ip_obj, ipaddress.IPv4Address):
        if ip_obj.is_global:
            return False
        if allow_private_network and any(ip_obj in net for net in _RFC1918_NETS):
            return False
        return True

    if ip_obj.is_global:
        return False
    if allow_private_network and ip_obj in _ULA_V6_NET:
        return False
    return True


def validate_and_pin_oidc_url(
    url: str,
    *,
    allowed_hosts: list[str],
    allow_private_network: bool,
) -> tuple[urllib.parse.SplitResult, str, int, list[tuple[int, int, str]]]:
    """Validate OIDC https URL against allowed_hosts and resolve + pin non-forbidden IPs."""
    clean = str(url or "").strip()
    if not clean or len(clean) > 2048:
        raise OidcAuthError("[2000] Invalid or overlong OIDC endpoint URL.", http_status=502, code=2000)
    if any(ch in clean for ch in ("\r", "\n", "\x00", "\t")):
        raise OidcAuthError("[2000] OIDC endpoint URL contains control characters.", http_status=502, code=2000)
    parts = urllib.parse.urlsplit(clean)
    if (parts.scheme or "").lower() != "https":
        raise SecurityCapabilityError("[2000] OIDC endpoints must strictly use https://.")
    if parts.username is not None or parts.password is not None:
        raise SecurityCapabilityError("[2000] OIDC endpoint URLs must not contain userinfo credentials.")

    raw_host = (parts.hostname or "").strip().rstrip(".").lower()
    if not raw_host:
        raise OidcAuthError("[2000] OIDC endpoint URL missing hostname.", http_status=502, code=2000)
    try:
        ipaddress.ip_address(raw_host)
        raise SecurityCapabilityError("[2000] OIDC endpoints must use allowlisted hostnames, not raw IP literals.")
    except ValueError:
        pass
    try:
        socket.inet_aton(raw_host)
        raise SecurityCapabilityError("[2000] OIDC endpoints reject obfuscated numeric hosts.")
    except OSError:
        pass

    norm_hosts = [str(h or "").strip().rstrip(".").lower() for h in (allowed_hosts or []) if str(h or "").strip()]
    if not norm_hosts:
        raise SecurityCapabilityError("[2000] OIDC allowed_hosts must be explicitly configured and non-empty.")

    if "." not in raw_host or any(raw_host.endswith(suf) for suf in _FORBIDDEN_HOST_SUFFIXES):
        raise SecurityCapabilityError(
            f"[2000] OIDC endpoint host '{raw_host}' is internal/single-label and forbidden."
        )
    if not _matches_host_allowlist(raw_host, norm_hosts):
        raise SecurityCapabilityError(
            f"[2000] OIDC endpoint host '{raw_host}' is not in identity.provider allowed_hosts."
        )

    try:
        explicit_port = parts.port
    except ValueError as exc:
        raise OidcAuthError(f"[2000] Invalid OIDC endpoint port: {exc}", http_status=502, code=2000) from exc
    port = explicit_port if explicit_port is not None else 443
    if port < 1 or port > 65535:
        raise OidcAuthError("[2000] OIDC endpoint port out of range.", http_status=502, code=2000)

    try:
        infos = socket.getaddrinfo(raw_host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise OidcAuthError(f"[2000] DNS lookup failed for OIDC host '{raw_host}': {exc}", http_status=502, code=2000) from exc

    pinned: list[tuple[int, int, str]] = []
    seen_ips: set[str] = set()
    for fam, _socktype, proto, _canon, sockaddr in infos:
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_oidc_forbidden_ip(ip_obj, allow_private_network=allow_private_network):
            raise SecurityCapabilityError(
                f"[2000] OIDC endpoint '{raw_host}' resolved to forbidden IP '{ip_obj}'."
            )
        norm_ip = str(ip_obj)
        if norm_ip not in seen_ips:
            seen_ips.add(norm_ip)
            pinned.append((fam, proto or socket.IPPROTO_TCP, norm_ip))

    if not pinned:
        raise OidcAuthError(f"[2000] No usable IP addresses resolved for OIDC host '{raw_host}'.", http_status=502, code=2000)
    return parts, raw_host, port, pinned


class OidcAuthEngine:
    """Thread/async-safe OIDC authenticator and ML-DSA-87 session store."""

    def __init__(self, driver: Any) -> None:
        self._driver = driver
        self._signing_cache: tuple[str, float, bytes, bytes, str] | None = None
        self._discovery_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._jwks_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._jwks_last_refetch_ts: dict[str, float] = {}

    @staticmethod
    def _signing_key_path() -> str:
        explicit = str(os.environ.get("FLOCK_OIDC_SIGNING_KEY_FILE") or "").strip()
        if explicit:
            return explicit
        if os.path.isfile("/run/secrets/oidc_signing_key.der"):
            return "/run/secrets/oidc_signing_key.der"
        host_root = str(os.environ.get("FLOCK_HOST_ROOT") or "").strip()
        if host_root:
            cand = os.path.join(host_root, "secrets", "oidc_signing_key.der")
            if os.path.isfile(cand):
                return cand
        return "/run/secrets/oidc_signing_key.der"

    def _get_signing_keys(self) -> tuple[bytes, bytes, str]:
        """Load ML-DSA-87 PKCS#8 private key from 0600 secret and derive SPKI public key + key_id."""
        path = self._signing_key_path()
        try:
            st = os.stat(path)
        except OSError as exc:
            raise OidcAuthError(
                f"[1003] Session signing key unavailable at '{path}' (fail-closed).",
                http_status=503,
                code=1003,
            ) from exc
        cached = self._signing_cache
        if cached and cached[0] == path and cached[1] == st.st_mtime:
            return cached[2], cached[3], cached[4]
        try:
            with open(path, "rb") as f:
                priv_der = f.read()
            prov = get_default_provider()
            pub_spki_der = prov.derive_signing_public_spki(priv_der)
            key_id = hashlib.sha256(pub_spki_der).hexdigest()[:16]
        except Exception as exc:
            raise OidcAuthError(
                f"[1003] Failed initializing ML-DSA-87 session signing key: {exc}",
                http_status=503,
                code=1003,
            ) from exc
        self._signing_cache = (path, st.st_mtime, priv_der, pub_spki_der, key_id)
        return priv_der, pub_spki_der, key_id

    async def load_session_settings(self) -> dict[str, Any]:
        """Load the 4 unlocked identity session/mode settings without failing on incomplete provider config."""
        q = (
            "SELECT "
            "  (public.fn_resolve_setting('identity.auth_mode'))->>'value' AS auth_mode, "
            "  (public.fn_resolve_setting('identity.active_auth_provider'))->>'value' AS active_auth_provider, "
            "  ((public.fn_resolve_setting('identity.session_ttl_sec'))->>'value')::int AS session_ttl_sec, "
            "  ((public.fn_resolve_setting('identity.session_idle_ttl_sec'))->>'value')::int AS session_idle_ttl_sec;"
        )
        row = await self._driver._query_database(q, [])
        if not isinstance(row, dict):
            raise OidcAuthError("[1004] Failed resolving identity auth settings from PostgreSQL.", http_status=500, code=1004)
        auth_mode = str(row.get("auth_mode") or "").strip().lower()
        if auth_mode not in AUTH_MODES:
            raise OidcAuthError(f"[1004] Invalid identity.auth_mode: {auth_mode!r}", http_status=500, code=1004)
        active_provider = str(row.get("active_auth_provider") or "").strip()
        if not active_provider:
            raise OidcAuthError("[1004] identity.active_auth_provider must be non-empty.", http_status=500, code=1004)
        session_ttl_sec = int(row["session_ttl_sec"])
        session_idle_ttl_sec = int(row["session_idle_ttl_sec"])
        if session_ttl_sec < 300 or session_ttl_sec > 86400 or session_idle_ttl_sec < 60 or session_idle_ttl_sec > 28800:
            raise OidcAuthError("[1004] Session TTL settings out of valid range.", http_status=500, code=1004)
        return {
            "auth_mode": auth_mode,
            "oidc_enabled": auth_mode in ("hybrid", "oidc"),
            "disable_legacy_schnorr": auth_mode == "oidc",
            "active_auth_provider": active_provider,
            "session_ttl_sec": session_ttl_sec,
            "session_idle_ttl_sec": session_idle_ttl_sec,
        }

    async def load_auth_runtime_config(self) -> OidcRuntimeConfig:
        """Load 4 identity auth settings + active identity.provider.* entity (zero hidden defaults)."""
        sess_cfg = await self.load_session_settings()
        auth_mode = sess_cfg["auth_mode"]
        active_provider = sess_cfg["active_auth_provider"]
        session_ttl_sec = sess_cfg["session_ttl_sec"]
        session_idle_ttl_sec = sess_cfg["session_idle_ttl_sec"]
        oidc_enabled = sess_cfg["oidc_enabled"]
        disable_legacy_schnorr = sess_cfg["disable_legacy_schnorr"]

        prow = await self._driver._query_database(
            "SELECT class_path, enabled, data FROM public.catalog_nodes "
            "WHERE class_path = $1::text AND kind = 'entity' LIMIT 1;",
            [active_provider],
        )
        pdata: dict[str, Any] = {}
        if isinstance(prow, dict):
            raw_pd = prow.get("data")
            if isinstance(raw_pd, str):
                pdata = json.loads(raw_pd)
            elif isinstance(raw_pd, dict):
                pdata = dict(raw_pd)

        if oidc_enabled:
            if not isinstance(prow, dict) or prow.get("enabled") is not True:
                raise OidcAuthError(
                    f"[1003] Active auth provider '{active_provider}' is missing or disabled.",
                    http_status=503,
                    code=1003,
                )
            if str(pdata.get("provider_type") or "").strip().lower() != "oidc":
                raise OidcAuthError(
                    f"[1004] Provider '{active_provider}' must declare provider_type='oidc'.",
                    http_status=500,
                    code=1004,
                )

        if "cnsa2_strict" not in pdata and oidc_enabled:
            raise OidcAuthError("[1004] Provider missing explicit boolean 'cnsa2_strict'.", http_status=500, code=1004)
        cnsa2_strict = bool(pdata.get("cnsa2_strict")) if "cnsa2_strict" in pdata else True
        issuer_raw = str(pdata.get("issuer_url") or "").strip()
        issuer_url = validate_issuer_url(issuer_raw) if oidc_enabled else issuer_raw.rstrip("/")
        client_id = str(pdata.get("client_id") or "").strip()
        client_secret_ref = str(pdata.get("client_secret_ref") or "").strip()
        redirect_base_url = str(pdata.get("redirect_base_url") or "").strip()
        canonical_origin = canonicalize_redirect_origin(redirect_base_url) if redirect_base_url else ""
        scopes = str(pdata.get("scopes") or "").strip()
        groups_claim = str(pdata.get("groups_claim") or "").strip()
        allowed_hosts = pdata.get("allowed_hosts") if isinstance(pdata.get("allowed_hosts"), list) else []
        allowed_hosts = [str(h or "").strip().lower() for h in allowed_hosts if str(h or "").strip()]
        allowed_tenant_ids = (
            pdata.get("allowed_tenant_ids") if isinstance(pdata.get("allowed_tenant_ids"), list) else []
        )
        allowed_tenant_ids = [str(t or "").strip() for t in allowed_tenant_ids if str(t or "").strip()]
        allow_private_network = bool(pdata.get("allow_private_network"))
        role_mapping_raw = pdata.get("role_mapping") if isinstance(pdata.get("role_mapping"), dict) else {}
        role_mapping = {
            str(k).strip(): str(v).strip().lower()
            for k, v in role_mapping_raw.items()
            if str(k).strip() and str(v).strip()
        }
        unmapped_policy = str(pdata.get("unmapped_role_policy") or "deny").strip().lower()
        if unmapped_policy not in ("deny", "guest", "member"):
            raise OidcAuthError(
                f"[1004] Invalid unmapped_role_policy {unmapped_policy!r}; expected 'deny', 'guest', or 'member'.",
                http_status=500,
                code=1004,
            )

        if oidc_enabled:
            if not client_id or not client_secret_ref:
                raise OidcAuthError(
                    "[1004] Active OIDC provider requires non-empty client_id and client_secret_ref.",
                    http_status=500,
                    code=1004,
                )
            if not canonical_origin:
                raise OidcAuthError(
                    "[1004] Active OIDC provider requires valid redirect_base_url.",
                    http_status=500,
                    code=1004,
                )
            if not scopes or not groups_claim:
                raise OidcAuthError(
                    "[1004] Active OIDC provider requires explicit scopes and groups_claim.",
                    http_status=500,
                    code=1004,
                )
            if not allowed_hosts:
                raise OidcAuthError(
                    "[1004] Active OIDC provider requires explicit non-empty allowed_hosts.",
                    http_status=500,
                    code=1004,
                )
            iss_host = (urllib.parse.urlsplit(issuer_url).hostname or "").strip().lower()
            if not _matches_host_allowlist(iss_host, allowed_hosts):
                raise SecurityCapabilityError(
                    f"[2000] OIDC issuer_url host '{iss_host}' must be in allowed_hosts."
                )

        return OidcRuntimeConfig(
            auth_mode=auth_mode,
            oidc_enabled=oidc_enabled,
            disable_legacy_schnorr=disable_legacy_schnorr,
            active_auth_provider=active_provider,
            session_ttl_sec=session_ttl_sec,
            session_idle_ttl_sec=session_idle_ttl_sec,
            provider_type=str(pdata.get("provider_type") or "oidc"),
            cnsa2_strict=cnsa2_strict,
            issuer_url=issuer_url,
            client_id=client_id,
            client_secret_ref=client_secret_ref,
            redirect_base_url=redirect_base_url,
            canonical_origin=canonical_origin,
            scopes=scopes,
            groups_claim=groups_claim,
            allowed_hosts=allowed_hosts,
            allowed_tenant_ids=allowed_tenant_ids,
            allow_private_network=allow_private_network,
            role_mapping=role_mapping,
            unmapped_role_policy=unmapped_policy,
        )

    async def compute_gateway_auth_config(self, worker_cp: str, *, enable_oidc_auth: bool) -> dict[str, Any]:
        """Compute minimal non-secret gateway config dict pushed to `http:gateway_config:<worker_cp>`."""
        sess_cfg = await self.load_session_settings()
        if not enable_oidc_auth:
            return {
                "worker_class_path": worker_cp,
                "enable_oidc_auth": False,
                "auth_mode": sess_cfg["auth_mode"],
                "oidc_enabled": False,
                "disable_legacy_schnorr": False,
                "allowed_origins": [],
                "break_glass_origins": [],
            }

        allowed_origins: list[str] = []
        break_glass_origins: list[str] = []
        try:
            prow = await self._driver._query_database(
                "SELECT COALESCE(data->>'redirect_base_url', '') AS redirect_base_url "
                "FROM public.catalog_nodes WHERE class_path = $1::text AND kind = 'entity' AND enabled = true LIMIT 1;",
                [sess_cfg["active_auth_provider"]],
            )
            raw_redir = str((prow or {}).get("redirect_base_url") or "").strip() if isinstance(prow, dict) else ""
            if raw_redir:
                canonical_origin = canonicalize_redirect_origin(raw_redir)
                if canonical_origin:
                    allowed_origins = [canonical_origin]
        except Exception as exc:
            logger.debug("Optional redirect_base_url lookup for %s skipped: %s", worker_cp, exc)

        wdata: dict[str, Any] = {}
        try:
            wrow = await self._driver._query_database(
                "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text AND kind = 'worker' LIMIT 1;",
                [worker_cp],
            )
            raw_wd = (wrow or {}).get("data") if isinstance(wrow, dict) else None
            wdata = json.loads(raw_wd) if isinstance(raw_wd, str) else (dict(raw_wd) if isinstance(raw_wd, dict) else {})
        except Exception as w_exc:
            logger.debug("Optional worker config lookup for %s skipped: %s", worker_cp, w_exc)

        raw_shell = str(wdata.get("default_shell") or "workspace").strip().lower()
        default_shell = raw_shell if raw_shell in ("workspace", "enterprise") else "workspace"
        raw_theme = str(wdata.get("default_theme") or "light").strip().lower()
        default_theme = raw_theme if raw_theme in ("light", "dark") else "light"
        raw_accent = str(wdata.get("brand_accent") or "teal").strip().lower()
        brand_accent = raw_accent if raw_accent in ("teal", "blue", "indigo", "emerald") else "teal"

        if (
            not allowed_origins
            and not sess_cfg["oidc_enabled"]
            and not sess_cfg["disable_legacy_schnorr"]
        ):
            try:
                try:
                    port_offset = int(os.environ.get("FLOCK_PORT_OFFSET", "0") or "0")
                except ValueError:
                    port_offset = 0
                raw_port = wdata.get("port")
                port_num = 0
                if isinstance(raw_port, (int, float)) and not isinstance(raw_port, bool):
                    port_num = int(raw_port)
                elif isinstance(raw_port, str) and raw_port.strip().isdigit():
                    port_num = int(raw_port.strip())
                if port_num > 0:
                    eff_port = port_num + port_offset
                    suffix = "" if eff_port == 80 else f":{eff_port}"
                    break_glass_origins.append(f"http://127.0.0.1{suffix}")
                    break_glass_origins.append(f"http://localhost{suffix}")
                pub_host = str(wdata.get("public_host") or "").strip().rstrip(".").lower()
                if (
                    pub_host
                    and "/" not in pub_host
                    and ":" not in pub_host
                    and not any(c.isspace() for c in pub_host)
                    and pub_host not in ("127.0.0.1", "localhost", "::1")
                ):
                    if port_offset == 0:
                        break_glass_origins.append(f"https://{pub_host}")
                    else:
                        break_glass_origins.append(f"https://{pub_host}:{443 + port_offset}")
            except Exception as bg_exc:
                logger.debug("Optional break_glass_origins derivation for %s skipped: %s", worker_cp, bg_exc)

        return {
            "worker_class_path": worker_cp,
            "enable_oidc_auth": True,
            "auth_mode": sess_cfg["auth_mode"],
            "oidc_enabled": bool(sess_cfg["oidc_enabled"]),
            "disable_legacy_schnorr": bool(sess_cfg["disable_legacy_schnorr"]),
            "allowed_origins": allowed_origins,
            "break_glass_origins": break_glass_origins,
            "default_shell": default_shell,
            "default_theme": default_theme,
            "brand_accent": brand_accent,
        }

    async def _ssrf_fetch_json(
        self,
        url: str,
        *,
        cfg: OidcRuntimeConfig,
        method: str = "GET",
        form_data: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """SSRF-hardened, pinned-DNS, non-redirecting JSON HTTP helper with 64 KiB cap."""
        _parts, norm_host, port, pinned = validate_and_pin_oidc_url(
            url,
            allowed_hosts=cfg.allowed_hosts,
            allow_private_network=cfg.allow_private_network,
        )
        resolver = PinnedPublicResolver()
        resolver.pin(norm_host, port, pinned)
        timeout = aiohttp.ClientTimeout(total=_HTTP_TIMEOUT_SEC, connect=5.0)
        headers = {
            "Accept": "application/json",
            "User-Agent": "FlockV-OIDC/1.0",
        }
        try:
            async with aiohttp.TCPConnector(resolver=resolver) as connector:
                async with aiohttp.ClientSession(connector=connector, timeout=timeout, trust_env=False) as sess:
                    req_kw: dict[str, Any] = {
                        "allow_redirects": False,
                        "headers": headers,
                    }
                    if method.upper() == "POST":
                        req_kw["data"] = form_data or {}
                    async with sess.request(method.upper(), url, **req_kw) as resp:
                        if 300 <= resp.status < 400:
                            raise SecurityCapabilityError(
                                f"[2000] OIDC endpoint '{url}' attempted HTTP {resp.status} redirect (forbidden)."
                            )
                        buf = bytearray()
                        async for chunk in resp.content.iter_chunked(8192):
                            buf.extend(chunk)
                            if len(buf) > _MAX_HTTP_RESPONSE_BYTES:
                                raise OidcAuthError(
                                    f"[2000] OIDC response from '{url}' exceeded {_MAX_HTTP_RESPONSE_BYTES} byte cap.",
                                    http_status=502,
                                    code=2000,
                                )
                        raw_text = buf.decode("utf-8", errors="replace")
                        if resp.status >= 400:
                            raise OidcAuthError(
                                f"OIDC upstream HTTP {resp.status} failure.",
                                http_status=502,
                                code=1003,
                            )
                        parsed = json.loads(raw_text)
                        if not isinstance(parsed, dict):
                            raise OidcAuthError("OIDC upstream response must be a JSON object.", http_status=502, code=1004)
                        return parsed
        finally:
            await resolver.close()

    async def get_discovery_metadata(self, cfg: OidcRuntimeConfig, *, force: bool = False) -> dict[str, Any]:
        """Fetch and strictly validate OIDC discovery metadata."""
        now = time.monotonic()
        cached = self._discovery_cache.get(cfg.issuer_url)
        if not force and cached and (now - cached[0]) < 300.0:
            return cached[1]
        disc_url = f"{cfg.issuer_url}/.well-known/openid-configuration"
        doc = await self._ssrf_fetch_json(disc_url, cfg=cfg, method="GET")
        if str(doc.get("issuer") or "").rstrip("/") != cfg.issuer_url.rstrip("/"):
            raise OidcAuthError(
                "[1003] OIDC discovery issuer mismatch against configured identity.provider issuer_url.",
                http_status=502,
                code=1003,
            )
        for req_ep in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            ep_url = str(doc.get(req_ep) or "").strip()
            if not ep_url:
                raise OidcAuthError(f"[1004] OIDC discovery missing '{req_ep}'.", http_status=502, code=1004)
            validate_and_pin_oidc_url(
                ep_url,
                allowed_hosts=cfg.allowed_hosts,
                allow_private_network=cfg.allow_private_network,
            )
        end_sess = str(doc.get("end_session_endpoint") or "").strip()
        if end_sess:
            validate_and_pin_oidc_url(
                end_sess,
                allowed_hosts=cfg.allowed_hosts,
                allow_private_network=cfg.allow_private_network,
            )
        self._discovery_cache[cfg.issuer_url] = (now, doc)
        return doc

    async def _get_jwks(self, cfg: OidcRuntimeConfig, jwks_uri: str, *, force_refetch: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        cached = self._jwks_cache.get(cfg.issuer_url)
        if not force_refetch and cached and (now - cached[0]) < 300.0:
            return cached[1]
        if force_refetch:
            last_refetch = self._jwks_last_refetch_ts.get(cfg.issuer_url, 0.0)
            if (now - last_refetch) < _JWKS_UNKNOWN_KID_COOLDOWN_SEC:
                raise OidcAuthError(
                    "[1003] Unknown OIDC signing key (JWKS refetch rate-limited; retry later).",
                    http_status=401,
                    code=1003,
                )
            self._jwks_last_refetch_ts[cfg.issuer_url] = now
        doc = await self._ssrf_fetch_json(jwks_uri, cfg=cfg, method="GET")
        keys = doc.get("keys")
        if not isinstance(keys, list):
            raise OidcAuthError("[1004] OIDC JWKS payload missing 'keys' array.", http_status=502, code=1004)
        clean_keys = [k for k in keys if isinstance(k, dict)]
        self._jwks_cache[cfg.issuer_url] = (now, clean_keys)
        return clean_keys

    async def verify_id_token(
        self,
        id_token: str,
        *,
        cfg: OidcRuntimeConfig,
        expected_nonce: str,
        jwks_uri: str | None = None,
    ) -> dict[str, Any]:
        """
        Verify an OIDC ID token using PyJWT[crypto] + cryptography with strict H3 controls:
          - Unverified header pre-check before key selection (`alg`, `kid`, zero `crit`, zero `jku`/`x5u`/`jwk`/`x5c`).
          - CNSA 2.0 strict mode (`RS384/RS512/PS384/PS512/ES384/ES512`, RSA >= 3072, P-384/P-521).
          - Exact iss/aud/azp/exp/nbf/iat(+-60s)/tid/nonce validation.
        """
        if not isinstance(id_token, str) or not id_token.strip():
            raise OidcAuthError("Missing ID token.", http_status=401, code=1003)
        try:
            header = jwt.get_unverified_header(id_token)
        except Exception as exc:
            raise OidcAuthError(f"Malformed ID token header: {exc}", http_status=401, code=1003) from exc
        if not isinstance(header, dict):
            raise OidcAuthError("ID token header must be a JSON object.", http_status=401, code=1003)

        if "crit" in header:
            raise OidcAuthError("ID token rejected: unsupported critical JOSE header 'crit'.", http_status=401, code=1003)
        for forbidden_hdr in _IGNORED_JOSE_HEADERS:
            if forbidden_hdr in header:
                raise OidcAuthError(
                    f"ID token rejected: forbidden JOSE header '{forbidden_hdr}'.",
                    http_status=401,
                    code=1003,
                )
        typ = header.get("typ")
        if typ is not None and str(typ).strip().upper() not in ("JWT", "ID+JWT"):
            raise OidcAuthError(f"ID token rejected: unsupported typ {typ!r}.", http_status=401, code=1003)

        alg = str(header.get("alg") or "").strip()
        allowed_algs = _STRICT_OIDC_ALGS if cfg.cnsa2_strict else _COMPAT_OIDC_ALGS
        if not alg or alg not in allowed_algs:
            raise OidcAuthError(
                f"ID token rejected: algorithm {alg!r} not permitted under cnsa2_strict={cfg.cnsa2_strict}.",
                http_status=401,
                code=1003,
            )

        kid = str(header.get("kid") or "").strip()
        if not kid:
            raise OidcAuthError("ID token rejected: missing required 'kid' header.", http_status=401, code=1003)

        if jwks_uri is None:
            disc = await self.get_discovery_metadata(cfg)
            jwks_uri = str(disc["jwks_uri"])

        keys = await self._get_jwks(cfg, jwks_uri, force_refetch=False)
        jwk_match = next(
            (k for k in keys if str(k.get("kid") or "").strip() == kid and k.get("use") in (None, "sig")),
            None,
        )
        if jwk_match is None:
            keys = await self._get_jwks(cfg, jwks_uri, force_refetch=True)
            jwk_match = next(
                (k for k in keys if str(k.get("kid") or "").strip() == kid and k.get("use") in (None, "sig")),
                None,
            )
        if jwk_match is None:
            raise OidcAuthError(f"ID token signing key '{kid}' not found in IdP JWKS.", http_status=401, code=1003)

        jwk_alg = str(jwk_match.get("alg") or "").strip()
        if jwk_alg and jwk_alg != alg:
            raise OidcAuthError(
                f"ID token signing key '{kid}' algorithm '{jwk_alg}' mismatches JWT header '{alg}'.",
                http_status=401,
                code=1003,
            )
        jwk_key_ops = jwk_match.get("key_ops")
        if jwk_key_ops is not None:
            if not isinstance(jwk_key_ops, list) or "verify" not in [str(op).strip() for op in jwk_key_ops]:
                raise OidcAuthError(
                    f"ID token signing key '{kid}' key_ops does not allow 'verify'.",
                    http_status=401,
                    code=1003,
                )

        sanitized_jwk = {k: v for k, v in jwk_match.items() if k not in _IGNORED_JOSE_HEADERS}
        sanitized_jwk["alg"] = alg
        try:
            pub_key = PyJWK.from_dict(sanitized_jwk, algorithm=alg).key
        except Exception as exc:
            raise OidcAuthError(f"Unsupported or invalid JWK '{kid}': {exc}", http_status=401, code=1003) from exc

        # Verify actual decoded cryptographic key parameters
        if alg.startswith(("RS", "PS")):
            if not isinstance(pub_key, rsa.RSAPublicKey):
                raise OidcAuthError("JWK key type mismatch for RSA algorithm.", http_status=401, code=1003)
            min_rsa = 3072 if cfg.cnsa2_strict else 2048
            if pub_key.key_size < min_rsa:
                raise OidcAuthError(
                    f"RSA key size {pub_key.key_size} bits below minimum {min_rsa} bits.",
                    http_status=401,
                    code=1003,
                )
        elif alg.startswith("ES"):
            if not isinstance(pub_key, ec.EllipticCurvePublicKey):
                raise OidcAuthError("JWK key type mismatch for ECDSA algorithm.", http_status=401, code=1003)
            if alg == "ES384" and not isinstance(pub_key.curve, ec.SECP384R1):
                raise OidcAuthError("ES384 token requires P-384 curve key.", http_status=401, code=1003)
            if alg == "ES512" and not isinstance(pub_key.curve, ec.SECP521R1):
                raise OidcAuthError("ES512 token requires P-521 curve key.", http_status=401, code=1003)
            if alg == "ES256":
                if cfg.cnsa2_strict or not isinstance(pub_key.curve, ec.SECP256R1):
                    raise OidcAuthError("ES256 rejected under strict mode or wrong curve.", http_status=401, code=1003)

        try:
            claims = jwt.decode(
                id_token,
                key=pub_key,
                algorithms=[alg],
                audience=cfg.client_id,
                issuer=cfg.issuer_url,
                leeway=60,
                options={
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iat": True,
                    "verify_aud": True,
                    "verify_iss": True,
                    "require": ["exp", "iat", "iss", "sub", "aud"],
                },
            )
        except jwt.InvalidTokenError as exc:
            raise OidcAuthError(f"ID token validation failed: {exc}", http_status=401, code=1003) from exc

        now = time.time()
        try:
            iat_val = float(claims.get("iat"))
        except (TypeError, ValueError) as exc:
            raise OidcAuthError("ID token missing numeric 'iat' claim.", http_status=401, code=1003) from exc
        if iat_val > now + 60:
            raise OidcAuthError("ID token 'iat' is too far in the future.", http_status=401, code=1003)

        aud_claim = claims.get("aud")
        has_multi_aud = isinstance(aud_claim, list) and len(aud_claim) > 1
        if "azp" in claims and claims.get("azp") is not None:
            if str(claims.get("azp") or "") != cfg.client_id:
                raise OidcAuthError("ID token 'azp' does not match client_id.", http_status=401, code=1003)
        elif has_multi_aud:
            raise OidcAuthError("ID token missing required 'azp' for multi-audience token.", http_status=401, code=1003)

        sub = str(claims.get("sub") or "").strip()
        if not sub:
            raise OidcAuthError("ID token missing non-empty 'sub' claim.", http_status=401, code=1003)

        if cfg.allowed_tenant_ids:
            tid = str(claims.get("tid") or "").strip()
            if not tid or tid not in cfg.allowed_tenant_ids:
                raise OidcAuthError(
                    f"Tenant '{tid or '<missing>'}' is not authorized in allowed_tenant_ids.",
                    http_status=403,
                    code=1003,
                )

        got_nonce = str(claims.get("nonce") or "")
        if not expected_nonce or not hmac.compare_digest(got_nonce, expected_nonce):
            raise OidcAuthError("ID token nonce mismatch.", http_status=401, code=1003)

        return claims

    @staticmethod
    def _resolve_role_from_claims(claims: dict[str, Any], cfg: OidcRuntimeConfig) -> str:
        """Resolve role strictly from mapped IdP group claims (fail-closed on Entra overage)."""
        claim_names = claims.get("_claim_names")
        if isinstance(claim_names, dict) and "groups" in claim_names:
            raise OidcAuthError(
                "[1003] OIDC groups overage (_claim_names.groups) detected; refusing login without complete group claims.",
                http_status=403,
                code=1003,
            )
        if claims.get("hasgroups") in (True, "true", "True", 1, "1"):
            raise OidcAuthError(
                "[1003] OIDC groups overage (hasgroups) detected; refusing login without complete group claims.",
                http_status=403,
                code=1003,
            )

        raw_groups = claims.get(cfg.groups_claim)
        group_vals: list[str] = []
        if isinstance(raw_groups, list):
            group_vals = [str(g).strip() for g in raw_groups if str(g or "").strip()]
        elif isinstance(raw_groups, str) and raw_groups.strip():
            group_vals = [raw_groups.strip()]

        matched_roles: list[str] = []
        for g in group_vals:
            mapped = cfg.role_mapping.get(g)
            if mapped:
                matched_roles.append(mapped)

        if matched_roles:
            if "admin" in matched_roles:
                return "admin"
            for r in matched_roles:
                if r not in ("member", "guest"):
                    return r
            if "member" in matched_roles:
                return "member"
            return matched_roles[0]

        if cfg.unmapped_role_policy == "member":
            return "member"
        if cfg.unmapped_role_policy == "guest":
            return "guest"
        raise OidcAuthError(
            "[1003] Access denied: no OIDC group matches role_mapping and unmapped_role_policy='deny'.",
            http_status=403,
            code=1003,
        )

    async def _resolve_invite_base_origin(self) -> str:
        """Resolve canonical HTTPS base origin for generated invite links (zero hidden defaults)."""
        try:
            active_row = await self._driver._query_database(
                "SELECT (public.fn_resolve_setting('identity.active_auth_provider'))->>'value' AS prov_cp;",
                [],
            )
            prov_cp = str((active_row or {}).get("prov_cp") or "").strip()
            if prov_cp:
                prow = await self._driver._query_database(
                    "SELECT data->>'redirect_base_url' AS rurl FROM public.catalog_nodes WHERE class_path = $1::text AND kind = 'entity' LIMIT 1;",
                    [prov_cp],
                )
                raw_rurl = str((prow or {}).get("rurl") or "").strip()
                if raw_rurl:
                    return canonicalize_redirect_origin(raw_rurl)
        except Exception as exc:
            logger.debug("Optional identity.provider redirect_base_url lookup failed: %s", exc)

        wrow = await self._driver._query_database(
            "SELECT data->>'public_host' AS public_host FROM public.catalog_nodes WHERE class_path = 'http.portal' AND kind = 'worker' LIMIT 1;",
            [],
        )
        host = str((wrow or {}).get("public_host") or "").strip()
        if not host or any(ch in host for ch in ("/", "\\", "?", "#", " ", "\r", "\n", "\x00")):
            raise OidcAuthError(
                "[1004] Cannot build invite URL: configure redirect_base_url on the active OIDC provider or http.portal.public_host.",
                http_status=400,
                code=1004,
            )
        return f"https://{host}"

    async def create_invite(
        self,
        *,
        role_id: Any,
        expires_in_hours: Any,
        allowed_email: Any = "",
        room_ids: Any = None,
        note: Any = "",
        created_by_principal: str = "system",
    ) -> dict[str, Any]:
        """Create a single-use OIDC invite stored as SHA-256 hash in public.data_records."""
        if not isinstance(role_id, str):
            raise OidcAuthError("[1004] role_id must be 'member' or 'guest'.", http_status=400, code=1004)
        clean_role = role_id.strip().lower()
        if clean_role not in _INVITE_ALLOWED_ROLES:
            raise OidcAuthError("[1004] role_id must be strictly 'member' or 'guest'.", http_status=400, code=1004)

        if isinstance(expires_in_hours, bool) or not isinstance(expires_in_hours, int):
            raise OidcAuthError("[1004] expires_in_hours must be an integer between 1 and 168.", http_status=400, code=1004)
        if expires_in_hours < 1 or expires_in_hours > _INVITE_MAX_HOURS:
            raise OidcAuthError(f"[1004] expires_in_hours must be between 1 and {_INVITE_MAX_HOURS}.", http_status=400, code=1004)

        if allowed_email is None:
            clean_email = ""
        elif not isinstance(allowed_email, str):
            raise OidcAuthError("[1004] allowed_email must be a string.", http_status=400, code=1004)
        else:
            clean_email = allowed_email.strip().lower()
        if clean_email:
            if len(clean_email) > 254 or not _INVITE_EMAIL_RE.match(clean_email):
                raise OidcAuthError("[1004] allowed_email must be a valid email address (max 254 chars).", http_status=400, code=1004)

        if room_ids is None:
            raw_rooms: list[Any] = []
        elif not isinstance(room_ids, list):
            raise OidcAuthError("[1004] room_ids must be an array of room ID strings.", http_status=400, code=1004)
        else:
            raw_rooms = room_ids
        clean_rooms: list[str] = []
        seen_rooms: set[str] = set()
        for item in raw_rooms:
            if not isinstance(item, str):
                raise OidcAuthError("[1004] Each entry in room_ids must be a string.", http_status=400, code=1004)
            rid = item.strip()
            if not rid or rid in seen_rooms:
                continue
            seen_rooms.add(rid)
            clean_rooms.append(rid)
        if len(clean_rooms) > _INVITE_MAX_ROOMS:
            raise OidcAuthError(f"[1004] room_ids cannot exceed {_INVITE_MAX_ROOMS} rooms.", http_status=400, code=1004)

        if note is None:
            clean_note = ""
        elif not isinstance(note, str):
            raise OidcAuthError("[1004] note must be a string.", http_status=400, code=1004)
        else:
            clean_note = note.strip()
        if len(clean_note) > 240:
            raise OidcAuthError("[1004] note must be 240 characters or fewer.", http_status=400, code=1004)

        role_row = await self._driver._query_database(
            "SELECT node_id FROM public.catalog_nodes WHERE kind = 'role' AND node_id = $1::text AND enabled = true LIMIT 1;",
            [clean_role],
        )
        if not role_row:
            raise OidcAuthError(f"[1004] Role '{clean_role}' does not exist or is disabled.", http_status=400, code=1004)

        if clean_rooms:
            room_rows = await self._driver._query_database_all(
                "SELECT node_id, COALESCE(data->>'type', '') AS room_type "
                "FROM public.catalog_nodes "
                "WHERE kind = 'room' AND node_id = ANY($1::text[]) AND enabled IS NOT FALSE;",
                [clean_rooms],
            )
            found_rooms = {str(r.get("node_id") or "").strip(): str(r.get("room_type") or "").strip().lower() for r in room_rows}
            for rid in clean_rooms:
                if rid not in found_rooms:
                    raise OidcAuthError(f"[1004] Room '{rid}' does not exist or is disabled.", http_status=400, code=1004)
                rtype = found_rooms[rid]
                if rtype != "public":
                    raise OidcAuthError(
                        f"[1004] Only enabled public rooms can be auto-joined via OIDC invite (room '{rid}' is '{rtype}').",
                        http_status=400,
                        code=1004,
                    )

        base_origin = await self._resolve_invite_base_origin()

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        invite_id = f"inv_{secrets.token_hex(8)}"
        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        created_at_iso = now_dt.isoformat().replace("+00:00", "Z")
        expires_at_iso = (now_dt + timedelta(hours=expires_in_hours)).isoformat().replace("+00:00", "Z")
        actor = str(created_by_principal or "system").strip() or "system"

        rec_data = {
            "invite_id": invite_id,
            "role_id": clean_role,
            "allowed_email": clean_email,
            "room_ids": clean_rooms,
            "note": clean_note,
            "status": "pending",
            "created_by_principal": actor,
            "created_at": created_at_iso,
            "expires_at": expires_at_iso,
            "redeemed_by_principal": "",
            "redeemed_at": "",
            "revoked_by_principal": "",
            "revoked_at": "",
        }
        await self._driver._execute_database_query(
            "INSERT INTO public.data_records ("
            "  class_path, domain, external_key, owner_principal_id, data, created_at, updated_at"
            ") VALUES ("
            "  'identity.invite', 'identity', $1::text, $2::text, $3::jsonb, clock_timestamp(), clock_timestamp()"
            ");",
            [f"sha256:{token_hash}", actor, json.dumps(rec_data)],
            action="execute",
        )
        await self._write_audit_event(
            actor,
            "OIDC_INVITE_CREATED",
            invite_id,
            {
                "invite_id": invite_id,
                "role_id": clean_role,
                "has_email_lock": bool(clean_email),
                "room_count": len(clean_rooms),
                "expires_at": expires_at_iso,
            },
        )
        invite_url = f"{base_origin}/?invite={raw_token}"
        return {
            "status": "ok",
            "invite_id": invite_id,
            "invite_url": invite_url,
            "role_id": clean_role,
            "allowed_email": clean_email,
            "room_ids": clean_rooms,
            "note": clean_note,
            "invite_status": "pending",
            "created_by_principal": actor,
            "created_at": created_at_iso,
            "expires_at": expires_at_iso,
        }

    async def list_invites(self, *, limit: Any = 100) -> dict[str, Any]:
        """List OIDC invites without ever exposing raw tokens or SHA-256 hashes."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
            raise OidcAuthError("[1004] limit must be an integer between 1 and 500.", http_status=400, code=1004)
        rows = await self._driver._query_database_all(
            "SELECT data FROM public.data_records "
            "WHERE class_path = 'identity.invite' "
            "ORDER BY created_at DESC "
            "LIMIT $1::int;",
            [limit],
        )
        now_dt = datetime.now(timezone.utc)
        invites: list[dict[str, Any]] = []
        for row in rows:
            raw_d = row.get("data")
            d = json.loads(raw_d) if isinstance(raw_d, str) else (dict(raw_d) if isinstance(raw_d, dict) else {})
            stored_status = str(d.get("status") or "pending").strip().lower()
            exp_dt = _parse_iso_utc(d.get("expires_at"))
            eff_status = "expired" if (stored_status == "pending" and exp_dt is not None and exp_dt <= now_dt) else stored_status
            invites.append({
                "invite_id": str(d.get("invite_id") or ""),
                "role_id": str(d.get("role_id") or ""),
                "allowed_email": str(d.get("allowed_email") or ""),
                "room_ids": [str(r) for r in (d.get("room_ids") if isinstance(d.get("room_ids"), list) else [])],
                "note": str(d.get("note") or ""),
                "status": eff_status,
                "created_by_principal": str(d.get("created_by_principal") or ""),
                "created_at": str(d.get("created_at") or ""),
                "expires_at": str(d.get("expires_at") or ""),
                "redeemed_by_principal": str(d.get("redeemed_by_principal") or ""),
                "redeemed_at": str(d.get("redeemed_at") or ""),
                "revoked_by_principal": str(d.get("revoked_by_principal") or ""),
                "revoked_at": str(d.get("revoked_at") or ""),
            })
        return {"status": "ok", "invites": invites, "count": len(invites)}

    async def revoke_invite(self, *, invite_id: Any, revoked_by_principal: str = "system") -> dict[str, Any]:
        """Atomically transition a pending non-expired invite to revoked."""
        if not isinstance(invite_id, str):
            raise OidcAuthError("[1004] invite_id must be a non-empty string.", http_status=400, code=1004)
        clean_id = invite_id.strip()
        if not clean_id:
            raise OidcAuthError("[1004] invite_id is required.", http_status=400, code=1004)
        actor = str(revoked_by_principal or "system").strip() or "system"
        now_iso = _utc_now_iso()
        updated = await self._driver._execute_database_query(
            "UPDATE public.data_records "
            "SET data = data || jsonb_build_object("
            "        'status', 'revoked', "
            "        'revoked_by_principal', $2::text, "
            "        'revoked_at', $3::text"
            "    ), "
            "    updated_at = clock_timestamp() "
            "WHERE class_path = 'identity.invite' "
            "  AND data->>'invite_id' = $1::text "
            "  AND data->>'status' = 'pending' "
            "  AND (data->>'expires_at')::timestamptz > NOW() "
            "RETURNING data;",
            [clean_id, actor, now_iso],
            action="execute_returning",
        )
        if not updated:
            cur = await self._driver._query_database(
                "SELECT data->>'status' AS status, data->>'expires_at' AS expires_at "
                "FROM public.data_records "
                "WHERE class_path = 'identity.invite' AND data->>'invite_id' = $1::text "
                "LIMIT 1;",
                [clean_id],
            )
            if not cur:
                raise OidcAuthError(f"[1004] Invite '{clean_id}' not found.", http_status=404, code=1004)
            cur_st = str(cur.get("status") or "").strip().lower()
            exp_dt = _parse_iso_utc(cur.get("expires_at"))
            if cur_st == "pending" and exp_dt is not None and exp_dt <= datetime.now(timezone.utc):
                raise OidcAuthError(f"[1004] Invite '{clean_id}' has already expired.", http_status=400, code=1004)
            raise OidcAuthError(f"[1004] Invite '{clean_id}' cannot be revoked (status: {cur_st or 'unknown'}).", http_status=400, code=1004)
        await self._write_audit_event(
            actor,
            "OIDC_INVITE_REVOKED",
            clean_id,
            {"invite_id": clean_id, "status": "revoked"},
        )
        return {"status": "ok", "invite_id": clean_id, "invite_status": "revoked", "revoked_at": now_iso}

    async def _auto_join_invited_rooms(self, principal_id: str, role_id: str, room_ids: list[str]) -> list[str]:
        """Grant membership in validated public invited rooms and bootstrap default rooms."""
        joined: list[str] = []
        clean_rooms = [str(r or "").strip() for r in (room_ids or []) if str(r or "").strip()]
        if clean_rooms:
            room_rows = await self._driver._query_database_all(
                "SELECT node_id, COALESCE(data->>'type', '') AS room_type "
                "FROM public.catalog_nodes "
                "WHERE kind = 'room' AND node_id = ANY($1::text[]) AND enabled IS NOT FALSE;",
                [clean_rooms],
            )
            room_map = {str(r.get("node_id") or "").strip(): str(r.get("room_type") or "").strip().lower() for r in room_rows}
            now_ts = time.time()
            for rid in clean_rooms:
                rtype = room_map.get(rid, "")
                if rtype != "public":
                    continue
                await self._driver._execute_database_query(
                    "INSERT INTO public.room_memberships (principal_id, room_id, joined_at) "
                    "VALUES ($1::text, $2::text, $3::double precision) "
                    "ON CONFLICT (principal_id, room_id) DO NOTHING;",
                    [principal_id, rid, now_ts],
                    action="execute",
                )
                joined.append(rid)

        if role_id != "guest":
            try:
                await self._driver._execute_database_query(
                    "SELECT public.fn_bootstrap_principal_rooms($1::text, $2::text) AS bootstrapped;",
                    [principal_id, role_id],
                    action="execute_returning",
                )
            except Exception as exc:
                logger.warning("fn_bootstrap_principal_rooms failed for invited user %s: %s", principal_id, exc)
        return joined

    async def resolve_or_provision_oidc_user(
        self,
        claims: dict[str, Any],
        cfg: OidcRuntimeConfig,
        *,
        invite_token_hash: str = "",
    ) -> dict[str, Any]:
        """
        Bind strictly by `(iss, sub)` (never by email or preferred_username).
        Looks up existing user BEFORE group->role mapping so `principal_operator` and
        `oidc_role_sync == false` users are never locked out under `unmapped_role_policy='deny'`.
        Syncs role for enabled role-synced users and immediately revokes prior sessions on change.
        """
        iss = str(claims.get("iss") or "").strip().rstrip("/")
        sub = str(claims.get("sub") or "").strip()
        if iss != cfg.issuer_url or not sub:
            raise OidcAuthError("[1003] OIDC issuer/subject binding mismatch.", http_status=403, code=1003)

        if cfg.allowed_tenant_ids:
            tid = str(claims.get("tid") or "").strip()
            if not tid or tid not in cfg.allowed_tenant_ids:
                raise OidcAuthError(
                    f"[1003] Tenant '{tid or '<missing>'}' is not authorized in allowed_tenant_ids.",
                    http_status=403,
                    code=1003,
                )

        existing = await self._driver._query_database(
            "SELECT class_path, node_id, title, enabled, data "
            "FROM public.catalog_nodes "
            "WHERE kind = 'user' "
            "  AND data->'oidc'->>'iss' = $1::text "
            "  AND data->'oidc'->>'sub' = $2::text "
            "LIMIT 1;",
            [iss, sub],
        )

        raw_name = (
            claims.get("preferred_username")
            or claims.get("name")
            or claims.get("email")
            or f"SSO-{sub[:8]}"
        )
        display_name = str(raw_name).strip()[:64] or f"SSO-{sub[:8]}"

        if isinstance(existing, dict) and existing.get("node_id"):
            pid = str(existing["node_id"]).strip()
            if existing.get("enabled") is False:
                raise OidcAuthError(f"[1003] Account '{pid}' is disabled.", http_status=403, code=1003)
            raw_d = existing.get("data")
            edata = json.loads(raw_d) if isinstance(raw_d, str) else (dict(raw_d) if isinstance(raw_d, dict) else {})
            current_role = str(edata.get("role") or "member").strip().lower()
            role_sync_enabled = pid != "principal_operator" and edata.get("oidc_role_sync") is not False

            if invite_token_hash:
                await self._write_audit_event(
                    pid,
                    "OIDC_INVITE_SKIPPED_EXISTING",
                    pid,
                    {"principal_id": pid, "invite_hash_prefix": str(invite_token_hash)[:12]},
                )

            if not role_sync_enabled:
                role_row = await self._driver._query_database(
                    "SELECT node_id FROM public.catalog_nodes WHERE kind = 'role' AND node_id = $1::text AND enabled = true LIMIT 1;",
                    [current_role],
                )
                if not role_row:
                    raise OidcAuthError(
                        f"[1003] Assigned role '{current_role}' does not exist or is disabled.",
                        http_status=403,
                        code=1003,
                    )
                if pid != "principal_operator" and display_name and not str(existing.get("title") or "").strip():
                    await self._driver._execute_database_query(
                        "UPDATE public.catalog_nodes "
                        "SET title = $2::text, "
                        "    data = jsonb_set(data, '{display_name}', to_jsonb($2::text), true), "
                        "    updated_at = EXTRACT(EPOCH FROM clock_timestamp()) "
                        "WHERE node_id = $1::text AND kind = 'user';",
                        [pid, display_name],
                        action="execute",
                    )
                return {"principal_id": pid, "role": current_role}

            target_role = self._resolve_role_from_claims(claims, cfg)
            role_row = await self._driver._query_database(
                "SELECT node_id FROM public.catalog_nodes WHERE kind = 'role' AND node_id = $1::text AND enabled = true LIMIT 1;",
                [target_role],
            )
            if not role_row:
                raise OidcAuthError(
                    f"[1003] Mapped role '{target_role}' does not exist or is disabled.",
                    http_status=403,
                    code=1003,
                )
            if current_role != target_role:
                await self._driver._execute_database_query(
                    "UPDATE public.catalog_nodes "
                    "SET data = jsonb_set(data, '{role}', to_jsonb($2::text), true), "
                    "    updated_at = EXTRACT(EPOCH FROM clock_timestamp()) "
                    "WHERE node_id = $1::text AND kind = 'user';",
                    [pid, target_role],
                    action="execute",
                )
                await self.revoke_principal_sessions(pid)
            elif pid != "principal_operator" and display_name and not str(existing.get("title") or "").strip():
                await self._driver._execute_database_query(
                    "UPDATE public.catalog_nodes "
                    "SET title = $2::text, "
                    "    data = jsonb_set(data, '{display_name}', to_jsonb($2::text), true), "
                    "    updated_at = EXTRACT(EPOCH FROM clock_timestamp()) "
                    "WHERE node_id = $1::text AND kind = 'user';",
                    [pid, display_name],
                    action="execute",
                )
            return {"principal_id": pid, "role": target_role}

        # Auto-provision new (iss, sub) user with zero npubs
        sub_digest = hashlib.sha256(f"{iss}\x00{sub}".encode("utf-8")).hexdigest()[:24]
        pid = f"ident_oidc_{sub_digest}"
        cp = f"identity.user.{pid}"
        clean_inv_hash = str(invite_token_hash or "").strip().lower()

        if clean_inv_hash:
            claim_email = str(claims.get("email") or "").strip().lower()
            email_verified = claims.get("email_verified") is True
            now_iso = _utc_now_iso()
            redeemed_rows = await self._driver._execute_database_query(
                "UPDATE public.data_records "
                "SET data = data || jsonb_build_object("
                "        'status', 'redeemed', "
                "        'redeemed_by_principal', $4::text, "
                "        'redeemed_at', $5::text"
                "    ), "
                "    updated_at = clock_timestamp() "
                "WHERE class_path = 'identity.invite' "
                "  AND external_key = 'sha256:' || $1::text "
                "  AND data->>'status' = 'pending' "
                "  AND (data->>'expires_at')::timestamptz > NOW() "
                "  AND ("
                "      COALESCE(data->>'allowed_email', '') = '' "
                "      OR ($2::boolean IS TRUE AND lower(data->>'allowed_email') = lower($3::text))"
                "  ) "
                "RETURNING data;",
                [clean_inv_hash, email_verified, claim_email, pid, now_iso],
                action="execute_returning",
            )
            if not redeemed_rows:
                diag = await self._driver._query_database(
                    "SELECT data->>'status' AS status, data->>'expires_at' AS expires_at, "
                    "       COALESCE(data->>'allowed_email', '') AS allowed_email "
                    "FROM public.data_records "
                    "WHERE class_path = 'identity.invite' AND external_key = 'sha256:' || $1::text "
                    "LIMIT 1;",
                    [clean_inv_hash],
                )
                if not diag:
                    raise OidcAuthError(
                        "[1003] Invite link is invalid.",
                        http_status=403,
                        code=1003,
                        redirect_error_code="invite_invalid",
                    )
                d_status = str(diag.get("status") or "").strip().lower()
                exp_dt = _parse_iso_utc(diag.get("expires_at"))
                allowed_email_val = str(diag.get("allowed_email") or "").strip().lower()
                if d_status == "revoked":
                    raise OidcAuthError(
                        "[1003] This invite link has been revoked.",
                        http_status=403,
                        code=1003,
                        redirect_error_code="invite_revoked",
                    )
                if d_status == "redeemed":
                    raise OidcAuthError(
                        "[1003] This invite link has already been used.",
                        http_status=403,
                        code=1003,
                        redirect_error_code="invite_redeemed",
                    )
                if exp_dt is not None and exp_dt <= datetime.now(timezone.utc):
                    raise OidcAuthError(
                        "[1003] This invite link has expired.",
                        http_status=403,
                        code=1003,
                        redirect_error_code="invite_expired",
                    )
                if allowed_email_val and not email_verified:
                    raise OidcAuthError(
                        "[1003] Your identity provider did not return a verified email address required by this invite.",
                        http_status=403,
                        code=1003,
                        redirect_error_code="invite_email_unverified",
                    )
                if allowed_email_val and claim_email != allowed_email_val:
                    raise OidcAuthError(
                        "[1003] Your SSO account email does not match the email authorized for this invite.",
                        http_status=403,
                        code=1003,
                        redirect_error_code="invite_email_mismatch",
                    )
                raise OidcAuthError(
                    "[1003] Invite link cannot be redeemed.",
                    http_status=403,
                    code=1003,
                    redirect_error_code="invite_invalid",
                )

            raw_inv = redeemed_rows[0].get("data")
            inv_data = json.loads(raw_inv) if isinstance(raw_inv, str) else (dict(raw_inv) if isinstance(raw_inv, dict) else {})
            target_role = str(inv_data.get("role_id") or "").strip().lower()
            invite_id = str(inv_data.get("invite_id") or "").strip()
            inv_rooms = inv_data.get("room_ids") if isinstance(inv_data.get("room_ids"), list) else []
            if target_role not in _INVITE_ALLOWED_ROLES:
                raise OidcAuthError(
                    "[1003] Invite role is not permitted.",
                    http_status=403,
                    code=1003,
                    redirect_error_code="invite_invalid",
                )
            role_row = await self._driver._query_database(
                "SELECT node_id FROM public.catalog_nodes WHERE kind = 'role' AND node_id = $1::text AND enabled = true LIMIT 1;",
                [target_role],
            )
            if not role_row:
                raise OidcAuthError(
                    f"[1003] Invited role '{target_role}' does not exist or is disabled.",
                    http_status=403,
                    code=1003,
                    redirect_error_code="invite_invalid",
                )
            user_data = {
                "type": "user",
                "role": target_role,
                "display_name": display_name,
                "avatar_icon": "🔐",
                "avatar": {"type": "emoji", "value": "🔐"},
                "oidc": {"iss": iss, "sub": sub},
                "oidc_role_sync": False,
                "oidc_invite_id": invite_id,
            }
            now_ts = time.time()
            await self._driver._execute_database_query(
                "INSERT INTO public.catalog_nodes ("
                "  class_path, parent_class_path, node_id, kind, domain, tier,"
                "  title, description, owner_principal_id, version_num, enabled,"
                "  is_locked, allowed_surfaces, input_schema, output_schema, data,"
                "  created_at, updated_at"
                ") VALUES ("
                "  $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',"
                "  $3::text, 'Enterprise OIDC user identity (invited).', 'principal_operator', 1, true,"
                "  false, ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb, $4::jsonb,"
                "  $5::double precision, $5::double precision"
                ");",
                [cp, pid, display_name, json.dumps(user_data), now_ts],
                action="execute",
            )
            joined_rooms = await self._auto_join_invited_rooms(pid, target_role, inv_rooms)
            await self._write_audit_event(
                pid,
                "OIDC_INVITE_REDEEMED",
                invite_id or pid,
                {
                    "invite_id": invite_id,
                    "principal_id": pid,
                    "role_id": target_role,
                    "joined_rooms_count": len(joined_rooms),
                },
            )
            return {"principal_id": pid, "role": target_role}

        target_role = self._resolve_role_from_claims(claims, cfg)
        role_row = await self._driver._query_database(
            "SELECT node_id FROM public.catalog_nodes WHERE kind = 'role' AND node_id = $1::text AND enabled = true LIMIT 1;",
            [target_role],
        )
        if not role_row:
            raise OidcAuthError(
                f"[1003] Mapped role '{target_role}' does not exist or is disabled.",
                http_status=403,
                code=1003,
            )
        user_data = {
            "type": "user",
            "role": target_role,
            "display_name": display_name,
            "avatar_icon": "🔐",
            "avatar": {"type": "emoji", "value": "🔐"},
            "oidc": {"iss": iss, "sub": sub},
            "oidc_role_sync": True,
        }
        now_ts = time.time()
        await self._driver._execute_database_query(
            "INSERT INTO public.catalog_nodes ("
            "  class_path, parent_class_path, node_id, kind, domain, tier,"
            "  title, description, owner_principal_id, version_num, enabled,"
            "  is_locked, allowed_surfaces, input_schema, output_schema, data,"
            "  created_at, updated_at"
            ") VALUES ("
            "  $1::text, 'identity.user', $2::text, 'user', 'identity', 'user',"
            "  $3::text, 'Enterprise OIDC user identity.', 'principal_operator', 1, true,"
            "  false, ARRAY['edge','http','uds']::text[], '{}'::jsonb, '{}'::jsonb, $4::jsonb,"
            "  $5::double precision, $5::double precision"
            ");",
            [cp, pid, display_name, json.dumps(user_data), now_ts],
            action="execute",
        )
        return {"principal_id": pid, "role": target_role}

    def _require_ekv(self) -> Any:
        state = getattr(self._driver, "state", None)
        if state is None or not hasattr(state, "get") or not hasattr(state, "set"):
            raise OidcAuthError(
                "[1003] Security state (EKV) unavailable: session operation rejected (fail-closed).",
                http_status=503,
                code=1003,
            )
        return state

    async def _getdel_ekv(self, key: str) -> Any:
        state = self._require_ekv()
        if hasattr(state, "getdel"):
            return await state.getdel(key)
        if hasattr(state, "execute_command"):
            try:
                return await state.execute_command("GETDEL", key)
            except Exception:
                pass
        val = await state.get(key)
        if val is not None and hasattr(state, "delete"):
            await state.delete(key)
        return val

    async def _write_audit_event(self, actor_pid: str, action: str, resource: str, payload_obj: dict[str, Any]) -> None:
        ts_val = time.time()
        entry_id = f"aud_auth_{secrets.token_hex(8)}"
        payload_json = json.dumps(payload_obj, separators=(",", ":"), sort_keys=True)
        try:
            prev_row = await self._driver._query_database(
                "SELECT COALESCE(entry_hash, '') AS entry_hash FROM public.audit_ledger ORDER BY timestamp DESC, entry_id DESC LIMIT 1;",
                [],
            )
            prev_hash = str((prev_row or {}).get("entry_hash") or "").strip()
            chain_input = f"{entry_id}|{actor_pid}|{action}|{resource}|{payload_json}|{prev_hash}".encode("utf-8")
            entry_hash = hashlib.sha256(chain_input).hexdigest()[:64].ljust(64, "0")
            await self._driver._execute_database_query(
                "INSERT INTO public.audit_ledger (entry_id, timestamp, actor_principal_id, action, resource, payload, prev_hash, entry_hash) "
                "VALUES ($1::text, $2::double precision, $3::text, $4::text, $5::text, $6::jsonb, NULLIF($7::text, '')::char(64), $8::char(64));",
                [entry_id, ts_val, actor_pid, action, resource, payload_json, prev_hash or "", entry_hash],
                action="execute",
            )
        except Exception as exc:
            logger.warning("Failed writing auth audit_ledger event %s: %s", action, exc)

    async def _publish_session_revoked(
        self,
        principal_id: str = "",
        sid_hashes: list[str] | None = None,
        *,
        revoke_all: bool = False,
        revoke_schnorr: bool = False,
    ) -> None:
        bus = getattr(self._driver, "bus", None)
        if bus is None or not hasattr(bus, "publish"):
            return
        payload = json.dumps({
            "type": "SESSION_REVOKED",
            "principal_id": principal_id,
            "sid_hashes": list(sid_hashes or []),
            "revoke_all": bool(revoke_all),
            "revoke_schnorr": bool(revoke_schnorr),
            "timestamp": time.time(),
        })
        try:
            pub_fn = getattr(bus, "publish")
            if asyncio.iscoroutinefunction(pub_fn):
                await pub_fn("portal:events:broadcast", payload)
            else:
                pub_fn("portal:events:broadcast", payload)
        except Exception as exc:
            logger.debug("Failed publishing SESSION_REVOKED: %s", exc)

    async def mint_session(
        self,
        *,
        principal_id: str,
        iss: str,
        sub: str,
        abs_ttl_sec: int,
        idle_ttl_sec: int,
        id_token: str = "",
    ) -> dict[str, Any]:
        """Mint a 384-bit opaque session cookie + ML-DSA-87 signed EKV envelope."""
        state = self._require_ekv()
        priv_der, _pub_der, key_id = self._get_signing_keys()
        sid = secrets.token_urlsafe(48)
        sid_hash = hashlib.sha384(sid.encode("utf-8")).hexdigest()
        csrf_token = secrets.token_urlsafe(32)
        csrf_hash = hashlib.sha384(csrf_token.encode("utf-8")).hexdigest()
        now = int(time.time())
        exp = now + max(1, int(abs_ttl_sec))
        idle_exp = min(now + max(1, int(idle_ttl_sec)), exp)
        claims = {
            "sid_hash": sid_hash,
            "principal_id": principal_id,
            "iss": iss,
            "sub": sub,
            "iat": now,
            "exp": exp,
            "idle_exp": idle_exp,
            "csrf_hash": csrf_hash,
        }
        signed_tok = sign_json_token(claims, priv_der, key_id=key_id, context=CTX_SESSION_V1)
        record = {
            "signed_token": signed_tok,
            "csrf_token": csrf_token,
            "id_token": id_token,
        }
        ttl_remaining = max(1, exp - now)
        await state.set(f"auth:session:{sid_hash}", json.dumps(record), ex=ttl_remaining)
        idx_key = f"auth:principal_sessions:{principal_id}"
        if hasattr(state, "sadd"):
            await state.sadd(idx_key, sid_hash)
            if hasattr(state, "expire"):
                await state.expire(idx_key, max(ttl_remaining, 86400))
        elif hasattr(state, "hset"):
            await state.hset(idx_key, sid_hash, str(exp))
            if hasattr(state, "expire"):
                await state.expire(idx_key, max(ttl_remaining, 86400))
        return {
            "cookie_value": sid,
            "sid_hash": sid_hash,
            "csrf_token": csrf_token,
            "principal_id": principal_id,
            "iat": now,
            "exp": exp,
            "idle_exp": idle_exp,
            "ttl_sec": ttl_remaining,
            "suite": SUITE_MLDSA87,
        }

    async def verify_session(
        self,
        cookie_value: str,
        *,
        expected_csrf: str | None = None,
        require_csrf: bool = False,
        touch_idle: bool = False,
        origin_surface: str = "http",
        client_ip: str = "",
        idle_ttl_sec: int | None = None,
    ) -> dict[str, Any]:
        """
        Verify opaque cookie -> SHA-384 EKV lookup -> ML-DSA-87 signature -> exp/idle_exp -> CSRF
        -> live Postgres principal lookup (never trusts stale cached role).
        """
        raw_sid = str(cookie_value or "").strip()
        if not raw_sid:
            raise OidcAuthError("Authentication required: missing session cookie.", http_status=401, code=1003)

        state = self._require_ekv()
        priv_der, pub_spki_der, key_id = self._get_signing_keys()
        sid_hash = hashlib.sha384(raw_sid.encode("utf-8")).hexdigest()
        ekv_key = f"auth:session:{sid_hash}"

        raw_rec = await state.get(ekv_key)
        if not raw_rec:
            raise OidcAuthError("Session expired or revoked.", http_status=401, code=1003)
        try:
            rec = json.loads(raw_rec) if isinstance(raw_rec, (str, bytes, bytearray)) else dict(raw_rec)
        except Exception as exc:
            await self.revoke_session_by_hash(sid_hash)
            raise OidcAuthError("Corrupted session record rejected.", http_status=401, code=1003) from exc

        signed_tok = rec.get("signed_token")
        try:
            claims = verify_json_token(signed_tok, pub_spki_der, context=CTX_SESSION_V1)
        except PqcVerificationError as exc:
            logger.warning("Rejected tampered/invalid ML-DSA-87 session %s: %s", sid_hash[:12], exc)
            raise OidcAuthError("Session signature verification failed.", http_status=401, code=1003) from exc

        if not hmac.compare_digest(str(claims.get("sid_hash") or ""), sid_hash):
            raise OidcAuthError("Session identifier binding mismatch.", http_status=401, code=1003)

        pid = str(claims.get("principal_id") or "").strip()
        if not pid:
            raise OidcAuthError("Session missing principal binding.", http_status=401, code=1003)

        now = int(time.time())
        exp = int(claims.get("exp") or 0)
        idle_exp = int(claims.get("idle_exp") or 0)
        if now >= exp or now >= idle_exp:
            await self.revoke_session_by_hash(sid_hash, principal_id=pid)
            raise OidcAuthError("Session has expired.", http_status=401, code=1003)

        if client_ip and hasattr(state, "hget"):
            if await state.hget("security:banned_ips", client_ip):
                raise OidcAuthError("Access permanently revoked.", http_status=403, code=1003)

        if require_csrf:
            got_csrf = str(expected_csrf or "").strip()
            if not got_csrf:
                raise OidcAuthError("Forbidden: missing X-Flock-CSRF token.", http_status=403, code=1003)
            got_csrf_hash = hashlib.sha384(got_csrf.encode("utf-8")).hexdigest()
            exp_csrf_hash = str(claims.get("csrf_hash") or "")
            if not exp_csrf_hash or not hmac.compare_digest(got_csrf_hash, exp_csrf_hash):
                raise OidcAuthError("Forbidden: invalid CSRF token.", http_status=403, code=1003)

        # Load live principal/role/capabilities from Postgres per request
        try:
            principal = await self._driver._load_principal_from_db(
                pid,
                origin_surface=origin_surface,
                hop_surface=origin_surface,
                parent_run_id=None,
            )
        except CapabilityDeniedException as exc:
            await self.revoke_principal_sessions(pid)
            raise OidcAuthError("Account disabled or revoked.", http_status=403, code=1003) from exc
        if principal.get("enabled") is False:
            await self.revoke_principal_sessions(pid)
            raise OidcAuthError("Account disabled.", http_status=403, code=1003)

        # Guardrail 2: Advance sliding idle_exp strictly on active API/WS requests (touch_idle=True),
        # capped strictly at min(now + idle_ttl_sec, exp) with EKV TTL = max(1, exp - now).
        if touch_idle:
            eff_idle = idle_ttl_sec
            if eff_idle is None:
                idle_row = await self._driver._query_database(
                    "SELECT ((public.fn_resolve_setting('identity.session_idle_ttl_sec'))->>'value')::int AS idle_ttl_sec;",
                    [],
                )
                eff_idle = int((idle_row or {}).get("idle_ttl_sec") or 0)
            if eff_idle and eff_idle > 0:
                # Break-glass sessions set iss='flockv:break_glass' and should never extend past exp anyway
                new_idle_exp = min(now + eff_idle, exp)
                if new_idle_exp > idle_exp:
                    updated_claims = dict(claims)
                    updated_claims["idle_exp"] = new_idle_exp
                    resigned = sign_json_token(updated_claims, priv_der, key_id=key_id, context=CTX_SESSION_V1)
                    rec["signed_token"] = resigned
                    rem_ttl = max(1, exp - now)
                    await state.set(ekv_key, json.dumps(rec), ex=rem_ttl)
                    idle_exp = new_idle_exp

        principal["session"] = {
            "sid_hash": sid_hash,
            "iss": str(claims.get("iss") or ""),
            "sub": str(claims.get("sub") or ""),
            "iat": int(claims.get("iat") or now),
            "exp": exp,
            "idle_exp": idle_exp,
            "csrf_token": str(rec.get("csrf_token") or ""),
            "id_token": str(rec.get("id_token") or ""),
            "suite": str(signed_tok.get("suite") or SUITE_MLDSA87),
        }
        return principal

    async def revoke_session_by_hash(self, sid_hash: str, *, principal_id: str = "") -> None:
        state = getattr(self._driver, "state", None)
        if state is None:
            return
        if hasattr(state, "delete"):
            await state.delete(f"auth:session:{sid_hash}")
        if principal_id:
            idx_key = f"auth:principal_sessions:{principal_id}"
            if hasattr(state, "srem"):
                await state.srem(idx_key, sid_hash)
            elif hasattr(state, "hdel"):
                await state.hdel(idx_key, sid_hash)
            await self._publish_session_revoked(principal_id, [sid_hash])

    async def revoke_principal_sessions(self, principal_id: str) -> int:
        state = getattr(self._driver, "state", None)
        clean_pid = str(principal_id or "").strip()
        if state is None or not clean_pid:
            return 0
        idx_key = f"auth:principal_sessions:{clean_pid}"
        hashes: list[str] = []
        try:
            if hasattr(state, "smembers"):
                raw = await state.smembers(idx_key)
                hashes = [str(x.decode() if isinstance(x, bytes) else x).strip() for x in (raw or []) if x]
            elif hasattr(state, "hkeys"):
                raw = await state.hkeys(idx_key)
                hashes = [str(x.decode() if isinstance(x, bytes) else x).strip() for x in (raw or []) if x]
        except Exception:
            hashes = []
        for sh in hashes:
            if hasattr(state, "delete"):
                await state.delete(f"auth:session:{sh}")
        if hasattr(state, "delete"):
            await state.delete(idx_key)
        await self._publish_session_revoked(clean_pid, hashes)
        return len(hashes)

    async def revoke_all_sessions(self, *, revoke_schnorr: bool = False) -> int:
        state = getattr(self._driver, "state", None)
        if state is None:
            return 0
        revoked = 0
        principal_ids: list[str] = []
        if hasattr(state, "keys"):
            try:
                p_keys = await state.keys("auth:principal_sessions:*")
                for pk in p_keys or []:
                    s = pk.decode() if isinstance(pk, bytes) else str(pk)
                    pid = s.split("auth:principal_sessions:", 1)[-1]
                    if pid:
                        principal_ids.append(pid)
                for pid in principal_ids:
                    revoked += await self.revoke_principal_sessions(pid)
                sess_keys = await state.keys("auth:session:*")
                for sk in sess_keys or []:
                    s = sk.decode() if isinstance(sk, bytes) else str(sk)
                    await state.delete(s)
                    revoked += 1
            except Exception as exc:
                logger.warning("revoke_all_sessions error: %s", exc)
        await self._publish_session_revoked(
            "",
            [],
            revoke_all=True,
            revoke_schnorr=bool(revoke_schnorr),
        )
        return revoked

    async def mint_break_glass_session(
        self,
        *,
        principal_id: str = "principal_operator",
        ttl_sec: int = _BREAK_GLASS_MAX_TTL_SEC,
        actor: str = "cli:fos auth break-glass",
    ) -> dict[str, Any]:
        """Host-CLI-only emergency admin session minting (capped at 900s, audited)."""
        clean_pid = str(principal_id or "").strip()
        if not clean_pid:
            raise OidcAuthError("[1004] principal_id is required.", http_status=400, code=1004)
        eff_ttl = int(ttl_sec)
        if eff_ttl < 1 or eff_ttl > _BREAK_GLASS_MAX_TTL_SEC:
            raise OidcAuthError(
                f"[1004] Break-glass TTL must be 1..{_BREAK_GLASS_MAX_TTL_SEC} seconds.",
                http_status=400,
                code=1004,
            )
        p = await self._driver._load_principal_from_db(clean_pid, origin_surface="uds", hop_surface="uds", parent_run_id=None)
        if p.get("enabled") is False or str(p.get("role_id") or "").lower() != "admin":
            raise OidcAuthError(
                f"[1003] Principal '{clean_pid}' must be an enabled admin account for break-glass.",
                http_status=403,
                code=1003,
            )
        minted = await self.mint_session(
            principal_id=clean_pid,
            iss="flockv:break_glass",
            sub=clean_pid,
            abs_ttl_sec=eff_ttl,
            idle_ttl_sec=eff_ttl,
            id_token="",
        )
        await self._write_audit_event(
            clean_pid,
            "BREAK_GLASS_SESSION_MINTED",
            clean_pid,
            {"actor": actor, "sid_hash_prefix": minted["sid_hash"][:16], "ttl_sec": eff_ttl, "exp": minted["exp"]},
        )
        return {
            "cookie_name": SESSION_COOKIE_NAME,
            "cookie_value": minted["cookie_value"],
            "csrf_token": minted["csrf_token"],
            "principal_id": clean_pid,
            "expires_at": minted["exp"],
            "ttl_sec": eff_ttl,
            "suite": minted["suite"],
        }

    # ── Gateway /auth/oidc/* EKV handlers ─────────────────────────────────────

    async def handle_oidc_login(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await self.load_auth_runtime_config()
        if not cfg.oidc_enabled:
            return {"status": "error", "http_status": 404, "error": "OIDC authentication is disabled."}
        state_kv = self._require_ekv()
        client_ip = str(payload.get("client_ip") or "").strip() or "unknown"

        # Per-IP rate limit + outstanding transaction cap
        tx_cnt_key = f"auth:oidc_tx_count:{client_ip}"
        tx_incremented = False
        if hasattr(state_kv, "incr"):
            rl_key = f"auth:oidc_login_rl:{client_ip}"
            cnt = await state_kv.incr(rl_key)
            if cnt == 1 and hasattr(state_kv, "expire"):
                await state_kv.expire(rl_key, _LOGIN_RL_WINDOW_SEC)
            if cnt > _LOGIN_RL_MAX_PER_IP:
                return {"status": "error", "http_status": 429, "error": "Too many OIDC login attempts. Please wait."}

            out_cnt = await state_kv.incr(tx_cnt_key)
            if out_cnt == 1 and hasattr(state_kv, "expire"):
                await state_kv.expire(tx_cnt_key, _TX_TTL_SEC)
            if out_cnt > _TX_MAX_OUTSTANDING_PER_IP:
                await self._decr_tx_count(state_kv, tx_cnt_key)
                return {"status": "error", "http_status": 429, "error": "Too many pending OIDC login transactions."}
            tx_incremented = True

        invite_token_hash = ""
        try:
            raw_invite = str(payload.get("invite_token") or "").strip()
            if raw_invite:
                if not _INVITE_TOKEN_RE.match(raw_invite):
                    raise OidcAuthError(
                        "[1004] Invalid invite token format.",
                        http_status=400,
                        code=1004,
                        redirect_error_code="invite_invalid",
                    )
                invite_token_hash = hashlib.sha256(raw_invite.encode("ascii")).hexdigest()
            return_to = _strip_invite_query_param(validate_return_to(payload.get("return_to")))
            disc = await self.get_discovery_metadata(cfg)
        except OidcAuthError as exc:
            if tx_incremented:
                await self._decr_tx_count(state_kv, tx_cnt_key)
            err_out: dict[str, Any] = {"status": "error", "http_status": exc.http_status, "error": str(exc)}
            if exc.redirect_error_code:
                err_out["redirect_error_code"] = exc.redirect_error_code
            return err_out
        except Exception as exc:
            if tx_incremented:
                await self._decr_tx_count(state_kv, tx_cnt_key)
            return {"status": "error", "http_status": 502, "error": str(exc)}

        state_tok = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = base64_url_no_pad(hashlib.sha256(code_verifier.encode("ascii")).digest())
        tx_binding = secrets.token_urlsafe(32)

        state_hash = hashlib.sha384(state_tok.encode("utf-8")).hexdigest()
        tx_binding_hash = hashlib.sha384(tx_binding.encode("utf-8")).hexdigest()
        redirect_uri = f"{cfg.canonical_origin}/auth/oidc/callback"

        tx_obj = {
            "tx_binding_hash": tx_binding_hash,
            "nonce": nonce,
            "code_verifier": code_verifier,
            "return_to": return_to,
            "client_ip": client_ip,
            "issuer_url": cfg.issuer_url,
            "redirect_uri": redirect_uri,
            "created_at": int(time.time()),
            "invite_token_hash": invite_token_hash,
        }
        await state_kv.set(f"auth:oidc_tx:{state_hash}", json.dumps(tx_obj), ex=_TX_TTL_SEC)

        auth_params = urllib.parse.urlencode({
            "response_type": "code",
            "client_id": cfg.client_id,
            "redirect_uri": redirect_uri,
            "scope": cfg.scopes,
            "state": state_tok,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        })
        auth_ep = str(disc["authorization_endpoint"])
        sep = "&" if "?" in auth_ep else "?"
        return {
            "status": "ok",
            "http_status": 302,
            "location": f"{auth_ep}{sep}{auth_params}",
            "set_tx_cookie": tx_binding,
            "tx_ttl_sec": _TX_TTL_SEC,
        }

    async def handle_oidc_callback(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = await self.load_auth_runtime_config()
        if not cfg.oidc_enabled:
            return {"status": "error", "http_status": 404, "error": "OIDC authentication is disabled."}

        query = payload.get("query_params") if isinstance(payload.get("query_params"), dict) else {}
        if query.get("error"):
            # Never reflect upstream error_description in HTML/response
            return {
                "status": "error",
                "http_status": 400,
                "error": f"OIDC provider returned error ({str(query.get('error'))[:48]}).",
                "redirect_error_code": "oidc_access_denied",
                "clear_tx_cookie": True,
            }

        state_tok = str(query.get("state") or "").strip()
        code = str(query.get("code") or "").strip()
        tx_cookie = str(payload.get("tx_cookie") or "").strip()
        if not state_tok or not code or not tx_cookie:
            return {
                "status": "error",
                "http_status": 400,
                "error": "Missing required OIDC callback state, code, or transaction cookie.",
                "clear_tx_cookie": True,
            }

        # RFC 9207 issuer query parameter validation when provided
        cb_iss = query.get("iss")
        if cb_iss is not None and str(cb_iss).strip().rstrip("/") != cfg.issuer_url.rstrip("/"):
            return {
                "status": "error",
                "http_status": 400,
                "error": "OIDC callback issuer parameter mismatch (RFC 9207).",
                "clear_tx_cookie": True,
            }

        state_hash = hashlib.sha384(state_tok.encode("utf-8")).hexdigest()
        tx_key = f"auth:oidc_tx:{state_hash}"
        raw_tx = await self._getdel_ekv(tx_key)
        if not raw_tx:
            return {
                "status": "error",
                "http_status": 400,
                "error": "OIDC transaction expired, already consumed, or unknown.",
                "redirect_error_code": "oidc_tx_expired",
                "clear_tx_cookie": True,
            }
        try:
            tx = json.loads(raw_tx) if isinstance(raw_tx, (str, bytes, bytearray)) else dict(raw_tx)
        except Exception:
            return {"status": "error", "http_status": 400, "error": "Malformed OIDC transaction state.", "clear_tx_cookie": True}

        got_tx_hash = hashlib.sha384(tx_cookie.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(got_tx_hash, str(tx.get("tx_binding_hash") or "")):
            return {
                "status": "error",
                "http_status": 403,
                "error": "Login CSRF transaction binding mismatch.",
                "clear_tx_cookie": True,
            }

        try:
            safe_return_to = _validate_stored_return_to(tx.get("return_to"))
        except OidcAuthError as exc:
            return {
                "status": "error",
                "http_status": exc.http_status,
                "error": str(exc),
                "clear_tx_cookie": True,
            }

        state_kv = self._require_ekv()
        tx_ip = str(tx.get("client_ip") or "").strip()
        if tx_ip:
            try:
                if hasattr(state_kv, "decr_floor"):
                    await state_kv.decr_floor(f"auth:oidc_tx_count:{tx_ip}", 0)
                elif hasattr(state_kv, "decr"):
                    rem = await state_kv.decr(f"auth:oidc_tx_count:{tx_ip}")
                    if int(rem) <= 0 and hasattr(state_kv, "delete"):
                        await state_kv.delete(f"auth:oidc_tx_count:{tx_ip}")
            except Exception:
                pass

        try:
            disc = await self.get_discovery_metadata(cfg)
            client_secret = resolve_secret_value(cfg.client_secret_ref)
            token_resp = await self._ssrf_fetch_json(
                str(disc["token_endpoint"]),
                cfg=cfg,
                method="POST",
                form_data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": str(tx["redirect_uri"]),
                    "client_id": cfg.client_id,
                    "client_secret": client_secret,
                    "code_verifier": str(tx["code_verifier"]),
                },
            )
            id_token = str(token_resp.get("id_token") or "").strip()
            claims = await self.verify_id_token(
                id_token,
                cfg=cfg,
                expected_nonce=str(tx["nonce"]),
                jwks_uri=str(disc["jwks_uri"]),
            )
            bound = await self.resolve_or_provision_oidc_user(
                claims,
                cfg,
                invite_token_hash=str(tx.get("invite_token_hash") or "").strip(),
            )
            minted = await self.mint_session(
                principal_id=bound["principal_id"],
                iss=str(claims["iss"]).rstrip("/"),
                sub=str(claims["sub"]),
                abs_ttl_sec=cfg.session_ttl_sec,
                idle_ttl_sec=cfg.session_idle_ttl_sec,
                id_token=id_token,
            )
            await self._write_audit_event(
                bound["principal_id"],
                "OIDC_LOGIN",
                bound["principal_id"],
                {"iss": str(claims["iss"]), "role": bound["role"], "sid_hash_prefix": minted["sid_hash"][:16]},
            )
            return {
                "status": "ok",
                "http_status": 302,
                "location": safe_return_to,
                "set_session_cookie": minted["cookie_value"],
                "session_ttl_sec": minted["ttl_sec"],
                "clear_tx_cookie": True,
            }
        except OidcAuthError as exc:
            return {
                "status": "error",
                "http_status": exc.http_status,
                "error": str(exc),
                "redirect_error_code": exc.redirect_error_code or "oidc_auth_failed",
                "clear_tx_cookie": True,
            }
        except Exception as exc:
            return {
                "status": "error",
                "http_status": 500,
                "error": f"OIDC callback processing error: {exc}",
                "redirect_error_code": "oidc_auth_failed",
                "clear_tx_cookie": True,
            }

    async def _decr_tx_count(self, state_kv: Any, tx_cnt_key: str) -> None:
        try:
            if hasattr(state_kv, "decr_floor"):
                await state_kv.decr_floor(tx_cnt_key, 0)
            elif hasattr(state_kv, "decr"):
                rem = await state_kv.decr(tx_cnt_key)
                if int(rem) <= 0 and hasattr(state_kv, "delete"):
                    await state_kv.delete(tx_cnt_key)
        except Exception:
            pass

    async def _load_portal_shell_defaults(self) -> dict[str, str]:
        """Read non-secret shell/theme/accent config from `http.portal` worker node."""
        default_shell = "workspace"
        default_theme = "light"
        brand_accent = "teal"
        try:
            wrow = await self._driver._query_database(
                "SELECT data FROM public.catalog_nodes WHERE class_path = 'http.portal' AND kind = 'worker' LIMIT 1;",
                [],
            )
            raw_wd = (wrow or {}).get("data") if isinstance(wrow, dict) else None
            wdata = json.loads(raw_wd) if isinstance(raw_wd, str) else (dict(raw_wd) if isinstance(raw_wd, dict) else {})
            raw_shell = str(wdata.get("default_shell") or "").strip().lower()
            if raw_shell in ("workspace", "enterprise"):
                default_shell = raw_shell
            raw_theme = str(wdata.get("default_theme") or "").strip().lower()
            if raw_theme in ("light", "dark"):
                default_theme = raw_theme
            raw_accent = str(wdata.get("brand_accent") or "").strip().lower()
            if raw_accent in ("teal", "blue", "indigo", "emerald"):
                brand_accent = raw_accent
        except Exception as exc:
            logger.debug("Optional portal shell config lookup skipped: %s", exc)
        return {
            "default_shell": default_shell,
            "default_theme": default_theme,
            "brand_accent": brand_accent,
        }

    async def handle_oidc_session(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Passive session probe (Guardrail 2: MUST NOT advance idle_exp)."""
        sess_cfg = await self.load_session_settings()
        portal_defaults = await self._load_portal_shell_defaults()
        cookie_val = str(payload.get("session_cookie") or "").strip()
        client_ip = str(payload.get("client_ip") or "").strip()
        base = {
            "status": "ok",
            "http_status": 200,
            "auth_mode": sess_cfg["auth_mode"],
            "oidc_enabled": sess_cfg["oidc_enabled"],
            "disable_legacy_schnorr": sess_cfg["disable_legacy_schnorr"],
            "default_shell": portal_defaults["default_shell"],
            "default_theme": portal_defaults["default_theme"],
            "brand_accent": portal_defaults["brand_accent"],
            "authenticated": False,
        }
        if not cookie_val:
            return base
        try:
            principal = await self.verify_session(
                cookie_val,
                require_csrf=False,
                touch_idle=False,
                origin_surface="http",
                client_ip=client_ip,
                idle_ttl_sec=sess_cfg["session_idle_ttl_sec"],
            )
            sess = principal["session"]
            ui_prefs: dict[str, Any] | None = None
            try:
                prow = await self._driver._query_database(
                    "SELECT data->'ui_prefs' AS ui_prefs FROM public.catalog_nodes WHERE kind IN ('user', 'persona') AND node_id = $1::text LIMIT 1;",
                    [principal["principal_id"]],
                )
                raw_prefs = (prow or {}).get("ui_prefs") if isinstance(prow, dict) else None
                if isinstance(raw_prefs, str):
                    raw_prefs = json.loads(raw_prefs)
                if isinstance(raw_prefs, dict):
                    ui_prefs = raw_prefs
            except Exception as pref_exc:
                logger.debug("Optional ui_prefs lookup in handle_oidc_session skipped: %s", pref_exc)
            return {
                **base,
                "authenticated": True,
                "principal_id": principal["principal_id"],
                "role": principal.get("role_id") or principal.get("role") or "guest",
                "display_name": principal.get("display_name") or principal["principal_id"],
                "csrf_token": sess["csrf_token"],
                "exp": sess["exp"],
                "idle_exp": sess["idle_exp"],
                "suite": sess["suite"],
                "ui_prefs": ui_prefs,
            }
        except OidcAuthError as exc:
            sid_prefix = hashlib.sha384(cookie_val.encode("utf-8")).hexdigest()[:12]
            status_code = int(getattr(exc, "http_status", 401))
            if status_code >= 500:
                logger.warning(
                    "OIDC session probe transient error sid=%s status=%s: %s",
                    sid_prefix,
                    status_code,
                    exc,
                )
                return {"status": "error", "http_status": status_code, "error": str(exc)}
            logger.info(
                "OIDC session probe rejected sid=%s status=%s: %s",
                sid_prefix,
                status_code,
                exc,
            )
            return {**base, "clear_session_cookie": True, "session_reason": "session_invalid"}

    async def handle_oidc_logout(self, payload: dict[str, Any]) -> dict[str, Any]:
        sess_cfg = await self.load_session_settings()
        cookie_val = str(payload.get("session_cookie") or "").strip()
        csrf_val = str(payload.get("csrf_token") or "").strip()
        client_ip = str(payload.get("client_ip") or "").strip()
        if not cookie_val:
            return {
                "status": "ok",
                "http_status": 200,
                "logged_out": True,
                "clear_session_cookie": True,
                "end_session_url": "",
            }
        try:
            principal = await self.verify_session(
                cookie_val,
                expected_csrf=csrf_val,
                require_csrf=True,
                touch_idle=False,
                origin_surface="http",
                client_ip=client_ip,
                idle_ttl_sec=sess_cfg["session_idle_ttl_sec"],
            )
        except OidcAuthError as exc:
            return {"status": "error", "http_status": exc.http_status, "error": str(exc)}

        sess = principal["session"]
        sid_hash = sess["sid_hash"]
        id_token = sess.get("id_token") or ""
        await self.revoke_session_by_hash(sid_hash, principal_id=principal["principal_id"])
        await self._write_audit_event(
            principal["principal_id"],
            "OIDC_LOGOUT",
            principal["principal_id"],
            {"sid_hash_prefix": sid_hash[:16]},
        )

        end_session_url = ""
        if sess_cfg["oidc_enabled"] and id_token:
            try:
                cfg = await self.load_auth_runtime_config()
                if cfg.oidc_enabled and cfg.canonical_origin:
                    disc = await self.get_discovery_metadata(cfg)
                    end_ep = str(disc.get("end_session_endpoint") or "").strip()
                    if end_ep:
                        q = urllib.parse.urlencode({
                            "id_token_hint": id_token,
                            "client_id": cfg.client_id,
                            "post_logout_redirect_uri": f"{cfg.canonical_origin}/",
                        })
                        sep = "&" if "?" in end_ep else "?"
                        end_session_url = f"{end_ep}{sep}{q}"
            except Exception as exc:
                logger.debug("Optional OIDC end_session lookup skipped: %s", exc)

        return {
            "status": "ok",
            "http_status": 200,
            "logged_out": True,
            "clear_session_cookie": True,
            "end_session_url": end_session_url,
        }


def base64_url_no_pad(raw: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
