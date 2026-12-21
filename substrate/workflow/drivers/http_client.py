# SPDX-License-Identifier: Apache-2.0
"""
Declarative HTTP Endpoint Contract Validator & Outbound Request Helper.

Provides zero-default contract validation for inbound and outbound `kind = 'endpoint'`
catalog nodes, SSRF-hardened outbound HTTP execution via aiohttp, server-side
credential injection, and response header scrubbing.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import os
import socket
import urllib.parse
from typing import Any, Optional

import aiohttp

from sdk.exceptions import (
    DriverConnectionError,
    DriverError,
    InvalidParamsError,
    SecurityCapabilityError,
)
from substrate.workflow.drivers.public_web_fetch import (
    PinnedPublicResolver,
    is_forbidden_ip,
    resolve_and_pin_public_ips,
)

logger = logging.getLogger("flock.substrate.workflow.http_client")

def _format_exc_detail(
    exc: BaseException,
    scrub_secrets: list[str],
    *,
    timeout_sec: float | None = None,
) -> str:
    """Format an exception with non-empty type/context even when str(exc) is blank (e.g. asyncio.TimeoutError)."""
    raw_msg = str(exc).strip()
    cls_name = type(exc).__name__
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) and not raw_msg:
        if timeout_sec is not None:
            detail = f"{cls_name} (timed out after {timeout_sec:g}s)"
        else:
            detail = f"{cls_name} (timed out)"
    elif raw_msg:
        detail = raw_msg if raw_msg.startswith(cls_name) else f"{cls_name}: {raw_msg}"
    else:
        detail = repr(exc) or cls_name
    return _scrub_secret_str(detail, scrub_secrets)


VALID_INBOUND_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "*"})
VALID_OUTBOUND_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"})
VALID_AUTH_MODES = frozenset({"edge_schnorr", "header_secret", "public"})
VALID_OUTBOUND_AUTH_TYPES = frozenset({"none", "bearer", "header", "api_key", "basic", "path_secret", "body_field"})

_FORBIDDEN_SECRET_HEADERS = frozenset({
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "proxy-connection",
    "keep-alive",
    "te",
    "trailer",
    "upgrade",
})


def _add_scrub_variants(val: str, scrub_secrets: list[str]) -> None:
    """Append raw and JSON-escaped variants of a secret for response/error scrubbing."""
    if not val:
        return
    if val not in scrub_secrets:
        scrub_secrets.append(val)
    esc = json.dumps(val)[1:-1]
    if esc and esc != val and esc not in scrub_secrets:
        scrub_secrets.append(esc)


def _strip_header_ci(headers: dict[str, str], target_name: str) -> None:
    """Remove any existing header entries matching target_name case-insensitively."""
    low = target_name.lower()
    for existing in [k for k in headers.keys() if k.lower() == low]:
        del headers[existing]

_SENSITIVE_RESPONSE_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "x-api-key",
    "cookie",
    "set-cookie",
})

_OUTBOUND_SECRETS_DEFAULT_PATH = "/flockvos/secrets/outbound.env"

_OUTBOUND_SECRETS_ENV_PATHS = (
    "/run/secrets/outbound.env",
    "/flockvos/secrets/outbound.env",
    "secrets/outbound.env",
)

_INBOUND_SECRETS_ENV_PATHS = (
    "/run/secrets/inbound.env",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "secrets", "inbound.env")),
    "secrets/inbound.env",
)


class EndpointContractError(InvalidParamsError):
    """[1004] Declarative HTTP endpoint contract validation failure."""

    code = 1004

    def __init__(self, message: str = "", **kwargs: Any) -> None:
        msg = str(message or "Invalid HTTP endpoint contract.")
        if not msg.startswith("[1004]"):
            msg = f"[1004] {msg}"
        super().__init__(msg, **kwargs)


def resolve_secret_value(secret_env_key: str) -> str:
    """
    Resolves an outbound endpoint credential secret server-side without ever logging values.
    Never consults DMZ/gateway credentials.env files.

    Lookup order:
      1. Environment variables (``FLOCK_SECRET_<UPPER>``, ``FLOCK_SECRET_<RAW>``)
      2. Outbound secrets env files (``FLOCK_OUTBOUND_SECRETS_FILE``, ``/flockvos/secrets/outbound.env``, etc.)
      3. Dedicated mounted secret file ``/run/secrets/<KEY>``
    """
    clean_ref = str(secret_env_key or "").strip()
    if not clean_ref:
        raise EndpointContractError("secret_env_key cannot be empty.")

    candidates = []
    raw_cands = [
        f"FLOCK_SECRET_{clean_ref.upper()}",
        f"FLOCK_SECRET_{clean_ref}",
    ]
    if clean_ref.upper().startswith("FLOCK_SECRET_"):
        raw_cands.extend([clean_ref.upper(), clean_ref])
    for cand in raw_cands:
        if cand not in candidates:
            candidates.append(cand)

    for var in candidates:
        val = os.environ.get(var)
        if val is not None and val.strip():
            return val.strip()

    explicit_file = os.environ.get("FLOCK_OUTBOUND_SECRETS_FILE", "").strip()
    if explicit_file:
        env_paths = [explicit_file]
    else:
        env_paths = list(_OUTBOUND_SECRETS_ENV_PATHS)

    for secret_path in env_paths:
        if not secret_path or not os.path.isfile(secret_path):
            continue
        try:
            with open(secret_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k in candidates and v:
                        return v
        except OSError as exc:
            logger.debug("Failed reading outbound secrets file %s: %s", secret_path, exc)

    direct_path = os.path.join("/run/secrets", os.path.basename(clean_ref))
    if os.path.isfile(direct_path):
        try:
            with open(direct_path, "r", encoding="utf-8") as f:
                val = f.read().strip()
                if val:
                    return val
        except OSError as exc:
            logger.debug("Failed reading secret file %s: %s", direct_path, exc)

    raise SecurityCapabilityError(
        f"Secret reference '{clean_ref}' not found in environment or credentials vault."
    )


def resolve_inbound_secret_value(secret_env_key: str) -> str:
    """
    Resolves an inbound `header_secret` endpoint credential strictly from `secrets/inbound.env`.
    Never consults `outbound.env`, `credentials.env`, `gw*.env`, or arbitrary process env vars.
    """
    clean_ref = str(secret_env_key or "").strip()
    if not clean_ref:
        raise EndpointContractError("secret_env_key cannot be empty.")

    candidates: list[str] = []
    raw_cands = [
        f"FLOCK_INBOUND_SECRET_{clean_ref.upper()}",
        f"FLOCK_INBOUND_SECRET_{clean_ref}",
        f"FLOCK_SECRET_{clean_ref.upper()}",
        f"FLOCK_SECRET_{clean_ref}",
    ]
    if clean_ref.upper().startswith(("FLOCK_INBOUND_SECRET_", "FLOCK_SECRET_")):
        raw_cands.extend([clean_ref.upper(), clean_ref])
    for cand in raw_cands:
        if cand not in candidates:
            candidates.append(cand)

    explicit_file = os.environ.get("FLOCK_INBOUND_SECRETS_FILE", "").strip()
    env_paths = [explicit_file] if explicit_file else list(_INBOUND_SECRETS_ENV_PATHS)

    for secret_path in env_paths:
        if not secret_path or not os.path.isfile(secret_path):
            continue
        try:
            with open(secret_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k in candidates and v:
                        return v
        except OSError as exc:
            logger.debug("Failed reading inbound secrets file %s: %s", secret_path, exc)

    raise SecurityCapabilityError(
        f"Inbound endpoint secret '{clean_ref}' not found in inbound secrets vault."
    )


def validate_inbound_endpoint_contract(data: Any) -> dict[str, Any]:
    """Validates an inbound `kind = 'endpoint'` node's JSON data with zero defaults."""
    if not isinstance(data, dict):
        raise EndpointContractError("Inbound endpoint data must be a JSON object.")

    direction = str(data.get("direction") or "").strip().lower()
    if direction != "inbound":
        raise EndpointContractError("Inbound endpoint requires explicit direction='inbound'.")

    method = str(data.get("http_method") or "").strip().upper()
    if method not in VALID_INBOUND_METHODS:
        raise EndpointContractError(
            f"Inbound endpoint requires explicit valid http_method ({sorted(VALID_INBOUND_METHODS)}), got {method!r}."
        )

    route_path = str(data.get("route_path") or "").strip()
    if not route_path or not route_path.startswith("/"):
        raise EndpointContractError("Inbound endpoint requires explicit route_path starting with '/'.")

    auth_mode = str(data.get("auth_mode") or "").strip().lower()
    if auth_mode not in VALID_AUTH_MODES:
        raise EndpointContractError(
            f"Inbound endpoint requires explicit auth_mode in {sorted(VALID_AUTH_MODES)}, got {auth_mode!r}."
        )

    target_workflow = str(data.get("target_workflow") or "").strip()
    if not target_workflow:
        raise EndpointContractError("Inbound endpoint requires explicit non-empty target_workflow.")

    normalized = dict(data)
    normalized["direction"] = "inbound"
    normalized["http_method"] = method
    normalized["route_path"] = route_path
    normalized["auth_mode"] = auth_mode
    normalized["target_workflow"] = target_workflow

    if auth_mode == "header_secret":
        header_name = str(data.get("header_name") or "").strip()
        secret_env_key = str(data.get("secret_env_key") or "").strip()
        if not header_name:
            raise EndpointContractError(
                "Inbound endpoint with auth_mode='header_secret' requires explicit header_name."
            )
        if not secret_env_key:
            raise EndpointContractError(
                "Inbound endpoint with auth_mode='header_secret' requires explicit secret_env_key."
            )
        normalized["header_name"] = header_name
        normalized["secret_env_key"] = secret_env_key

    return normalized


