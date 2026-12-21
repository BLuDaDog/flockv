# SPDX-License-Identifier: Apache-2.0
"""Unit tests for Batch C1 configurable inbound/outbound HTTP endpoints & SSRF guards (#74)."""

import json
import pytest
from aiohttp import web

from sdk.edge_gateway import (
    build_endpoint_context,
    compile_route_pattern,
    match_inbound_endpoint,
    validate_inbound_endpoint_spec,
)
from sdk.exceptions import DriverConnectionError, SecurityCapabilityError
from substrate.workflow.drivers.http_client import (
    EndpointContractError,
    build_and_validate_outbound_url,
    execute_outbound_http_request,
    resolve_secret_value,
    validate_inbound_endpoint_contract,
    validate_outbound_endpoint_contract,
)


def test_zero_default_inbound_contract_validation():
    with pytest.raises(EndpointContractError) as exc1:
        validate_inbound_endpoint_contract({})
    assert exc1.value.code == 1004 and "[1004]" in str(exc1.value)

    with pytest.raises(EndpointContractError) as exc2:
        validate_inbound_endpoint_contract({
            "direction": "inbound",
            "http_method": "POST",
            "route_path": "/api/hooks/test",
            "target_workflow": "room.public.list",
        })
    assert exc2.value.code == 1004 and "[1004]" in str(exc2.value)

    with pytest.raises(EndpointContractError) as exc3:
        validate_inbound_endpoint_contract({
            "direction": "inbound",
            "http_method": "POST",
            "route_path": "/api/hooks/test",
            "auth_mode": "header_secret",
            "target_workflow": "room.public.list",
            "header_name": "X-Flock-Secret",
        })
    assert exc3.value.code == 1004 and "secret_env_key" in str(exc3.value)

    with pytest.raises(EndpointContractError) as exc4:
        validate_inbound_endpoint_contract({
            "direction": "inbound",
            "http_method": "POST",
            "route_path": "/api/hooks/test",
            "auth_mode": "header_secret",
            "target_workflow": "room.public.list",
            "secret_env_key": "MY_HOOK_SECRET",
        })
    assert exc4.value.code == 1004 and "header_name" in str(exc4.value)

    ok = validate_inbound_endpoint_contract({
        "direction": "inbound",
        "http_method": "post",
        "route_path": "/api/hooks/{hook_id}",
        "auth_mode": "header_secret",
        "header_name": "X-Flock-Secret",
        "secret_env_key": "MY_HOOK_SECRET",
        "target_workflow": "room.public.list",
    })
    assert ok["http_method"] == "POST"

    with pytest.raises(ValueError) as gw_exc:
        validate_inbound_endpoint_spec({"direction": "inbound", "http_method": "GET"})
    assert "[1004]" in str(gw_exc.value)


def test_zero_default_outbound_contract_validation():
    with pytest.raises(EndpointContractError) as e1:
        validate_outbound_endpoint_contract({"direction": "inbound"})
    assert e1.value.code == 1004 and "[1004]" in str(e1.value)

    with pytest.raises(EndpointContractError) as e2:
        validate_outbound_endpoint_contract({
            "direction": "outbound",
            "http_method": "GET",
            "base_url": "https://api.example.com",
        })
    assert e2.value.code == 1004 and "allowed_hosts" in str(e2.value)

    with pytest.raises(EndpointContractError) as e3:
        validate_outbound_endpoint_contract({
            "direction": "outbound",
            "http_method": "GET",
            "base_url": "https://api.example.com",
            "allowed_hosts": [],
        })
    assert e3.value.code == 1004 and "allowed_hosts" in str(e3.value)

    with pytest.raises(EndpointContractError) as e4:
        validate_outbound_endpoint_contract({
            "direction": "outbound",
            "http_method": "GET",
            "allowed_hosts": ["api.example.com"],
        })
    assert e4.value.code == 1004 and "base_url" in str(e4.value)

    with pytest.raises(EndpointContractError) as e5:
        validate_outbound_endpoint_contract({
            "direction": "outbound",
            "http_method": "GET",
            "base_url": "https://api.example.com",
            "allowed_hosts": ["api.example.com"],
            "auth_type": "bearer",
            "auth_header": "Authorization",
        })
    assert e5.value.code == 1004 and "secret_env_key" in str(e5.value)


