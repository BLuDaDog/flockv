# SPDX-License-Identifier: Apache-2.0
"""Batch W1 offline unit tests for public_web_fetch.py and DAGEngineDriver.web_fetch CBAC."""

from __future__ import annotations

import ipaddress
import socket
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sdk.exceptions import CapabilityDeniedException, DriverConnectionError, SecurityCapabilityError
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from substrate.workflow.drivers.public_web_fetch import (
    PinnedPublicResolver,
    PublicFetchError,
    _build_accept_header,
    _supported_accept_encoding,
    extract_readable_text,
    fetch_public_url,
    is_forbidden_ip,
    resolve_and_pin_public_ips,
    validate_public_url,
)


def test_is_forbidden_ip_blocks_all_non_global_and_maps_ipv6():
    forbidden = [
        "127.0.0.1",
        "::1",
        "::ffff:127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "172.21.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "fe80::1",
        "fc00::1",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
    ]
    for raw in forbidden:
        assert is_forbidden_ip(ipaddress.ip_address(raw)) is True, f"Expected forbidden: {raw}"

    allowed = [
        "8.8.8.8",
        "1.1.1.1",
        "93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
    ]
    for raw in allowed:
        assert is_forbidden_ip(ipaddress.ip_address(raw)) is False, f"Expected allowed: {raw}"


def test_validate_public_url_rejects_ssrf_vectors_and_narrows_hosts():
    bad_empty = [
        "",
        "   ",
        "https://example.com/" + ("a" * 2040),
        "example.com/no-scheme",
        "https://example.com/bad\nline",
    ]
    for u in bad_empty:
        with pytest.raises(PublicFetchError):
            validate_public_url(u, [])

    bad_security = [
        "file:///etc/passwd",
        "ftp://example.com/file.txt",
        "javascript:alert(1)",
        "http://user:pw@example.com/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://192.168.1.1/",
        "http://10.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost/",
        "http://flockvsbx_postgres/",
        "http://flockvsbx_postgres:5432/",
        "http://flockvsbx_ekv:6379/",
        "http://flockvsbx_web_searxng:8080/",
        "https://example.internal/secret",
        "https://example.com:8443/",
        "http://example.com:8080/",
    ]
    for u in bad_security:
        with pytest.raises(SecurityCapabilityError):
            validate_public_url(u, [])

    # Host allowlist strictly narrows public hosts
    parts, host, port = validate_public_url("https://www.congress.gov/119/bills/hr1531/BILLS-119hr1531rfs.htm", ["www.congress.gov", "www.govinfo.gov"])
    assert host == "www.congress.gov" and port == 443 and parts.scheme == "https"

    with pytest.raises(SecurityCapabilityError):
        validate_public_url("https://example.org/test", ["www.congress.gov", "www.govinfo.gov"])

    # Allowlist NEVER overrides private/loopback IP rejection
    with pytest.raises(SecurityCapabilityError):
        validate_public_url("http://127.0.0.1/", ["127.0.0.1"])
    with pytest.raises(SecurityCapabilityError):
        validate_public_url("http://flockvsbx_web_searxng:80/", ["flockvsbx_web_searxng"])


def test_resolve_and_pin_public_ips_fails_closed_on_mixed_or_failed_dns():
    # Mixed public + private DNS records must fail closed
    fake_mixed = [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("172.21.0.5", 443)),
    ]
    with patch("substrate.workflow.drivers.public_web_fetch.socket.getaddrinfo", return_value=fake_mixed):
        with pytest.raises(SecurityCapabilityError):
            resolve_and_pin_public_ips("rebind.example.com", 443)

    # DNS failure must raise DriverConnectionError (never pass silently)
    with patch("substrate.workflow.drivers.public_web_fetch.socket.getaddrinfo", side_effect=socket.gaierror("NXDOMAIN")):
        with pytest.raises(DriverConnectionError):
            resolve_and_pin_public_ips("nonexistent.invalid", 443)

    # Clean public IPv4 + IPv6 sorts IPv4 first and pins both
    fake_public = [
        (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("2606:2800:220:1:248:1893:25c8:1946", 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443)),
    ]
    with patch("substrate.workflow.drivers.public_web_fetch.socket.getaddrinfo", return_value=fake_public):
        pinned = resolve_and_pin_public_ips("example.com", 443)
    assert pinned[0] == (socket.AF_INET, socket.IPPROTO_TCP, "93.184.216.34")
    assert pinned[1][0] == socket.AF_INET6