_SCRUB_REPLACEMENT = "***REDACTED***"


def _expand_secret_tokens(secret_val: Optional[str | list[str] | tuple[str, ...]]) -> list[str]:
    if not secret_val:
        return []
    raw_list = [secret_val] if isinstance(secret_val, str) else [str(s) for s in secret_val if s]
    expanded: set[str] = set()
    for sv in raw_list:
        candidates: set[str] = {
            sv,
            urllib.parse.quote(sv, safe=""),
            urllib.parse.quote(sv, safe="/"),
            urllib.parse.quote(sv, safe="/:@"),
            urllib.parse.quote_plus(sv),
        }
        for c in candidates:
            if not c:
                continue
            expanded.add(c)
            if "%" in c:
                chars = []
                i = 0
                while i < len(c):
                    if c[i] == "%" and i + 2 < len(c):
                        chars.append(c[i : i + 3].lower())
                        i += 3
                    else:
                        chars.append(c[i])
                        i += 1
                expanded.add("".join(chars))
    return sorted(expanded, key=len, reverse=True)


def _scrub_secret_str(val: str, secret_val: Optional[str | list[str] | tuple[str, ...]]) -> str:
    """Replaces raw, URL-encoded, and encoded forms of secret_val in string values."""
    if not val or not secret_val:
        return val
    out = val
    for pat in _expand_secret_tokens(secret_val):
        out = out.replace(pat, _SCRUB_REPLACEMENT)
    return out


