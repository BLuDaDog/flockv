#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Batch 4 Test Suite: Holistic Operating Modes (#110), Workpool least_busy, SearXNG Fix & Deploy Sync."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from cli.release_deploy import (
    EXCLUDED_INIT_TABLES,
    _compute_reload_plan,
    clean_init_sql_text,
    docker_exec,
)
from sdk.exceptions import DriverError
from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
from substrate.inference.drivers import workpool_router
from substrate.inference.drivers.vllm_driver import VllmDriver
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver

REPO_ROOT = Path(__file__).resolve().parent.parent
PG_CONTAINER = os.environ.get("FLOCK_PG_CONTAINER", "flockvsbx_postgres")


def _psql(sql: str, *, db: str = "flock", quiet: bool = False) -> str:
    cmd = ["psql", "-v", "ON_ERROR_STOP=1"]
    if quiet:
        cmd.append("-q")
    cmd.extend(["-U", "flock", "-d", db, "-Atc", sql])
    return docker_exec(PG_CONTAINER, cmd).decode("utf-8").strip()


def _psql_json(sql: str) -> Any:
    raw = _psql(sql)
    return json.loads(raw) if raw else None


class _FakeEkvState:
    """In-memory async EKV stub matching AbstractStateDriver + decr_floor semantics."""

    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key: str) -> Any:
        return self.kv.get(key)

    async def set(self, key: str, value: Any, ttl_sec: int | None = None) -> None:
        self.kv[key] = value
        if ttl_sec is not None:
            self.ttls[key] = int(ttl_sec)

    async def delete(self, key: str) -> None:
        self.kv.pop(key, None)
        self.ttls.pop(key, None)

    async def incr(self, key: str, amount: int = 1) -> int:
        cur = int(self.kv.get(key) or 0) + int(amount)
        self.kv[key] = cur
        return cur

    async def expire(self, key: str, ttl_sec: int) -> None:
        if key in self.kv:
            self.ttls[key] = int(ttl_sec)

    async def ttl(self, key: str) -> int:
        return int(self.ttls.get(key, -1 if key in self.kv else -2))

    async def decr_floor(self, key: str, floor: int = 0) -> int:
        cur = int(self.kv.get(key) or 0) - 1
        fl = int(floor)
        if cur <= fl:
            self.kv.pop(key, None)
            self.ttls.pop(key, None)
            return fl
        self.kv[key] = cur
        return cur


# ─── 1. DB Schema, Validator & Resolvers (#110) ───────────────────────────────


def test_mode_overrides_schema_fk_and_validator():
    fk_sql = """
    SELECT rc.delete_rule || '/' || rc.update_rule
    FROM information_schema.referential_constraints rc
    JOIN information_schema.table_constraints tc ON tc.constraint_name = rc.constraint_name
    WHERE tc.table_schema = 'public' AND tc.table_name = 'mode_overrides';
    """
    assert "CASCADE/CASCADE" in _psql(fk_sql)

    mig_tbl = _psql("SELECT to_regclass('public.mode_migration_state')::text;")
    assert mig_tbl == "mode_migration_state"

    # Contract accepts all 5 kinds + rejects bad inputs with [1004]/[1005]
    valid_checks = _psql_json(
        """
        SELECT jsonb_build_array(
            public.fn_validate_mode_override('tracker.triage_max_per_tick', 'value', '6'::jsonb),
            public.fn_validate_mode_override('tracker.triage.drain', 'cron_expression', '"paused"'::jsonb),
            public.fn_validate_mode_override('cognition.workpool.default', 'strategy', '"least_busy"'::jsonb),
            public.fn_validate_mode_override(
                (SELECT class_path FROM public.catalog_nodes WHERE kind='persona' AND is_locked=false AND class_path <> 'identity.system.instance' ORDER BY class_path LIMIT 1),
                'cognitive_profile_id',
                '"default"'::jsonb
            ),
            public.fn_validate_mode_override(
                (SELECT class_path FROM public.catalog_nodes WHERE kind='cognitive_engine' AND enabled=true AND class_path <> 'system.default.cognitive_engine' ORDER BY class_path LIMIT 1),
                'desired_state',
                '"unloaded"'::jsonb
            )
        )::text;
        """
    )
    assert valid_checks == ["", "", "", "", ""]

    invalid_checks = _psql_json(
        """
        SELECT jsonb_build_array(
            public.fn_validate_mode_override('tracker.triage_max_per_tick', 'value', '"not_an_int"'::jsonb),
            public.fn_validate_mode_override('cognition.workpool.default', 'strategy', '"bogus_strat"'::jsonb),
            public.fn_validate_mode_override('cognition.workpool.default', 'members', '[]'::jsonb),
            public.fn_validate_mode_override(
                (SELECT class_path FROM public.catalog_nodes WHERE kind='persona' AND is_locked=false AND class_path <> 'identity.system.instance' ORDER BY class_path LIMIT 1),
                'cognitive_profile_id',
                '""'::jsonb
            ),
            public.fn_validate_mode_override(
                (SELECT class_path FROM public.catalog_nodes WHERE kind='cognitive_engine' AND enabled=true AND class_path <> 'system.default.cognitive_engine' ORDER BY class_path LIMIT 1),
                'desired_state',
                '"hibernating"'::jsonb
            ),
            public.fn_validate_mode_override('identity.persona.ident_robin', 'enabled', 'true'::jsonb)
        )::text;
        """
    )
    for err in invalid_checks[:-1]:
        assert "[1004]" in err, f"Expected [1004], got {err!r}"
    assert "[1005]" in invalid_checks[-1]