def test_extract_readable_text_strips_boilerplate_and_preserves_pre():
    news_html = """
    <html><head><title>Article Title</title><meta name="description" content="Lead summary"></head>
    <body>
      <nav><a href="/">Home</a><a href="/about">About</a></nav>
      <script>window.SECRET_TRACKER = "drop me";</script>
      <style>.hidden { display: none; }</style>
      <article>
        <h1>Main Headline</h1>
        <p>First real paragraph with factual content covering the policy announcement and timeline.</p>
        <ul><li>Point one is confirmed by officials.</li><li>Point two remains under review.</li></ul>
        <p>""" + ("More body detail for length threshold checking. " * 12) + """</p>
      </article>
      <aside>Recommended articles sidebar drop me</aside>
      <footer>Copyright footer drop me</footer>
    </body></html>
    """
    ext = extract_readable_text(news_html, "text/html", 20000, 100)
    assert ext["title"] == "Article Title"
    assert ext["description"] == "Lead summary"
    assert "SECRET_TRACKER" not in ext["text"]
    assert "display: none" not in ext["text"]
    assert "HomeAbout" not in ext["text"]
    assert "sidebar drop me" not in ext["text"]
    assert "footer drop me" not in ext["text"]
    assert "# Main Headline" in ext["text"]
    assert "- Point one is confirmed by officials." in ext["text"]

    # GPO / Congress / Federal Register <pre>-wrapped statutory text keeps indentation and line breaks
    gpo_html = "<html><body><pre>  [119th Congress]\n  SECTION 1. SHORT TITLE.\n      This Act may be cited as the Test Act.\n</pre></body></html>"
    ext_gpo = extract_readable_text(gpo_html, "text/plain", 5000, 100)
    assert "<pre>" not in ext_gpo["text"]
    assert "  SECTION 1. SHORT TITLE.\n      This Act may be cited as the Test Act." in ext_gpo["text"]

    # Max-chars enforcement
    ext_small = extract_readable_text("A" * 500, "text/plain", 120, 200)
    assert ext_small["truncated"] is True and ext_small["char_count"] <= 120 and ext_small["char_count_total"] == 500


def test_accept_header_encoding_and_html_extraction_hardening():
    # Accept prioritization: HTML > XML > text/plain > application/json; JSON-only stays q=1
    acc_multi = _build_accept_header(
        frozenset({"application/json", "text/html", "text/plain", "application/xhtml+xml"})
    )
    assert acc_multi.startswith("text/html, application/xhtml+xml;q=0.95")
    assert acc_multi.endswith("application/json;q=0.5")
    assert _build_accept_header(frozenset({"application/json"})) == "application/json"

    enc = _supported_accept_encoding()
    assert "gzip" in enc and "deflate" in enc

    # 1. <form>-wrapped prose (ASP.NET / Steam Workshop) is preserved while controls stay skipped
    form_html = """
    <html><head><meta property="og:description" content="OG summary text"></head>
    <body><form action="/post">
      <p>""" + ("Mod installation instructions inside a WebForms wrapper. " * 6) + """</p>
      <select><option>Choice A</option><option>Choice B</option></select>
      <button>Submit</button>
    </form></body></html>
    """
    ext_form = extract_readable_text(form_html, "text/html", 20000, 100)
    assert "Mod installation instructions" in ext_form["text"]
    assert "Choice A" not in ext_form["text"]
    assert "Submit" not in ext_form["text"]
    assert ext_form["description"] == "OG summary text"

    # 2. Malformed HTML: unclosed <head> before <body> + unclosed <nav> before <div role="main"> + nested <div>
    malformed_html = """
    <html><head><title>Malformed Page</title><meta name="twitter:description" content="Twitter fallback desc">
    <body>
      <nav><a href="/">Broken Nav Never Closed</a>
      <div role="main">
        <div class="inner"><p>""" + ("Core body content after nested div inside role=main. " * 10) + """</p></div>
      </div>
      <footer>Footer after role=main drop me</footer>
    </body></html>
    """
    ext_mal = extract_readable_text(malformed_html, "text/html", 20000, 100)
    assert ext_mal["title"] == "Malformed Page"
    assert ext_mal["description"] == "Twitter fallback desc"
    assert "Core body content" in ext_mal["text"]
    assert "Footer after role=main drop me" not in ext_mal["text"]

    # 3. Stage 2 clean <noscript> prose promoted when main body is empty & not an empty SPA root
    noscript_prose_html = (
        "<html><head><title>NoScript Article</title></head><body>"
        "<noscript><p>" + ("Readable fallback article rendered inside noscript tag. " * 6) + "</p></noscript>"
        "</body></html>"
    )
    ext_ns = extract_readable_text(noscript_prose_html, "text/html", 20000, 150)
    assert ext_ns["extraction_source"] == "html_relaxed"
    assert "Readable fallback article" in ext_ns["text"]

    # 4. Stage 3 JSON-LD @graph articleBody promoted when prose >= min_readable_chars; description-only NOT promoted
    ld_prose = "Full structured articleBody prose inside JSON-LD graph node. " * 6
    ld_html = (
        '<html><head><title>JSON-LD News</title>'
        '<script type="application/ld+json">'
        + json_dumps_helper({
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "WebSite", "name": "Example Site"},
                {"@type": "NewsArticle", "headline": "JSON-LD Headline", "articleBody": ld_prose},
            ],
        })
        + "</script></head><body><div id='shell'></div></body></html>"
    )
    ext_ld = extract_readable_text(ld_html, "text/html", 20000, 150)
    assert ext_ld["extraction_source"] == "json_ld"
    assert "Full structured articleBody prose" in ext_ld["text"]

    ld_meta_only_html = (
        '<html><head><title>Thin Meta Only</title>'
        '<meta name="description" content="Only a short meta description without body">'
        '<script type="application/ld+json">{"@type":"WebPage","description":"Only a meta blurb"}</script>'
        '</head><body><div id="app"></div><script src="/app.js"></script></body></html>'
    )
    ext_meta_only = extract_readable_text(ld_meta_only_html, "text/html", 20000, 150)
    assert ext_meta_only["char_count"] < 150
    assert ext_meta_only["description"] == "Only a short meta description without body"

    # 5. Missing/invalid min_readable_chars fails closed [1004]
    with pytest.raises(PublicFetchError):
        extract_readable_text("<p>Hi</p>", "text/html", 1000, 0)