def _scrub_secret_obj(obj: Any, secret_val: Optional[str | list[str] | tuple[str, ...]]) -> Any:
    """Recursively scrubs secret_val from parsed JSON dicts, lists, and strings."""
    if not secret_val:
        return obj
    if isinstance(obj, str):
        return _scrub_secret_str(obj, secret_val)
    if isinstance(obj, list):
        return [_scrub_secret_obj(item, secret_val) for item in obj]
    if isinstance(obj, dict):
        return {
            _scrub_secret_str(str(k), secret_val) if isinstance(k, str) else k: _scrub_secret_obj(v, secret_val)
            for k, v in obj.items()
        }
    return obj


def validate_outbound_endpoint_contract(data: Any) -> dict[str, Any]:
    """Validates an outbound `kind = 'endpoint'` node's JSON data with zero defaults."""
    if not isinstance(data, dict):
        raise EndpointContractError("Outbound endpoint data must be a JSON object.")

    direction = str(data.get("direction") or "").strip().lower()
    if direction != "outbound":
        raise EndpointContractError("Outbound endpoint requires explicit direction='outbound'.")

    method = str(data.get("http_method") or "").strip().upper()
    if method not in VALID_OUTBOUND_METHODS:
        raise EndpointContractError(
            f"Outbound endpoint requires explicit valid http_method ({sorted(VALID_OUTBOUND_METHODS)}), got {method!r}."
        )

    base_url = str(data.get("base_url") or "").strip()
    if not base_url:
        raise EndpointContractError("Outbound endpoint requires explicit non-empty base_url.")
    parsed_base = urllib.parse.urlparse(base_url)
    if parsed_base.scheme.lower() not in ("http", "https") or not parsed_base.hostname:
        raise EndpointContractError(
            f"Outbound endpoint base_url must use http:// or https:// with a valid host, got {base_url!r}."
        )

    raw_hosts = data.get("allowed_hosts")
    if not isinstance(raw_hosts, list):
        raise EndpointContractError("Outbound endpoint requires non-empty allowed_hosts list.")
    allowed_hosts = [str(h).strip() for h in raw_hosts if str(h or "").strip()]
    if not allowed_hosts:
        raise EndpointContractError("Outbound endpoint requires non-empty allowed_hosts whitelist.")

    auth_type = str(data.get("auth_type") or "none").strip().lower()
    if auth_type not in VALID_OUTBOUND_AUTH_TYPES:
        raise EndpointContractError(
            f"Outbound endpoint auth_type must be one of {sorted(VALID_OUTBOUND_AUTH_TYPES)}, got {auth_type!r}."
        )

    normalized = dict(data)
    normalized["direction"] = "outbound"
    normalized["http_method"] = method
    normalized["base_url"] = base_url
    normalized["allowed_hosts"] = allowed_hosts
    normalized["auth_type"] = auth_type

    if auth_type == "path_secret":
        secret_env_key = str(data.get("secret_env_key") or "").strip()
        if not secret_env_key:
            raise EndpointContractError(
                "Outbound endpoint with auth_type='path_secret' requires explicit secret_env_key."
            )
        secret_query_env_key = str(data.get("secret_query_env_key") or "").strip()
        raw_sq_opt = data.get("secret_query_optional")
        if raw_sq_opt is None:
            secret_query_optional = False
        elif isinstance(raw_sq_opt, bool):
            secret_query_optional = raw_sq_opt
        else:
            raise EndpointContractError(
                "Outbound endpoint secret_query_optional must be a boolean."
            )
        normalized["secret_env_key"] = secret_env_key
        normalized["secret_query_env_key"] = secret_query_env_key
        normalized["secret_query_optional"] = secret_query_optional
    elif auth_type == "body_field":
        secret_env_key = str(data.get("secret_env_key") or "").strip()
        auth_body_field = str(data.get("auth_body_field") or "").strip()
        if not secret_env_key:
            raise EndpointContractError(
                "Outbound endpoint with auth_type='body_field' requires explicit secret_env_key."
            )
        if (
            not auth_body_field
            or len(auth_body_field) > 128
            or any(ch in auth_body_field for ch in ("\r", "\n", "\x00", "\t"))
            or any(ch.isspace() for ch in auth_body_field)
        ):
            raise EndpointContractError(
                "Outbound endpoint with auth_type='body_field' requires a valid non-empty auth_body_field (1..128 chars, no whitespace/control chars)."
            )
        normalized["secret_env_key"] = secret_env_key
        normalized["auth_body_field"] = auth_body_field
    elif auth_type != "none":
        secret_env_key = str(data.get("secret_env_key") or "").strip()
        auth_header = str(data.get("auth_header") or "").strip()
        auth_query_param = str(data.get("auth_query_param") or "").strip()
        if not secret_env_key:
            raise EndpointContractError(
                f"Outbound endpoint with auth_type={auth_type!r} requires explicit secret_env_key."
            )
        if not auth_header and not auth_query_param:
            raise EndpointContractError(
                f"Outbound endpoint with auth_type={auth_type!r} requires explicit auth_header or auth_query_param."
            )
        normalized["secret_env_key"] = secret_env_key
        normalized["auth_header"] = auth_header
        normalized["auth_query_param"] = auth_query_param

    raw_extra = data.get("extra_secret_headers")
    extra_secret_headers: dict[str, str] = {}
    if raw_extra is not None:
        if not isinstance(raw_extra, dict):
            raise EndpointContractError("Outbound endpoint extra_secret_headers must be a JSON object.")
        primary_hdr_low = str(normalized.get("auth_header") or "").strip().lower()
        seen_hdrs_low: set[str] = set()
        for raw_hdr, raw_env_key in raw_extra.items():
            hdr_name = str(raw_hdr or "").strip() if isinstance(raw_hdr, str) else ""
            if (
                not hdr_name
                or ":" in hdr_name
                or any(ch in hdr_name for ch in ("\r", "\n", "\x00", "\t"))
                or any(ch.isspace() for ch in hdr_name)
            ):
                raise EndpointContractError(
                    f"Outbound endpoint extra_secret_headers contains invalid header name {raw_hdr!r}."
                )
            hdr_low = hdr_name.lower()
            if hdr_low in _FORBIDDEN_SECRET_HEADERS:
                raise EndpointContractError(
                    f"Outbound endpoint extra_secret_headers forbids reserved header '{hdr_name}'."
                )
            if primary_hdr_low and hdr_low == primary_hdr_low:
                raise EndpointContractError(
                    f"Outbound endpoint extra_secret_headers header '{hdr_name}' collides with auth_header."
                )
            if hdr_low in seen_hdrs_low:
                raise EndpointContractError(
                    f"Outbound endpoint extra_secret_headers contains duplicate header '{hdr_name}' (case-insensitive)."
                )
            env_key = str(raw_env_key or "").strip() if isinstance(raw_env_key, str) else ""
            if not env_key or any(ch in env_key for ch in ("\r", "\n", "\x00", "\t")):
                raise EndpointContractError(
                    f"Outbound endpoint extra_secret_headers['{hdr_name}'] requires a valid non-empty secret_env_key."
                )
            seen_hdrs_low.add(hdr_low)
            extra_secret_headers[hdr_name] = env_key
    normalized["extra_secret_headers"] = extra_secret_headers

    return normalized


