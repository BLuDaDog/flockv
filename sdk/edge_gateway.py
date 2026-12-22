# SPDX-License-Identifier: Apache-2.0
"""
FlockV Air-Gapped HTTP/Edge Gateway (DMZ / LAN Micro-Server).
Zero UDS socket mounts. Communicates exclusively via locked-down EKV Pub/Sub:
  - PUBLISH   <surface>:ingress:<site_slug>   (edge:ingress:* for WAN, http:ingress:* for LAN)
  - SUBSCRIBE <surface>:egress:<request_id>
"""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
from email.utils import formatdate
import fnmatch
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import time
import urllib.parse
import uuid
from typing import Any
from aiohttp import web
import redis.asyncio as aioredis
import redis.exceptions as redis_exc

logger = logging.getLogger("edge_gateway")

SITE_SLUG = os.environ.get("FLOCK_EDGE_SITE", "public")
GATEWAY_ZONE = os.environ.get("FLOCK_GATEWAY_ZONE", "wan")
_raw_surface = os.environ.get("FLOCK_GATEWAY_SURFACE", "").strip().lower()
if _raw_surface in ("edge", "http"):
    SURFACE_NAME = _raw_surface
else:
    SURFACE_NAME = "http" if GATEWAY_ZONE.lower() == "lan" else "edge"
