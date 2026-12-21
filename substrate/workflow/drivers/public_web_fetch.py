# SPDX-License-Identifier: Apache-2.0
"""
SSRF-Hardened Public URL Fetcher & Pure-HTML Text Extractor.

Strict security invariants:
- Explicit public-only egress (arbitrary public hosts only; never widens private/internal access).
- Only `http://` and `https://` schemes and ports 80 / 443; rejects userinfo (`user:pass@`),
  single-label hosts, obfuscated numeric/octal/hex IPv4 literals, and all non-global / private /
  loopback / link-local / CGNAT / multicast / reserved IPs (including IPv4-mapped IPv6).
- DNS resolved once per hop and pinned onto aiohttp's resolver (eliminating DNS rebinding TOCTOU);
  DNS failures fail closed.
- Manual bounded redirect loop re-validating every Location hop and blocking https -> http downgrade.
- Hard decompressed byte cap, strict Content-Type allow-list, and fail-closed bot-wall detection
  (never bypasses anti-bot/Cloudflare challenges).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
from html.parser import HTMLParser
import importlib.util
import ipaddress
import json
import logging
import re
import socket
import urllib.parse
from typing import Any, Optional

import aiohttp
import aiohttp.abc
import idna

try:
    from charset_normalizer import from_bytes as charset_from_bytes
except ImportError:  # pragma: no cover - optional outside flockvsbx_workflow
    charset_from_bytes = None

from sdk.exceptions import (
    DriverConnectionError,
    DriverError,
    InvalidParamsError,
    SealedPackIntegrityError,
    SecurityCapabilityError,
)

logger = logging.getLogger("flock.substrate.workflow.public_web_fetch")

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({80, 443})
MAX_URL_LENGTH = 2048
REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})

_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_FORBIDDEN_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".arpa", ".localdomain")

# Tags whose contents are never prose (scripts, styles, vectors, embeds).
_HARD_SKIP_TAGS = frozenset({
    "script", "style", "template", "svg", "canvas",
    "iframe", "object", "embed",
})
# Interactive form controls whose option/button chrome should stay suppressed.
# Note: `<form>` itself is intentionally NOT skipped so Form-wrapped pages retain body text.
_CONTROL_SKIP_TAGS = frozenset({
    "button", "select", "option", "optgroup", "textarea", "datalist",
})
_CHROME_SKIP_TAGS = frozenset({"nav", "footer", "aside", "noscript"}) | _CONTROL_SKIP_TAGS
_RELAXED_SKIP_TAGS = _HARD_SKIP_TAGS | _CONTROL_SKIP_TAGS | frozenset({"noscript"})

_BLOCK_HTML_TAGS = frozenset({
    "p", "div", "section", "article", "main", "header", "blockquote",
    "pre", "li", "tr", "dt", "dd", "figcaption", "caption", "br", "hr",
    "ul", "ol", "table", "thead", "tbody",
})
_HEADING_TAGS = {"h1": "#", "h2": "##", "h3": "###", "h4": "####", "h5": "#####", "h6": "######"}
_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_SPA_ROOT_IDS = frozenset({"root", "app", "__next", "__nuxt", "svelte", "gatsby-focus-wrapper"})

_ACCEPT_PRIORITY: tuple[tuple[str, float], ...] = (
    ("text/html", 1.0),
    ("application/xhtml+xml", 0.95),
    ("application/xml", 0.9),
    ("text/xml", 0.9),
    ("text/plain", 0.8),
    ("application/json", 0.5),
)

_NON_2XX_CHALLENGE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Cloudflare / Turnstile", (
        "cf-chl-bypass",
        "_cf_chl_opt",
        "challenge-platform",
        "just a moment...",
        "attention required! | cloudflare",
        "enable javascript and cookies to continue",
        "cf-turnstile",
    )),
    ("DataDome", ("geo.captcha-delivery.com", "captcha-delivery.com", "datadome")),
    ("Akamai EdgeSuite", ("errors.edgesuite.net",)),
    ("PerimeterX / HUMAN", ("px-captcha", "_pxhd", "human security")),
    ("Imperva / Incapsula", ("_incapsula_resource", "incapsula incident")),
    ("WAF / CAPTCHA", (
        "sucuri website firewall",
        "sgcaptcha",
        "ddos-guard",
        "checking your browser before accessing",
        "verify you are human",
        "h-captcha",
        "g-recaptcha",
    )),
)

_SOFT_200_STRONG_MARKERS: tuple[str, ...] = (
    "_cf_chl_opt",
    "cf-chl-bypass",
    "just a moment...",
    "attention required! | cloudflare",
    "checking your browser",
    "verify you are human",
    "captcha-delivery.com",
    "px-captcha",
    "_incapsula_resource",
    "sgcaptcha",
    "ddos-guard",
    "cf-turnstile",
)

_NOSCRIPT_JS_WARNING_MARKERS: tuple[str, ...] = (
    "enable javascript",
    "javascript is disabled",
    "javascript is required",
    "javascript must be enabled",
    "turn on javascript",
    "please turn javascript on",
    "requires javascript",
    "need to enable javascript",
    "needs javascript",
    "without javascript",
    "does not work properly without javascript",
    "cookies to continue",
    "browser does not support javascript",
)

_MAX_LD_JSON_BLOCKS = 16
_MAX_LD_JSON_BYTES = 262144
_NUMERIC_RESOLVER_FLAGS = socket.AI_NUMERICHOST | socket.AI_NUMERICSERV


class PublicFetchError(InvalidParamsError):
    """[1004] Invalid parameter or unsupported content for public URL fetch."""

    code = 1004

    def __init__(self, message: str = "", **kwargs: Any) -> None:
        msg = str(message or "Invalid public fetch parameters.")
        if not msg.startswith("[1004]"):
            msg = f"[1004] {msg}"
        super().__init__(msg, **kwargs)


def is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True unless the IP is strictly a globally routable public unicast address."""
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            return is_forbidden_ip(ip_obj.ipv4_mapped)
        if ip_obj.sixtofour is not None and is_forbidden_ip(ip_obj.sixtofour):
            return True
        if ip_obj.teredo is not None:
            client_ip, server_ip = ip_obj.teredo
            if is_forbidden_ip(client_ip) or is_forbidden_ip(server_ip):
                return True
    elif isinstance(ip_obj, ipaddress.IPv4Address):
        if ip_obj in _CGNAT_NET:
            return True

    return (
        (not ip_obj.is_global)
        or ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _matches_host_allowlist(hostname: str, allowed_hosts: list[str]) -> bool:
    h = hostname.lower()
    for raw in allowed_hosts:
        pat = str(raw or "").strip().lower().rstrip(".")
        if not pat:
            continue
        if pat == h:
            return True
        if pat.startswith("*.") and len(pat) > 2:
            if h.endswith(pat[1:]) and h != pat[2:]:
                return True
    return False


def validate_public_url(
    url: Any,
    allowed_hosts: list[str],
) -> tuple[urllib.parse.SplitResult, str, int]:
    """
    Validates a target public URL for scheme, userinfo, port, host normalization,
    obfuscated numeric literals, forbidden IP literals, and optional host narrowing.
    Returns `(parsed_parts, normalized_hostname, effective_port)`.
    """
    if not isinstance(url, str) or not url.strip():
        raise PublicFetchError("Parameter 'url' must be a non-empty http(s) URL.")
    clean = url.strip()
    if len(clean) > MAX_URL_LENGTH:
        raise PublicFetchError(f"URL exceeds maximum length ({MAX_URL_LENGTH} chars).")
    if any(ch in clean for ch in ("\r", "\n", "\x00", "\t")):
        raise PublicFetchError("URL contains forbidden control characters.")

    parts = urllib.parse.urlsplit(clean)
    scheme = (parts.scheme or "").lower()
    if not scheme:
        raise PublicFetchError("URL must include an explicit http:// or https:// scheme.")
    if scheme not in ALLOWED_SCHEMES:
        raise SecurityCapabilityError(
            f"[2000] Outbound public fetch rejected unsupported URL scheme '{scheme}'."
        )
    if parts.username is not None or parts.password is not None:
        raise SecurityCapabilityError(
            "[2000] Outbound public fetch rejects URLs containing userinfo credentials."
        )

    raw_host = (parts.hostname or "").strip().rstrip(".")
    if not raw_host:
        raise PublicFetchError("URL is missing a valid hostname.")

    try:
        explicit_port = parts.port
    except ValueError as exc:
        raise PublicFetchError(f"Invalid port in URL: {exc}") from exc
    port = explicit_port if explicit_port is not None else (443 if scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise SecurityCapabilityError(
            f"[2000] Outbound public fetch to port {port} rejected: only ports 80 and 443 are permitted."
        )

    ip_literal: Optional[ipaddress.IPv4Address | ipaddress.IPv6Address] = None
    try:
        ip_literal = ipaddress.ip_address(raw_host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if is_forbidden_ip(ip_literal):
            raise SecurityCapabilityError(
                f"[2000] Outbound public fetch to non-global IP '{ip_literal}' rejected."
            )
        norm_host = str(ip_literal)
    else:
        # Catch non-canonical numeric/octal/hex/short IPv4 forms (e.g. 2130706433, 0x7f000001, 127.1, 0177.0.0.1)
        packed_obf: Optional[bytes] = None
        try:
            packed_obf = socket.inet_aton(raw_host)
        except OSError:
            packed_obf = None
        if packed_obf is not None:
            ipv4_obf = ipaddress.IPv4Address(packed_obf)
            if is_forbidden_ip(ipv4_obf):
                raise SecurityCapabilityError(
                    f"[2000] Outbound public fetch to obfuscated non-global IP '{raw_host}' ({ipv4_obf}) rejected."
                )
            raise SecurityCapabilityError(
                f"[2000] Outbound public fetch rejected ambiguous numeric host '{raw_host}'."
            )

        try:
            norm_host = idna.encode(raw_host, uts46=False).decode("ascii").lower()
        except idna.IDNAError:
            try:
                norm_host = raw_host.encode("idna").decode("ascii").lower()
            except UnicodeError as exc:
                raise PublicFetchError(f"Invalid IDNA hostname '{raw_host}': {exc}") from exc

        if "." not in norm_host or any(norm_host.endswith(suf) for suf in _FORBIDDEN_HOST_SUFFIXES):
            raise SecurityCapabilityError(
                f"[2000] Outbound public fetch to internal or single-label host '{norm_host}' rejected."
            )

    if allowed_hosts:
        if not _matches_host_allowlist(norm_host, allowed_hosts):
            raise SecurityCapabilityError(
                f"[2000] Outbound public fetch to host '{norm_host}' rejected: not in allowed_hosts."
            )

    return parts, norm_host, port


def resolve_and_pin_public_ips(
    hostname: str,
    port: int,
) -> list[tuple[int, int, str]]:
    """
    Resolves `hostname` via `socket.getaddrinfo`, enforces `is_forbidden_ip` on EVERY
    returned IPv4/IPv6 record, and fails closed on DNS errors or mixed private/public results.
    """
    try:
        ip_lit = ipaddress.ip_address(hostname)
    except ValueError:
        ip_lit = None

    if ip_lit is not None:
        if is_forbidden_ip(ip_lit):
            raise SecurityCapabilityError(
                f"[2000] Outbound public fetch to non-global IP '{ip_lit}' rejected."
            )
        fam = socket.AF_INET6 if isinstance(ip_lit, ipaddress.IPv6Address) else socket.AF_INET
        return [(fam, socket.IPPROTO_TCP, str(ip_lit))]

    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise DriverConnectionError(
            f"DNS resolution failed for public host '{hostname}': {exc}"
        ) from exc

    v4_entries: list[tuple[int, int, str]] = []
    v6_entries: list[tuple[int, int, str]] = []
    seen: set[str] = set()

    for fam, _socktype, proto, _canon, sockaddr in infos:
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if is_forbidden_ip(ip_obj):
            raise SecurityCapabilityError(
                f"[2000] Outbound public fetch to '{hostname}' rejected: resolved to non-global IP '{ip_obj}'."
            )
        ip_str = str(ip_obj)
        if ip_str in seen:
            continue
        seen.add(ip_str)
        entry = (fam, proto or socket.IPPROTO_TCP, ip_str)
        if fam == socket.AF_INET:
            v4_entries.append(entry)
        elif fam == socket.AF_INET6:
            v6_entries.append(entry)

    combined = v4_entries + v6_entries
    if not combined:
        raise DriverConnectionError(
            f"DNS resolution returned no usable addresses for public host '{hostname}'."
        )
    return combined


class PinnedPublicResolver(aiohttp.abc.AbstractResolver):
    """aiohttp resolver that strictly returns pre-validated pinned IPs with zero re-lookup."""

    def __init__(self) -> None:
        self._pinned: dict[tuple[str, int], list[tuple[int, int, str]]] = {}

    def pin(self, hostname: str, port: int, entries: list[tuple[int, int, str]]) -> None:
        self._pinned[(hostname.lower(), int(port))] = list(entries)

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: socket.AddressFamily = socket.AF_UNSPEC,
    ) -> list[aiohttp.abc.ResolveResult]:
        key = (str(host or "").strip().rstrip(".").lower(), int(port))
        entries = self._pinned.get(key)
        if not entries:
            raise SecurityCapabilityError(
                f"[2000] Unpinned DNS lookup blocked for host '{host}:{port}'."
            )
        filtered = entries
        if family != socket.AF_UNSPEC:
            fam_match = [e for e in entries if e[0] == family]
            if fam_match:
                filtered = fam_match
        return [
            aiohttp.abc.ResolveResult(
                hostname=host,
                host=ip_str,
                port=int(port),
                family=fam,
                proto=proto,
                flags=_NUMERIC_RESOLVER_FLAGS,
            )
            for fam, proto, ip_str in filtered
        ]

    async def close(self) -> None:
        self._pinned.clear()


class _ReadableHTMLParser(HTMLParser):
    """Stdlib HTMLParser extracting clean readable text and preserving <pre> whitespace."""

    def __init__(self, *, relaxed: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._relaxed: bool = bool(relaxed)
        self._active_skip_tags: frozenset[str] = (
            _RELAXED_SKIP_TAGS if self._relaxed else (_HARD_SKIP_TAGS | _CHROME_SKIP_TAGS)
        )
        self.title: str = ""
        self.og_title: str = ""
        self.twitter_title: str = ""
        self.description: str = ""
        self.og_description: str = ""
        self.twitter_description: str = ""
        self.meta_refresh: list[str] = []
        self.ld_json_blocks: list[str] = []
        self._ld_total_bytes: int = 0
        self._in_ld_json: bool = False
        self._ld_buf: list[str] = []
        self.noscript_chunks: list[str] = []
        self._in_noscript: bool = False
        self.script_count: int = 0
        self.external_script_count: int = 0
        self.script_chars: int = 0
        self._in_script: bool = False
        self.spa_roots: list[str] = []
        self.spa_root_had_text: bool = False
        self._in_title: bool = False
        self._title_parts: list[str] = []
        self._head_depth: int = 0
        self._skip_stack: list[str] = []
        self._el_stack: list[tuple[str, bool, bool]] = []
        self._pre_depth: int = 0
        self._main_depth: int = 0
        self._spa_root_depth: int = 0
        self.body_chunks: list[str] = []
        self.main_chunks: list[str] = []

    def _emit(self, text: str) -> None:
        if not text:
            return
        self.body_chunks.append(text)
        if self._main_depth > 0:
            self.main_chunks.append(text)
        if self._spa_root_depth > 0 and text.strip():
            self.spa_root_had_text = True

    def _handle_meta(self, attr_map: dict[str, str]) -> None:
        http_equiv = attr_map.get("http-equiv", "").strip().lower()
        prop = attr_map.get("property", "").strip().lower()
        name = attr_map.get("name", "").strip().lower()
        content = attr_map.get("content", "").strip()
        if not content:
            return
        if http_equiv == "refresh":
            self.meta_refresh.append(content)
        elif prop == "og:title" and not self.og_title:
            self.og_title = content
        elif name == "twitter:title" and not self.twitter_title:
            self.twitter_title = content
        elif name == "description" and not self.description:
            self.description = content
        elif prop == "og:description" and not self.og_description:
            self.og_description = content
        elif name == "twitter:description" and not self.twitter_description:
            self.twitter_description = content

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {str(k).lower(): (v or "") for k, v in attrs if k}
        if t == "meta":
            self._handle_meta(attr_map)
            return

        if t in _VOID_HTML_TAGS:
            if t in ("br", "hr") and not self._skip_stack and self._head_depth == 0:
                self._emit("\n")
            return

        if t == "head":
            self._head_depth += 1
            return
        if t == "body":
            self._head_depth = 0
            self._in_title = False
            self._skip_stack = [st for st in self._skip_stack if st in _HARD_SKIP_TAGS]
        if t == "title" and not self._skip_stack:
            self._in_title = True
            return

        elem_id = attr_map.get("id", "").strip()
        is_spa_root = (
            elem_id in _SPA_ROOT_IDS
            or "data-reactroot" in attr_map
            or "ng-app" in attr_map
            or "ng-version" in attr_map
        )
        if is_spa_root:
            label = f"#{elem_id}" if elem_id in _SPA_ROOT_IDS else t
            if label not in self.spa_roots and len(self.spa_roots) < 10:
                self.spa_roots.append(label)

        if t == "script":
            self.script_count += 1
            self._in_script = True
            if attr_map.get("src", "").strip():
                self.external_script_count += 1
            stype = attr_map.get("type", "").strip().lower()
            if (
                "ld+json" in stype
                and not self._relaxed
                and len(self.ld_json_blocks) < _MAX_LD_JSON_BLOCKS
                and self._ld_total_bytes < _MAX_LD_JSON_BYTES
            ):
                self._in_ld_json = True
                self._ld_buf = []
            self._skip_stack.append(t)
            return

        if t == "noscript":
            self._in_noscript = True
            if self.noscript_chunks:
                self.noscript_chunks.append("\n")

        role = attr_map.get("role", "").strip().lower()
        is_main = t in ("article", "main") or role in ("main", "article")
        if is_main:
            # Unwind unclosed chrome skip tags (e.g. unclosed <nav>/<aside>) before main content.
            self._skip_stack = [st for st in self._skip_stack if st not in _CHROME_SKIP_TAGS]

        self._el_stack.append((t, is_main, is_spa_root))
        if is_main:
            self._main_depth += 1
        if is_spa_root:
            self._spa_root_depth += 1

        if t in self._active_skip_tags:
            self._skip_stack.append(t)
            return
        if self._skip_stack or self._head_depth > 0:
            return
        if t == "pre":
            self._pre_depth += 1
            self._emit("\n")
        elif t in _HEADING_TAGS:
            self._emit(f"\n{_HEADING_TAGS[t]} ")
        elif t == "li":
            self._emit("\n- ")
        elif t in _BLOCK_HTML_TAGS:
            self._emit("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map = {str(k).lower(): (v or "") for k, v in attrs if k}
        if t == "meta":
            self._handle_meta(attr_map)
        elif t in ("br", "hr") and not self._skip_stack and self._head_depth == 0:
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_HTML_TAGS:
            return
        if t == "head" and self._head_depth > 0:
            self._head_depth -= 1
            return
        if t == "title" and self._in_title:
            self._in_title = False
            candidate = " ".join("".join(self._title_parts).split()).strip()
            if candidate and not self.title:
                self.title = candidate
            return
        if t == "script":
            self._in_script = False
            if self._in_ld_json:
                self._in_ld_json = False
                blk = "".join(self._ld_buf).strip()
                self._ld_buf = []
                if blk and (self._ld_total_bytes + len(blk)) <= _MAX_LD_JSON_BYTES:
                    self.ld_json_blocks.append(blk)
                    self._ld_total_bytes += len(blk)
            if self._skip_stack:
                for idx in range(len(self._skip_stack) - 1, -1, -1):
                    if self._skip_stack[idx] == "script":
                        del self._skip_stack[idx:]
                        break
            return
        if t == "noscript":
            self._in_noscript = False
            if self.noscript_chunks:
                self.noscript_chunks.append("\n")

        for idx in range(len(self._el_stack) - 1, -1, -1):
            if self._el_stack[idx][0] == t:
                popped = self._el_stack[idx:]
                del self._el_stack[idx:]
                for _, was_main, was_spa in popped:
                    if was_main and self._main_depth > 0:
                        self._main_depth -= 1
                    if was_spa and self._spa_root_depth > 0:
                        self._spa_root_depth -= 1
                break

        if t in self._active_skip_tags and self._skip_stack:
            for idx in range(len(self._skip_stack) - 1, -1, -1):
                if self._skip_stack[idx] == t:
                    del self._skip_stack[idx:]
                    break
            return
        if self._skip_stack or self._head_depth > 0:
            return
        if t == "pre" and self._pre_depth > 0:
            self._pre_depth -= 1
            self._emit("\n")
        elif t in _HEADING_TAGS or t in _BLOCK_HTML_TAGS or t == "li":
            self._emit("\n")

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_script:
            self.script_chars += len(data)
        if self._in_ld_json:
            if (self._ld_total_bytes + sum(len(x) for x in self._ld_buf) + len(data)) <= _MAX_LD_JSON_BYTES:
                self._ld_buf.append(data)
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._in_noscript and self._head_depth == 0 and not any(st in _HARD_SKIP_TAGS for st in self._skip_stack):
            ns_collapsed = re.sub(r"[ \t\r\n]+", " ", data)
            if ns_collapsed.strip():
                self.noscript_chunks.append(ns_collapsed)
        if self._skip_stack or self._head_depth > 0:
            return
        if self._pre_depth > 0:
            self._emit(data.replace("\r\n", "\n").replace("\r", "\n"))
        else:
            collapsed = re.sub(r"[ \t\r\n]+", " ", data)
            if collapsed:
                self._emit(collapsed)


class _SimpleXMLTextParser(HTMLParser):
    """Lightweight XML text extractor preserving block/section line breaks."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if data and data.strip():
            self.chunks.append(" ".join(data.split()))


def _clean_text_lines(raw_text: str) -> str:
    norm = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.rstrip() for ln in norm.split("\n")]
    joined = "\n".join(lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def _filter_noscript_text(chunks: list[str]) -> tuple[str, bool]:
    """Extracts non-boilerplate text from `<noscript>` blocks and detects JS-required notices."""
    if not chunks:
        return "", False
    raw_ns = _clean_text_lines("".join(chunks))
    if not raw_ns:
        return "", False
    saw_warning = False
    kept_lines: list[str] = []
    for line in raw_ns.split("\n"):
        line_str = " ".join(line.split()).strip()
        if not line_str:
            continue
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", line_str) if s.strip()]
        kept_sentences: list[str] = []
        for sent in sentences:
            low_s = sent.lower()
            if any(marker in low_s for marker in _NOSCRIPT_JS_WARNING_MARKERS):
                saw_warning = True
            else:
                kept_sentences.append(sent)
        if kept_sentences:
            kept_lines.append(" ".join(kept_sentences))
    return _clean_text_lines("\n".join(kept_lines)), saw_warning


def _extract_json_ld_text(blocks: list[str]) -> tuple[str, str, str]:
    """Safely extracts articleBody/text prose plus fallback title/description from JSON-LD."""
    bodies: list[str] = []
    titles: list[str] = []
    descriptions: list[str] = []
    seen_bodies: set[str] = set()
    nodes_visited = 0

    def _walk(node: Any, depth: int) -> None:
        nonlocal nodes_visited
        if depth > 6 or nodes_visited >= 200:
            return
        nodes_visited += 1
        if isinstance(node, list):
            for item in node:
                _walk(item, depth + 1)
            return
        if not isinstance(node, dict):
            return
        for key in ("headline", "name"):
            val = node.get(key)
            if isinstance(val, str):
                cleaned = " ".join(html.unescape(val).split()).strip()
                if cleaned and cleaned not in titles:
                    titles.append(cleaned)
        desc_val = node.get("description")
        if isinstance(desc_val, str):
            cleaned = " ".join(html.unescape(desc_val).split()).strip()
            if cleaned and cleaned not in descriptions:
                descriptions.append(cleaned)
        for key in ("articleBody", "text"):
            val = node.get(key)
            if isinstance(val, str):
                cleaned = _clean_text_lines(html.unescape(val))
                if cleaned and cleaned not in seen_bodies:
                    seen_bodies.add(cleaned)
                    bodies.append(cleaned)
        for sub_key in ("@graph", "mainEntity", "itemListElement"):
            sub_val = node.get(sub_key)
            if sub_val is not None:
                _walk(sub_val, depth + 1)

    for raw_blk in blocks:
        if not raw_blk or not raw_blk.strip():
            continue
        try:
            parsed = json.loads(raw_blk)
        except Exception:
            continue
        _walk(parsed, 0)

    return (
        _clean_text_lines("\n\n".join(bodies)),
        titles[0] if titles else "",
        descriptions[0] if descriptions else "",
    )


def extract_readable_text(
    raw_text: str,
    content_type: str,
    max_chars: int,
    min_readable_chars: int,
) -> dict[str, Any]:
    """
    Converts HTML / XML / plain / JSON response bodies into clean bounded text,
    preserving `<pre>` formatting and running bounded fallback passes when semantic HTML yields tiny text.
    """
    try:
        eff_min_input = int(min_readable_chars)
    except (TypeError, ValueError) as exc:
        raise PublicFetchError("Parameter 'min_readable_chars' must be a positive integer.") from exc
    if eff_min_input < 1 or eff_min_input > 50000:
        raise PublicFetchError("Parameter 'min_readable_chars' must be between 1 and 50000.")

    ct = str(content_type or "text/plain").split(";", 1)[0].strip().lower()
    raw = str(raw_text or "")
    leading = raw.lstrip()[:64].lower()

    title = ""
    description = ""
    clean = ""
    extraction_source = ct or "plain"
    eff_min_chars = eff_min_input if ct in _HTML_CONTENT_TYPES else 1
    signals: dict[str, Any] = {
        "spa_roots": [],
        "spa_root_had_text": False,
        "script_count": 0,
        "external_script_count": 0,
        "script_chars": 0,
        "noscript_js_warning": False,
        "meta_refresh": [],
    }

    is_html_payload = ct in _HTML_CONTENT_TYPES or (
        ct == "text/plain" and leading.startswith(("<html", "<!doctype", "<pre"))
    )
    if is_html_payload:
        parser = _ReadableHTMLParser(relaxed=False)
        parser.feed(raw)
        parser.close()
        body_text = _clean_text_lines("".join(parser.body_chunks))
        main_text = _clean_text_lines("".join(parser.main_chunks))
        if len(main_text) >= 400:
            clean = main_text
            extraction_source = "html_main"
        else:
            clean = body_text
            extraction_source = "html_body"

        noscript_clean, noscript_warn = _filter_noscript_text(parser.noscript_chunks)
        signals = {
            "spa_roots": list(parser.spa_roots),
            "spa_root_had_text": bool(parser.spa_root_had_text),
            "script_count": int(parser.script_count),
            "external_script_count": int(parser.external_script_count),
            "script_chars": int(parser.script_chars),
            "noscript_js_warning": bool(noscript_warn),
            "meta_refresh": list(parser.meta_refresh),
        }

        title = parser.title or parser.og_title or parser.twitter_title
        description = parser.description or parser.og_description or parser.twitter_description

        is_empty_spa_shell = bool(parser.spa_roots) and not bool(parser.spa_root_had_text)
        # Stage 2: relaxed pass (retain chrome text + filtered <noscript>), never over empty SPA roots.
        if len(clean) < eff_min_chars and len(raw) >= 200 and not is_empty_spa_shell:
            relaxed_parser = _ReadableHTMLParser(relaxed=True)
            relaxed_parser.feed(raw)
            relaxed_parser.close()
            relaxed_body = _clean_text_lines("".join(relaxed_parser.body_chunks))
            parts = [p for p in (relaxed_body, noscript_clean) if p]
            candidate = _clean_text_lines("\n\n".join(parts))
            if len(candidate) >= eff_min_chars:
                clean = candidate
                extraction_source = "html_relaxed"

        # Stage 3: structured JSON-LD fallback only when articleBody/text prose meets threshold.
        if parser.ld_json_blocks:
            ld_body, ld_title, ld_desc = _extract_json_ld_text(parser.ld_json_blocks)
            if not title and ld_title:
                title = ld_title
            if not description and ld_desc:
                description = ld_desc
            if len(clean) < eff_min_chars and len(ld_body) >= eff_min_chars:
                eff_head = title or ld_title
                clean = (
                    f"# {eff_head}\n\n{ld_body}"
                    if eff_head and not ld_body.startswith(eff_head)
                    else ld_body
                )
                extraction_source = "json_ld"
    elif ct in ("application/xml", "text/xml"):
        xparser = _SimpleXMLTextParser()
        xparser.feed(raw)
        xparser.close()
        clean = _clean_text_lines("".join(xparser.chunks))
        extraction_source = "xml"
    elif ct == "application/json":
        try:
            clean = json.dumps(json.loads(raw), indent=2, ensure_ascii=False)
        except Exception:
            clean = _clean_text_lines(raw)
        extraction_source = "json"
    else:
        clean = _clean_text_lines(raw)
        extraction_source = "plain"

    total_chars = len(clean)
    cap = max(1, int(max_chars))
    truncated = total_chars > cap
    bounded = clean[:cap]
    if truncated:
        last_nl = bounded.rfind("\n", max(0, cap - 400))
        if last_nl > cap // 2:
            bounded = bounded[:last_nl].rstrip()

    return {
        "title": title,
        "description": description,
        "text": bounded,
        "char_count_total": total_chars,
        "char_count": len(bounded),
        "truncated": truncated,
        "extraction_source": extraction_source,
        "signals": signals,
    }


def _decode_bytes(raw_bytes: bytes, header_ct: str) -> str:
    m = re.search(r"charset=([^\s;\"']+)", header_ct or "", re.IGNORECASE)
    if m:
        enc = m.group(1).strip()
        try:
            return raw_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            pass
    head_ascii = raw_bytes[:4096].decode("ascii", errors="ignore")
    meta_m = re.search(r"<meta[^>]+charset=[\"']?\s*([a-zA-Z0-9_.-]+)", head_ascii, re.IGNORECASE)
    if meta_m:
        enc = meta_m.group(1).strip()
        try:
            return raw_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            pass
    if charset_from_bytes is not None:
        best = charset_from_bytes(raw_bytes[:65536]).best()
        if best is not None:
            return raw_bytes.decode(best.encoding, errors="replace")
    return raw_bytes.decode("utf-8", errors="replace")


def _infer_content_type(header_ct: str, url: str) -> str:
    ct = str(header_ct or "").split(";", 1)[0].strip().lower()
    if ct and ct != "application/octet-stream":
        return ct
    path = urllib.parse.urlsplit(url).path.lower()
    if path.endswith((".htm", ".html")):
        return "text/html"
    if path.endswith(".xml"):
        return "application/xml"
    if path.endswith(".txt"):
        return "text/plain"
    if path.endswith(".json"):
        return "application/json"
    return ct


def _build_accept_header(accepted_set: frozenset[str]) -> str:
    """Orders Accept MIME types with quality weights (HTML preferred over JSON)."""
    ordered: list[tuple[str, float]] = []
    seen: set[str] = set()
    for mime, weight in _ACCEPT_PRIORITY:
        if mime in accepted_set:
            ordered.append((mime, weight))
            seen.add(mime)
    for mime in sorted(accepted_set - seen):
        ordered.append((mime, 0.4))
    parts: list[str] = []
    for idx, (mime, weight) in enumerate(ordered):
        if idx == 0 and weight < 1.0:
            parts.append(mime)
        elif weight >= 1.0:
            parts.append(mime)
        else:
            parts.append(f"{mime};q={weight:g}")
    return ", ".join(parts)


def _supported_accept_encoding() -> str:
    """Advertises only content codings that installed Python libraries can decode."""
    encs = ["gzip", "deflate"]
    if (
        importlib.util.find_spec("brotli") is not None
        or importlib.util.find_spec("brotlicffi") is not None
    ):
        encs.append("br")
    if importlib.util.find_spec("zstandard") is not None:
        encs.append("zstd")
    return ", ".join(encs)


def _is_bot_challenge(
    status_code: int,
    headers: Any,
    raw_text: str,
    extracted_chars: int,
    eff_min_chars: int,
    meta_refresh: list[str] | None = None,
) -> tuple[bool, str]:
    """Fail-closed detection of anti-bot, WAF, and CAPTCHA challenges (headers, non-2xx, or thin HTTP 200)."""
    cf_mit = str(headers.get("cf-mitigated") or "").lower()
    if "challenge" in cf_mit:
        return True, f"Target resource is gated by Cloudflare mitigated challenge (HTTP {status_code})."
    if headers.get("x-datadome") or headers.get("x-dd-b") or headers.get("x-dd-type"):
        return True, f"Target resource is gated by DataDome anti-bot protection (HTTP {status_code})."
    server_low = str(headers.get("server") or "").lower()
    if "akamaighost" in server_low and status_code in (403, 429):
        return True, f"Target resource is blocked by Akamai WAF (HTTP {status_code})."

    low = raw_text[:32768].lower()
    if status_code in (401, 403, 429, 503):
        for vendor, markers in _NON_2XX_CHALLENGE_RULES:
            if any(m in low for m in markers):
                return True, f"Target resource is gated by {vendor} anti-bot/WAF challenge (HTTP {status_code})."
        if "access denied" in low and "reference #" in low:
            return True, f"Target resource is gated by Akamai EdgeSuite WAF challenge (HTTP {status_code})."
        return False, ""

    # Strictly never flag HTTP 2xx soft challenges when readable body prose already cleared threshold.
    if 200 <= status_code < 300 and extracted_chars < eff_min_chars:
        if any(m in low for m in _SOFT_200_STRONG_MARKERS):
            return True, (
                f"HTTP {status_code} response appears to be an anti-bot or WAF interstitial "
                f"(extracted {extracted_chars} readable chars)."
            )
        has_auto_submit = "document.forms[0]" in low and (
            "requestsubmit" in low or ".submit()" in low
        )
        retry_zero = str(headers.get("Retry-After") or headers.get("retry-after") or "").strip() == "0"
        has_pow_hint = (
            "solution" in low
            or "jschl_vc" in low
            or "challenge" in low
            or retry_zero
        )
        if has_auto_submit and has_pow_hint:
            return True, (
                f"HTTP {status_code} response is a JavaScript proof-of-work auto-submit bot interstitial "
                f"(extracted {extracted_chars} readable chars)."
            )
        refresh_vals = meta_refresh if meta_refresh is not None else []
        if (refresh_vals or 'http-equiv="refresh"' in low or "http-equiv='refresh'" in low) and (
            retry_zero
            or any(k in low for k in ("challenge", "bot", "captcha", "verify", "security", "ddos", "checking"))
        ):
            return True, (
                f"HTTP {status_code} response uses a meta-refresh anti-bot gate "
                f"(extracted {extracted_chars} readable chars)."
            )
    return False, ""


def _is_js_spa_shell(
    content_type: str,
    raw_text: str,
    extracted_chars: int,
    eff_min_chars: int,
    signals: dict[str, Any],
) -> tuple[bool, str]:
    """Identifies HTTP 200 HTML shells that rely on client-side JS frameworks without SSR text."""
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    if ct not in _HTML_CONTENT_TYPES or extracted_chars >= eff_min_chars:
        return False, ""

    spa_roots = list(signals.get("spa_roots") or [])
    spa_root_had_text = bool(signals.get("spa_root_had_text", False))
    script_count = int(signals.get("script_count", 0))
    external_script_count = int(signals.get("external_script_count", 0))
    script_chars = int(signals.get("script_chars", 0))
    noscript_js_warning = bool(signals.get("noscript_js_warning", False))

    reasons: list[str] = []
    if spa_roots and not spa_root_had_text and script_count >= 1:
        reasons.append(f"empty SPA mount ({', '.join(spa_roots[:3])})")
    if noscript_js_warning:
        reasons.append("<noscript> JavaScript-required notice")
    if (external_script_count >= 1 or script_count >= 2 or script_chars >= 500) and len(raw_text) >= 200:
        reasons.append(
            f"{script_count} <script> tags ({external_script_count} external, {script_chars} script chars)"
        )

    if not reasons:
        return False, ""
    return (
        True,
        f"Page appears to require client-side JavaScript rendering ({'; '.join(reasons)}): "
        f"extracted {extracted_chars} readable chars (< {eff_min_chars}) from {len(raw_text)} chars of {ct}.",
    )


def _non_ok_payload(
    *,
    status: str,
    status_code: int,
    url: str,
    final_url: str,
    host: str,
    content_type: str,
    raw_bytes: int,
    char_count: int,
    title: str,
    description: str,
    reason: str,
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": status,
        "http_status": int(status_code),
        "status_code": int(status_code),
        "url": url,
        "final_url": final_url,
        "host": host,
        "content_type": content_type,
        "raw_bytes": int(raw_bytes),
        "bytes_downloaded": int(raw_bytes),
        "char_count": int(char_count),
        "title": title,
        "description": description[:400],
        "reason": reason,
    }


async def fetch_public_url(
    *,
    url: str,
    allowed_hosts: list[str],
    max_bytes: int,
    max_redirects: int,
    timeout_sec: float,
    max_chars: int,
    min_readable_chars: int,
    user_agent: str,
    accepted_content_types: list[str],
) -> dict[str, Any]:
    """
    Executes an SSRF-hardened, pinned-DNS, bounded GET request against a public URL
    and extracts readable text without bypassing anti-bot challenges.
    """
    if not isinstance(allowed_hosts, list):
        raise PublicFetchError("Parameter 'allowed_hosts' must be a list of strings.")
    clean_allowed = [str(h).strip() for h in allowed_hosts if str(h or "").strip()]
    if not isinstance(accepted_content_types, list) or not accepted_content_types:
        raise PublicFetchError("Parameter 'accepted_content_types' must be a non-empty list.")
    accepted_set = frozenset(str(c).strip().lower() for c in accepted_content_types if str(c or "").strip())
    if not accepted_set:
        raise PublicFetchError("Parameter 'accepted_content_types' must contain valid MIME types.")
    if not isinstance(user_agent, str) or not user_agent.strip():
        raise PublicFetchError("Parameter 'user_agent' must be a non-empty string.")
    try:
        eff_min_input = int(min_readable_chars)
    except (TypeError, ValueError) as exc:
        raise PublicFetchError("Parameter 'min_readable_chars' must be an explicit integer.") from exc
    if eff_min_input < 1 or eff_min_input > 50000:
        raise PublicFetchError("Parameter 'min_readable_chars' must be between 1 and 50000.")

    eff_max_bytes = max(1024, min(10_000_000, int(max_bytes)))
    eff_max_redirects = max(0, min(10, int(max_redirects)))
    eff_timeout = max(1.0, min(120.0, float(timeout_sec)))
    eff_max_chars = max(100, min(500_000, int(max_chars)))

    resolver = PinnedPublicResolver()
    connector = aiohttp.TCPConnector(resolver=resolver, limit=4)
    loop = asyncio.get_running_loop()

    current_url = str(url or "").strip()
    hops = 0

    try:
        async with aiohttp.ClientSession(
            connector=connector,
            trust_env=False,
            headers={
                "User-Agent": user_agent.strip(),
                "Accept": _build_accept_header(accepted_set),
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": _supported_accept_encoding(),
            },
        ) as session:
            while True:
                parsed, hostname, port = validate_public_url(current_url, clean_allowed)
                entries = await loop.run_in_executor(None, resolve_and_pin_public_ips, hostname, port)
                resolver.pin(hostname, port, entries)

                async with session.get(
                    current_url,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=eff_timeout),
                ) as resp:
                    if resp.status in REDIRECT_STATUS_CODES:
                        loc = str(resp.headers.get("Location") or "").strip()
                        if not loc:
                            return _non_ok_payload(
                                status="http_error",
                                status_code=resp.status,
                                url=url,
                                final_url=current_url,
                                host=hostname,
                                content_type=_infer_content_type(str(resp.headers.get("Content-Type") or ""), current_url),
                                raw_bytes=0,
                                char_count=0,
                                title="",
                                description="",
                                reason=f"Redirect HTTP {resp.status} missing Location header.",
                            )
                        hops += 1
                        if hops > eff_max_redirects:
                            raise DriverConnectionError(
                                f"Public URL exceeded max_redirects ({eff_max_redirects})."
                            )
                        next_url = urllib.parse.urljoin(current_url, loc)
                        next_scheme = urllib.parse.urlsplit(next_url).scheme.lower()
                        if parsed.scheme.lower() == "https" and next_scheme == "http":
                            raise SecurityCapabilityError(
                                "[2000] Redirect downgrade from https:// to http:// rejected."
                            )
                        current_url = next_url
                        continue

                    raw_hdr_ct = str(resp.headers.get("Content-Type") or "")
                    chunks: list[bytes] = []
                    total_read = 0
                    bytes_truncated = False
                    async for chunk in resp.content.iter_chunked(65536):
                        if not chunk:
                            continue
                        remaining = eff_max_bytes - total_read
                        if len(chunk) > remaining:
                            if remaining > 0:
                                chunks.append(chunk[:remaining])
                            total_read = eff_max_bytes
                            bytes_truncated = True
                            break
                        chunks.append(chunk)
                        total_read += len(chunk)
                    raw_bytes = b"".join(chunks)
                    ct = _infer_content_type(raw_hdr_ct, current_url)

                    if resp.status < 200 or resp.status >= 300:
                        preview = _decode_bytes(raw_bytes[:65536], raw_hdr_ct)
                        is_chal, chal_reason = _is_bot_challenge(
                            resp.status,
                            resp.headers,
                            preview,
                            0,
                            eff_min_input,
                        )
                        if is_chal:
                            return _non_ok_payload(
                                status="blocked_by_bot_challenge",
                                status_code=resp.status,
                                url=url,
                                final_url=current_url,
                                host=hostname,
                                content_type=ct,
                                raw_bytes=len(raw_bytes),
                                char_count=0,
                                title="",
                                description="",
                                reason=chal_reason,
                            )
                        return _non_ok_payload(
                            status="http_error",
                            status_code=resp.status,
                            url=url,
                            final_url=current_url,
                            host=hostname,
                            content_type=ct,
                            raw_bytes=len(raw_bytes),
                            char_count=0,
                            title="",
                            description="",
                            reason=f"Upstream server returned HTTP {resp.status}.",
                        )

                    if ct not in accepted_set:
                        raise PublicFetchError(
                            f"Unsupported content_type '{ct or 'unknown'}' for '{current_url}'. Allowed: {sorted(accepted_set)}."
                        )

                    decoded = _decode_bytes(raw_bytes, raw_hdr_ct)
                    extracted = extract_readable_text(decoded, ct, eff_max_chars, eff_min_input)
                    eff_min_chars = eff_min_input if ct in _HTML_CONTENT_TYPES else 1
                    signals = extracted.get("signals") or {}
                    ext_chars = int(extracted.get("char_count") or 0)
                    ext_text = str(extracted.get("text") or "")

                    if ext_chars < eff_min_chars or not ext_text.strip():
                        is_chal, chal_reason = _is_bot_challenge(
                            resp.status,
                            resp.headers,
                            decoded,
                            ext_chars,
                            eff_min_chars,
                            signals.get("meta_refresh"),
                        )
                        if is_chal:
                            return _non_ok_payload(
                                status="blocked_by_bot_challenge",
                                status_code=resp.status,
                                url=url,
                                final_url=current_url,
                                host=hostname,
                                content_type=ct,
                                raw_bytes=len(raw_bytes),
                                char_count=ext_chars,
                                title=extracted["title"] or hostname,
                                description=extracted["description"],
                                reason=chal_reason,
                            )
                        is_spa, spa_reason = _is_js_spa_shell(
                            ct,
                            decoded,
                            ext_chars,
                            eff_min_chars,
                            signals,
                        )
                        if is_spa:
                            return _non_ok_payload(
                                status="js_required",
                                status_code=resp.status,
                                url=url,
                                final_url=current_url,
                                host=hostname,
                                content_type=ct,
                                raw_bytes=len(raw_bytes),
                                char_count=ext_chars,
                                title=extracted["title"] or hostname,
                                description=extracted["description"],
                                reason=spa_reason,
                            )
                        return _non_ok_payload(
                            status="empty_content",
                            status_code=resp.status,
                            url=url,
                            final_url=current_url,
                            host=hostname,
                            content_type=ct,
                            raw_bytes=len(raw_bytes),
                            char_count=ext_chars,
                            title=extracted["title"] or hostname,
                            description=extracted["description"],
                            reason=(
                                f"Extracted only {ext_chars} readable chars "
                                f"(minimum {eff_min_chars}) from {len(raw_bytes)} raw bytes of {ct}."
                            ),
                        )

                    return {
                        "ok": True,
                        "status": "ok",
                        "http_status": resp.status,
                        "status_code": resp.status,
                        "url": url,
                        "final_url": current_url,
                        "host": hostname,
                        "content_type": ct,
                        "title": extracted["title"] or hostname,
                        "description": extracted["description"],
                        "extracted_text": ext_text,
                        "extraction_source": extracted["extraction_source"],
                        "char_count_total": extracted["char_count_total"],
                        "char_count": ext_chars,
                        "truncated": bool(extracted["truncated"] or bytes_truncated),
                        "raw_bytes": len(raw_bytes),
                        "bytes_downloaded": len(raw_bytes),
                        "redirect_hops": hops,
                    }
    except aiohttp.ClientError as exc:
        raise DriverConnectionError(f"Public URL fetch failed for '{current_url}': {exc}") from exc
    except Exception as exc:
        if isinstance(exc, (PublicFetchError, SecurityCapabilityError, DriverConnectionError, DriverError)):
            raise
        raise DriverError(f"Public URL fetch error for '{current_url}': {exc}") from exc
    finally:
        await resolver.close()


_HEX_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


async def fetch_public_json_https(
    *,
    url: str,
    max_bytes: int,
    max_redirects: int,
    timeout_sec: float,
    user_agent: str,
    expected_sha256: Optional[str] = None,
    accept_text_plain_json: bool = True,
) -> dict[str, Any]:
    """
    Executes an SSRF-hardened, HTTPS-only (port 443), pinned-DNS GET request for static
    pack registry indexes and .flock.json bundles. Fails closed on size overflow,
    non-JSON responses, and SHA-256 mismatch (never truncates).
    """
    if not isinstance(url, str) or not url.strip():
        raise InvalidParamsError("[1004] Parameter 'url' must be a non-empty https:// URL.")
    if not isinstance(user_agent, str) or not user_agent.strip():
        raise InvalidParamsError("[1004] Parameter 'user_agent' must be a non-empty string.")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1024 or max_bytes > 15_000_000:
        raise InvalidParamsError("[1004] Parameter 'max_bytes' must be an integer between 1024 and 15000000.")
    if isinstance(max_redirects, bool) or not isinstance(max_redirects, int) or max_redirects < 0 or max_redirects > 5:
        raise InvalidParamsError("[1004] Parameter 'max_redirects' must be an integer between 0 and 5.")
    try:
        eff_timeout = float(timeout_sec)
    except (TypeError, ValueError) as exc:
        raise InvalidParamsError("[1004] Parameter 'timeout_sec' must be numeric.") from exc
    if eff_timeout < 1.0 or eff_timeout > 120.0:
        raise InvalidParamsError("[1004] Parameter 'timeout_sec' must be between 1.0 and 120.0.")

    exp_digest: Optional[str] = None
    if expected_sha256 is not None:
        raw_exp = str(expected_sha256).strip()
        if not _HEX_SHA256_RE.fullmatch(raw_exp):
            raise InvalidParamsError("[1004] expected_sha256 must be a 64-character hex SHA-256 digest.")
        exp_digest = raw_exp.lower()

    allowed_cts = frozenset({"application/json", "text/plain"} if accept_text_plain_json else {"application/json"})
    resolver = PinnedPublicResolver()
    connector = aiohttp.TCPConnector(resolver=resolver, limit=4)
    loop = asyncio.get_running_loop()

    current_url = url.strip()
    hops = 0

    try:
        async with aiohttp.ClientSession(
            connector=connector,
            trust_env=False,
            headers={
                "User-Agent": user_agent.strip(),
                "Accept": "application/json, text/plain;q=0.5" if accept_text_plain_json else "application/json",
                "Accept-Encoding": _supported_accept_encoding(),
            },
        ) as session:
            while True:
                parsed, hostname, port = validate_public_url(current_url, [])
                if parsed.scheme.lower() != "https" or port != 443:
                    raise SecurityCapabilityError(
                        "[2000] Pack registry fetch requires https:// on port 443."
                    )
                entries = await loop.run_in_executor(None, resolve_and_pin_public_ips, hostname, port)
                resolver.pin(hostname, port, entries)

                async with session.get(
                    current_url,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=eff_timeout),
                ) as resp:
                    if resp.status in REDIRECT_STATUS_CODES:
                        loc = str(resp.headers.get("Location") or "").strip()
                        if not loc:
                            raise DriverConnectionError(
                                f"Pack registry redirect HTTP {resp.status} missing Location header."
                            )
                        hops += 1
                        if hops > max_redirects:
                            raise DriverConnectionError(
                                f"Pack registry URL exceeded max_redirects ({max_redirects})."
                            )
                        next_url = urllib.parse.urljoin(current_url, loc)
                        next_parts = urllib.parse.urlsplit(next_url)
                        if (next_parts.scheme or "").lower() != "https":
                            raise SecurityCapabilityError(
                                "[2000] Pack registry redirect to non-https scheme rejected."
                            )
                        current_url = next_url
                        continue

                    if resp.status < 200 or resp.status >= 300:
                        raise DriverConnectionError(
                            f"Pack registry upstream returned HTTP {resp.status}."
                        )

                    ct = _infer_content_type(str(resp.headers.get("Content-Type") or ""), current_url)
                    if ct not in allowed_cts:
                        raise PublicFetchError(
                            f"Unsupported pack registry content_type '{ct or 'unknown'}' (allowed: {sorted(allowed_cts)})."
                        )

                    chunks: list[bytes] = []
                    total_read = 0
                    async for chunk in resp.content.iter_chunked(65536):
                        if not chunk:
                            continue
                        if total_read + len(chunk) > max_bytes:
                            raise InvalidParamsError(
                                f"[1004] Pack registry payload exceeded max_bytes ({max_bytes})."
                            )
                        chunks.append(chunk)
                        total_read += len(chunk)
                    raw_bytes = b"".join(chunks)
                    if not raw_bytes:
                        raise InvalidParamsError("[1004] Pack registry upstream returned an empty response body.")

                    actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
                    if exp_digest is not None and not hmac.compare_digest(actual_sha256, exp_digest):
                        raise SealedPackIntegrityError(
                            f"[1005] Pack bundle SHA-256 mismatch (expected {exp_digest[:16]}..., got {actual_sha256[:16]}...)."
                        )

                    try:
                        decoded = raw_bytes.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise InvalidParamsError(f"[1004] Pack registry payload is not valid UTF-8: {exc}") from exc
                    try:
                        payload = json.loads(decoded)
                    except json.JSONDecodeError as exc:
                        raise InvalidParamsError(f"[1004] Pack registry payload is not valid JSON: {exc}") from exc
                    if not isinstance(payload, dict):
                        raise InvalidParamsError("[1004] Pack registry JSON payload must be an object.")

                    return {
                        "final_url": current_url,
                        "host": hostname,
                        "sha256": actual_sha256,
                        "bytes_downloaded": len(raw_bytes),
                        "redirect_hops": hops,
                        "payload": payload,
                    }
    except aiohttp.ClientError as exc:
        raise DriverConnectionError(f"Pack registry fetch failed for '{current_url}': {exc}") from exc
    except Exception as exc:
        if isinstance(
            exc,
            (PublicFetchError, SecurityCapabilityError, DriverConnectionError, DriverError, InvalidParamsError, SealedPackIntegrityError),
        ):
            raise
        raise DriverError(f"Pack registry fetch error for '{current_url}': {exc}") from exc
    finally:
        await resolver.close()