_INTERNAL_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".arpa", ".localdomain")
_STANDARD_PORTS = frozenset({80, 443})


def _split_host_port_pattern(entry: str) -> tuple[str, Optional[int]]:
    """Splits an allowed_hosts entry into normalized (host_pattern, explicit_port_or_None)."""
    pat = entry.strip().lower().rstrip(".")
    if not pat:
        return "", None
    if pat.startswith("["):
        end_br = pat.find("]")
        if end_br != -1:
            host_part = pat[1:end_br]
            rem = pat[end_br + 1 :]
            if rem.startswith(":") and rem[1:].isdigit():
                return host_part, int(rem[1:])
            return host_part, None
    if ":" in pat:
        host_candidate, port_candidate = pat.rsplit(":", 1)
        if port_candidate.isdigit() and ":" not in host_candidate:
            return host_candidate.rstrip("."), int(port_candidate)
    return pat, None


def _matches_allowed_hosts(hostname: str, port: int, allowed_hosts: list[str]) -> bool:
    """
    Matches hostname & port against allowed_hosts:
    - Standard ports (80/443) match bare host, exact host:port, or *.domain entries.
    - Non-standard ports match ONLY if allowed_hosts explicitly specifies host:port for that port.
    """
    h = hostname.strip().rstrip(".").lower()
    for entry in allowed_hosts:
        pat_host, pat_port = _split_host_port_pattern(entry)
        if not pat_host:
            continue
        if pat_port is not None:
            if port != pat_port:
                continue
        elif port not in _STANDARD_PORTS:
            continue

        if pat_host == h:
            return True
        if pat_host.startswith("*.") and len(pat_host) > 2:
            suffix = pat_host[1:]
            bare = pat_host[2:]
            if h.endswith(suffix) and h != bare:
                return True
    return False