def json_dumps_helper(obj):
    import json
    return json.dumps(obj)


@pytest.mark.asyncio
async def test_fetch_public_url_redirect_validation_bot_wall_and_byte_cap():
    class _FakeContent:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        async def iter_chunked(self, size: int):
            for i in range(0, len(self._payload), size):
                yield self._payload[i : i + size]

    class _FakeResponse:
        def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
            self.status = status
            self.headers = headers
            self.content = _FakeContent(body)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeSession:
        def __init__(self, responders):
            self._responders = responders
            self.requested = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def get(self, url, allow_redirects=False, timeout=None):
            assert allow_redirects is False
            self.requested.append(url)
            return self._responders.pop(0)

    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]

    # 1. Redirect into loopback must be blocked BEFORE second hop fires
    sess_ssrf = _FakeSession([_FakeResponse(302, {"Location": "http://127.0.0.1/secret"}, b"")])
    with patch("substrate.workflow.drivers.public_web_fetch.resolve_and_pin_public_ips", return_value=public_dns), \
         patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", return_value=sess_ssrf):
        with pytest.raises(SecurityCapabilityError):
            await fetch_public_url(
                url="https://example.com/start",
                allowed_hosts=[],
                max_bytes=100000,
                max_redirects=5,
                timeout_sec=10,
                max_chars=10000,
                min_readable_chars=200,
                user_agent="TestUA/1.0",
                accepted_content_types=["text/html", "text/plain"],
            )
    assert len(sess_ssrf.requested) == 1

    # 2. HTTPS -> HTTP downgrade redirect rejected
    sess_downgrade = _FakeSession([_FakeResponse(301, {"Location": "http://example.com/plain"}, b"")])
    with patch("substrate.workflow.drivers.public_web_fetch.resolve_and_pin_public_ips", return_value=public_dns), \
         patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", return_value=sess_downgrade):
        with pytest.raises(SecurityCapabilityError, match="downgrade"):
            await fetch_public_url(
                url="https://example.com/start",
                allowed_hosts=[],
                max_bytes=100000,
                max_redirects=5,
                timeout_sec=10,
                max_chars=10000,
                min_readable_chars=200,
                user_agent="TestUA/1.0",
                accepted_content_types=["text/html"],
            )

    # 3. Cloudflare challenge returns fail-closed status without retrying or bypassing
    sess_cf = _FakeSession([_FakeResponse(403, {"cf-mitigated": "challenge", "Content-Type": "text/html"}, b"<html>Just a moment...</html>")])
    with patch("substrate.workflow.drivers.public_web_fetch.resolve_and_pin_public_ips", return_value=public_dns), \
         patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", return_value=sess_cf):
        res_cf = await fetch_public_url(
            url="https://example.com/gated",
            allowed_hosts=[],
            max_bytes=100000,
            max_redirects=5,
            timeout_sec=10,
            max_chars=10000,
            min_readable_chars=200,
            user_agent="TestUA/1.0",
            accepted_content_types=["text/html"],
        )
    assert res_cf["ok"] is False and res_cf["status"] == "blocked_by_bot_challenge"
    assert res_cf["http_status"] == 403 and res_cf["raw_bytes"] > 0
    assert len(sess_cf.requested) == 1

    # 4. Unsupported Content-Type rejected [1004]
    sess_pdf = _FakeSession([_FakeResponse(200, {"Content-Type": "application/pdf"}, b"%PDF-1.7")])
    with patch("substrate.workflow.drivers.public_web_fetch.resolve_and_pin_public_ips", return_value=public_dns), \
         patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", return_value=sess_pdf):
        with pytest.raises(PublicFetchError, match="Unsupported content_type"):
            await fetch_public_url(
                url="https://example.com/doc.pdf",
                allowed_hosts=[],
                max_bytes=100000,
                max_redirects=5,
                timeout_sec=10,
                max_chars=10000,
                min_readable_chars=200,
                user_agent="TestUA/1.0",
                accepted_content_types=["text/html", "text/plain"],
            )

    # 5. Byte cap limits download size and flags truncated=True
    sess_big = _FakeSession([_FakeResponse(200, {"Content-Type": "text/plain"}, b"X" * 5000)])
    with patch("substrate.workflow.drivers.public_web_fetch.resolve_and_pin_public_ips", return_value=public_dns), \
         patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", return_value=sess_big):
        res_big = await fetch_public_url(
            url="https://example.com/big.txt",
            allowed_hosts=[],
            max_bytes=2048,
            max_redirects=5,
            timeout_sec=10,
            max_chars=10000,
            min_readable_chars=200,
            user_agent="TestUA/1.0",
            accepted_content_types=["text/plain"],
        )
    assert res_big["ok"] is True and res_big["bytes_downloaded"] == 2048 and res_big["truncated"] is True