def test_holistic_modes_seeded_migrated_and_resolvers_rollback_clean():
    # Starter holistic modes exist, legacy modes cleaned, system.default.mode preserved disabled
    modes = _psql_json(
        """
        SELECT jsonb_agg(jsonb_build_object('class_path', class_path, 'enabled', enabled, 'baseline', COALESCE((data->>'is_baseline')::boolean, false)) ORDER BY class_path)
        FROM public.catalog_nodes
        WHERE kind = 'mode';
        """
    )
    by_cp = {m["class_path"]: m for m in modes}
    assert by_cp["system.default.mode"]["enabled"] is False
    assert by_cp["system.mode.cruise"]["baseline"] is True
    assert "system.mode.glide" in by_cp
    assert "system.mode.afterburner" in by_cp
    assert "system.mode.default" not in by_cp
    assert "system.mode.sleep" not in by_cp
    assert all(not (k.endswith(".mode.sleep") or k.endswith(".mode.default")) for k in by_cp)


def test_central_resolvers_and_cascade_delete_in_isolated_tx():
    sql = """
    BEGIN;
    INSERT INTO public.catalog_nodes (node_id, class_path, parent_class_path, kind, domain, tier, title, description, owner_principal_id, enabled, is_locked, input_schema, output_schema, data)
    VALUES (
        'wp_test_b4_tmp', 'cognition.workpool.test_b4_wp', 'cognition.workpool', 'workpool', 'cognition', 'system',
        'Tmp WP', 'Tmp', 'principal_operator', true, false, '{}'::jsonb, '{}'::jsonb,
        '{"pool_id":"test_b4_wp","strategy":"priority_fallback","members":["default"],"cooldown_sec":60}'::jsonb
    );
    INSERT INTO public.mode_overrides (mode_class_path, target_class_path, target_kind, field_name, override_value, updated_by)
    VALUES
        ('system.mode.afterburner', 'cognition.workpool.test_b4_wp', 'workpool', 'strategy', '"least_busy"'::jsonb, 'pytest'),
        ('system.mode.afterburner', (SELECT class_path FROM public.catalog_nodes WHERE kind='persona' AND is_locked=false AND class_path <> 'identity.system.instance' ORDER BY class_path LIMIT 1), 'persona', 'cognitive_profile_id', '"default"'::jsonb, 'pytest');
    UPDATE public.catalog_nodes
    SET data = jsonb_set(jsonb_set(data, '{value,mode}', '"afterburner"'::jsonb), '{value,expires_at}', '9999999999'::jsonb)
    WHERE class_path = 'system.mode_override';
    CREATE TEMP TABLE _tmp_res AS
    SELECT
        (SELECT row_to_json(w) FROM public.fn_resolve_effective_workpool('test_b4_wp') w) AS wp_row,
        public.fn_resolve_effective_persona((SELECT class_path FROM public.catalog_nodes WHERE kind='persona' AND is_locked=false AND class_path <> 'identity.system.instance' ORDER BY class_path LIMIT 1)) AS persona_row,
        (SELECT COUNT(*) FROM public.fn_resolve_effective_engine_states('system.mode.glide') WHERE effective_desired_state = 'unloaded') AS glide_unloaded_cnt,
        (SELECT COUNT(*) FROM public.fn_resolve_effective_engine_states('system.mode.cruise') WHERE effective_desired_state = 'loaded') AS cruise_loaded_cnt,
        public.fn_migrate_modes_v2() AS mig_again,
        public.fn_migrate_web_search_settings() AS search_mig_again;
    DELETE FROM public.catalog_nodes WHERE class_path = 'cognition.workpool.test_b4_wp';
    SELECT jsonb_build_object(
        'wp_row', (SELECT wp_row FROM _tmp_res),
        'persona_row', (SELECT persona_row FROM _tmp_res),
        'remaining_ov', (SELECT COUNT(*) FROM public.mode_overrides WHERE target_class_path = 'cognition.workpool.test_b4_wp'),
        'glide_unloaded_cnt', (SELECT glide_unloaded_cnt FROM _tmp_res),
        'cruise_loaded_cnt', (SELECT cruise_loaded_cnt FROM _tmp_res),
        'mig_status', (SELECT mig_again->>'status' FROM _tmp_res),
        'search_healed', (SELECT search_mig_again FROM _tmp_res)
    );
    ROLLBACK;
    """
    raw = _psql(sql, quiet=True)
    out = json.loads(raw)
    assert out["wp_row"]["strategy"] == "least_busy"
    assert out["wp_row"]["effective_source"] == "mode:system.mode.afterburner"
    assert out["persona_row"]["cognitive_profile_id"] == "default"
    assert out["persona_row"]["effective_source"] == "mode:system.mode.afterburner"
    assert out["remaining_ov"] == 0  # FK ON DELETE CASCADE verified
    assert out["glide_unloaded_cnt"] >= 1
    assert out["cruise_loaded_cnt"] >= 1
    assert out["mig_status"] in ("ok", "already_migrated")
    assert isinstance(out["search_healed"], dict)