def _validate_public_host_literal_and_shape(hostname: str) -> None:
    """Rejects private/loopback/link-local/CGNAT/mapped IPs, obfuscated IPv4 literals, and internal hostnames."""
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if is_forbidden_ip(ip_literal):
            raise SecurityCapabilityError(
                f"Outbound HTTP egress to non-global IP '{ip_literal}' rejected."
            )
        return

    packed_obf: Optional[bytes] = None
    try:
        packed_obf = socket.inet_aton(hostname)
    except OSError:
        packed_obf = None
    if packed_obf is not None:
        ipv4_obf = ipaddress.IPv4Address(packed_obf)
        if is_forbidden_ip(ipv4_obf):
            raise SecurityCapabilityError(
                f"Outbound HTTP egress to obfuscated non-global IP '{hostname}' ({ipv4_obf}) rejected."
            )
        raise SecurityCapabilityError(
            f"Outbound HTTP egress rejected ambiguous numeric host '{hostname}'."
        )

    if "." not in hostname or any(hostname.endswith(suf) for suf in _INTERNAL_HOST_SUFFIXES):
        raise SecurityCapabilityError(
            f"Outbound HTTP egress to internal or single-label host '{hostname}' rejected."
        )


def _resolve_pinned_entries(
    hostname: str,
    port: int,
    *,
    allow_internal_network: bool,
) -> list[tuple[int, int, str]]:
    """Resolves target IP addresses once (failing closed on DNS errors) for PinnedPublicResolver."""
    if not allow_internal_network:
        return resolve_and_pin_public_ips(hostname, port)

    try:
        ip_lit = ipaddress.ip_address(hostname)
    except ValueError:
        ip_lit = None
    if ip_lit is not None:
        fam = socket.AF_INET6 if isinstance(ip_lit, ipaddress.IPv6Address) else socket.AF_INET
        return [(fam, socket.IPPROTO_TCP, str(ip_lit))]

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise DriverConnectionError(
            f"DNS resolution failed for internal endpoint host '{hostname}': {exc}"
        ) from exc

    entries: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for fam, _socktype, proto, _canon, sockaddr in infos:
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        if raw_ip in seen:
            continue
        seen.add(raw_ip)
        entries.append((fam, proto or socket.IPPROTO_TCP, raw_ip))
    if not entries:
        raise DriverConnectionError(
            f"DNS resolution returned no usable addresses for internal host '{hostname}'."
        )
    return entries


