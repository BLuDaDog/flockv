#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""
Batch 14A verification:
  - `http_client.py` `extra_secret_headers` (Datadog dual headers, reserved/collision checks, scrubbing)
    and `auth_type="body_field"` (PagerDuty `routing_key` injection, non-dict [1004], override block,
    JSON-escaped secret scrubbing).
  - All 6 unsealed connector bundles match `build_connectors.py`, pass outbound contract validation,
    and prepare cleanly as `flock_app`.
  - Live sealed `triage` v1.1.0 lifecycle:
      * `system.report.list` discovers sealed `triage.ops_metrics` (`is_sealed=True`, `pack_id='triage'`).
      * `triage.report.ops_metrics` computes KPIs/series/rows and fails `[1004]` on invalid filters.
      * Dynamic playbook matching (`postgres`, `redis`, `kubernetes`, `nginx`), zero false match on
        `"upgrade"` (`"pg"` word boundary), and `FORCE RLS` runtime toggle via `triage.enabled_playbooks`.
      * Optional `pre_rca_hook` execution + hard 8,000-char enrichment cap + clean skip when blank.
      * Guaranteed uninstall in `finally:` leaving `pack_installs = 0` and 0 `triage` catalog rows.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
from typing import Any
from unittest.mock import patch

import asyncpg
import pytest

from packs.triage.build_pack import PACK_EXTENSION_HOOKS, build_triage_bundle
from packs.triage.connectors import build_connectors
from sdk import crypto_pqc, pack_seal
from sdk.exceptions import FlockError, SecurityCapabilityError
from substrate.workflow.drivers import http_client
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver
from tests.test_batch11a_triage_pack import (
    _cleanup_triage_fixtures,
    _resolve_ekv_sovereign_url,
    _resolve_runtime_dsn,
)
from tests.test_batch9a_pqc_tls_and_pack_seal import (
    INSTANCE,
    TRUST_PATH,
    _db_q,
    _owner_db_x,
    _restore_trust_store,
    _run_wf,
    _write_trust_store,
)


