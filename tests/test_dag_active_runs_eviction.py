import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


def _make_driver() -> DagEngineDriver:
    driver = DagEngineDriver(
        db_socket_path="/tmp/nonexistent_test_db.sock",
        inference_socket_path="/tmp/nonexistent_test_inf.sock",
        hypervisor_socket_path="/tmp/nonexistent_test_hyp.sock",
    )
    driver._persist_run_transition = AsyncMock()
    driver._resolve_principal = AsyncMock(return_value={
        "principal_id": "principal_operator",
        "role": "admin",
        "capabilities": ["*"],
    })
    driver._authorize_workflow_trigger = MagicMock(return_value=None)
    return driver


@pytest.mark.asyncio
async def test_loop_children_evicted_and_pre_loop_steps_not_duplicated():
    driver = _make_driver()
    big_blob = "X" * 200_000  # 200 KB pre-loop payload
    dag_def = {
        "workflow_id": "wf_loop_test",
        "tag": "loop_test",
        "class_path": "system.test.loop_evict",
        "domain": "system",
        "tier": "primitive",
        "is_locked": True,
        "allowed_surfaces": ["cron", "uds"],
        "steps": [
            {
                "id": "big_pre_step",
                "type": "transform",
                "params": {"mapping": {"blob": "{{ run.context.blob }}"}},
            },
            {
                "id": "iter_items",
                "type": "loop",
                "depends_on": ["big_pre_step"],
                "items": "{{ run.context.items }}",
                "item_var": "x",
                "steps": [
                    {
                        "id": "echo",
                        "type": "transform",
                        "params": {"mapping": {"val": "{{ x }}:{{ steps.big_pre_step.output.blob | length }}"}},
                    }
                ],
            },
        ],
    }
    driver._resolve_dag = AsyncMock(return_value=dag_def)

    res = await driver.trigger_run(
        tag_or_id="system.test.loop_evict",
        context={"blob": big_blob, "items": list(range(50))},
        caller="uds",
        principal_id="principal_operator",
        sync=True,
    )
    assert res["status"] == "completed"
    assert not any("_loop_" in k for k in driver._active_runs)
    loop_out = res["output"]["steps"]["iter_items"]["output"]
    assert len(loop_out) == 50
    assert loop_out[0]["echo"]["output"]["val"] == "0:200000"
    assert "big_pre_step" not in loop_out[0]

    # Detached cron run must evict itself immediately upon completion
    det = await driver.trigger_run(
        tag_or_id="system.test.loop_evict",
        context={"blob": "small", "items": [1, 2, 3]},
        caller="cron",
        principal_id="principal_operator",
        background=True,
    )
    for _ in range(50):
        if det["run_id"] not in driver._active_runs:
            break
        await asyncio.sleep(0.02)
    assert det["run_id"] not in driver._active_runs
    assert not any("_loop_" in k for k in driver._active_runs)


@pytest.mark.asyncio
async def test_terminal_ring_is_bounded_and_preserves_hitl_runs():
    driver = _make_driver()
    driver._active_runs["run_waiting"] = {
        "run_id": "run_waiting",
        "status": "awaiting_approval",
        "context": {},
    }
    driver._active_runs["run_running"] = {
        "run_id": "run_running",
        "status": "running",
        "context": {},
    }
    now = time.time()
    for i in range(40):
        rid = f"run_done_{i}"
        driver._active_runs[rid] = {
            "run_id": rid,
            "status": "completed",
            "_finished_at": now - (40 - i),
            "_graph": object(),
            "context": {},
        }

    removed = driver._prune_terminal_runs(keep_run_id="run_done_39")
    assert removed == 40 - driver._MAX_RETAINED_TERMINAL_RUNS
    assert "run_waiting" in driver._active_runs
    assert "run_running" in driver._active_runs
    assert "run_done_39" in driver._active_runs
    assert "run_done_0" not in driver._active_runs
    assert "_graph" not in driver._active_runs["run_done_39"]

    for rid, st in driver._active_runs.items():
        if st.get("status") == "completed":
            st["_finished_at"] = now - (driver._TERMINAL_RUN_TTL_SEC + 5.0)
    driver._prune_terminal_runs()
    assert set(driver._active_runs.keys()) == {"run_waiting", "run_running"}


def test_strip_nul_chars_removes_embedded_nuls_recursively():
    payload = {
        "ok": "clean",
        "bad\x00key": "hello\x00world",
        "nested": [{"text": "a\x00b"}, ("c\x00d", 42)],
    }
    cleaned = DagEngineDriver._strip_nul_chars(payload)
    assert cleaned == {
        "ok": "clean",
        "badkey": "helloworld",
        "nested": [{"text": "ab"}, ["cd", 42]],
    }