def test_inbound_route_matching_and_context_mapping():
    is_exact, _ = compile_route_pattern("/api/v1/rooms")
    assert is_exact is True
    is_exact2, _ = compile_route_pattern("/api/hooks/{hook_id}/events/{event_type}")
    assert is_exact2 is False

    endpoints = [
        {
            "class_path": "http.portal.edge_rpc",
            "data": {
                "direction": "inbound",
                "http_method": "POST",
                "route_path": "/api/edge/{class_path}",
                "auth_mode": "edge_schnorr",
                "target_workflow": "*",
            },
        },
        {
            "class_path": "http.portal.hook_param",
            "data": {
                "direction": "inbound",
                "http_method": "POST",
                "route_path": "/api/hooks/{hook_id}",
                "auth_mode": "header_secret",
                "header_name": "X-Hook-Token",
                "secret_env_key": "HOOK_TOK",
                "target_workflow": "room.public.list",
            },
        },
        {
            "class_path": "http.portal.hook_exact",
            "data": {
                "direction": "inbound",
                "http_method": "POST",
                "route_path": "/api/hooks/special",
                "auth_mode": "public",
                "target_workflow": "room.public.list",
            },
        },
        {
            "class_path": "http.portal.status_any",
            "data": {
                "direction": "inbound",
                "http_method": "*",
                "route_path": "/api/status",
                "auth_mode": "public",
                "target_workflow": "room.public.list",
            },
        },
    ]

    exact_ep, exact_params = match_inbound_endpoint("POST", "/api/hooks/special", endpoints)
    assert exact_ep is not None and exact_ep["class_path"] == "http.portal.hook_exact"
    assert exact_params == {}

    param_ep, param_vals = match_inbound_endpoint("POST", "/api/hooks/gh-42/", endpoints)
    assert param_ep is not None and param_ep["class_path"] == "http.portal.hook_param"
    assert param_vals == {"hook_id": "gh-42"}

    any_ep, _ = match_inbound_endpoint("GET", "/api/status", endpoints)
    assert any_ep is not None and any_ep["class_path"] == "http.portal.status_any"

    miss_ep, _ = match_inbound_endpoint("GET", "/api/hooks/gh-42", endpoints)
    assert miss_ep is None

    ctx = build_endpoint_context(
        {"room_id": "query_room", "q": "abc"},
        {"hook_id": "h1"},
        {"payload": {"event": "push"}, "hook_id": "body_override"},
        {"X-Req-Id": "req-9"},
        request_mapping={"event_name": "body.payload.event", "req_header": "headers.x-req-id"},
        static_context={"hook_id": "locked_static", "fixed": True},
    )
    assert ctx["q"] == "abc"
    assert ctx["event_name"] == "push"
    assert ctx["req_header"] == "req-9"
    assert ctx["hook_id"] == "locked_static"
    assert ctx["fixed"] is True