# ─── 2. VllmDriver & DagEngineDriver Mode Transition Reconciler ───────────────


def test_vllm_reconcile_respects_manage_containers_and_unloads_before_loads(monkeypatch, tmp_path):
    async def _run() -> None:
        monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "false")
        drv_disabled = VllmDriver(manage_containers=False)
        res_skip = await drv_disabled.reconcile_engine_states([
            {"engine_id": "local_vllm_0", "desired_state": "unloaded"},
            {"engine_id": "local_vllm_1", "desired_state": "loaded"},
        ])
        assert res_skip["status"] == "skipped"
        assert res_skip["manage_containers"] is False
        assert len(res_skip["would_change"]) == 2

        with pytest.raises(DriverError):
            await drv_disabled.reconcile_engine_states([{"engine_id": "x", "desired_state": "invalid"}])

        monkeypatch.setenv("FLOCK_INFERENCE_MANAGE_CONTAINERS", "true")
        hyp_sock = tmp_path / "hypervisor.sock"
        hyp_sock.write_text("")
        drv = VllmDriver(hypervisor_socket_path=str(hyp_sock), manage_containers=True)
        events: list[tuple[str, str]] = []

        async def fake_resolve(eid: str) -> dict[str, Any]:
            return {"engine_id": eid, "backend": "vllm", "device_id": "GPU0", "port": 8000, "model_name": "m"}

        async def fake_ensure(*, engine_id: str) -> dict[str, Any]:
            events.append(("load", engine_id))
            return {"endpoint": "http://x:8000/v1", "container_name": f"flock_{engine_id}"}

        class _FakeHypClient:
            def __init__(self, sock: str, timeout: float = 30.0) -> None:
                pass

            async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
                events.append(("unload", str(params.get("container_id_or_name"))))
                return {"status": "ok"}

            async def close(self) -> None:
                pass

        monkeypatch.setattr(drv, "resolve_engine", fake_resolve)
        monkeypatch.setattr(drv, "ensure_worker", fake_ensure)
        with patch("substrate.inference.drivers.vllm_driver.UdsClient", _FakeHypClient):
            out = await drv.reconcile_engine_states([
                {"engine_id": "eng_load_first_in_list", "desired_state": "loaded"},
                {"engine_id": "eng_unload_second_in_list", "desired_state": "unloaded"},
            ])
        assert out["status"] == "ok"
        assert len(events) == 2
        assert events[0][0] == "unload" and events[1] == ("load", "eng_load_first_in_list")

    asyncio.run(_run())