@pytest.mark.asyncio
async def test_fetch_public_url_honest_diagnostics_and_zero_false_positives():
    class _FakeContent:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        async def iter_chunked(self, size: int):
            yield self._payload

    class _FakeResponse:
        def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
            self.status = status
            self.headers = headers
            self.content = _FakeContent(body)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeSession:
        def __init__(self, resp) -> None:
            self._resp = resp

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def get(self, url, allow_redirects=False, timeout=None):
            return self._resp

    public_dns = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]

    async def _run_case(status: int, hdrs: dict[str, str], body: bytes, min_chars: int = 200):
        sess = _FakeSession(_FakeResponse(status, hdrs, body))
        with patch("substrate.workflow.drivers.public_web_fetch.resolve_and_pin_public_ips", return_value=public_dns), \
             patch("substrate.workflow.drivers.public_web_fetch.aiohttp.ClientSession", return_value=sess):
            return await fetch_public_url(
                url="https://example.com/page",
                allowed_hosts=[],
                max_bytes=100000,
                max_redirects=2,
                timeout_sec=10,
                max_chars=10000,
                min_readable_chars=min_chars,
                user_agent="FlockV-WebReader/1.0",
                accepted_content_types=["text/html", "text/plain", "application/json"],
            )

    # 1. HTTP 200 JS PoW auto-submit interstitial (Reddit snooserv shape) -> blocked_by_bot_challenge
    pow_html = (
        b"<html><head><title>Verify</title><script>"
        b"document.addEventListener('DOMContentLoaded',function(){var e=document.forms[0];"
        b"e.elements.namedItem('solution').value='abc';e.requestSubmit();});</script></head>"
        b"<body><form method='POST'><input type='hidden' name='solution'></form></body></html>"
    )
    res_pow = await _run_case(200, {"Content-Type": "text/html", "Retry-After": "0"}, pow_html)
    assert res_pow["ok"] is False and res_pow["status"] == "blocked_by_bot_challenge"
    assert res_pow["http_status"] == 200 and res_pow["char_count"] == 0 and res_pow["raw_bytes"] == len(pow_html)

    # 2. HTTP 401 DataDome CAPTCHA JSON -> blocked_by_bot_challenge
    res_dd = await _run_case(
        401,
        {"Content-Type": "application/json"},
        b'{"url": "https://geo.captcha-delivery.com/captcha/?initialCid=abc"}',
    )
    assert res_dd["ok"] is False and res_dd["status"] == "blocked_by_bot_challenge" and res_dd["http_status"] == 401

    # 3. HTTP 403 Akamai EdgeSuite -> blocked_by_bot_challenge
    res_ak = await _run_case(
        403,
        {"Content-Type": "text/html", "Server": "AkamaiGHost"},
        b"<html><head><title>Access Denied</title></head><body><H1>Access Denied</H1>Reference #18.abc https://errors.edgesuite.net/18.abc</body></html>",
    )
    assert res_ak["ok"] is False and res_ak["status"] == "blocked_by_bot_challenge" and res_ak["http_status"] == 403

    # 4. HTTP 200 empty #root React SPA with footer chrome -> MUST NOT rescue footer, returns js_required + preserves metadata
    spa_html = (
        b'<html><head><title>App SPA</title><meta name="description" content="Client rendered app meta blurb">'
        b'<script defer src="/bundle.js"></script></head><body>'
        b'<section id="root"></section>'
        b'<footer>' + (b"Footer boilerplate text that must not rescue an empty SPA root. " * 6) + b'</footer>'
        b'<script src="/vendor.js"></script></body></html>'
    )
    res_spa = await _run_case(200, {"Content-Type": "text/html"}, spa_html)
    assert res_spa["ok"] is False and res_spa["status"] == "js_required"
    assert res_spa["title"] == "App SPA"
    assert res_spa["description"] == "Client rendered app meta blurb"
    assert res_spa["raw_bytes"] == len(spa_html) and res_spa["char_count"] == 0

    # 5. HTTP 200 empty/stub HTML without scripts -> empty_content
    stub_html = b"<html><head><title>Stub</title></head><body><p>Short stub.</p></body></html>"
    res_empty = await _run_case(200, {"Content-Type": "text/html"}, stub_html)
    assert res_empty["ok"] is False and res_empty["status"] == "empty_content" and res_empty["char_count"] == 11

    # 6. Compact valid JSON & text/plain (>= 1 char) succeed under min_readable_chars=200
    res_json = await _run_case(200, {"Content-Type": "application/json"}, b'{"healthy": true}')
    assert res_json["ok"] is True and res_json["status"] == "ok" and res_json["char_count"] >= 1
    res_txt = await _run_case(200, {"Content-Type": "text/plain"}, b"OK")
    assert res_txt["ok"] is True and res_txt["status"] == "ok" and res_txt["char_count"] == 2

    # 7. Real readable page mentioning "cloudflare" / "challenge-platform" / "captcha" in body stays ok (zero FP)
    real_html = (
        b"<html><head><title>Security Writeup</title></head><body><article>"
        b"<p>Security analysis discussing cloudflare challenge-platform scripts and captcha telemetry. "
        + (b"Detailed technical explanation for verified readable content. " * 6)
        + b"</p></article></body></html>"
    )
    res_real = await _run_case(200, {"Content-Type": "text/html"}, real_html)
    assert res_real["ok"] is True and res_real["status"] == "ok" and res_real["char_count"] >= 200