def test_ssrf_and_whitelist_checks():
    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "https://evil.example.com/v1",
            allowed_hosts=["api.example.com"],
        )

    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "http://169.254.169.254/latest/meta-data/",
            allowed_hosts=["169.254.169.254"],
        )

    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "https://[::ffff:169.254.169.254]/latest",
            allowed_hosts=["[::ffff:169.254.169.254]"],
        )

    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "file:///etc/passwd",
            allowed_hosts=["localhost"],
        )

    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "https://api.example.com",
            path="//evil.com/leak",
            allowed_hosts=["api.example.com"],
        )

    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "http://10.0.0.5:8080/internal",
            allowed_hosts=["*.internal.example"],
        )

    url, host = build_and_validate_outbound_url(
        "https://sub.example.com/v1",
        path="/items",
        query_params={"limit": 10},
        allowed_hosts=["*.example.com"],
    )
    assert url == "https://sub.example.com/v1/items?limit=10"
    assert host == "sub.example.com"

    # Repeated array query_params supported cleanly while '?' in path, nested objects, and control chars stay blocked
    arr_url, arr_host = build_and_validate_outbound_url(
        "https://www.federalregister.gov/api/v1",
        path="/documents.json",
        query_params={
            "per_page": 3,
            "conditions[type][]": ["RULE", "PRORULE"],
            "fields[]": ["document_number", "title"],
            "skip": None,
        },
        allowed_hosts=["www.federalregister.gov"],
    )
    assert arr_host == "www.federalregister.gov"
    assert (
        arr_url
        == "https://www.federalregister.gov/api/v1/documents.json?"
        "per_page=3&conditions%5Btype%5D%5B%5D=RULE&conditions%5Btype%5D%5B%5D=PRORULE"
        "&fields%5B%5D=document_number&fields%5B%5D=title"
    )
    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "https://www.federalregister.gov/api/v1",
            path="/documents.json?per_page=3",
            allowed_hosts=["www.federalregister.gov"],
        )
    with pytest.raises(EndpointContractError):
        build_and_validate_outbound_url(
            "https://www.federalregister.gov/api/v1",
            path="/documents.json",
            query_params={"bad": {"nested": "dict"}},
            allowed_hosts=["www.federalregister.gov"],
        )
    with pytest.raises(EndpointContractError):
        build_and_validate_outbound_url(
            "https://www.federalregister.gov/api/v1",
            path="/documents.json",
            query_params={"bad": [["nested"]]},
            allowed_hosts=["www.federalregister.gov"],
        )
    with pytest.raises(SecurityCapabilityError):
        build_and_validate_outbound_url(
            "https://www.federalregister.gov/api/v1",
            path="/documents.json",
            query_params={"a": ["ok", "bad\r\ninject"]},
            allowed_hosts=["www.federalregister.gov"],
        )