def test_dag_engine_mode_reconciler_diffs_and_broadcasts(tmp_path):
    async def _run() -> None:
        db_sock = tmp_path / "database.sock"
        inf_sock = tmp_path / "inference.sock"
        db_sock.write_text("")
        inf_sock.write_text("")

        published_events: list[tuple[str, dict[str, Any]]] = []

        class _FakeBus:
            async def publish(self, channel: str, msg: str) -> None:
                published_events.append((channel, json.loads(msg)))

        driver = DagEngineDriver(
            db_socket_path=str(db_sock),
            inference_socket_path=str(inf_sock),
            bus_driver=_FakeBus(),
            state_url="redis://flockvsbx_ekv:6379/0",
        )
        reconcile_calls: list[Any] = []

        class _FakeUds:
            def __init__(self, path: str, timeout: float = 10.0) -> None:
                self.path = path

            async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
                if self.path == str(db_sock):
                    mode_cp = (params.get("params") or [""])[0]
                    if mode_cp == "system.mode.cruise":
                        return {"status": "ok", "data": [
                            {"engine_id": "eng0", "class_path": "cognition.engine.eng0", "effective_desired_state": "loaded"},
                            {"engine_id": "eng1", "class_path": "cognition.engine.eng1", "effective_desired_state": "loaded"},
                        ]}
                    return {"status": "ok", "data": [
                        {"engine_id": "eng0", "class_path": "cognition.engine.eng0", "effective_desired_state": "unloaded"},
                        {"engine_id": "eng1", "class_path": "cognition.engine.eng1", "effective_desired_state": "loaded"},
                    ]}
                if self.path == str(inf_sock) and method == "reconcile_engine_states":
                    reconcile_calls.append(params.get("changes"))
                    return {"status": "ok", "data": {"status": "ok", "applied": params.get("changes"), "errors": []}}
                return {"status": "ok", "data": []}

            async def close(self) -> None:
                pass

        with patch("sdk.ipc.client.UdsClient", _FakeUds):
            res = await driver._reconcile_mode_transition(
                "system.mode.cruise",
                "system.mode.glide",
                trigger="manual",
            )

        assert driver._last_reconciled_mode_cp == "system.mode.glide"
        assert len(reconcile_calls) == 1
        assert reconcile_calls[0] == [{
            "engine_id": "eng0",
            "class_path": "cognition.engine.eng0",
            "from_state": "loaded",
            "desired_state": "unloaded",
        }]
        assert res["applied"][0]["engine_id"] == "eng0"
        assert any(
            ch == "portal:events:broadcast" and ev.get("type") == "SYSTEM_MODE_RECONCILED"
            for ch, ev in published_events
        )

    asyncio.run(_run())


# ─── 3. Workpool least_busy & Shared Engine In-Flight Tracking ───────────────