def build_and_validate_outbound_url(
    base_url: str,
    path: str = "",
    query_params: Optional[dict[str, Any]] = None,
    allowed_hosts: Optional[list[str]] = None,
    *,
    allow_internal_network: bool = False,
) -> tuple[str, str]:
    """
    Combines base_url + relative path + query_params safely, enforcing scheme,
    no userinfo, path traversal/injection blocks, port pinning, `allowed_hosts`,
    and public-only SSRF guards unless `allow_internal_network=True`.
    Returns (final_url, hostname).
    """
    raw_path = str(path or "").strip()
    if raw_path:
        if any(ch in raw_path for ch in ("\r", "\n", "\x00", "\t")):
            raise SecurityCapabilityError("Outbound HTTP path contains forbidden control characters.")
        if "://" in raw_path or raw_path.startswith("//"):
            raise SecurityCapabilityError(
                f"Outbound HTTP path override rejected: {raw_path!r} must be a relative path."
            )
        low_path = raw_path.lower()
        decoded_path = urllib.parse.unquote(low_path)
        if (
            ".." in raw_path
            or ".." in decoded_path
            or "%2e" in low_path
            or "\\" in raw_path
            or "\\" in decoded_path
            or "?" in raw_path
            or "#" in raw_path
        ):
            raise SecurityCapabilityError(
                f"Outbound HTTP path contains forbidden traversal or delimiter characters: {raw_path!r}."
            )

    clean_base = str(base_url or "").strip()
    if any(ch in clean_base for ch in ("\r", "\n", "\x00", "\t")):
        raise SecurityCapabilityError("Outbound base_url contains forbidden control characters.")

    base_parts = urllib.parse.urlsplit(clean_base)
    scheme = base_parts.scheme.lower()
    if scheme not in ("http", "https") or not base_parts.hostname:
        raise SecurityCapabilityError(f"Unsupported or invalid outbound URL scheme in {base_url!r}.")
    if base_parts.username is not None or base_parts.password is not None or "@" in base_parts.netloc:
        raise SecurityCapabilityError("Outbound URLs containing userinfo credentials ('@') are forbidden.")

    base_path = base_parts.path or ""
    if raw_path:
        joined_path = base_path.rstrip("/") + "/" + raw_path.lstrip("/")
    else:
        joined_path = base_path

    _forbidden_q_ctrl = ("\r", "\n", "\x00", "\t")
    merged_q: list[tuple[str, str]] = []
    if base_parts.query:
        merged_q.extend(urllib.parse.parse_qsl(base_parts.query, keep_blank_values=True))
    if query_params is not None and not isinstance(query_params, dict):
        raise EndpointContractError("Outbound HTTP query_params must be a JSON object.")
    if isinstance(query_params, dict):
        for k, v in query_params.items():
            if v is None:
                continue
            k_str = str(k)
            if not k_str or any(ch in k_str for ch in _forbidden_q_ctrl):
                raise SecurityCapabilityError(
                    "Outbound HTTP query parameter key is empty or contains forbidden control characters."
                )
            if isinstance(v, (dict, set)):
                raise EndpointContractError(
                    f"Outbound HTTP query parameter '{k_str}' must be a scalar or list of scalars, not a nested object."
                )
            if isinstance(v, (list, tuple)):
                for item in v:
                    if item is None:
                        continue
                    if isinstance(item, (dict, list, tuple, set)):
                        raise EndpointContractError(
                            f"Outbound HTTP query parameter '{k_str}' cannot contain nested objects or arrays."
                        )
                    item_str = str(item)
                    if any(ch in item_str for ch in _forbidden_q_ctrl):
                        raise SecurityCapabilityError(
                            f"Outbound HTTP query parameter '{k_str}' contains forbidden control characters."
                        )
                    merged_q.append((k_str, item_str))
            else:
                v_str = str(v)
                if any(ch in v_str for ch in _forbidden_q_ctrl):
                    raise SecurityCapabilityError(
                        f"Outbound HTTP query parameter '{k_str}' contains forbidden control characters."
                    )
                merged_q.append((k_str, v_str))

    query_str = urllib.parse.urlencode(merged_q)
    final_url = urllib.parse.urlunsplit((scheme, base_parts.netloc, joined_path, query_str, ""))

    final_parts = urllib.parse.urlsplit(final_url)
    if final_parts.scheme.lower() not in ("http", "https") or not final_parts.hostname:
        raise SecurityCapabilityError(f"Resolved invalid outbound URL {final_url!r}.")
    if final_parts.username is not None or final_parts.password is not None or "@" in final_parts.netloc:
        raise SecurityCapabilityError("Resolved outbound URL contains forbidden userinfo ('@').")

    hostname = final_parts.hostname.strip().rstrip(".").lower()
    try:
        explicit_port = final_parts.port
    except ValueError as exc:
        raise SecurityCapabilityError(f"Invalid port in outbound URL: {exc}") from exc
    port = explicit_port if explicit_port is not None else (443 if scheme == "https" else 80)

    hosts = list(allowed_hosts or [])
    if not hosts or not _matches_allowed_hosts(hostname, port, hosts):
        raise SecurityCapabilityError(
            f"Outbound HTTP egress to '{hostname}:{port}' rejected: not in allowed_hosts / port whitelist."
        )

    if not allow_internal_network:
        _validate_public_host_literal_and_shape(hostname)

    return final_url, hostname