WORKER_CLASS_PATH = (
    os.environ.get("FLOCK_WORKER_CLASS_PATH")
    or os.environ.get("FLOCK_GATEWAY_WORKER")
    or ""
).strip()
ENABLE_WS = os.environ.get("FLOCK_ENABLE_WS", "").strip().lower() == "true"
ENDPOINT_CACHE_TTL_SEC = float(os.environ.get("FLOCK_ENDPOINT_CACHE_TTL", "1.0"))
VALID_INBOUND_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "*"})
VALID_AUTH_MODES = frozenset({"edge_schnorr", "header_secret", "public"})
BIND_ADDRESS = os.environ.get("FLOCK_BIND_ADDRESS", "0.0.0.0").strip() or "0.0.0.0"
HTTP_PORT = int(os.environ.get("FLOCK_EDGE_PORT", "8085"))
_raw_tls_port = os.environ.get("FLOCK_TLS_PORT", "").strip()
TLS_PORT = int(_raw_tls_port) if _raw_tls_port.isdigit() and int(_raw_tls_port) > 0 else 0
STATIC_ROOT = os.environ.get("FLOCK_EDGE_STATIC_DIR", "/app/static")
_FORBIDDEN_STATIC_SUFFIXES = (".pem", ".key", ".crt", ".env", ".py", ".bak", ".old", ".sql", ".db")
SDK_WEB_ROOT = os.environ.get("FLOCK_SDK_WEB_DIR", "/app/flock-sdk")
PACKS_DIR = str(os.environ.get("FLOCK_PACKS_DIR") or "").strip()
_PACK_ID_ROUTE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_PACK_FLAT_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.(js|css|svg)$")
_PACK_ALLOWED_EXTS = frozenset({".js", ".css", ".svg"})
_PACK_MIME_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
}
SESSION_COOKIE_NAME = "__Host-flock_session"
TX_COOKIE_NAME = "__Host-flock_oidc_tx"
_SAFE_REDIRECT_ERROR_CODES = frozenset({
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

DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' data: blob:; "
    "connect-src 'self' ws: wss:; "
    "font-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def _is_under_base_dir(candidate_path: str, base_dir: str) -> bool:
    try:
        return os.path.commonpath([base_dir, candidate_path]) == base_dir
    except ValueError:
        return False


def _apply_security_headers(resp: web.StreamResponse, request: web.Request) -> None:
    if getattr(resp, "prepared", False):
        return
    resp.headers.pop("Access-Control-Allow-Origin", None)
    resp.headers["Content-Security-Policy"] = DEFAULT_CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    path_val = str(getattr(request, "path", "") or "")
    if path_val.startswith("/auth/oidc/"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Pragma"] = "no-cache"
    elif path_val in ("", "/") or path_val.lower().endswith(".html"):
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
    if request.secure:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"


def _set_host_cookie(resp: web.StreamResponse, name: str, value: str, max_age: int) -> None:
    """Set strict `__Host-` cookie (`HttpOnly; Secure; SameSite=Lax; Path=/`, zero `Domain`)."""
    ttl = max(1, int(max_age))
    expires_hdr = formatdate(time.time() + ttl, usegmt=True)
    resp.set_cookie(
        name,
        value,
        path="/",
        max_age=ttl,
        expires=expires_hdr,
        httponly=True,
        secure=True,
        samesite="Lax",
    )


def _clear_host_cookie(resp: web.StreamResponse, name: str) -> None:
    """Expire strict `__Host-` cookie (`HttpOnly; Secure; SameSite=Lax; Path=/`, zero `Domain`)."""
    resp.set_cookie(
        name,
        "",
        path="/",
        max_age=0,
        expires="Thu, 01 Jan 1970 00:00:00 GMT",
        httponly=True,
        secure=True,
        samesite="Lax",
    )


def _extract_gateway_origin_policy(gw_cfg: dict[str, Any]) -> dict[str, Any]:
    """Derive fail-closed Origin allowlist policy for a gateway worker from EKV config."""
    cfg_unavailable = bool(gw_cfg.get("_config_unavailable"))
    enable_oidc_worker = bool(not cfg_unavailable and gw_cfg.get("enable_oidc_auth"))
    oidc_strict = bool(
        enable_oidc_worker
        and (gw_cfg.get("oidc_enabled") or gw_cfg.get("disable_legacy_schnorr"))
    )
    raw_allowed = gw_cfg.get("allowed_origins") if isinstance(gw_cfg.get("allowed_origins"), list) else []
    raw_bg = gw_cfg.get("break_glass_origins") if isinstance(gw_cfg.get("break_glass_origins"), list) else []
    if cfg_unavailable:
        allowed_origins: list[str] = []
        strict_origins: list[str] = []
    else:
        allowed_origins = list(raw_allowed) if enable_oidc_worker else []
        strict_origins = (
            list(allowed_origins)
            if allowed_origins
            else (list(raw_bg) if (enable_oidc_worker and not oidc_strict) else [])
        )
    return {
        "cfg_unavailable": cfg_unavailable,
        "enable_oidc_worker": enable_oidc_worker,
        "oidc_strict": oidc_strict,
        "allowed_origins": allowed_origins,
        "strict_origins": strict_origins,
    }


def _extract_schnorr_auth_info(request: web.Request, body: dict[str, Any]) -> dict[str, Any]:
    """
    Separate explicit Schnorr auth headers/envelopes from plain JSON business payload fields
    (such as `body.npub` or `body.signature`) so OIDC/break-glass admins can pass them cleanly.
    """
    hdr_npub = str(request.headers.get("X-Flock-Npub") or "").strip()
    hdr_sig = str(request.headers.get("X-Flock-Sig") or "").strip()
    hdr_ts = str(request.headers.get("X-Flock-Timestamp") or "").strip()
    nostr_event = body.get("nostr_event")
    body_npub = str(body.get("npub") or "").strip()
    body_sig = str(body.get("sig") or "").strip()
    body_signature = str(body.get("signature") or "").strip()
    body_ts_val = body.get("timestamp") if body.get("timestamp") not in (None, "") else body.get("created_at")
    body_ts = str(body_ts_val if body_ts_val is not None else "").strip()
    has_legacy_body_pair = bool(body_sig and body_ts)
    has_explicit_schnorr = bool(hdr_npub or hdr_sig or hdr_ts or nostr_event or has_legacy_body_pair)
    return {
        "npub": hdr_npub or body_npub,
        "sig": hdr_sig or body_sig or body_signature,
        "timestamp": hdr_ts if hdr_ts else (body_ts_val if body_ts_val not in (None, "") else ""),
        "nostr_event": nostr_event,
        "hdr_npub": hdr_npub,
        "hdr_sig": hdr_sig,
        "hdr_ts": hdr_ts,
        "has_legacy_body_pair": has_legacy_body_pair,
        "has_explicit_schnorr": has_explicit_schnorr,
    }


@web.middleware
async def security_headers_middleware(
    request: web.Request,
    handler: Any,
) -> web.StreamResponse:
    method = request.method.upper()
    if method in ("POST", "PUT", "PATCH", "DELETE"):
        gw_cfg = await _load_gateway_config()
        policy = _extract_gateway_origin_policy(gw_cfg)
        has_session_cookie = bool(
            (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
            or (request.cookies.get("flock_session") or "").strip()
        )
        is_logout_path = request.path == "/auth/oidc/logout"
        is_rpc_or_auth = request.path.startswith(("/api/edge/", "/api/apps/", "/auth/oidc/"))
        has_origin_header = "Origin" in request.headers
        has_explicit_origins = bool(policy["allowed_origins"])
        strict_origin_required = (
            has_session_cookie
            or is_logout_path
            or (is_rpc_or_auth and (policy["oidc_strict"] or has_explicit_origins))
        )
        req_explicit = bool(strict_origin_required or policy["cfg_unavailable"])
        if strict_origin_required:
            if not has_origin_header or not _is_origin_allowed(
                request,
                policy["strict_origins"],
                require_explicit_allowlist=req_explicit,
            ):
                resp = web.json_response(
                    {"status": "error", "error": "Forbidden cross-origin request."},
                    status=403,
                )
                _apply_security_headers(resp, request)
                return resp
        elif has_origin_header:
            origin_allowlist = (
                policy["strict_origins"]
                if (policy["oidc_strict"] or has_explicit_origins)
                else policy["allowed_origins"]
            )
            if not _is_origin_allowed(
                request,
                origin_allowlist,
                require_explicit_allowlist=bool(
                    policy["oidc_strict"] or has_explicit_origins or policy["cfg_unavailable"]
                ),
            ):
                resp = web.json_response(
                    {"status": "error", "error": "Forbidden cross-origin request."},
                    status=403,
                )
                _apply_security_headers(resp, request)
                return resp
        if method == "POST" and request.path.startswith("/api/"):
            ctype = (request.content_type or "").strip().lower()
            is_strict_rpc = has_session_cookie or request.path.startswith(("/api/edge/", "/api/apps/"))
            allowed_ctypes = (
                ("application/json",)
                if is_strict_rpc
                else ("application/json", "application/x-ndjson", "application/ndjson", "text/plain")
            )
            if ctype not in allowed_ctypes:
                resp = web.json_response(
                    {
                        "status": "error",
                        "error": (
                            "Unsupported Media Type: Content-Type must be application/json."
                            if is_strict_rpc
                            else "Unsupported Media Type: Content-Type must be application/json, application/x-ndjson, or text/plain."
                        ),
                    },
                    status=415,
                )
                _apply_security_headers(resp, request)
                return resp
    try:
        resp = await handler(request)
        _apply_security_headers(resp, request)
        return resp
    except web.HTTPException as exc:
        _apply_security_headers(exc, request)
        raise
_raw_trusted = ",".join(
    part
    for part in (
        os.environ.get("FLOCK_EDGE_TRUSTED_PROXIES", ""),
        os.environ.get("FLOCK_TRUSTED_PROXY_IPS", ""),
    )
    if part.strip()
)
TRUSTED_PROXY_IPS = frozenset(ip.strip() for ip in _raw_trusted.split(",") if ip.strip())
TRUSTED_PROXY_HOSTS: tuple[str, ...] = tuple(
    h.strip() for h in os.environ.get("FLOCK_TRUSTED_PROXY_HOSTS", "").split(",") if h.strip()
)
_trusted_host_ips_cache: set[str] = set()
_trusted_host_ips_ts: float = 0.0
_TRUSTED_HOST_CACHE_TTL_SEC: float = 30.0
WRITE_RATE_LIMIT_PER_MIN = int(os.environ.get("FLOCK_EDGE_RATE_LIMIT", "45"))
READ_RATE_LIMIT_PER_MIN = int(os.environ.get("FLOCK_EDGE_READ_RATE_LIMIT", "300"))
MAX_RATE_BUCKETS = int(os.environ.get("FLOCK_EDGE_MAX_RATE_BUCKETS", "10000"))
MAX_WS_CONNECTIONS = int(os.environ.get("FLOCK_EDGE_MAX_WS", "100"))
MAX_WS_PER_IP = int(os.environ.get("FLOCK_EDGE_MAX_WS_PER_IP", "10"))


def _read_env_secret(secret_paths: list[str], candidates: list[str]) -> str:
    for secret_path in secret_paths:
        if not secret_path or not os.path.isfile(secret_path):
            continue
        try:
            with open(secret_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() in candidates:
                        val = v.strip().strip('"').strip("'")
                        if val:
                            return val
        except OSError:
            pass
    raise KeyError(f"Secret reference '{candidates[0] if candidates else ''}' not found.")


def _resolve_gw_secret_value(var_name: str) -> str:
    """Resolve per-worker EKV ACL username/password strictly from process env or FLOCK_GW_SECRETS_FILE (/run/secrets/gw.env)."""
    clean_var = str(var_name or "").strip()
    if not clean_var:
        raise ValueError("[1003] Gateway secret variable name cannot be empty.")
    val = os.environ.get(clean_var)
    if val is not None and val.strip():
        return val.strip()
    explicit_file = os.environ.get("FLOCK_GW_SECRETS_FILE", "").strip()
    paths = [explicit_file] if explicit_file else ["/run/secrets/gw.env"]
    return _read_env_secret(paths, [clean_var])


def _resolve_inbound_secret_value(secret_env_key: str) -> str:
    """Resolve an inbound header_secret credential strictly from FLOCK_INBOUND_SECRETS_FILE / /run/secrets/inbound.env."""
    clean_ref = str(secret_env_key or "").strip()
    if not clean_ref:
        raise ValueError("[1004] secret_env_key cannot be empty.")
    candidates = []
    for cand in (
        f"FLOCK_INBOUND_SECRET_{clean_ref.upper()}",
        f"FLOCK_INBOUND_SECRET_{clean_ref}",
        f"FLOCK_SECRET_{clean_ref.upper()}",
        f"FLOCK_SECRET_{clean_ref}",
    ):
        if cand not in candidates:
            candidates.append(cand)
    if clean_ref.upper().startswith(("FLOCK_INBOUND_SECRET_", "FLOCK_SECRET_")):
        for cand in (clean_ref.upper(), clean_ref):
            if cand not in candidates:
                candidates.append(cand)

    explicit_file = os.environ.get("FLOCK_INBOUND_SECRETS_FILE", "").strip()
    paths = [explicit_file] if explicit_file else ["/run/secrets/inbound.env"]
    return _read_env_secret(paths, candidates)


def validate_inbound_endpoint_spec(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("[1004] Endpoint contract data must be a JSON object.")
    direction = str(data.get("direction") or "").strip().lower()
    if direction != "inbound":
        raise ValueError("[1004] Inbound endpoint requires explicit direction='inbound'.")
    method = str(data.get("http_method") or "").strip().upper()
    if method not in VALID_INBOUND_METHODS:
        raise ValueError(f"[1004] Inbound endpoint requires valid http_method, got {method!r}.")
    route_path = str(data.get("route_path") or "").strip()
    if not route_path or not route_path.startswith("/"):
        raise ValueError("[1004] Inbound endpoint requires explicit route_path starting with '/'.")
    auth_mode = str(data.get("auth_mode") or "").strip().lower()
    if auth_mode not in VALID_AUTH_MODES:
        raise ValueError(f"[1004] Inbound endpoint requires explicit auth_mode in {sorted(VALID_AUTH_MODES)}.")
    target_wf = str(data.get("target_workflow") or "").strip()
    if not target_wf:
        raise ValueError("[1004] Inbound endpoint requires explicit target_workflow.")
    norm = dict(data)
    norm["direction"] = "inbound"
    norm["http_method"] = method
    norm["route_path"] = route_path
    norm["auth_mode"] = auth_mode
    norm["target_workflow"] = target_wf
    if auth_mode == "header_secret":
        header_name = str(data.get("header_name") or "").strip()
        secret_env_key = str(data.get("secret_env_key") or "").strip()
        if not header_name:
            raise ValueError("[1004] header_secret auth_mode requires explicit header_name.")
        if not secret_env_key:
            raise ValueError("[1004] header_secret auth_mode requires explicit secret_env_key.")
        norm["header_name"] = header_name
        norm["secret_env_key"] = secret_env_key
    return norm


def _normalize_route_path(path: str) -> str:
    s = (path or "/").strip()
    if not s or s == "/":
        return "/"
    return "/" + s.strip("/")


def compile_route_pattern(route_path: str) -> tuple[bool, re.Pattern[str]]:
    norm = _normalize_route_path(route_path)
    if "{" not in norm:
        return True, re.compile("^" + re.escape(norm) + "$")
    parts: list[str] = []
    pos = 0
    for m in re.finditer(r"\{([a-zA-Z_][a-zA-Z0-9_]*)(?::([^}]+))?\}", norm):
        if m.start() > pos:
            parts.append(re.escape(norm[pos : m.start()]))
        p_name = m.group(1)
        p_regex = m.group(2) or "[^/]+"
        parts.append(f"(?P<{p_name}>{p_regex})")
        pos = m.end()
    if pos < len(norm):
        parts.append(re.escape(norm[pos:]))
    return False, re.compile("^" + "".join(parts) + "$")


def match_inbound_endpoint(
    method: str, path: str, endpoints: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, dict[str, str]]:
    req_method = (method or "GET").strip().upper()
    norm_path = _normalize_route_path(path)
    exact_matches: list[dict[str, Any]] = []
    param_matches: list[tuple[int, dict[str, Any], dict[str, str]]] = []
    for ep in endpoints or []:
        if not isinstance(ep, dict):
            continue
        data = ep.get("data") if isinstance(ep.get("data"), dict) else ep
        if str(data.get("direction") or "").strip().lower() != "inbound":
            continue
        ep_method = str(data.get("http_method") or "").strip().upper()
        if ep_method not in ("*", req_method):
            continue
        ep_route = str(data.get("route_path") or "").strip()
        if not ep_route.startswith("/"):
            continue
        try:
            is_exact, pat = compile_route_pattern(ep_route)
        except re.error:
            continue
        m = pat.match(norm_path)
        if not m:
            continue
        if is_exact:
            exact_matches.append(ep)
        else:
            params = {k: str(v) for k, v in m.groupdict().items() if v is not None}
            literal_len = len(re.sub(r"\{[^}]+\}", "", ep_route))
            param_matches.append((literal_len, ep, params))
    if exact_matches:
        return exact_matches[0], {}
    if param_matches:
        param_matches.sort(key=lambda item: -item[0])
        _, best_ep, best_params = param_matches[0]
        return best_ep, best_params
    return None, {}


def _resolve_dot_path(obj: Any, dot_path: str) -> Any:
    cur = obj
    for seg in str(dot_path or "").split("."):
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        else:
            return None
    return cur


def build_endpoint_context(
    query_params: dict[str, Any] | None,
    path_params: dict[str, Any] | None,
    body: dict[str, Any] | None,
    headers: dict[str, Any] | None,
    request_mapping: dict[str, Any] | None = None,
    static_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    q = dict(query_params or {})
    p = dict(path_params or {})
    b = dict(body or {})
    h = {str(k).lower(): v for k, v in (headers or {}).items()}
    merged: dict[str, Any] = {**q, **p, **b}
    if isinstance(request_mapping, dict):
        sources = {"query": q, "path": p, "body": b, "headers": h, **merged}
        for dst_key, src_path in request_mapping.items():
            if not dst_key or not isinstance(src_path, str):
                continue
            val = _resolve_dot_path(sources, src_path)
            if val is not None:
                merged[str(dst_key)] = val
    if isinstance(static_context, dict):
        merged.update(static_context)
    return merged


def _parse_allowed_class_paths(raw: str | list[str] | None = None) -> list[str]:
    if raw is None:
        raw = os.environ.get("FLOCK_ALLOWED_CLASS_PATHS", "*")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    s = str(raw or "*").strip()
    if not s:
        return ["*"]
    if s.startswith("["):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return [p.strip() for p in s.split(",") if p.strip()]


def normalize_edge_class_path(raw_path: str) -> tuple[str, str, str, str]:
    target_class_path = ".".join(seg for seg in (raw_path or "").replace(".", "/").split("/") if seg)
    parts = [seg for seg in target_class_path.split(".") if seg]
    domain = parts[0] if len(parts) >= 1 else ""
    tag = parts[-1] if len(parts) >= 2 else ""
    category = ".".join(parts[1:-1]) if len(parts) >= 3 else ""
    return target_class_path, domain, category, tag


def is_class_path_allowed(target_class_path: str, allowed_patterns: list[str] | None = None) -> bool:
    patterns = allowed_patterns if allowed_patterns is not None else _parse_allowed_class_paths()
    cp = (target_class_path or "").strip(".")
    if not cp or not patterns:
        return False
    for pat in patterns:
        pat = str(pat or "").strip()
        if not pat:
            continue
        if pat == "*":
            return True
        if fnmatch.fnmatch(cp, pat):
            return True
        if target_class_path == pat.rstrip(".*") or target_class_path.startswith(pat.rstrip("*") if pat.endswith(".*") else pat + "."):
            return True
    return False


def _resolve_ekv_host_port() -> tuple[str, int]:
    endpoint_url = (
        os.environ.get("FLOCK_EKV_ENDPOINT")
        or os.environ.get("FLOCK_STATE_URL")
        or ""
    ).strip()
    if not endpoint_url:
        instance = os.environ.get("FLOCK_INSTANCE")
        if not instance:
            raise ValueError("FLOCK_STATE_URL or FLOCK_EDGE_REDIS_URL is required for Edge Gateway")
        return f"{instance}_ekv", 6379
    from urllib.parse import urlparse
    parsed = urlparse(endpoint_url)
    host = parsed.hostname or f"{os.environ.get('FLOCK_INSTANCE')}_ekv"
    port = parsed.port or 6379
    return host, port


def _resolve_edge_redis_url() -> str:
    explicit_url = (
        os.environ.get("FLOCK_EKV_URL")
        or os.environ.get("FLOCK_EDGE_REDIS_URL")
        or ""
    ).strip()
    if explicit_url:
        return explicit_url

    host, port = _resolve_ekv_host_port()
    try:
        acl_user = _resolve_gw_secret_value("FLOCK_GW_EKV_USER")
    except KeyError as exc:
        raise ValueError(
            "[1003] FLOCK_GW_EKV_USER is required in per-worker gateway vault (zero-default policy)."
        ) from exc
    try:
        acl_pass = _resolve_gw_secret_value("FLOCK_GW_EKV_PASS")
    except KeyError as exc:
        raise ValueError(
            f"[1003] FLOCK_GW_EKV_PASS is required in per-worker gateway vault for '{acl_user}' (zero-default policy)."
        ) from exc
    return f"redis://{acl_user}:{acl_pass}@{host}:{port}/0"


def _resolve_ws_redis_url() -> str:
    explicit_url = (
        os.environ.get("FLOCK_WS_REDIS_URL")
        or os.environ.get("FLOCK_EKV_URL")
        or os.environ.get("FLOCK_EDGE_REDIS_URL")
        or ""
    ).strip()
    if explicit_url:
        return explicit_url

    host, port = _resolve_ekv_host_port()
    try:
        ws_user = _resolve_gw_secret_value("FLOCK_GW_WS_USER")
        ws_pass = _resolve_gw_secret_value("FLOCK_GW_WS_PASS")
    except KeyError as exc:
        raise ValueError(
            "[1003] FLOCK_GW_WS_USER and FLOCK_GW_WS_PASS are required in per-worker gateway vault for WS stream subscription."
        ) from exc
    return f"redis://{ws_user}:{ws_pass}@{host}:{port}/0"


_ip_read_buckets: OrderedDict[str, list[float]] = OrderedDict()
_ip_write_buckets: OrderedDict[str, list[float]] = OrderedDict()
_redis_client: aioredis.Redis | None = None
_ws_redis_client: aioredis.Redis | None = None
_redis_reset_lock: asyncio.Lock | None = None
_ws_redis_reset_lock: asyncio.Lock | None = None
_endpoint_cache: list[dict[str, Any]] = []
_endpoint_cache_ts: float = 0.0
_gateway_config_cache: dict[str, Any] = {}
_gateway_config_loaded: bool = False
_gateway_config_cache_ts: float = 0.0

_EKV_AUTH_ERRORS: tuple[type[BaseException], ...] = tuple(
    cls
    for cls in (
        redis_exc.AuthenticationError,
        getattr(redis_exc, "AuthorizationError", None),
        redis_exc.ResponseError,
    )
    if cls is not None
)
_EKV_TRANSIENT_ERRORS: tuple[type[BaseException], ...] = (
    redis_exc.ConnectionError,
    redis_exc.TimeoutError,
    ConnectionError,
    TimeoutError,
    OSError,
)


class _EkvTransientUnavailable(RuntimeError):
    """Raised when EKV connection remains unavailable after single reconnect attempt or drops mid-flight."""


def _is_ekv_transient_error(exc: BaseException) -> bool:
    """Return True strictly for transient transport/connection errors; never match ACL or auth errors."""
    if isinstance(exc, _EKV_AUTH_ERRORS):
        return False
    return isinstance(exc, _EKV_TRANSIENT_ERRORS)


async def _reset_redis_client(failed_client: aioredis.Redis | None = None) -> None:
    global _redis_client, _redis_reset_lock
    if _redis_reset_lock is None:
        _redis_reset_lock = asyncio.Lock()
    old_client: aioredis.Redis | None = None
    async with _redis_reset_lock:
        if _redis_client is not None and (failed_client is None or _redis_client is failed_client):
            old_client = _redis_client
            _redis_client = None
    if old_client is not None:
        try:
            await old_client.aclose()
        except Exception:
            pass


async def _reset_ws_redis_client(failed_client: aioredis.Redis | None = None) -> None:
    global _ws_redis_client, _ws_redis_reset_lock
    if _ws_redis_reset_lock is None:
        _ws_redis_reset_lock = asyncio.Lock()
    old_client: aioredis.Redis | None = None
    async with _ws_redis_reset_lock:
        if _ws_redis_client is not None and (failed_client is None or _ws_redis_client is failed_client):
            old_client = _ws_redis_client
            _ws_redis_client = None
    if old_client is not None:
        try:
            await old_client.aclose()
        except Exception:
            pass


def _resolve_trusted_proxy_host_ips() -> set[str]:
    global _trusted_host_ips_cache, _trusted_host_ips_ts
    if not TRUSTED_PROXY_HOSTS:
        return set()
    now = time.monotonic()
    if _trusted_host_ips_cache and (now - _trusted_host_ips_ts) < _TRUSTED_HOST_CACHE_TTL_SEC:
        return _trusted_host_ips_cache
    resolved: set[str] = set()
    for host in TRUSTED_PROXY_HOSTS:
        try:
            infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            for info in infos:
                sockaddr = info[4]
                if sockaddr and sockaddr[0]:
                    resolved.add(str(sockaddr[0]).strip())
        except OSError:
            continue
    if resolved:
        _trusted_host_ips_cache = resolved
        _trusted_host_ips_ts = now
    return resolved


def _parse_trusted_proxy_nets(entries: frozenset[str]) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for entry in entries:
        try:
            nets.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            continue
    return tuple(nets)


def _is_trusted_proxy_ip(ip_str: str, trusted_entries: frozenset[str] | None = None) -> bool:
    clean = (ip_str or "").strip()
    if not clean:
        return False
    entries = trusted_entries if trusted_entries is not None else TRUSTED_PROXY_IPS
    if clean in entries:
        return True
    if trusted_entries is None and clean in _resolve_trusted_proxy_host_ips():
        return True
    try:
        ip_obj = ipaddress.ip_address(clean)
    except ValueError:
        return False
    for net in _parse_trusted_proxy_nets(entries):
        if ip_obj in net:
            return True
    return False


def _extract_client_ip(request: web.Request, trusted_entries: frozenset[str] | None = None) -> str:
    """
    Resolves client IP safely: uses peer `request.remote`, and ONLY when the peer is
    a configured trusted proxy IP/host, walks `X-Forwarded-For` right-to-left skipping trusted
    proxy hops. Never trusts spoofed `X-Real-IP` or untrusted `X-Forwarded-For`.
    """
    peer_ip = (getattr(request, "remote", None) or "unknown").strip()
    if _is_trusted_proxy_ip(peer_ip, trusted_entries):
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            hops = [h.strip() for h in xff.split(",") if h.strip()]
            for hop in reversed(hops):
                if not _is_trusted_proxy_ip(hop, trusted_entries):
                    return hop
            if hops:
                return hops[0]
    return peer_ip


def _normalize_authority(raw_netloc: str, scheme_hint: str = "") -> str:
    netloc = (raw_netloc or "").strip().lower()
    if not netloc:
        return ""
    try:
        parsed = urllib.parse.urlsplit(f"{scheme_hint or 'http'}://{netloc}")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return ""
        if ":" in host and not host.startswith("["):
            formatted_host = f"[{host}]"
        else:
            formatted_host = host
        port = parsed.port
    except ValueError:
        return ""
    if port is None:
        return formatted_host
    if (scheme_hint == "http" and port == 80) or (scheme_hint == "https" and port == 443):
        return formatted_host
    return f"{formatted_host}:{port}"


def _canonical_origin_from_header(raw_origin: str) -> str:
    origin = (raw_origin or "").strip()
    if not origin or any(ch in origin for ch in ("\r", "\n", "\x00", "\t")):
        return ""
    try:
        origin_parts = urllib.parse.urlsplit(origin)
    except ValueError:
        return ""
    scheme = (origin_parts.scheme or "").lower()
    if scheme not in ("http", "https") or not origin_parts.netloc:
        return ""
    if (
        origin_parts.username is not None
        or origin_parts.password is not None
        or origin_parts.path not in ("", "/")
        or origin_parts.query
        or origin_parts.fragment
    ):
        return ""
    norm_auth = _normalize_authority(origin_parts.netloc, scheme_hint=scheme)
    if not norm_auth:
        return ""
    return f"{scheme}://{norm_auth}"


def _is_origin_allowed(
    request: web.Request,
    allowed_origins: list[str] | tuple[str, ...] | None = None,
    *,
    require_explicit_allowlist: bool = False,
) -> bool:
    """
    Validates `Origin` against canonicalized explicit `allowed_origins` when configured,
    failing closed when `require_explicit_allowlist=True` and empty, or falling back to
    normalized `Origin == Host` comparison ONLY for homelab Schnorr mode.
    """
    origin = (request.headers.get("Origin") or "").strip()
    if not origin:
        return False
    norm_full_origin = _canonical_origin_from_header(origin)
    if not norm_full_origin:
        return False
    clean_allow = [
        canon
        for raw_a in (allowed_origins or [])
        if (canon := _canonical_origin_from_header(str(raw_a)))
    ]
    if clean_allow:
        return any(hmac.compare_digest(norm_full_origin, allowed) for allowed in clean_allow)
    if require_explicit_allowlist:
        return False
    host_hdr = (request.headers.get("Host") or "").strip()
    if not host_hdr:
        return False
    try:
        origin_parts = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    scheme = (origin_parts.scheme or "").lower()
    norm_origin = _normalize_authority(origin_parts.netloc, scheme_hint=scheme)
    norm_host = _normalize_authority(host_hdr, scheme_hint=scheme)
    return bool(norm_origin and norm_host and hmac.compare_digest(norm_origin, norm_host))


def _check_rate_limit(ip: str, is_read: bool = False) -> bool:
    now = time.time()
    window_start = now - 60.0
    store = _ip_read_buckets if is_read else _ip_write_buckets
    limit = READ_RATE_LIMIT_PER_MIN if is_read else WRITE_RATE_LIMIT_PER_MIN
    if ip in store:
        store.move_to_end(ip)
    bucket = [t for t in store.get(ip, []) if t > window_start]
    if len(bucket) >= limit:
        store[ip] = bucket
        while len(store) > MAX_RATE_BUCKETS:
            store.popitem(last=False)
        return False
    bucket.append(now)
    store[ip] = bucket
    while len(store) > MAX_RATE_BUCKETS:
        store.popitem(last=False)
    return True


@dataclass(eq=False)
class _WsSession:
    ws: web.WebSocketResponse
    principal_id: str
    role_id: str
    allowed_room_ids: set[str] = field(default_factory=set)
    client_ip: str = ""
    sid_hash: str = ""


class _WsHub:
    """Single process-wide multiplexed Redis Pub/Sub dispatcher for authenticated `/ws` sessions."""

    def __init__(self) -> None:
        self.sessions: set[_WsSession] = set()
        self.ip_counts: dict[str, int] = {}
        self._pending_count: int = 0
        self._task: asyncio.Task[None] | None = None

    def reserve_slot(self, client_ip: str) -> tuple[bool, int, str]:
        total = len(self.sessions) + self._pending_count
        if total >= MAX_WS_CONNECTIONS:
            return False, 503, "Too many concurrent WebSocket connections on gateway."
        if self.ip_counts.get(client_ip, 0) >= MAX_WS_PER_IP:
            return False, 429, "Too many concurrent WebSocket connections from this IP."
        self.ip_counts[client_ip] = self.ip_counts.get(client_ip, 0) + 1
        self._pending_count += 1
        return True, 200, ""

    def activate_session(self, session: _WsSession) -> None:
        if self._pending_count > 0:
            self._pending_count -= 1
        self.sessions.add(session)

    def release(self, client_ip: str, session: _WsSession | None = None, *, was_pending: bool = False) -> None:
        if session is not None:
            self.sessions.discard(session)
        if was_pending and self._pending_count > 0:
            self._pending_count -= 1
        cur = self.ip_counts.get(client_ip, 0)
        if cur <= 1:
            self.ip_counts.pop(client_ip, None)
        else:
            self.ip_counts[client_ip] = cur - 1

    async def dispatch_message(self, channel: str, data: str) -> None:
        ch = channel.decode("utf-8", errors="replace") if isinstance(channel, bytes) else str(channel)
        payload = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
        if not isinstance(payload, str):
            return

        if ch == "portal:events:broadcast":
            try:
                parsed = json.loads(payload)
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and parsed.get("type") == "SESSION_REVOKED":
                revoke_all = bool(parsed.get("revoke_all"))
                revoke_schnorr = bool(parsed.get("revoke_schnorr"))
                revoked_pid = str(parsed.get("principal_id") or "").strip()
                revoked_hashes = {
                    str(h).strip()
                    for h in (parsed.get("sid_hashes") or [])
                    if str(h or "").strip()
                }
                to_close = [
                    s
                    for s in list(self.sessions)
                    if not s.ws.closed
                    and (
                        (revoke_all and (bool(s.sid_hash) or revoke_schnorr))
                        or (revoke_schnorr and not s.sid_hash)
                        or (revoked_hashes and s.sid_hash in revoked_hashes)
                        or (not revoked_hashes and revoked_pid and s.principal_id == revoked_pid)
                        or (revoked_pid and not s.sid_hash and s.principal_id == revoked_pid)
                    )
                ]
                notice = json.dumps({"type": "session_revoked", "reason": "Session revoked"})
                for sess in to_close:
                    try:
                        await sess.ws.send_str(notice)
                    except Exception:
                        pass
                    try:
                        await sess.ws.close(code=4001, message=b"Session revoked")
                    except Exception:
                        pass
                return
            if isinstance(parsed, dict) and parsed.get("room_id") and not str(parsed.get("type") or "").startswith("workflow:approval:"):
                return
            targets = [s for s in list(self.sessions) if s.role_id == "admin" and not s.ws.closed]
        elif ch.startswith("room:") and ch.endswith(":stream"):
            room_id = ch[len("room:") : -len(":stream")]
            if not room_id:
                return
            targets = [s for s in list(self.sessions) if room_id in s.allowed_room_ids and not s.ws.closed]
        else:
            return

        for sess in targets:
            try:
                await sess.ws.send_str(payload)
            except Exception:
                pass

    async def _run_pubsub_loop(self) -> None:
        while True:
            pubsub = None
            r: aioredis.Redis | None = None
            try:
                r = await get_ws_redis()
                pubsub = r.pubsub()
                await pubsub.psubscribe("room:*:stream")
                await pubsub.subscribe("portal:events:broadcast")
                while True:
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                    if msg and msg.get("type") in ("message", "pmessage"):
                        await self.dispatch_message(msg.get("channel") or "", msg.get("data"))
                    await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                if pubsub is not None:
                    try:
                        await pubsub.punsubscribe("room:*:stream")
                        await pubsub.unsubscribe("portal:events:broadcast")
                        await pubsub.aclose()
                    except Exception:
                        pass
                raise
            except Exception as exc:
                if _is_ekv_transient_error(exc):
                    logger.warning("Multiplexed WS PubSub connection lost (%s); resetting pool and reconnecting.", exc)
                    await _reset_ws_redis_client(r)
                else:
                    logger.error("Multiplexed WS PubSub failed with non-transient error: %s", exc)
                if pubsub is not None:
                    try:
                        await pubsub.aclose()
                    except Exception:
                        pass
                await asyncio.sleep(1.0)

    def ensure_started(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_pubsub_loop())

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None


_ws_hub = _WsHub()


async def get_redis() -> aioredis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = aioredis.from_url(
            _resolve_edge_redis_url(),
            decode_responses=True,
            health_check_interval=30,
            socket_keepalive=True,
            retry_on_timeout=False,
        )
    return _redis_client


async def get_ws_redis() -> aioredis.Redis:
    global _ws_redis_client
    if _ws_redis_client is None:
        _ws_redis_client = aioredis.from_url(
            _resolve_ws_redis_url(),
            decode_responses=True,
            health_check_interval=30,
            socket_keepalive=True,
            retry_on_timeout=False,
        )
    return _ws_redis_client


async def handle_edge_api(request: web.Request) -> web.Response:
    client_ip = _extract_client_ip(request)

    raw_path = request.match_info.get("class_path", "").strip()
    if not raw_path:
        domain_seg = request.match_info.get("domain", "").strip()
        category_seg = request.match_info.get("category", "").strip()
        tag_seg = request.match_info.get("tag", "").strip()
        raw_path = "/".join(seg for seg in (domain_seg, category_seg, tag_seg) if seg)
    target_class_path, domain, category, tag = normalize_edge_class_path(raw_path)
    target = target_class_path

    if not is_class_path_allowed(target_class_path):
        return web.json_response(
            {
                "status": "error",
                "error": f"Forbidden: class_path '{target_class_path}' is not permitted by gateway policy.",
                "class_path": target_class_path,
            },
            status=403,
        )

    is_read_op = tag in ("list", "history", "get", "bootstrap_workspace", "explore", "list_directory", "list_approvals", "list_runs", "list_artifacts", "get_state")
    if not _check_rate_limit(client_ip, is_read=is_read_op):
        return web.json_response(
            {"status": "error", "error": "Rate limit exceeded. Please wait a moment."},
            status=429
        )

    try:
        body = await request.json() if request.can_read_body else {}
    except web.HTTPRequestEntityTooLarge:
        return web.json_response(
            {"status": "error", "error": "Request entity too large for the edge gateway (max 32 MB)."},
            status=413,
        )
    except web.HTTPException:
        raise
    except (ValueError, UnicodeDecodeError):
        return web.json_response(
            {"status": "error", "error": "Malformed JSON or invalid UTF-8 request body."},
            status=400,
        )
    if not isinstance(body, dict):
        body = {"data": body}

    session_cookie = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    csrf_token = str(request.headers.get("X-Flock-CSRF") or "").strip()
    schnorr_info = _extract_schnorr_auth_info(request, body)
    if session_cookie:
        gw_cfg = await _load_gateway_config()
        if gw_cfg.get("_config_unavailable"):
            return web.json_response(
                {"status": "error", "error": "Gateway authentication configuration temporarily unavailable; please retry."},
                status=503,
            )
        if not gw_cfg.get("enable_oidc_auth"):
            return web.json_response(
                {"status": "error", "error": "Session authentication is disabled for this gateway."},
                status=403,
            )
        if schnorr_info["has_explicit_schnorr"]:
            return web.json_response(
                {
                    "status": "error",
                    "error": "Ambiguous authentication: cannot supply both session cookie and Schnorr credentials.",
                },
                status=400,
            )
        npub = ""
        sig = ""
        timestamp: Any = ""
        nostr_event = None
    else:
        npub = schnorr_info["npub"]
        sig = schnorr_info["sig"]
        timestamp = schnorr_info["timestamp"]
        nostr_event = schnorr_info["nostr_event"]

    request_id = f"req_{uuid.uuid4().hex}"
    envelope: dict[str, Any] = {
        "request_id": request_id,
        "target": target_class_path,
        "class_path": target_class_path,
        "domain": domain,
        "category": category,
        "tag": tag,
        "zone": GATEWAY_ZONE,
        "worker_class_path": WORKER_CLASS_PATH,
        "npub": npub,
        "sig": sig,
        "timestamp": timestamp,
        "nostr_event": nostr_event,
        "client_ip": client_ip,
        "context": body,
    }
    if session_cookie:
        envelope["session_cookie"] = session_cookie
        envelope["csrf_token"] = csrf_token

    try:
        data = await _publish_and_await_ingress(envelope, timeout_sec=25.0)
    except _EkvTransientUnavailable:
        return web.json_response(
            {
                "status": "error",
                "request_id": request_id,
                "error": "Gateway state bus temporarily unavailable; please retry.",
            },
            status=503,
        )
    if data is None:
        return web.json_response(
            {"status": "error", "request_id": request_id, "error": "Gateway timeout waiting for workflow response"},
            status=504,
        )
    if data.get("http_status"):
        http_status = int(data["http_status"])
    else:
        http_status = 200 if data.get("status") == "ok" else 403
    return web.json_response(data, status=http_status)


async def handle_ws(request: web.Request) -> web.StreamResponse:
    """
    Authenticated, room-scoped WebSocket handler:
    - Enforces Origin == Host normalization (`403` on missing/mismatched Origin)
    - Enforces rate limits and global/per-IP concurrent WS caps
    - Requires initial signed `ws.connect` BIP-340 handshake within 5s via air-gapped EKV RPC
    - Uses single multiplexed `_WsHub` and forwards `room:<id>:stream` ONLY for authorized rooms
      and `portal:events:broadcast` ONLY for `admin` sessions.
    """
    gw_cfg = await _load_gateway_config()
    policy = _extract_gateway_origin_policy(gw_cfg)
    ws_session_cookie = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if ws_session_cookie and policy["cfg_unavailable"]:
        return web.json_response(
            {"status": "error", "error": "Gateway authentication configuration temporarily unavailable; please retry."},
            status=503,
        )
    if ws_session_cookie and not policy["enable_oidc_worker"]:
        return web.json_response(
            {"status": "error", "error": "Session authentication is disabled for this gateway."},
            status=403,
        )
    req_explicit = bool(policy["oidc_strict"] or ws_session_cookie)
    ws_origins = policy["strict_origins"] if req_explicit else policy["allowed_origins"]
    if not _is_origin_allowed(request, ws_origins, require_explicit_allowlist=req_explicit):
        return web.json_response(
            {"status": "error", "error": "Forbidden WebSocket Origin."},
            status=403,
        )

    client_ip = _extract_client_ip(request)
    if not _check_rate_limit(client_ip, is_read=False):
        return web.json_response(
            {"status": "error", "error": "Rate limit exceeded. Please wait a moment."},
            status=429,
        )

    ok_slot, slot_status, slot_err = _ws_hub.reserve_slot(client_ip)
    if not ok_slot:
        return web.json_response({"status": "error", "error": slot_err}, status=slot_status)

    ws = web.WebSocketResponse(heartbeat=25.0)
    session: _WsSession | None = None
    was_pending = True
    try:
        await ws.prepare(request)
        try:
            init_msg = await asyncio.wait_for(ws.receive(), timeout=5.0)
        except asyncio.TimeoutError:
            await ws.send_str(json.dumps({"type": "auth_error", "error": "Authentication timeout: expected ws.connect handshake within 5s."}))
            await ws.close(code=4001, message=b"Authentication timeout")
            return ws

        if init_msg.type != web.WSMsgType.TEXT:
            await ws.close(code=4001, message=b"Expected text auth handshake")
            return ws
        try:
            auth_frame = json.loads(init_msg.data)
        except Exception:
            auth_frame = None

        if not isinstance(auth_frame, dict) or auth_frame.get("type") != "auth":
            await ws.send_str(json.dumps({"type": "auth_error", "error": "First WebSocket frame must be signed auth handshake."}))
            await ws.close(code=4001, message=b"Authentication required")
            return ws

        req_id = f"req_{uuid.uuid4().hex}"
        auth_mode_frame = str(auth_frame.get("mode") or "").strip().lower()
        has_ws_schnorr = bool(
            str(auth_frame.get("npub") or "").strip()
            or str(auth_frame.get("sig") or "").strip()
            or auth_frame.get("nostr_event")
        )
        if (
            (auth_mode_frame == "session" and has_ws_schnorr)
            or (ws_session_cookie and has_ws_schnorr)
            or (ws_session_cookie and auth_mode_frame != "session")
        ):
            await ws.send_str(json.dumps({
                "type": "auth_error",
                "error": "Ambiguous authentication: cannot supply both session cookie/mode and Schnorr credentials.",
            }))
            await ws.close(code=4000, message=b"Ambiguous authentication")
            return ws
        if auth_mode_frame == "session" and not policy["enable_oidc_worker"]:
            await ws.send_str(json.dumps({
                "type": "auth_error",
                "error": "Session authentication is disabled for this gateway.",
            }))
            await ws.close(code=4003, message=b"Session auth disabled")
            return ws
        ws_auth_envelope: dict[str, Any] = {
            "request_id": req_id,
            "type": "ws_auth",
            "target": "ws.connect",
            "class_path": "ws.connect",
            "client_ip": client_ip,
            "context": {},
        }
        if auth_mode_frame == "session":
            ws_auth_envelope["auth_mode"] = "session"
            ws_auth_envelope["session_cookie"] = ws_session_cookie
            ws_auth_envelope["csrf_token"] = str(auth_frame.get("csrf_token") or "").strip()
        else:
            ws_auth_envelope["npub"] = str(auth_frame.get("npub") or "").strip()
            ws_auth_envelope["nostr_event"] = auth_frame.get("nostr_event")
        try:
            auth_resp = await _publish_and_await_ingress(
                ws_auth_envelope,
                timeout_sec=5.0,
            )
        except _EkvTransientUnavailable:
            await ws.send_str(json.dumps({"type": "auth_error", "error": "Gateway state bus temporarily unavailable; please retry."}))
            await ws.close(code=1013, message=b"State bus unavailable")
            return ws
        if not isinstance(auth_resp, dict) or auth_resp.get("status") != "ok":
            err_msg = (auth_resp or {}).get("error") or "WebSocket authentication failed."
            close_code = 4001 if (auth_resp or {}).get("http_status") == 401 else 4003
            await ws.send_str(json.dumps({"type": "auth_error", "error": err_msg}))
            await ws.close(code=close_code, message=str(err_msg)[:120].encode("utf-8", "replace"))
            return ws

        allowed_rooms = {
            str(rid).strip()
            for rid in (auth_resp.get("allowed_room_ids") or [])
            if str(rid or "").strip()
        }
        session = _WsSession(
            ws=ws,
            principal_id=str(auth_resp.get("principal_id") or "").strip(),
            role_id=str(auth_resp.get("role_id") or "guest").strip().lower(),
            allowed_room_ids=allowed_rooms,
            client_ip=client_ip,
            sid_hash=str(auth_resp.get("sid_hash") or "").strip(),
        )
        _ws_hub.activate_session(session)
        was_pending = False
        _ws_hub.ensure_started()

        await ws.send_str(
            json.dumps({
                "type": "auth_ok",
                "principal_id": session.principal_id,
                "role_id": session.role_id,
                "allowed_room_ids": sorted(session.allowed_room_ids),
            })
        )
        logger.info("Authenticated WS session principal=%s role=%s rooms=%d ip=%s", session.principal_id, session.role_id, len(session.allowed_room_ids), client_ip)

        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                if msg.data == "ping":
                    await ws.send_str("pong")
                    continue
                try:
                    frame = json.loads(msg.data)
                except Exception:
                    continue
                if not isinstance(frame, dict):
                    continue
                ftype = str(frame.get("type") or "").strip().lower()
                if ftype == "ping":
                    await ws.send_str(json.dumps({"type": "pong"}))
                elif ftype == "resync":
                    resync_id = f"req_{uuid.uuid4().hex}"
                    resync_mode = str(frame.get("mode") or "").strip().lower()
                    has_resync_schnorr = bool(
                        str(frame.get("npub") or "").strip()
                        or str(frame.get("sig") or "").strip()
                        or frame.get("nostr_event")
                    )
                    if (
                        (resync_mode == "session" and has_resync_schnorr)
                        or (ws_session_cookie and has_resync_schnorr)
                        or (ws_session_cookie and resync_mode != "session")
                    ):
                        await ws.send_str(json.dumps({"type": "resync_error", "error": "Ambiguous authentication in resync frame."}))
                        await ws.close(code=4000, message=b"Ambiguous authentication")
                        return ws
                    if bool(session.sid_hash) != (resync_mode == "session"):
                        await ws.send_str(json.dumps({"type": "session_revoked", "reason": "Authentication mode mismatch on resync"}))
                        await ws.close(code=4001, message=b"Auth mode mismatch")
                        return ws
                    resync_env: dict[str, Any] = {
                        "request_id": resync_id,
                        "type": "ws_resync",
                        "target": "ws.resync",
                        "class_path": "ws.resync",
                        "client_ip": client_ip,
                        "context": {},
                    }
                    if resync_mode == "session":
                        resync_env["auth_mode"] = "session"
                        resync_env["session_cookie"] = ws_session_cookie
                        resync_env["csrf_token"] = str(frame.get("csrf_token") or "").strip()
                    else:
                        resync_env["npub"] = str(frame.get("npub") or "").strip()
                        resync_env["nostr_event"] = frame.get("nostr_event")
                    try:
                        resync_resp = await _publish_and_await_ingress(
                            resync_env,
                            timeout_sec=5.0,
                        )
                    except _EkvTransientUnavailable:
                        resync_resp = {"status": "error", "error": "Gateway state bus temporarily unavailable; please retry."}
                    if isinstance(resync_resp, dict) and resync_resp.get("status") == "ok":
                        resync_pid = str(resync_resp.get("principal_id") or "").strip()
                        resync_sid_hash = str(resync_resp.get("sid_hash") or "").strip()
                        if (
                            not resync_pid
                            or resync_pid != session.principal_id
                            or (session.sid_hash and resync_sid_hash != session.sid_hash)
                        ):
                            await ws.send_str(json.dumps({"type": "session_revoked", "reason": "WebSocket resync identity mismatch"}))
                            await ws.close(code=4001, message=b"Identity mismatch")
                            return ws
                        session.role_id = str(resync_resp.get("role_id") or session.role_id).strip().lower()
                        session.allowed_room_ids = {
                            str(rid).strip()
                            for rid in (resync_resp.get("allowed_room_ids") or [])
                            if str(rid or "").strip()
                        }
                        await ws.send_str(
                            json.dumps({
                                "type": "resync_ok",
                                "principal_id": session.principal_id,
                                "role_id": session.role_id,
                                "allowed_room_ids": sorted(session.allowed_room_ids),
                            })
                        )
                    else:
                        await ws.send_str(
                            json.dumps({
                                "type": "resync_error",
                                "error": (resync_resp or {}).get("error") or "WebSocket resync failed.",
                            })
                        )
            elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                break
    finally:
        _ws_hub.release(client_ip, session, was_pending=was_pending)
        logger.info("WebSocket client disconnected from %s", client_ip)
    return ws


async def handle_favicon(request: web.Request) -> web.Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 28" width="28" height="28" fill="none">'
        '<rect x="0" y="0" width="28" height="28" rx="7" fill="#0f766e"/>'
        '<path d="M16.2 8.6 Q18.1 7.0 20.0 9.6 Q21.6 7.4 23.8 7.5" stroke="#ffffff" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" stroke-opacity="1.0"/>'
        '<path d="M10.4 12.6 Q12.1 11.2 13.8 13.5 Q15.3 11.6 17.2 11.7" stroke="#ffffff" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" stroke-opacity="0.84"/>'
        '<path d="M14.2 16.7 Q15.7 15.5 17.2 17.5 Q18.5 15.9 20.2 16.0" stroke="#ffffff" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" stroke-opacity="0.62"/>'
        '<path d="M5.6 18.8 Q7.0 17.7 8.4 19.5 Q9.6 18.0 11.2 18.1" stroke="#ffffff" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" stroke-opacity="0.42"/>'
        '</svg>'
    )
    return web.Response(text=svg, content_type="image/svg+xml")


def _is_forbidden_static_path(rel_path: str) -> bool:
    for seg in rel_path.replace("\\", "/").split("/"):
        if not seg:
            continue
        low = seg.lower()
        if (seg.startswith(".") and seg != ".well-known") or low.endswith(_FORBIDDEN_STATIC_SUFFIXES):
            return True
    return False


async def _load_pack_asset_from_ekv(pack_id: str, filename: str) -> dict[str, Any] | None:
    """Read a self-contained pack UI asset from air-gapped EKV (`http:pack_assets:<pack_id>:<filename>`)."""
    key = f"http:pack_assets:{pack_id}:{filename}"
    for attempt in range(2):
        r: aioredis.Redis | None = None
        try:
            r = await get_redis()
            raw = await r.get(key)
            if not raw:
                return None
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict) and isinstance(parsed.get("content"), str):
                return parsed
            return None
        except Exception as exc:
            if _is_ekv_transient_error(exc):
                logger.warning("EKV connection lost loading pack asset %s (attempt %d): %s", key, attempt + 1, exc)
                await _reset_redis_client(r)
                if attempt == 0:
                    continue
            else:
                logger.warning("Failed loading pack asset %s from EKV: %s", key, exc)
            return None
    return None


def _if_none_match_matches(header_val: str, etag: str) -> bool:
    if not header_val:
        return False
    norm_etag = etag.strip()
    if norm_etag.startswith("W/"):
        norm_etag = norm_etag[2:].strip()
    for part in header_val.split(","):
        tok = part.strip()
        if tok == "*":
            return True
        if tok.startswith("W/"):
            tok = tok[2:].strip()
        if tok == norm_etag:
            return True
    return False


async def handle_pack_static(request: web.Request) -> web.StreamResponse:
    """
    Strictly serve frontend pack assets (`.js`, `.css`, `.svg`):
      1. First from air-gapped EKV (`http:pack_assets:<pack_id>:<filename>`) with ETag/304,
         immutable cache-busting when `?v=` is present, nosniff, and strict CSP.
      2. On EKV miss, fall back to read-only `${FLOCK_PACKS_DIR}/<pack_id>/www/<rel>`.
    Never serves pack installers, Python scripts, manifests, secrets, HTML, or dotfiles.
    """
    if request.method.upper() not in ("GET", "HEAD"):
        raise web.HTTPMethodNotAllowed(request.method, ["GET", "HEAD"])

    pack_id = str(request.match_info.get("pack_id") or "").strip()
    raw_rel = str(request.match_info.get("rel") or "").lstrip("/")
    if (
        not _PACK_ID_ROUTE_RE.fullmatch(pack_id)
        or not raw_rel
        or "\\" in raw_rel
        or "\x00" in raw_rel
    ):
        raise web.HTTPNotFound()

    segments = raw_rel.split("/")
    for seg in segments:
        if (
            not seg
            or seg in (".", "..")
            or seg.startswith(".")
            or seg.lower().endswith(_FORBIDDEN_STATIC_SUFFIXES)
        ):
            raise web.HTTPNotFound()

    ext = os.path.splitext(raw_rel)[1].lower()
    if ext not in _PACK_ALLOWED_EXTS:
        raise web.HTTPNotFound()

    # 1. Air-gapped EKV-first delivery for flat self-contained pack UI assets
    if "/" not in raw_rel and _PACK_FLAT_FILE_RE.fullmatch(raw_rel) and ".." not in raw_rel:
        asset = await _load_pack_asset_from_ekv(pack_id, raw_rel)
        if asset is not None:
            content_bytes = asset["content"].encode("utf-8")
            sha256_hex = str(asset.get("sha256") or "").strip() or hashlib.sha256(content_bytes).hexdigest()
            etag = f'"{sha256_hex[:32]}"'
            has_v = bool(str(request.query.get("v") or "").strip())
            cache_ctrl = "public, max-age=31536000, immutable" if has_v else "no-cache"
            headers = {
                "Content-Type": _PACK_MIME_TYPES[ext],
                "ETag": etag,
                "Cache-Control": cache_ctrl,
                "X-Content-Type-Options": "nosniff",
                "X-Flock-Pack-Asset-Source": "ekv",
            }
            if _if_none_match_matches(request.headers.get("If-None-Match", ""), etag):
                return web.Response(status=304, headers=headers)
            if request.method.upper() == "HEAD":
                return web.Response(status=200, body=b"", headers=headers)
            return web.Response(status=200, body=content_bytes, headers=headers)

    # 2. Read-only local disk fallback (seamless local dev)
    if not PACKS_DIR or not os.path.isdir(PACKS_DIR):
        raise web.HTTPNotFound()

    packs_root_real = os.path.realpath(PACKS_DIR)
    pack_www_root = os.path.realpath(os.path.join(packs_root_real, pack_id, "www"))
    if (
        pack_www_root == packs_root_real
        or not _is_under_base_dir(pack_www_root, packs_root_real)
        or not os.path.isdir(pack_www_root)
    ):
        raise web.HTTPNotFound()
    target = os.path.realpath(os.path.join(pack_www_root, raw_rel))
    if (
        target == pack_www_root
        or not _is_under_base_dir(target, pack_www_root)
        or not os.path.isfile(target)
        or _is_forbidden_static_path(os.path.relpath(target, pack_www_root))
    ):
        raise web.HTTPNotFound()

    return web.FileResponse(
        target,
        headers={
            "Content-Type": _PACK_MIME_TYPES[ext],
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "X-Flock-Pack-Asset-Source": "disk",
        },
    )


async def handle_static(request: web.Request) -> web.StreamResponse:
    rel_path = request.match_info.get("path", "").lstrip("/")
    if _is_forbidden_static_path(rel_path):
        raise web.HTTPForbidden()
    if rel_path.startswith("flock-sdk/") and os.path.isdir(SDK_WEB_ROOT):
        sub_sdk = rel_path[len("flock-sdk/"):]
        sdk_base = os.path.realpath(SDK_WEB_ROOT)
        sdk_file = os.path.realpath(os.path.join(sdk_base, sub_sdk))
        if _is_under_base_dir(sdk_file, sdk_base) and os.path.isfile(sdk_file):
            if _is_forbidden_static_path(os.path.relpath(sdk_file, sdk_base)):
                raise web.HTTPForbidden()
            return web.FileResponse(sdk_file)

    static_base = os.path.realpath(STATIC_ROOT)
    if rel_path == "workspace.html":
        candidate_rel = "index.html"
    elif not rel_path:
        candidate_rel = "index.html"
        if os.path.isfile(os.path.join(static_base, "enterprise.html")):
            gw_cfg = await _load_gateway_config()
            if (
                not gw_cfg.get("_config_unavailable")
                and bool(gw_cfg.get("enable_oidc_auth"))
                and gw_cfg.get("default_shell") == "enterprise"
            ):
                candidate_rel = "enterprise.html"
    else:
        candidate_rel = rel_path
    full_path = os.path.realpath(os.path.join(static_base, candidate_rel))
    if not _is_under_base_dir(full_path, static_base):
        raise web.HTTPForbidden()

    if not os.path.exists(full_path) and candidate_rel.startswith("apps/"):
        alt_rel = candidate_rel[len("apps/"):] or "index.html"
        alt_path = os.path.realpath(os.path.join(static_base, alt_rel))
        if _is_under_base_dir(alt_path, static_base) and os.path.exists(alt_path):
            full_path = alt_path

    if os.path.isdir(full_path):
        idx_path = os.path.join(full_path, "index.html")
        if os.path.isfile(idx_path):
            full_path = idx_path
        elif not rel_path or rel_path.rstrip("/") == "apps":
            apps = [
                d for d in sorted(os.listdir(static_base))
                if not d.startswith("_") and os.path.isdir(os.path.join(static_base, d))
            ]
            links = "".join(
                f'<li><a href="/apps/{html.escape(a, quote=True)}/">{html.escape(a)}</a></li>'
                for a in apps
            )
            return web.Response(
                text=f"<!doctype html><html><body><h2>FlockV Gateway ({html.escape(SITE_SLUG)})</h2><ul>{links}</ul></body></html>",
                content_type="text/html",
            )

    if not os.path.isfile(full_path):
        if not rel_path and os.path.isdir(static_base):
            apps = [
                d for d in sorted(os.listdir(static_base))
                if not d.startswith("_") and os.path.isdir(os.path.join(static_base, d))
            ]
            links = "".join(
                f'<li><a href="/apps/{html.escape(a, quote=True)}/">{html.escape(a)}</a></li>'
                for a in apps
            )
            return web.Response(
                text=f"<!doctype html><html><body><h2>FlockV Gateway ({html.escape(SITE_SLUG)})</h2><ul>{links}</ul></body></html>",
                content_type="text/html",
            )
        raise web.HTTPNotFound()
    if _is_forbidden_static_path(os.path.relpath(full_path, static_base)):
        raise web.HTTPForbidden()
    if full_path.lower().endswith(".html"):
        return web.FileResponse(
            full_path,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
            },
        )
    return web.FileResponse(full_path)


def _client_ip_for_request(request: web.Request) -> str:
    return _extract_client_ip(request)


async def _load_worker_endpoints(force_refresh: bool = False) -> list[dict[str, Any]]:
    global _endpoint_cache, _endpoint_cache_ts
    now = time.time()
    if not force_refresh and (now - _endpoint_cache_ts) < ENDPOINT_CACHE_TTL_SEC and _endpoint_cache:
        return _endpoint_cache
    for attempt in range(2):
        r: aioredis.Redis | None = None
        try:
            r = await get_redis()
            raw = await r.get(f"http:endpoints:{WORKER_CLASS_PATH}")
            if raw:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, list):
                    _endpoint_cache = parsed
                    _endpoint_cache_ts = now
                    return _endpoint_cache
            break
        except Exception as exc:
            if _is_ekv_transient_error(exc):
                logger.warning("EKV connection lost loading endpoints for %s (attempt %d): %s", WORKER_CLASS_PATH, attempt + 1, exc)
                await _reset_redis_client(r)
                if attempt == 0:
                    continue
            else:
                logger.error("Failed loading worker endpoints from EKV for %s: %s", WORKER_CLASS_PATH, exc)
            break
    _endpoint_cache_ts = now
    return _endpoint_cache


async def _load_gateway_config(force_refresh: bool = False) -> dict[str, Any]:
    """
    Loads cached worker auth config from EKV (`http:gateway_config:<worker>`).
    NEVER caches an empty `{}` fallback on EKV read error or missing key; if no valid
    prior config was ever loaded, returns an uncached `_config_unavailable=True` sentinel.
    """
    global _gateway_config_cache, _gateway_config_loaded, _gateway_config_cache_ts
    now = time.time()
    if (
        not force_refresh
        and _gateway_config_loaded
        and (now - _gateway_config_cache_ts) < ENDPOINT_CACHE_TTL_SEC
    ):
        return _gateway_config_cache
    for attempt in range(2):
        r: aioredis.Redis | None = None
        try:
            r = await get_redis()
            raw = await r.get(f"http:gateway_config:{WORKER_CLASS_PATH}")
            if raw:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, dict) and "enable_oidc_auth" in parsed:
                    _gateway_config_cache = parsed
                    _gateway_config_loaded = True
                    _gateway_config_cache_ts = now
                    return _gateway_config_cache
            break
        except Exception as exc:
            if _is_ekv_transient_error(exc):
                logger.warning(
                    "EKV connection lost loading gateway_config for %s (attempt %d): %s",
                    WORKER_CLASS_PATH,
                    attempt + 1,
                    exc,
                )
                await _reset_redis_client(r)
                if attempt == 0:
                    continue
            else:
                logger.debug("Failed loading gateway_config from EKV for %s: %s", WORKER_CLASS_PATH, exc)
            break
    if _gateway_config_loaded:
        return _gateway_config_cache
    return {
        "_config_unavailable": True,
        "enable_oidc_auth": False,
        "allowed_origins": [],
        "break_glass_origins": [],
    }


def _static_file_exists(rel_path: str) -> bool:
    clean = (rel_path or "").lstrip("/")
    if clean.startswith("api/") or _is_forbidden_static_path(clean):
        return False
    if clean.startswith("flock-sdk/") and os.path.isdir(SDK_WEB_ROOT):
        sub_sdk = clean[len("flock-sdk/"):]
        sdk_base = os.path.realpath(SDK_WEB_ROOT)
        sdk_file = os.path.realpath(os.path.join(sdk_base, sub_sdk))
        return (sdk_file == sdk_base or sdk_file.startswith(sdk_base + os.sep)) and os.path.isfile(sdk_file)
    static_base = os.path.realpath(STATIC_ROOT)
    candidate_rel = clean or "index.html"
    full_path = os.path.realpath(os.path.join(static_base, candidate_rel))
    if not (full_path == static_base or full_path.startswith(static_base + os.sep)):
        return False
    if os.path.isdir(full_path):
        return os.path.isfile(os.path.join(full_path, "index.html")) or clean.rstrip("/") in ("", "apps")
    if not clean and os.path.isdir(static_base):
        return True
    return os.path.isfile(full_path)


async def _parse_request_body(request: web.Request) -> dict[str, Any]:
    if not request.can_read_body:
        return {}
    raw_bytes = await request.read()
    if not raw_bytes:
        return {}
    text = raw_bytes.decode("utf-8")
    if not text.strip():
        return {}
    ctype = (request.content_type or "").lower()
    if "application/x-www-form-urlencoded" in ctype:
        parsed_qs = urllib.parse.parse_qs(text, keep_blank_values=True)
        return {k: (v[0] if len(v) == 1 else v) for k, v in parsed_qs.items()}
    if "ndjson" in ctype:
        return {"raw_body": text}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"data": parsed}
    except ValueError:
        if "json" in ctype:
            raise
        return {"raw_body": text}


async def _publish_and_await_ingress(
    envelope: dict[str, Any],
    *,
    timeout_sec: float = 25.0,
) -> dict[str, Any] | None:
    request_id = envelope["request_id"]
    egress_channel = f"{SURFACE_NAME}:egress:{SITE_SLUG}:{request_id}"
    ingress_channel = f"{SURFACE_NAME}:ingress:{SITE_SLUG}"
    payload_str = json.dumps(envelope)

    for attempt in range(2):
        r: aioredis.Redis | None = None
        pubsub = None
        published = False
        try:
            r = await get_redis()
            pubsub = r.pubsub()
            await pubsub.subscribe(egress_channel)
            await r.publish(ingress_channel, payload_str)
            published = True
            deadline = time.time() + timeout_sec
            while time.time() < deadline:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                if msg and msg.get("type") == "message":
                    return json.loads(msg["data"]) if isinstance(msg["data"], str) else msg["data"]
            return None
        except Exception as exc:
            if not _is_ekv_transient_error(exc):
                raise
            logger.warning(
                "EKV connection error during edge ingress dispatch (%s, attempt=%d, published=%s); resetting pool.",
                exc,
                attempt + 1,
                published,
            )
            await _reset_redis_client(r)
            if (not published) and attempt == 0:
                continue
            raise _EkvTransientUnavailable(
                f"Gateway state bus unavailable after EKV disconnect ({type(exc).__name__})."
            ) from exc
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe(egress_channel)
                except Exception:
                    pass
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
    return None


async def _dispatch_inbound_endpoint(
    request: web.Request,
    ep_row: dict[str, Any] | None,
    path_params: dict[str, str],
    *,
    is_cache_miss_probe: bool = False,
) -> web.Response:
    client_ip = _client_ip_for_request(request)
    req_path_low = (request.path or "").strip().lower()
    is_read = (
        request.method.upper() in ("GET", "HEAD")
        or req_path_low.endswith((".list", ".detail", ".get", ".search", "/list", "/detail", "/get", "/search"))
    )
    if not _check_rate_limit(client_ip, is_read=is_read):
        return web.json_response(
            {"status": "error", "error": "Rate limit exceeded. Please wait a moment."},
            status=429,
        )

    try:
        body = await _parse_request_body(request)
    except web.HTTPRequestEntityTooLarge:
        return web.json_response(
            {"status": "error", "error": "Request entity too large for the edge gateway (max 32 MB)."},
            status=413,
        )
    except web.HTTPException:
        raise
    except (ValueError, UnicodeDecodeError):
        return web.json_response(
            {"status": "error", "error": "Malformed JSON or invalid UTF-8 request body."},
            status=400,
        )

    query_params = {k: v for k, v in request.query.items()}
    http_headers = {str(k): str(v) for k, v in request.headers.items()}
    request_id = f"req_{uuid.uuid4().hex}"

    schnorr_info = _extract_schnorr_auth_info(request, body)
    npub = schnorr_info["npub"]
    sig = schnorr_info["sig"]
    timestamp = schnorr_info["timestamp"]
    nostr_event = schnorr_info["nostr_event"]

    target_wf = ""
    endpoint_cp = ""
    endpoint_auth_proof = ""
    endpoint_auth_ts = 0
    matched_ep_auth_mode = ""
    _SENSITIVE_HTTP_HEADERS = {"authorization", "x-api-key", "cookie", "x-flock-principal", "x-flock-csrf"}
    sanitized_http_headers = {
        k: v for k, v in http_headers.items() if str(k).lower() not in _SENSITIVE_HTTP_HEADERS
    }
    merged_context = build_endpoint_context(query_params, path_params, body, sanitized_http_headers)

    if ep_row is not None and not is_cache_miss_probe:
        raw_data = ep_row.get("data") if isinstance(ep_row.get("data"), dict) else ep_row
        try:
            contract = validate_inbound_endpoint_spec(raw_data)
        except ValueError as contract_err:
            return web.json_response({"status": "error", "error": str(contract_err)}, status=400)

        endpoint_cp = str(ep_row.get("class_path") or "").strip()
        target_wf = contract["target_workflow"]
        effective_path_params = dict(path_params or {})
        if target_wf == "*":
            raw_cp = str(effective_path_params.pop("class_path", "") or "").strip()
            target_wf, _, _, _ = normalize_edge_class_path(raw_cp)
            if not target_wf:
                return web.json_response(
                    {
                        "status": "error",
                        "error": "[1004] Wildcard endpoint requires a non-empty class_path path parameter.",
                    },
                    status=400,
                )
        if not is_class_path_allowed(target_wf):
            return web.json_response(
                {
                    "status": "error",
                    "error": f"Forbidden: class_path '{target_wf}' is not permitted by gateway policy.",
                    "class_path": target_wf,
                },
                status=403,
            )

        auth_mode = contract["auth_mode"]
        matched_ep_auth_mode = auth_mode
        if auth_mode == "header_secret":
            header_name = contract["header_name"]
            raw_hdr = str(request.headers.get(header_name) or "").strip()
            prefix = str(contract.get("auth_prefix") or "")
            if prefix and raw_hdr.startswith(prefix):
                endpoint_secret = raw_hdr[len(prefix):].strip()
            else:
                endpoint_secret = raw_hdr
            if not endpoint_secret:
                return web.json_response(
                    {"status": "error", "error": f"Authentication required: missing {header_name} header."},
                    status=401,
                )
            try:
                expected_secret = _resolve_inbound_secret_value(contract["secret_env_key"])
            except KeyError:
                return web.json_response(
                    {"status": "error", "error": "Endpoint secret not provisioned on this gateway."},
                    status=503,
                )
            if not expected_secret or not hmac.compare_digest(endpoint_secret, expected_secret):
                return web.json_response(
                    {"status": "error", "error": "Authentication failed: invalid endpoint secret."},
                    status=401,
                )
            _SENSITIVE_HTTP_HEADERS.add(header_name.lower())
            sanitized_http_headers = {
                k: v for k, v in http_headers.items() if str(k).lower() not in _SENSITIVE_HTTP_HEADERS
            }
            endpoint_auth_ts = int(time.time())
            proof_msg = f"{request_id}:{WORKER_CLASS_PATH}:{endpoint_cp}:{endpoint_auth_ts}".encode("utf-8")
            endpoint_auth_proof = hmac.new(
                expected_secret.encode("utf-8"), proof_msg, hashlib.sha256
            ).hexdigest()
        elif auth_mode == "edge_schnorr":
            peek_cookie = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
            if peek_cookie:
                gw_cfg = await _load_gateway_config()
                if gw_cfg.get("_config_unavailable"):
                    return web.json_response(
                        {"status": "error", "error": "Gateway authentication configuration temporarily unavailable; please retry."},
                        status=503,
                    )
                if not gw_cfg.get("enable_oidc_auth"):
                    return web.json_response(
                        {"status": "error", "error": "Session authentication is disabled for this gateway."},
                        status=403,
                    )
            elif not npub:
                return web.json_response(
                    {"status": "error", "error": "Authentication required: missing npub or session credential."},
                    status=401,
                )

        merged_context = build_endpoint_context(
            query_params,
            effective_path_params,
            body,
            sanitized_http_headers,
            contract.get("request_mapping"),
            contract.get("static_context"),
        )

    session_cookie = ""
    csrf_token = ""
    if matched_ep_auth_mode in ("public", "header_secret"):
        pass
    elif is_cache_miss_probe:
        peek_cookie = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
        if peek_cookie:
            gw_cfg = await _load_gateway_config()
            if not gw_cfg.get("_config_unavailable") and gw_cfg.get("enable_oidc_auth"):
                session_cookie = peek_cookie
                csrf_token = str(request.headers.get("X-Flock-CSRF") or "").strip()
                if not schnorr_info["has_explicit_schnorr"]:
                    npub = ""
                    sig = ""
                    timestamp = ""
                    nostr_event = None
                else:
                    npub = schnorr_info["hdr_npub"] or (
                        str(body.get("npub") or "").strip() if schnorr_info["has_legacy_body_pair"] else ""
                    )
                    sig = schnorr_info["hdr_sig"] or (
                        str(body.get("sig") or "").strip() if schnorr_info["has_legacy_body_pair"] else ""
                    )
                    timestamp = schnorr_info["timestamp"]
                    nostr_event = schnorr_info["nostr_event"]
    else:
        peek_cookie = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
        if peek_cookie:
            if schnorr_info["has_explicit_schnorr"]:
                return web.json_response(
                    {
                        "status": "error",
                        "error": "Ambiguous authentication: cannot supply both session cookie and Schnorr credentials.",
                    },
                    status=400,
                )
            session_cookie = peek_cookie
            csrf_token = str(request.headers.get("X-Flock-CSRF") or "").strip()
            npub = ""
            sig = ""
            timestamp = ""
            nostr_event = None

    norm_cp, domain, category, tag = normalize_edge_class_path(target_wf)
    envelope: dict[str, Any] = {
        "request_id": request_id,
        "target": norm_cp,
        "class_path": norm_cp,
        "domain": domain,
        "category": category,
        "tag": tag,
        "zone": GATEWAY_ZONE,
        "worker_class_path": WORKER_CLASS_PATH,
        "http_method": request.method.upper(),
        "route_path": _normalize_route_path(request.path),
        "endpoint_class_path": endpoint_cp,
        "endpoint_dispatch": bool(is_cache_miss_probe),
        "query_params": query_params,
        "path_params": path_params,
        "body": body,
        "http_headers": sanitized_http_headers,
        "npub": npub,
        "sig": sig,
        "timestamp": timestamp,
        "nostr_event": nostr_event,
        "client_ip": client_ip,
        "context": merged_context,
    }
    if session_cookie:
        envelope["session_cookie"] = session_cookie
        envelope["csrf_token"] = csrf_token
    if endpoint_auth_proof:
        envelope["endpoint_auth_proof"] = endpoint_auth_proof
        envelope["endpoint_auth_ts"] = endpoint_auth_ts
    try:
        data = await _publish_and_await_ingress(envelope)
    except _EkvTransientUnavailable:
        return web.json_response(
            {
                "status": "error",
                "request_id": request_id,
                "error": "Gateway state bus temporarily unavailable; please retry.",
            },
            status=503,
        )
    if data is None:
        return web.json_response(
            {"status": "error", "request_id": request_id, "error": "Gateway timeout waiting for workflow response"},
            status=504,
        )
    if data.get("http_status"):
        http_status = int(data["http_status"])
    else:
        http_status = 200 if data.get("status") == "ok" else 403
    return web.json_response(data, status=http_status)


async def handle_inbound_or_static(request: web.Request) -> web.StreamResponse:
    method = request.method.upper()
    path = request.path
    endpoints = await _load_worker_endpoints(force_refresh=False)
    matched_ep, path_params = match_inbound_endpoint(method, path, endpoints)
    if matched_ep is not None:
        return await _dispatch_inbound_endpoint(request, matched_ep, path_params, is_cache_miss_probe=False)

    if method in ("GET", "HEAD") and _static_file_exists(path):
        return await handle_static(request)

    refreshed = await _load_worker_endpoints(force_refresh=True)
    matched_ep, path_params = match_inbound_endpoint(method, path, refreshed)
    if matched_ep is not None:
        return await _dispatch_inbound_endpoint(request, matched_ep, path_params, is_cache_miss_probe=False)

    if method not in ("GET", "HEAD") or path.startswith("/api/"):
        return await _dispatch_inbound_endpoint(request, None, {}, is_cache_miss_probe=True)

    return await handle_static(request)


async def _require_oidc_enabled_on_worker() -> web.Response | None:
    gw_cfg = await _load_gateway_config()
    if gw_cfg.get("_config_unavailable"):
        return web.json_response(
            {"status": "error", "error": "Gateway authentication configuration temporarily unavailable; please retry."},
            status=503,
        )
    if not gw_cfg.get("enable_oidc_auth"):
        return web.json_response(
            {"status": "error", "error": "OIDC authentication routes are disabled for this gateway."},
            status=404,
        )
    return None


async def handle_oidc_login(request: web.Request) -> web.StreamResponse:
    denied = await _require_oidc_enabled_on_worker()
    if denied is not None:
        return denied
    client_ip = _client_ip_for_request(request)
    if not _check_rate_limit(client_ip, is_read=False):
        return web.json_response({"status": "error", "error": "Rate limit exceeded. Please wait a moment."}, status=429)
    request_id = f"req_{uuid.uuid4().hex}"
    try:
        data = await _publish_and_await_ingress(
            {
                "request_id": request_id,
                "type": "oidc_login",
                "return_to": str(request.query.get("return_to") or "/"),
                "invite_token": str(request.query.get("invite") or "").strip(),
                "client_ip": client_ip,
                "context": {},
            },
            timeout_sec=15.0,
        )
    except _EkvTransientUnavailable:
        return web.json_response({"status": "error", "error": "Gateway state bus unavailable."}, status=503)
    if not isinstance(data, dict):
        return web.json_response({"status": "error", "error": "Gateway timeout waiting for OIDC login."}, status=504)
    if data.get("status") == "ok" and int(data.get("http_status") or 0) == 302 and data.get("location"):
        resp = web.Response(status=302, headers={"Location": str(data["location"])})
        tx_val = str(data.get("set_tx_cookie") or "").strip()
        if tx_val:
            _set_host_cookie(resp, TX_COOKIE_NAME, tx_val, int(data.get("tx_ttl_sec") or 300))
        return resp
    return web.json_response(
        {"status": "error", "error": str(data.get("error") or "OIDC login failed.")},
        status=int(data.get("http_status") or 400),
    )


async def handle_oidc_callback(request: web.Request) -> web.StreamResponse:
    denied = await _require_oidc_enabled_on_worker()
    if denied is not None:
        return denied
    client_ip = _client_ip_for_request(request)
    if not _check_rate_limit(client_ip, is_read=False):
        return web.json_response({"status": "error", "error": "Rate limit exceeded. Please wait a moment."}, status=429)
    request_id = f"req_{uuid.uuid4().hex}"
    query_params = {str(k): str(v) for k, v in request.query.items()}
    tx_cookie = str(request.cookies.get(TX_COOKIE_NAME) or "").strip()
    try:
        data = await _publish_and_await_ingress(
            {
                "request_id": request_id,
                "type": "oidc_callback",
                "query_params": query_params,
                "tx_cookie": tx_cookie,
                "client_ip": client_ip,
                "context": {},
            },
            timeout_sec=20.0,
        )
    except _EkvTransientUnavailable:
        return web.json_response({"status": "error", "error": "Gateway state bus unavailable."}, status=503)
    if not isinstance(data, dict):
        return web.json_response({"status": "error", "error": "Gateway timeout waiting for OIDC callback."}, status=504)
    if data.get("status") == "ok" and int(data.get("http_status") or 0) == 302 and data.get("location"):
        resp = web.Response(status=302, headers={"Location": str(data["location"])})
        if data.get("clear_tx_cookie"):
            _clear_host_cookie(resp, TX_COOKIE_NAME)
        sess_val = str(data.get("set_session_cookie") or "").strip()
        if sess_val:
            _set_host_cookie(resp, SESSION_COOKIE_NAME, sess_val, int(data.get("session_ttl_sec") or 3600))
        return resp
    redirect_code = str(data.get("redirect_error_code") or "").strip()
    accept_hdr = str(request.headers.get("Accept") or "").lower()
    if redirect_code in _SAFE_REDIRECT_ERROR_CODES and "text/html" in accept_hdr:
        err_resp = web.Response(status=302, headers={"Location": f"/?auth_error={urllib.parse.quote(redirect_code, safe='')}"})
    else:
        err_resp = web.json_response(
            {"status": "error", "error": str(data.get("error") or "OIDC callback authentication failed.")},
            status=int(data.get("http_status") or 400),
        )
    if data.get("clear_tx_cookie"):
        _clear_host_cookie(err_resp, TX_COOKIE_NAME)
    return err_resp


async def handle_oidc_session(request: web.Request) -> web.Response:
    denied = await _require_oidc_enabled_on_worker()
    if denied is not None:
        return denied
    client_ip = _client_ip_for_request(request)
    if not _check_rate_limit(client_ip, is_read=True):
        return web.json_response({"status": "error", "error": "Rate limit exceeded. Please wait a moment."}, status=429)
    request_id = f"req_{uuid.uuid4().hex}"
    session_cookie = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    try:
        data = await _publish_and_await_ingress(
            {
                "request_id": request_id,
                "type": "oidc_session",
                "session_cookie": session_cookie,
                "client_ip": client_ip,
                "context": {},
            },
            timeout_sec=10.0,
        )
    except _EkvTransientUnavailable:
        return web.json_response({"status": "error", "error": "Gateway state bus unavailable."}, status=503)
    if not isinstance(data, dict):
        return web.json_response({"status": "error", "error": "Gateway timeout waiting for session probe."}, status=504)
    resp = web.json_response(data, status=int(data.get("http_status") or 200))
    if data.get("clear_session_cookie"):
        _clear_host_cookie(resp, SESSION_COOKIE_NAME)
    return resp


async def handle_oidc_logout(request: web.Request) -> web.Response:
    denied = await _require_oidc_enabled_on_worker()
    if denied is not None:
        return denied
    client_ip = _client_ip_for_request(request)
    if not _check_rate_limit(client_ip, is_read=False):
        return web.json_response({"status": "error", "error": "Rate limit exceeded. Please wait a moment."}, status=429)
    request_id = f"req_{uuid.uuid4().hex}"
    session_cookie = str(request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    csrf_token = str(request.headers.get("X-Flock-CSRF") or "").strip()
    try:
        data = await _publish_and_await_ingress(
            {
                "request_id": request_id,
                "type": "oidc_logout",
                "session_cookie": session_cookie,
                "csrf_token": csrf_token,
                "client_ip": client_ip,
                "context": {},
            },
            timeout_sec=15.0,
        )
    except _EkvTransientUnavailable:
        return web.json_response({"status": "error", "error": "Gateway state bus unavailable."}, status=503)
    if not isinstance(data, dict):
        return web.json_response({"status": "error", "error": "Gateway timeout waiting for logout."}, status=504)
    resp = web.json_response(data, status=int(data.get("http_status") or 200))
    if data.get("clear_session_cookie"):
        _clear_host_cookie(resp, SESSION_COOKIE_NAME)
    return resp


async def main() -> None:
    if not WORKER_CLASS_PATH:
        raise SystemExit(
            "[edge_gateway] FLOCK_WORKER_CLASS_PATH (or FLOCK_GATEWAY_WORKER) is required; "
            "refusing to guess worker identity."
        )
    app = web.Application(client_max_size=32 * 1024 * 1024, middlewares=[security_headers_middleware])
    app.router.add_get("/favicon.ico", handle_favicon)
    app.router.add_get("/auth/oidc/login", handle_oidc_login)
    app.router.add_get("/auth/oidc/callback", handle_oidc_callback)
    app.router.add_get("/auth/oidc/session", handle_oidc_session)
    app.router.add_post("/auth/oidc/logout", handle_oidc_logout)
    if ENABLE_WS:
        app.router.add_get("/ws", handle_ws)
    app.router.add_get("/packs/{pack_id}/{rel:.+}", handle_pack_static)
    app.router.add_post("/api/edge/{class_path:.+}", handle_edge_api)
    app.router.add_post("/api/apps/{class_path:.+}", handle_edge_api)
    app.router.add_route("*", "/{path:.*}", handle_inbound_or_static)

    if ENABLE_WS:
        async def _on_startup(_app: web.Application) -> None:
            _ws_hub.ensure_started()

        async def _on_cleanup(_app: web.Application) -> None:
            await _ws_hub.stop()

        app.on_startup.append(_on_startup)
        app.on_cleanup.append(_on_cleanup)

    ssl_ctx = None
    if TLS_PORT > 0:
        tls_cert = os.environ.get("FLOCK_TLS_CERT", "").strip()
        tls_key = os.environ.get("FLOCK_TLS_KEY", "").strip()
        try:
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ssl_ctx.load_cert_chain(tls_cert, tls_key)
        except Exception as exc:
            raise SystemExit(
                f"[edge_gateway] TLS requested on :{TLS_PORT} but cert/key failed to load "
                f"({tls_cert!r}, {tls_key!r}): {exc}"
            ) from exc

    runner = web.AppRunner(app)
    await runner.setup()
    if ssl_ctx is not None and TLS_PORT == HTTP_PORT:
        site = web.TCPSite(runner, BIND_ADDRESS, HTTP_PORT, ssl_context=ssl_ctx)
        await site.start()
        listening = f"https://{BIND_ADDRESS}:{HTTP_PORT}"
    elif ssl_ctx is not None:
        http_site = web.TCPSite(runner, BIND_ADDRESS, HTTP_PORT, ssl_context=None)
        await http_site.start()
        https_site = web.TCPSite(runner, BIND_ADDRESS, TLS_PORT, ssl_context=ssl_ctx)
        await https_site.start()
        listening = f"http://{BIND_ADDRESS}:{HTTP_PORT} and https://{BIND_ADDRESS}:{TLS_PORT}"
    else:
        site = web.TCPSite(runner, BIND_ADDRESS, HTTP_PORT, ssl_context=None)
        await site.start()
        listening = f"http://{BIND_ADDRESS}:{HTTP_PORT}"
    print(
        f"[edge_gateway] Air-gapped {GATEWAY_ZONE} site '{SITE_SLUG}' listening on "
        f"{listening} -> {STATIC_ROOT}",
        flush=True,
    )
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())