def test_workpool_least_busy_ordering_and_shared_engine_inflight():
    async def _run() -> None:
        state = _FakeEkvState()
        # Two profiles share eng_busy (currently 3 active), one profile on eng_idle (0 active), tie-breaker on priority
        await state.set("cognition:engine:inflight:eng_busy", 3, ttl_sec=120)
        await state.set("cognition:engine:inflight:eng_warm", 1, ttl_sec=120)

        members = [
            {"profile_id": "p_busy_0", "engine_id": "eng_busy", "data": {"backend": "vllm", "engine_id": "eng_busy"}},
            {"profile_id": "p_warm_1", "engine_id": "eng_warm", "data": {"backend": "vllm", "engine_id": "eng_warm"}},
            {"profile_id": "p_idle_2", "engine_id": "eng_idle", "data": {"backend": "vllm", "engine_id": "eng_idle"}},
            {"profile_id": "p_idle_3", "engine_id": "eng_other_idle", "data": {"backend": "vllm", "engine_id": "eng_other_idle"}},
        ]
        ordered = await workpool_router.order_members_for_dispatch(
            "test_lb",
            "least_busy",
            members,
            state=state,
        )
        assert [m["profile_id"] for m in ordered] == ["p_idle_2", "p_idle_3", "p_warm_1", "p_busy_0"]

        # Shared engine inflight acquisition & atomic release across BOTH workpool AND direct profile dispatches
        observed_mid_dispatch: list[tuple[str, int]] = []
        prof_to_eng = {"p_busy_0": "eng_busy", "p_idle_2": "eng_idle", "direct_same_eng": "eng_idle"}

        async def fake_local_ok(prof_id: str, prompt: str, sampling_params: Any = None, *, timeout: float = 180.0) -> dict[str, Any]:
            eid = prof_to_eng[prof_id]
            observed_mid_dispatch.append((eid, await workpool_router._read_engine_inflight(state, eid)))
            return {"text": "ok", "model": prof_id}

        wp_resolved = {
            "kind": "workpool",
            "pool_id": "lb_pool",
            "strategy": "least_busy",
            "cooldown_sec": 30,
            "members": [
                {"profile_id": "p_busy_0", "engine_id": "eng_busy", "data": {"backend": "vllm", "engine_id": "eng_busy"}},
                {"profile_id": "p_idle_2", "engine_id": "eng_idle", "data": {"backend": "vllm", "engine_id": "eng_idle"}},
            ],
        }
        res_wp = await workpool_router.dispatch_via_workpool_or_profile(
            prompt="hi",
            model_profile="lb_pool",
            state=state,
            _resolved_override=wp_resolved,
            _local_caller=fake_local_ok,
        )
        assert res_wp is not None and (res_wp.get("data") or {}).get("text") == "ok"
        assert ("eng_idle", 1) in observed_mid_dispatch
        assert await workpool_router._read_engine_inflight(state, "eng_idle") == 0

        # Direct profile dispatch using same shared engine ALSO increments & decrements eng_idle
        direct_resolved = {
            "kind": "profile",
            "member": {
                "profile_id": "direct_same_eng",
                "engine_id": "eng_idle",
                "data": {"backend": "vllm", "engine_id": "eng_idle"},
            },
        }

        async def fake_local_fail(prof_id: str, prompt: str, sampling_params: Any = None, *, timeout: float = 180.0) -> dict[str, Any]:
            eid = prof_to_eng[prof_id]
            assert await workpool_router._read_engine_inflight(state, eid) == 1
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            await workpool_router.dispatch_via_workpool_or_profile(
                prompt="hi",
                model_profile="direct_same_eng",
                state=state,
                _resolved_override=direct_resolved,
                _local_caller=fake_local_fail,
            )
        # Even after exception, counter cleanly returned to 0 (key evicted)
        assert await state.get("cognition:engine:inflight:eng_idle") is None

    asyncio.run(_run())


def test_redis_state_driver_lua_decr_floor():
    class _FakeRedis:
        def __init__(self) -> None:
            self.val = 2
            self.deleted = False

        async def eval(self, script: str, numkeys: int, key: str, floor: int) -> int:
            nxt = self.val - 1
            if nxt <= int(floor):
                self.val = 0
                self.deleted = True
                return int(floor)
            self.val = nxt
            return nxt

    drv = RedisStateDriver.__new__(RedisStateDriver)
    drv._client = _FakeRedis()
    drv._prefix = "flock:"

    async def _run() -> tuple[int, int]:
        a = await drv.decr_floor("cognition:engine:inflight:e0", 0)
        b = await drv.decr_floor("cognition:engine:inflight:e0", 0)
        return a, b

    a, b = asyncio.run(_run())
    assert (a, b) == (1, 0)
    assert drv._client.deleted is True


# ─── 4. SearXNG Config, Web Search Workflows & CLI Deploy Ordering ────────────