@pytest.mark.asyncio
async def test_member_and_agent_cannot_bypass_to_raw_web_fetch():
    member_caps = ["workflow.web.fetch", "workflow.web.search", "workflow.legislation.research.*", "workflow.*"]

    # Direct tool call as member+agent MUST be denied despite workflow.* / workflow.web.fetch
    assert DagEngineDriver._check_caps_for_action(
        member_caps,
        "workflow",
        "web_fetch",
        workflow_domain=None,
        is_direct_tool_call=True,
    ) is False

    # Internal T1 domain workflow outside web/legislation ALSO denied
    assert DagEngineDriver._check_caps_for_action(
        member_caps,
        "workflow",
        "web_fetch",
        workflow_domain="news",
        is_direct_tool_call=False,
    ) is False

    # Governed T1 workflow step inside web / legislation IS authorized
    assert DagEngineDriver._check_caps_for_action(
        member_caps,
        "workflow",
        "web_fetch",
        workflow_domain="web",
        is_direct_tool_call=False,
    ) is True
    assert DagEngineDriver._check_caps_for_action(
        member_caps,
        "workflow",
        "web_fetch",
        workflow_domain="legislation",
        is_direct_tool_call=False,
    ) is True

    # Calling driver.web_fetch without internal _t1_authorized flag fails closed [1003]
    drv = DagEngineDriver.__new__(DagEngineDriver)
    with pytest.raises(CapabilityDeniedException, match="1003"):
        await drv.web_fetch(url="https://example.com/")

    # Calling driver.web_fetch authorized without min_readable_chars fails closed [1004] (zero-default)
    with pytest.raises(PublicFetchError, match="min_readable_chars"):
        await drv.web_fetch(
            _t1_authorized=True,
            url="https://example.com/",
            allowed_hosts=[],
            max_bytes=100000,
            max_redirects=2,
            timeout_sec=10,
            max_chars=10000,
            user_agent="TestUA/1.0",
            accepted_content_types=["text/html"],
        )