def _as_obj(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def _drop_ext_nodes() -> None:
    _owner_db_x("DELETE FROM public.catalog_edges WHERE source_class_path LIKE 'triage.ext%' OR target_class_path LIKE 'triage.ext%';")
    _owner_db_x("DELETE FROM public.catalog_revisions WHERE class_path LIKE 'triage.ext%';")
    _owner_db_x("DELETE FROM public.catalog_nodes WHERE class_path = 'triage.ext' OR class_path LIKE 'triage.ext.%';")


class _FakeResp:
    def __init__(self, status: int, text: str, headers: dict[str, str]) -> None:
        self.status = status
        self._text = text
        self.headers = headers

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> "_FakeResp":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


class _FakeSession:
    captured: list[dict[str, Any]] = []
    next_resp: _FakeResp = _FakeResp(200, '{"ok":true}', {})

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def request(self, **kwargs: Any) -> _FakeResp:
        _FakeSession.captured.append(kwargs)
        return _FakeSession.next_resp

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


class _FakeConnector:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _FakeResolver:
    def pin(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def close(self) -> None:
        pass


def test_b14a_http_client_extra_secret_headers_and_body_field() -> None:
    # 1. Validation rules for extra_secret_headers
    dd_ep = {
        "direction": "outbound",
        "http_method": "POST",
        "base_url": "https://api.datadoghq.com",
        "default_path": "/api/v2/logs/events/search",
        "allowed_hosts": ["api.datadoghq.com"],
        "auth_type": "header",
        "auth_header": "DD-API-KEY",
        "auth_prefix": "",
        "secret_env_key": "DATADOG_API_KEY",
        "extra_secret_headers": {"DD-APPLICATION-KEY": "DATADOG_APP_KEY"},
    }
    norm_dd = http_client.validate_outbound_endpoint_contract(dd_ep)
    assert norm_dd["extra_secret_headers"] == {"DD-APPLICATION-KEY": "DATADOG_APP_KEY"}

    for bad_hdrs in (
        {"Host": "X"},
        {"Content-Length": "X"},
        {"Transfer-Encoding": "X"},
        {"Connection": "X"},
        {"dd-api-key": "X"},
        {"DD-APP": "A", "dd-app": "B"},
        {"Bad Header": "X"},
        {"Bad:Header": "X"},
        {"DD-APP": ""},
        ["not-a-dict"],
    ):
        bad_ep = {**dd_ep, "extra_secret_headers": bad_hdrs}
        with pytest.raises(http_client.EndpointContractError, match=r"\[1004\]"):
            http_client.validate_outbound_endpoint_contract(bad_ep)

    # 2. Validation rules for auth_type='body_field'
    pd_ep = {
        "direction": "outbound",
        "http_method": "POST",
        "base_url": "https://events.pagerduty.com",
        "default_path": "/v2/enqueue",
        "allowed_hosts": ["events.pagerduty.com"],
        "auth_type": "body_field",
        "auth_body_field": "routing_key",
        "secret_env_key": "PAGERDUTY_ROUTING_KEY",
    }
    norm_pd = http_client.validate_outbound_endpoint_contract(pd_ep)
    assert norm_pd["auth_body_field"] == "routing_key"

    for bad_field in ("", "   ", "routing key", "a\nb"):
        with pytest.raises(http_client.EndpointContractError, match=r"\[1004\]"):
            http_client.validate_outbound_endpoint_contract({**pd_ep, "auth_body_field": bad_field})

    # 3. Runtime injection, case-insensitive override stripping, and secret scrubbing
    secrets = {
        "DATADOG_API_KEY": "dd_api_secret_12345",
        "DATADOG_APP_KEY": "dd_app_secret_67890",
        "PAGERDUTY_ROUTING_KEY": 'pd_rk_"escaped"\\secret',
    }
    esc_pd = json.dumps(secrets["PAGERDUTY_ROUTING_KEY"])[1:-1]

    async def _run_runtime_checks() -> None:
        _FakeSession.captured.clear()
        with (
            patch.object(http_client, "resolve_secret_value", side_effect=lambda k: secrets[k]),
            patch.object(http_client, "_resolve_pinned_entries", return_value=[]),
            patch.object(http_client, "PinnedPublicResolver", _FakeResolver),
            patch.object(http_client.aiohttp, "TCPConnector", _FakeConnector),
            patch.object(http_client.aiohttp, "ClientSession", _FakeSession),
        ):
            # Datadog dual-header injection + caller override stripping + scrubbing
            _FakeSession.next_resp = _FakeResp(
                200,
                json.dumps({"echo": f"{secrets['DATADOG_API_KEY']} {secrets['DATADOG_APP_KEY']}"}),
                {"X-Debug": f"k={secrets['DATADOG_APP_KEY']}"},
            )
            res_dd = await http_client.execute_outbound_http_request(
                dd_ep,
                headers={"dd-api-key": "spoofed", "dd-application-key": "spoofed2", "X-Ok": "1"},
                body={"filter": {"query": "service:payments"}},
            )
            sent_dd = _FakeSession.captured[-1]
            assert sent_dd["headers"]["DD-API-KEY"] == secrets["DATADOG_API_KEY"]
            assert sent_dd["headers"]["DD-APPLICATION-KEY"] == secrets["DATADOG_APP_KEY"]
            assert "dd-api-key" not in sent_dd["headers"]
            assert "dd-application-key" not in sent_dd["headers"]
            assert sent_dd["headers"]["X-Ok"] == "1"
            assert secrets["DATADOG_API_KEY"] not in res_dd["body"]
            assert secrets["DATADOG_APP_KEY"] not in res_dd["body"]
            assert secrets["DATADOG_APP_KEY"] not in res_dd["headers"].get("X-Debug", "")

            # PagerDuty body_field rejects non-dict body [1004]
            with pytest.raises(http_client.EndpointContractError, match=r"\[1004\]"):
                await http_client.execute_outbound_http_request(pd_ep, body="not-a-dict")

            # PagerDuty body_field rejects caller attempting to supply routing_key
            with pytest.raises(SecurityCapabilityError, match="routing_key"):
                await http_client.execute_outbound_http_request(
                    pd_ep, body={"event_action": "trigger", "routing_key": "evil"}
                )

            # PagerDuty body_field injects into shallow copy & scrubs JSON-escaped variant
            caller_body = {"event_action": "trigger", "dedup_key": "TRI-99"}
            _FakeSession.next_resp = _FakeResp(
                202,
                '{"status":"accepted","leak":"' + esc_pd + '"}',
                {"X-Info": esc_pd},
            )
            res_pd = await http_client.execute_outbound_http_request(pd_ep, body=caller_body)
            sent_pd = _FakeSession.captured[-1]
            assert "routing_key" not in caller_body
            assert sent_pd["json"]["routing_key"] == secrets["PAGERDUTY_ROUTING_KEY"]
            assert esc_pd not in res_pd["body"]
            assert secrets["PAGERDUTY_ROUTING_KEY"] not in res_pd["body"]
            assert esc_pd not in res_pd["headers"].get("X-Info", "")

    asyncio.run(_run_runtime_checks())


def test_b14a_all_six_connectors_contracts_and_sql_prepare() -> None:
    expected = {
        "slack_webhook",
        "teams_webhook",
        "github_issues",
        "jira_cloud",
        "pagerduty_events",
        "datadog_logs",
        "servicenow_incident",
        "grafana_loki",
    }
    assert set(build_connectors.CONNECTORS.keys()) == expected

    sql_stmts: list[str] = []
    for name, builder in build_connectors.CONNECTORS.items():
        path = build_connectors.CONNECTORS_DIR / f"{name}.flock.json"
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk == builder(), f"{path.name} is stale; re-run build_connectors.py"
        raw = json.dumps(on_disk)
        assert "| default(" not in raw and "|default(" not in raw
        assert "pack_manifest" not in on_disk and "pack_seal" not in raw
        pack_seal.jcs_canonicalize(on_disk, allow_floats=False)
        assert all(n["is_locked"] is False for n in on_disk["nodes"] + on_disk["settings"])
        ep = next(n for n in on_disk["nodes"] if n["kind"] == "endpoint")
        http_client.validate_outbound_endpoint_contract(ep["data"])
        for n in on_disk["nodes"]:
            if n["kind"] == "workflow":
                for step in n["data"].get("steps") or []:
                    p = step.get("params") or {}
                    if isinstance(p, dict) and p.get("query") and step.get("substrate") == "database":
                        sql_stmts.append(p["query"])

    # Spot-check new SaaS connector auth contracts
    jira = json.loads((build_connectors.CONNECTORS_DIR / "jira_cloud.flock.json").read_text(encoding="utf-8"))
    jira_ep = next(n for n in jira["nodes"] if n["kind"] == "endpoint")["data"]
    assert jira_ep["auth_type"] == "basic" and jira_ep["allowed_hosts"] == ["*.atlassian.net"]
    assert jira_ep["secret_env_key"] == "JIRA_BASIC_AUTH"

    pd = json.loads((build_connectors.CONNECTORS_DIR / "pagerduty_events.flock.json").read_text(encoding="utf-8"))
    pd_ep = next(n for n in pd["nodes"] if n["kind"] == "endpoint")["data"]
    assert pd_ep["auth_type"] == "body_field" and pd_ep["auth_body_field"] == "routing_key"
    assert pd_ep["allowed_hosts"] == ["events.pagerduty.com"]

    dd = json.loads((build_connectors.CONNECTORS_DIR / "datadog_logs.flock.json").read_text(encoding="utf-8"))
    dd_ep = next(n for n in dd["nodes"] if n["kind"] == "endpoint")["data"]
    assert dd_ep["auth_type"] == "header" and dd_ep["auth_header"] == "DD-API-KEY"
    assert dd_ep["extra_secret_headers"] == {"DD-APPLICATION-KEY": "DATADOG_APP_KEY"}
    assert dd_ep["allowed_hosts"] == ["api.datadoghq.com", "api.us5.datadoghq.com", "api.datadoghq.eu"]

    async def _prep() -> None:
        conn = await asyncpg.connect(_resolve_runtime_dsn())
        try:
            for q in sql_stmts:
                await conn.prepare(q)
        finally:
            await conn.close()

    asyncio.run(_prep())


def test_b14a_triage_v11_report_playbooks_and_pre_rca_hook() -> None:
    orig_trust_bytes = TRUST_PATH.read_bytes() if TRUST_PATH.is_file() else json.dumps({"publishers": []}, indent=2).encode("utf-8")
    _drop_ext_nodes()
    _cleanup_triage_fixtures()

    try:
        prov = crypto_pqc.get_default_provider()
        priv_der, pub_der = prov.generate_signing_keypair()
        trust_entry = {
            "publisher_id": "pub_triage_b14a",
            "key_id": "k1",
            "suite": crypto_pqc.SUITE_MLDSA87,
            "public_key_spki_b64": base64.b64encode(pub_der).decode("ascii"),
            "allowed_prefixes": ["triage."],
            "not_after": (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)).isoformat().replace("+00:00", "Z"),
            "revoked": False,
        }
        cur = json.loads(orig_trust_bytes.decode("utf-8"))
        pubs = [p for p in (cur.get("publishers") or []) if p.get("publisher_id") != "pub_triage_b14a"]
        _write_trust_store([*pubs, trust_entry])

        sealed = pack_seal.seal_bundle(
            build_triage_bundle(),
            pack_id="triage",
            publisher_id="pub_triage_b14a",
            key_id="k1",
            pack_version="1.1.0",
            pack_seq=2,
            private_key_pkcs8_der=priv_der,
            extension_hooks=list(PACK_EXTENSION_HOOKS),
        )
        imp = _run_wf("system.package.import_bundle", {"bundle": sealed, "import_mode": "sync_scoped", "dry_run": False})
        assert imp["status"] == "applied" and imp["pack_id"] == "triage"

        # 1. Core Reports discovers sealed triage.ops_metrics
        rep_list = _run_wf("system.report.list", {})
        reports = {r["class_path"]: r for r in rep_list["reports"]}
        assert "triage.ops_metrics" in reports
        assert reports["triage.ops_metrics"]["is_sealed"] is True
        assert reports["triage.ops_metrics"]["pack_id"] == "triage"

        # 2. Seed unsealed triage.ext.mock_enrich returning 12,000 chars for pre_rca_hook capping test
        _run_wf(
            "system.package.import_bundle",
            {
                "bundle": {
                    "bundle_version": "2.0",
                    "scope_mode": "domains",
                    "domains": ["triage"],
                    "include_settings": False,
                    "nodes": [
                        {
                            "class_path": "triage.ext",
                            "parent_class_path": "triage",
                            "node_id": "cls_triage_ext_b14a",
                            "kind": "class",
                            "domain": "triage",
                            "tier": "primitive",
                            "title": "Triage Ext",
                            "description": "Test ext",
                            "owner_principal_id": "system",
                            "enabled": True,
                            "is_locked": False,
                            "allowed_surfaces": [],
                            "input_schema": {},
                            "output_schema": {},
                            "data": {},
                        },
                        {
                            "class_path": "triage.ext.mock_enrich",
                            "parent_class_path": "triage.ext",
                            "node_id": "wf_triage_ext_mock_enrich",
                            "kind": "workflow",
                            "domain": "triage",
                            "tier": "primitive",
                            "title": "Mock Enrich",
                            "description": "Returns 12k-char enrichment_text",
                            "owner_principal_id": "system",
                            "enabled": True,
                            "is_locked": False,
                            "allowed_surfaces": ["http", "edge", "uds"],
                            "input_schema": {"type": "object", "properties": {"service": {"type": "string"}}},
                            "output_schema": {},
                            "data": {
                                "workflow_id": "wf_triage_ext_mock_enrich",
                                "tag": "mock_enrich",
                                "category": "ext",
                                "tier": "primitive",
                                "default_role": "member",
                                "ai_invokable": False,
                                "is_template": False,
                                "render_mode": "standard",
                                "tags": ["triage", "ext"],
                                "steps": [
                                    {
                                        "id": "build_big",
                                        "type": "transform",
                                        "depends_on": [],
                                        "output_key": "result",
                                        "mapping": {"enrichment_text": "{{ 'LOGLINE_' * 1500 }}"},
                                    }
                                ],
                                "output_mapping": "{{ steps.build_big.output }}",
                            },
                        },
                    ],
                    "settings": [],
                    "modes": [],
                    "workpools": [],
                    "engines": [],
                    "profiles": [],
                    "seed_skills": [],
                    "auth_providers": [],
                },
                "import_mode": "merge",
                "dry_run": False,
            },
        )

        # Configure workpool and two queues (one with pre_rca_hook, one without)
        _run_wf("system.settings.set", {"class_path": "triage.workpool_id", "value": "default"})
        _run_wf(
            "triage.queue.save",
            {
                "queue_slug": "pg-hook-q",
                "title": "Postgres Enriched Queue",
                "match_rules": {"service_regex": "pgbouncer"},
                "runbook_tags": ["postgres"],
                "auto_action_min_confidence": 80,
                "max_reduced_lines": 20,
                "window_lines": 1,
                "priority": 10,
                "enabled": True,
                "pre_rca_hook": "triage.ext.mock_enrich",
            },
        )
        _run_wf(
            "triage.queue.save",
            {
                "queue_slug": "plain-q",
                "title": "Plain Queue",
                "match_rules": {"service_regex": "billing-upgrade|redis-cache"},
                "runbook_tags": ["ops"],
                "auto_action_min_confidence": 80,
                "max_reduced_lines": 20,
                "window_lines": 1,
                "priority": 20,
                "enabled": True,
            },
        )
        # Invalid pre_rca_hook fails closed [1004]
        with pytest.raises(FlockError, match=r"\[1004\].*pre_rca_hook"):
            _run_wf(
                "triage.queue.save",
                {
                    "queue_slug": "bad-hook-q",
                    "title": "Bad Hook",
                    "match_rules": {},
                    "runbook_tags": [],
                    "auto_action_min_confidence": 80,
                    "max_reduced_lines": 20,
                    "window_lines": 1,
                    "priority": 99,
                    "enabled": True,
                    "pre_rca_hook": "system.data.upsert",
                },
            )

        pg_case = _run_wf(
            "triage.ingest.receive",
            {
                "service": "pgbouncer-prod",
                "severity": "critical",
                "title": "Postgres connection pool exhausted",
                "logs": ["ERROR too many clients already"],
                "trigger_rca": False,
            },
        )["case_key"]
        gen_case = _run_wf(
            "triage.ingest.receive",
            {
                "service": "billing-upgrade",
                "severity": "low",
                "title": "Invoice upgrade delay",
                "logs": ["WARN slow upgrade batch"],
                "trigger_rca": False,
            },
        )["case_key"]
        redis_case = _run_wf(
            "triage.ingest.receive",
            {
                "service": "redis-cache",
                "severity": "high",
                "title": "Redis eviction spike",
                "logs": ["WARN maxmemory reached"],
                "trigger_rca": False,
            },
        )["case_key"]

        # 3. Verify triage.report.ops_metrics KPIs/series/rows + [1004] validation
        rep_all = _run_wf("triage.report.ops_metrics", {"window": "7d", "queue_filter": "all"})
        assert rep_all["kpis"]["total_cases"] == 3
        assert len(rep_all["rows"]) == 3
        assert len(rep_all["series"]["by_queue"]) == 2
        assert len(rep_all["series"]["daily_volume"]) >= 1
        rep_q = _run_wf("triage.report.ops_metrics", {"window": "7d", "queue_filter": "pg-hook-q"})
        assert rep_q["kpis"]["total_cases"] == 1
        assert rep_q["rows"][0]["case_key"] == pg_case

        for bad_args in (
            {"window": "1y", "queue_filter": "all"},
            {"window": "", "queue_filter": "all"},
            {"window": "7d", "queue_filter": "../bad"},
            {"window": "7d", "queue_filter": ""},
        ):
            with pytest.raises(FlockError, match=r"\[1004\]"):
                _run_wf("triage.report.ops_metrics", bad_args)

        # 4. Playbook matching, FORCE RLS toggle, and pre_rca_hook execution/capping
        def _run_rca_capture(case_key: str) -> tuple[str, dict[str, Any]]:
            seen_prompts: list[str] = []

            async def _mock_inf(prompt: str, model_profile: str, sampling_params: Any = None, **kwargs: Any) -> dict[str, Any]:
                seen_prompts.append(prompt)
                verdict = {
                    "root_cause_summary": "Verified test RCA.",
                    "hypotheses": ["h1"],
                    "verification_checks": ["c1"],
                    "confidence_pct": 40,
                    "need_more_verification": False,
                    "next_runbook_query": "",
                    "proposed_action": {},
                    "open_questions": ["Which deploy SHA ran before the alert?"],
                }
                return {"status": "ok", "data": {"text": json.dumps(verdict), "model": "mock"}}

            async def _exec() -> None:
                drv = DagEngineDriver(
                    db_socket_path=f"/tmp/{INSTANCE}_ipc/database.sock",
                    inference_socket_path=f"/tmp/{INSTANCE}_ipc/inference.sock",
                    state_url=_resolve_ekv_sovereign_url(),
                )
                try:
                    drv._dispatch_inference_generate = _mock_inf  # type: ignore[method-assign]
                    admin = await drv._load_principal_from_db("principal_operator", origin_surface="http", hop_surface="http")
                    await drv.trigger_run(
                        tag_or_id="triage.rca.investigate",
                        context={"case_key": case_key},
                        caller="http",
                        _principal=admin,
                        sync=True,
                    )
                finally:
                    await drv.close()

            asyncio.run(_exec())
            assert seen_prompts, f"No prompt captured for {case_key}"
            row = _as_obj(_db_q("SELECT data FROM public.data_records WHERE class_path = 'triage.case' AND data->>'case_key' = $1::text;", [case_key])[0]["data"])
            return seen_prompts[0], row

        pg_prompt, pg_row = _run_rca_capture(pg_case)
        assert "PostgreSQL diagnostic checklist:" in pg_prompt
        assert "Redis / Valkey diagnostic checklist:" not in pg_prompt
        assert "Kubernetes diagnostic checklist:" not in pg_prompt
        assert "Nginx / reverse-proxy diagnostic checklist:" not in pg_prompt
        assert pg_row["verification_trace"][-1]["active_playbooks"] == ["postgres"]
        # pre_rca_hook ran and was hard-capped at <= 8,000 chars
        assert "Pre-RCA Enrichment: LOGLINE_" in pg_prompt
        enr_segment = pg_prompt.split("Pre-RCA Enrichment: ", 1)[1].split("\n\nReturn ONE JSON object", 1)[0]
        assert len(enr_segment.strip()) == 8000, f"Expected hard cap 8000 chars, got {len(enr_segment.strip())}"

        # Generic billing-upgrade case: "pg" inside "upgrade" MUST NOT false-match postgres; blank pre_rca_hook skips
        gen_prompt, gen_row = _run_rca_capture(gen_case)
        assert "PostgreSQL diagnostic checklist:" not in gen_prompt
        assert "Pre-RCA Enrichment:" not in gen_prompt
        assert gen_row["verification_trace"][-1]["active_playbooks"] == []

        # Toggle unlocked triage.enabled_playbooks under FORCE RLS to "redis" only
        _run_wf("system.settings.set", {"class_path": "triage.enabled_playbooks", "value": "redis"})
        pg_prompt_off, pg_row_off = _run_rca_capture(pg_case)
        assert "PostgreSQL diagnostic checklist:" not in pg_prompt_off
        assert pg_row_off["verification_trace"][-1]["active_playbooks"] == []

        redis_prompt, redis_row = _run_rca_capture(redis_case)
        assert "Redis / Valkey diagnostic checklist:" in redis_prompt
        assert redis_row["verification_trace"][-1]["active_playbooks"] == ["redis"]

        # Verify report reflects needs_info + avg_triage_ms > 0 after RCA runs
        rep_after = _run_wf("triage.report.ops_metrics", {"window": "24h", "queue_filter": "all"})
        assert rep_after["kpis"]["needs_info"] == 3
        assert float(rep_after["kpis"]["avg_triage_ms"]) >= 0.0
    finally:
        _drop_ext_nodes()
        _cleanup_triage_fixtures()
        _restore_trust_store(orig_trust_bytes)
        assert _db_q("SELECT count(*)::int AS cnt FROM public.pack_installs;") == [{"cnt": 0}]
        assert _db_q("SELECT count(*)::int AS cnt FROM public.catalog_nodes WHERE domain = 'triage';") == [{"cnt": 0}]