@pytest.mark.asyncio
async def test_execute_outbound_http_request_end_to_end(monkeypatch):
    received = {}

    async def handle_items(request: web.Request) -> web.Response:
        received["method"] = request.method
        received["query"] = dict(request.query)
        received["auth"] = request.headers.get("Authorization")
        received["accept"] = request.headers.get("Accept")
        received["body"] = await request.text()
        return web.json_response(
            {"ok": True, "echo": json.loads(received["body"]) if received["body"] else None},
            headers={
                "X-Safe-Header": "visible",
                "Set-Cookie": "session=secret",
                "X-Leaked": "contains-supersecret-token-value",
            },
        )

    async def handle_redirect(request: web.Request) -> web.Response:
        return web.Response(status=302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    app = web.Application()
    app.router.add_get("/v1/items", handle_items)
    app.router.add_post("/v1/items", handle_items)
    app.router.add_get("/v1/redir", handle_redirect)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    monkeypatch.setenv("FLOCK_SECRET_TEST_OUTBOUND_TOKEN", "supersecret-token-value")
    assert resolve_secret_value("TEST_OUTBOUND_TOKEN") == "supersecret-token-value"

    try:
        ep_contract = {
            "direction": "outbound",
            "http_method": "GET",
            "base_url": f"http://127.0.0.1:{port}/v1",
            "default_path": "/items",
            "allowed_hosts": [f"127.0.0.1:{port}"],
            "auth_type": "bearer",
            "auth_header": "Authorization",
            "auth_prefix": "Bearer ",
            "secret_env_key": "TEST_OUTBOUND_TOKEN",
            "default_headers": {"Accept": "application/json"},
            "timeout_sec": 5,
        }

        res_get = await execute_outbound_http_request(ep_contract, query_params={"page": 2}, allow_internal_network=True)
        assert res_get["status_code"] == 200
        assert res_get["json"] == {"ok": True, "echo": None}
        assert received["method"] == "GET"
        assert received["query"] == {"page": "2"}
        assert received["auth"] == "Bearer supersecret-token-value"
        assert res_get["headers"].get("X-Safe-Header") == "visible"
        assert "Set-Cookie" not in res_get["headers"]
        assert res_get["headers"].get("X-Leaked") == "contains-***REDACTED***"
        assert "supersecret-token-value" not in res_get["headers"].get("X-Leaked", "")

        res_post = await execute_outbound_http_request(
            ep_contract,
            http_method="POST",
            path="/items",
            body={"hello": "world"},
            allow_internal_network=True,
        )
        assert res_post["status_code"] == 200
        assert res_post["json"] == {"ok": True, "echo": {"hello": "world"}}

        # Redirects must not be followed to internal/metadata endpoints
        res_redir = await execute_outbound_http_request(ep_contract, path="/redir", allow_internal_network=True)
        assert res_redir["status_code"] == 302
    finally:
        await runner.cleanup()


def test_substrate_host_action_reflection_and_merge(tmp_path):
    from substrate.daemon import _EXCLUDED_LIFECYCLE_ACTIONS, SubstrateHost, _merge_action_maps

    class _DummyDriver:
        async def connect(self):
            return None

        async def stop(self):
            return None

        async def _private_helper(self):
            return None

        async def http_request(self, endpoint: str, method: str = "GET", timeout_sec: int = 10):
            """Execute outbound HTTP call."""
            return {"status": "ok"}

        async def get_run_state(self, run_id: str):
            """Inspect workflow run state."""
            return {"status": "ok"}

    host = SubstrateHost("workflow", ipc_dir=str(tmp_path))
    host.driver = _DummyDriver()

    reflected = host._reflect_driver_actions()
    for excluded in _EXCLUDED_LIFECYCLE_ACTIONS:
        assert excluded not in reflected
    assert "_private_helper" not in reflected
    assert "http_request" in reflected
    assert "get_run_state" in reflected
    assert "introspect" in reflected

    hr_meta = reflected["http_request"]
    assert hr_meta["doc"] == "Execute outbound HTTP call."
    assert hr_meta["arguments"] == ["endpoint", "method", "timeout_sec"]
    assert hr_meta["parameters"]["endpoint"]["required"] is True
    assert hr_meta["parameters"]["method"] == {
        "type": "<class 'str'>",
        "default": "GET",
        "required": False,
    }
    assert hr_meta["parameters"]["timeout_sec"]["default"] == 10

    merged = _merge_action_maps(
        reflected,
        {"http_request": {"description": "Outbound HTTP via endpoint", "category": "http"}},
        ["extra_manifest_action"],
    )
    assert merged["http_request"]["description"] == "Outbound HTTP via endpoint"
    assert merged["http_request"]["category"] == "http"
    assert merged["http_request"]["arguments"] == ["endpoint", "method", "timeout_sec"]
    assert merged["get_run_state"]["arguments"] == ["run_id"]
    assert "extra_manifest_action" in merged


@pytest.mark.asyncio
async def test_path_secret_contract_and_scrubbing(monkeypatch):
    # Contract validation: path_secret requires secret_env_key and bool secret_query_optional
    with pytest.raises(EndpointContractError, match="secret_env_key"):
        validate_outbound_endpoint_contract({
            "direction": "outbound",
            "http_method": "POST",
            "base_url": "https://hooks.slack.com",
            "allowed_hosts": ["hooks.slack.com"],
            "auth_type": "path_secret",
        })
    with pytest.raises(EndpointContractError, match="boolean"):
        validate_outbound_endpoint_contract({
            "direction": "outbound",
            "http_method": "POST",
            "base_url": "https://hooks.slack.com",
            "allowed_hosts": ["hooks.slack.com"],
            "auth_type": "path_secret",
            "secret_env_key": "TEST_PATH_SECRET",
            "secret_query_optional": "yes",
        })

    received = {}

    async def handle_hook(request: web.Request) -> web.Response:
        received["path"] = request.path
        received["raw_path_qs"] = request.raw_path
        received["query"] = dict(request.query)
        return web.json_response(
            {"echo_path": request.path, "echo_sig": request.query.get("sig", "")},
            headers={"X-Echo": f"leak-{request.path}-{request.query.get('sig', '')}"},
        )

    app = web.Application()
    app.router.add_post("/services/TSECRET1/BSECRET2/HOOKTOK3", handle_hook)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    try:
        ep = validate_outbound_endpoint_contract({
            "direction": "outbound",
            "http_method": "POST",
            "base_url": f"http://127.0.0.1:{port}/",
            "allowed_hosts": [f"127.0.0.1:{port}"],
            "auth_type": "path_secret",
            "secret_env_key": "TEST_PS_PATH",
            "secret_query_env_key": "TEST_PS_QUERY",
            "secret_query_optional": True,
            "timeout_sec": 5,
        })

        # Missing required path secret fails closed
        monkeypatch.delenv("FLOCK_SECRET_TEST_PS_PATH", raising=False)
        with pytest.raises(EndpointContractError, match="not found in environment or credentials vault"):
            await execute_outbound_http_request(ep, body={"x": 1}, allow_internal_network=True)

        # Caller path override forbidden
        monkeypatch.setenv("FLOCK_SECRET_TEST_PS_PATH", "/services/TSECRET1/BSECRET2/HOOKTOK3")
        with pytest.raises(EndpointContractError, match="forbids caller path overrides"):
            await execute_outbound_http_request(ep, path="/other", body={"x": 1}, allow_internal_network=True)

        # Forbidden traversal/scheme/delimiter characters rejected
        for bad_path in ("../etc/passwd", "https://evil.test/x", "//evil.test/x", "/a/%2e%2e/b", "/a?b=1", "/a#frag", "/a b"):
            monkeypatch.setenv("FLOCK_SECRET_TEST_PS_PATH", bad_path)
            with pytest.raises(SecurityCapabilityError):
                await execute_outbound_http_request(ep, body={"x": 1}, allow_internal_network=True)

        # Leading slash normalized cleanly (no "//") and optional missing query secret allowed
        monkeypatch.setenv("FLOCK_SECRET_TEST_PS_PATH", "services/TSECRET1/BSECRET2/HOOKTOK3")
        monkeypatch.delenv("FLOCK_SECRET_TEST_PS_QUERY", raising=False)
        res_no_q = await execute_outbound_http_request(ep, query_params={"trace": "abc"}, body={"ok": True}, allow_internal_network=True)
        assert res_no_q["status_code"] == 200
        assert received["path"] == "/services/TSECRET1/BSECRET2/HOOKTOK3"
        assert not received["raw_path_qs"].startswith("//")
        assert received["query"] == {"trace": "abc"}
        assert "HOOKTOK3" not in res_no_q["url"]
        assert "TSECRET1" not in res_no_q["body"]
        assert "HOOKTOK3" not in res_no_q["json"]["echo_path"]
        assert "HOOKTOK3" not in res_no_q["headers"]["X-Echo"]

        # Vault query secret appended & caller override of colliding key rejected
        monkeypatch.setenv("FLOCK_SECRET_TEST_PS_QUERY", "api-version=2016-06-01&sig=VAULTSIGSECRET99")
        with pytest.raises(SecurityCapabilityError, match="override vault-pinned parameter"):
            await execute_outbound_http_request(ep, query_params={"sig": "attacker"}, body={"ok": True}, allow_internal_network=True)

        res_q = await execute_outbound_http_request(ep, query_params={"trace": "xyz"}, body={"ok": True}, allow_internal_network=True)
        assert res_q["status_code"] == 200
        assert received["query"] == {"trace": "xyz", "api-version": "2016-06-01", "sig": "VAULTSIGSECRET99"}
        assert "VAULTSIGSECRET99" not in res_q["url"]
        assert "VAULTSIGSECRET99" not in res_q["body"]
        assert "VAULTSIGSECRET99" not in res_q["json"]["echo_sig"]
        assert "VAULTSIGSECRET99" not in res_q["headers"]["X-Echo"]
    finally:
        await runner.cleanup()