def test_searxng_settings_web_search_workflow_and_cli_deploy():
    yml = (REPO_ROOT / "domains" / "web" / "searxng" / "settings.yml").read_text(encoding="utf-8")
    assert "startpage" not in yml
    for eng in ("duckduckgo", "bing", "mojeek", "wikipedia", "yahoo"):
        assert eng in yml

    # Verify live catalog workflows updated cleanly
    ws_data = _psql_json("SELECT data::text FROM public.catalog_nodes WHERE class_path = 'web.search';")
    ws_txt = json.dumps(ws_data)
    assert "infoboxes" in ws_txt
    assert "unresponsive_engines" in ws_txt
    assert "backend_degraded" in ws_txt

    api_data = _psql_json("SELECT data::text FROM public.catalog_nodes WHERE class_path = 'web.api.searxng';")
    assert "X-Forwarded-For" in json.dumps(api_data)

    # Verify fn_migrate_web_search_settings heals drifted settings inside rolled-back tx
    heal_res = _psql(
        """
        BEGIN;
        DELETE FROM public.mode_migration_state WHERE migration_key = 'web_search_v1_healed';
        UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '"en"'::jsonb) WHERE class_path = 'web.search_language';
        UPDATE public.catalog_nodes SET data = jsonb_set(data, '{value}', '["startpage","duckduckgo","wikipedia"]'::jsonb) WHERE class_path = 'web.searxng_engines';
        CREATE TEMP TABLE _tmp_heal AS
        SELECT public.fn_migrate_web_search_settings() AS mig_out;
        SELECT jsonb_build_object(
            'status', (SELECT mig_out->>'status' FROM _tmp_heal),
            'lang', (SELECT data->'value' FROM public.catalog_nodes WHERE class_path = 'web.search_language'),
            'engines', (SELECT data->'value' FROM public.catalog_nodes WHERE class_path = 'web.searxng_engines')
        )::text;
        ROLLBACK;
        """,
        quiet=True,
    )
    heal_json = json.loads(heal_res)
    assert heal_json["status"] == "ok"
    assert heal_json["lang"] == "en-US"
    assert "startpage" not in heal_json["engines"]
    assert heal_json["engines"] == ["duckduckgo", "bing", "mojeek", "wikipedia"]

    # CLI cleanups & reload plan checks
    assert "public.mode_migration_state" in EXCLUDED_INIT_TABLES
    sample_sql = (
        "COPY public.catalog_nodes (node_id, class_path, parent_class_path, kind, tier, owner_principal_id) FROM stdin;\n"
        "n1\tsystem.mode.cruise\tsystem.mode\tmode\tsystem\tprincipal_operator\n"
        "n2\tcognition.workpool.default\tcognition.workpool\tworkpool\tsystem\tprincipal_operator\n"
        "n3\tcognition.workpool.custom_sbx\tcognition.workpool\tworkpool\tsystem\tprincipal_operator\n\\.\n"
        "COPY public.catalog_edges (source_class_path, target_class_path, rel_type) FROM stdin;\n"
        "system.mode\tsystem.mode.cruise\tcontains\n\\.\n"
        "COPY public.mode_overrides (override_id, mode_class_path, target_class_path) FROM stdin;\n"
        "1\tsystem.mode.cruise\tcognition.workpool.default\n"
        "2\tsystem.mode.cruise\tcognition.workpool.custom_sbx\n\\.\n"
    )
    cleaned, stats = clean_init_sql_text(sample_sql)
    assert "cognition.workpool.default" in cleaned
    assert "custom_sbx" not in cleaned
    assert stats["nodes_kept"] == 2 and stats["nodes_dropped"] == 1

    # SearXNG change + edge_gateway change must NOT shadow each other
    reload_plan = _compute_reload_plan(
        [
            "sdk/edge_gateway.py",
            "domains/web/searxng/settings.yml",
        ],
        set(),
        "flockvsbx",
    )
    launches = reload_plan["launch_workflows"]
    assert {"workflow": "web.searxng.launch", "context": {"force": True}} in launches
    assert any(l["workflow"] != "web.searxng.launch" for l in launches)

    # cmd_deploy invokes fn_migrate_modes_v2 and fn_migrate_web_search_settings strictly AFTER import_bundle
    deploy_src = (REPO_ROOT / "cli" / "release_deploy.py").read_text(encoding="utf-8")
    imp_idx = deploy_src.index("system.package.import_bundle")
    mig_idx = deploy_src.index("SELECT public.fn_migrate_modes_v2();", imp_idx)
    web_idx = deploy_src.index("SELECT public.fn_migrate_web_search_settings();", mig_idx)
    assert web_idx > mig_idx > imp_idx
    assert '"web.searxng.launch"' in deploy_src and '{"force": True}' in deploy_src