async def execute_outbound_http_request(
    endpoint_data: dict[str, Any],
    *,
    path: str = "",
    http_method: str = "",
    query_params: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    body: Any = None,
    timeout_sec: Any = None,
    allow_internal_network: bool = False,
) -> dict[str, Any]:
    """
    Validates an outbound endpoint contract, enforces SSRF/whitelist/DNS-pinning rules,
    injects vault credentials server-side, executes the request with trust_env=False,
    and scrubs raw/encoded secrets.
    """
    contract = validate_outbound_endpoint_contract(endpoint_data)

    method = str(http_method or contract["http_method"]).strip().upper()
    if method not in VALID_OUTBOUND_METHODS:
        raise EndpointContractError(
            f"Outbound HTTP method must be one of {sorted(VALID_OUTBOUND_METHODS)}, got {method!r}."
        )

    secret_val: Optional[str] = None
    scrub_secrets: list[str] = []
    auth_type = contract.get("auth_type", "none")
    eff_query_params = dict(query_params) if isinstance(query_params, dict) else {}
    eff_body: Any = body
    if auth_type == "path_secret":
        if path is not None and str(path).strip() != "":
            raise EndpointContractError(
                "Outbound endpoint with auth_type='path_secret' forbids caller path overrides."
            )
        try:
            raw_secret_path = resolve_secret_value(contract["secret_env_key"])
        except SecurityCapabilityError as exc:
            raise EndpointContractError(str(exc)) from exc
        if any(ch in raw_secret_path for ch in ("\r", "\n", "\x00", "\t")) or any(ch.isspace() for ch in raw_secret_path):
            raise SecurityCapabilityError(
                "Vault path_secret contains forbidden whitespace or control characters."
            )
        low_sp = raw_secret_path.lower()
        decoded_sp = urllib.parse.unquote(low_sp)
        if (
            "://" in raw_secret_path
            or "//" in raw_secret_path
            or ".." in raw_secret_path
            or ".." in decoded_sp
            or "%2e" in low_sp
            or "\\" in raw_secret_path
            or "\\" in decoded_sp
            or "?" in raw_secret_path
            or "#" in raw_secret_path
        ):
            raise SecurityCapabilityError(
                "Vault path_secret contains forbidden URL scheme, traversal, or delimiter characters."
            )
        eff_path = raw_secret_path.lstrip("/")
        if not eff_path:
            raise SecurityCapabilityError("Vault path_secret resolved to an empty path.")
        scrub_secrets.extend([raw_secret_path, eff_path])
        for seg in eff_path.split("/"):
            if len(seg) >= 6:
                scrub_secrets.append(seg)

        sq_env_key = str(contract.get("secret_query_env_key") or "").strip()
        if sq_env_key:
            try:
                raw_sq = resolve_secret_value(sq_env_key)
            except SecurityCapabilityError as exc:
                if contract.get("secret_query_optional") is True:
                    raw_sq = ""
                else:
                    raise EndpointContractError(str(exc)) from exc
            if raw_sq:
                clean_sq = raw_sq[1:] if raw_sq.startswith("?") else raw_sq
                if any(ch in clean_sq for ch in ("\r", "\n", "\x00", "\t")) or "#" in clean_sq:
                    raise SecurityCapabilityError(
                        "Vault secret_query contains forbidden control or fragment characters."
                    )
                scrub_secrets.append(clean_sq)
                try:
                    secret_pairs = urllib.parse.parse_qsl(
                        clean_sq,
                        keep_blank_values=True,
                        strict_parsing=True,
                    )
                except ValueError as exc:
                    raise EndpointContractError(
                        f"Vault secret_query_env_key '{sq_env_key}' contains malformed query pairs."
                    ) from exc
                caller_keys_lower = {str(k).strip().lower() for k in eff_query_params.keys()}
                for sk, sv in secret_pairs:
                    if not sk:
                        raise EndpointContractError(
                            f"Vault secret_query_env_key '{sq_env_key}' contains an empty parameter key."
                        )
                    if sk.strip().lower() in caller_keys_lower:
                        raise SecurityCapabilityError(
                            f"Caller query_params cannot override vault-pinned parameter '{sk}'."
                        )
                    if len(sv) >= 6:
                        scrub_secrets.append(sv)
                # Append vault-pinned parameters strictly after caller params.
                merged_vault_q: dict[str, Any] = dict(eff_query_params)
                vault_grouped: dict[str, list[str]] = {}
                for sk, sv in secret_pairs:
                    vault_grouped.setdefault(sk, []).append(sv)
                for sk, svals in vault_grouped.items():
                    merged_vault_q[sk] = svals[0] if len(svals) == 1 else svals
                eff_query_params = merged_vault_q
    elif auth_type == "body_field":
        try:
            secret_val = resolve_secret_value(contract["secret_env_key"])
        except SecurityCapabilityError as exc:
            raise EndpointContractError(str(exc)) from exc
        _add_scrub_variants(secret_val, scrub_secrets)
        if not isinstance(body, dict):
            raise EndpointContractError(
                "[1004] Outbound endpoint with auth_type='body_field' requires a JSON object body."
            )
        auth_body_field = contract["auth_body_field"]
        if auth_body_field in body:
            raise SecurityCapabilityError(
                f"Caller body cannot supply or override vault-pinned field '{auth_body_field}'."
            )
        eff_body = dict(body)
        eff_body[auth_body_field] = secret_val
        eff_path = str(path).strip() if (path is not None and str(path).strip() != "") else str(contract.get("default_path") or "").strip()
    else:
        if auth_type != "none":
            secret_val = resolve_secret_value(contract["secret_env_key"])
            if secret_val:
                _add_scrub_variants(secret_val, scrub_secrets)
                if auth_type == "basic":
                    b64_val = base64.b64encode(secret_val.encode("utf-8")).decode("ascii")
                    _add_scrub_variants(b64_val, scrub_secrets)
        auth_query_param = str(contract.get("auth_query_param") or "").strip()
        if auth_type != "none" and auth_query_param and secret_val is not None:
            eff_query_params[auth_query_param] = secret_val
        eff_path = str(path).strip() if (path is not None and str(path).strip() != "") else str(contract.get("default_path") or "").strip()
    final_url, hostname = build_and_validate_outbound_url(
        contract["base_url"],
        path=eff_path,
        query_params=eff_query_params,
        allowed_hosts=contract["allowed_hosts"],
        allow_internal_network=allow_internal_network,
    )
    safe_url = _scrub_secret_str(final_url, scrub_secrets)

    parsed_final = urllib.parse.urlsplit(final_url)
    eff_port = parsed_final.port if parsed_final.port is not None else (443 if parsed_final.scheme == "https" else 80)

    req_headers: dict[str, str] = {}
    default_hdrs = contract.get("default_headers")
    if isinstance(default_hdrs, dict):
        for k, v in default_hdrs.items():
            if k:
                req_headers[str(k)] = str(v)
    if isinstance(headers, dict):
        for k, v in headers.items():
            if k:
                req_headers[str(k)] = str(v)

    if auth_type not in ("none", "path_secret", "body_field") and secret_val is not None:
        auth_header = str(contract.get("auth_header") or "").strip()
        if auth_header:
            raw_prefix = contract.get("auth_prefix")
            if raw_prefix is None:
                auth_prefix = "Bearer " if auth_type == "bearer" else ("Basic " if auth_type == "basic" else "")
            else:
                auth_prefix = str(raw_prefix)
            injected_val = secret_val
            if auth_type == "basic" and ":" in secret_val and auth_prefix.lower().startswith("basic"):
                injected_val = base64.b64encode(secret_val.encode("utf-8")).decode("ascii")
                _add_scrub_variants(injected_val, scrub_secrets)
            _strip_header_ci(req_headers, auth_header)
            req_headers[auth_header] = f"{auth_prefix}{injected_val}"

    extra_secret_hdrs = contract.get("extra_secret_headers") or {}
    if isinstance(extra_secret_hdrs, dict):
        for hdr_name, env_key in extra_secret_hdrs.items():
            extra_val = resolve_secret_value(env_key)
            _add_scrub_variants(extra_val, scrub_secrets)
            _strip_header_ci(req_headers, hdr_name)
            req_headers[hdr_name] = extra_val

    pinned_entries = _resolve_pinned_entries(
        hostname,
        eff_port,
        allow_internal_network=allow_internal_network,
    )
    resolver = PinnedPublicResolver()
    resolver.pin(hostname, eff_port, pinned_entries)

    raw_timeout = timeout_sec if (timeout_sec is not None and str(timeout_sec).strip() != "") else contract.get("timeout_sec", 15)
    try:
        eff_timeout = max(1.0, min(120.0, float(raw_timeout)))
    except (ValueError, TypeError) as exc:
        raise EndpointContractError(f"Invalid timeout_sec value {raw_timeout!r}.") from exc

    req_kwargs: dict[str, Any] = {
        "method": method,
        "url": final_url,
        "headers": req_headers,
        "timeout": aiohttp.ClientTimeout(total=eff_timeout),
        "allow_redirects": False,
    }
    if eff_body is not None and eff_body != "":
        if isinstance(eff_body, (dict, list)):
            req_kwargs["json"] = eff_body
        elif isinstance(eff_body, (bytes, bytearray)):
            req_kwargs["data"] = bytes(eff_body)
        else:
            req_kwargs["data"] = str(eff_body).encode("utf-8")

    connector = aiohttp.TCPConnector(resolver=resolver)
    try:
        async with aiohttp.ClientSession(connector=connector, trust_env=False) as session:
            async with session.request(**req_kwargs) as resp:
                raw_text = await resp.text()
                text = _scrub_secret_str(raw_text, scrub_secrets)
                try:
                    parsed_json = _scrub_secret_obj(json.loads(text), scrub_secrets)
                except Exception:
                    parsed_json = None

                scrubbed_headers: dict[str, str] = {}
                for k, v in resp.headers.items():
                    if k.lower() in _SENSITIVE_RESPONSE_HEADERS:
                        continue
                    scrubbed_headers[k] = _scrub_secret_str(v, scrub_secrets)

                return {
                    "url": safe_url,
                    "status_code": resp.status,
                    "headers": scrubbed_headers,
                    "body": text,
                    "json": parsed_json,
                }
    except aiohttp.ClientError as exc:
        raise DriverConnectionError(
            f"Outbound HTTP request to '{safe_url}' failed: "
            f"{_format_exc_detail(exc, scrub_secrets, timeout_sec=eff_timeout)}"
        ) from exc
    except Exception as exc:
        if isinstance(exc, (EndpointContractError, SecurityCapabilityError, DriverConnectionError)):
            raise
        raise DriverError(
            f"Outbound HTTP request execution error for '{safe_url}': "
            f"{_format_exc_detail(exc, scrub_secrets, timeout_sec=eff_timeout)}"
        ) from exc
    finally:
        if not connector.closed:
            await connector.close()
        await resolver.close()
