# SPDX-License-Identifier: Apache-2.0
"""
Tests for Workflow Storage Hierarchy, Path Standardization, and Asynchronous Task Dispatch.
Verifies FLOCK-SPEC-V-A §A.0.5 & Architecture Directives:
  - Resolution Hierarchy:
      Priority 1: PostgreSQL `workflows` table (canonical system of record)
      Priority 2: `/data/workflows/{target}.json` (untracked local runtime overrides)
      Priority 3: `substrate/workflow/workflows/{target}.json` (git-tracked system defaults)
  - Eradication of `.flock/` from repo, filesystem, and search paths
  - Asynchronous non-blocking dispatch for background tasks (`autonomous_task`, `allowed_surfaces` containing `cron`/`system`, `background=True`)
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from sdk.exceptions import InvalidParamsError
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


REPO_ROOT = Path(__file__).resolve().parent.parent
SYSTEM_WORKFLOWS_DIR = REPO_ROOT / "substrate" / "workflow" / "workflows"
UNTRACKED_WORKFLOWS_DIR = REPO_ROOT / "data" / "workflows"


@pytest.fixture(autouse=True)
def ensure_directories(monkeypatch):
    """Ensure runtime and system workflow directories and state URL exist."""
    monkeypatch.setenv("FLOCK_STATE_URL", os.environ.get("FLOCK_STATE_URL") or "redis://flockvsbx_ekv:6379/0")
    monkeypatch.setenv("FLOCK_INSTANCE", os.environ.get("FLOCK_INSTANCE") or "flockvsbx")
    SYSTEM_WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    UNTRACKED_WORKFLOWS_DIR.mkdir(parents=True, exist_ok=True)
    yield


def _make_mock_workflow_db(defs: dict[str, dict]) -> AsyncMock:
    """Builds a minimal AsyncMock DB resolving definitions via get_entity."""
    mock_db = AsyncMock()
    mock_db.query_one = AsyncMock(return_value=None)
    mock_db.query = AsyncMock(return_value=[])
    mock_db.get_entity = AsyncMock(side_effect=lambda _st, _si, key: defs.get(key))
    mock_db.put_entity = AsyncMock(return_value=True)
    return mock_db


@pytest.mark.asyncio
async def test_priority_1_postgresql_overrides_filesystem(tmp_path):
    """
    Priority 1 Test:
    When a workflow exists in PostgreSQL `workflows` table, it MUST take precedence
    over conflicting definitions in /data/workflows/ and substrate/workflow/workflows/.
    """
    wf_tag = "test_priority_conflict_wf"
    
    # 1. System default file in substrate/workflow/workflows/
    sys_file = SYSTEM_WORKFLOWS_DIR / f"{wf_tag}.json"
    sys_file.write_text(json.dumps({
        "workflow_id": f"wf_{wf_tag}_sys",
        "tag": wf_tag,
        "name": "System Default Version",
        "steps": [{"id": "s_sys", "type": "transform", "template": "System"}]
    }), encoding="utf-8")

    # 2. Untracked runtime file in data/workflows/
    untracked_file = UNTRACKED_WORKFLOWS_DIR / f"{wf_tag}.json"
    untracked_file.write_text(json.dumps({
        "workflow_id": f"wf_{wf_tag}_untracked",
        "tag": wf_tag,
        "name": "Untracked Runtime Version",
        "steps": [{"id": "s_untracked", "type": "transform", "template": "Untracked"}]
    }), encoding="utf-8")

    try:
        # 3. PostgreSQL database mock returning database record
        mock_db = AsyncMock()
        mock_db.query_one = AsyncMock(return_value={
            "workflow_id": f"wf_{wf_tag}_db",
            "tag": wf_tag,
            "name": "PostgreSQL Canonical Version",
            "description": "Database system of record",
            "steps_json": [{"id": "s_db", "type": "transform", "template": "Postgres"}],
            "allowed_surfaces": ["uds", "http"],
            "default_role": "member",
            "render_mode": "standard"
        })

        driver = DagEngineDriver(db=mock_db, db_socket_path="/tmp/non_existent.sock")
        wf = await driver._load_workflow_definition(wf_tag)

        # Assert Priority 1: Postgres won over both filesystem layers
        assert wf["name"] == "PostgreSQL Canonical Version"
        assert wf["workflow_id"] == f"wf_{wf_tag}_db"
        assert wf["steps"][0]["id"] == "s_db"
        assert wf["steps_json"][0]["id"] == "s_db"
        mock_db.query_one.assert_awaited_once()

    finally:
        if sys_file.exists():
            sys_file.unlink()
        if untracked_file.exists():
            untracked_file.unlink()


@pytest.mark.asyncio
async def test_priority_2_untracked_runtime_overrides_git_tracked(tmp_path):
    """
    Priority 2 Test:
    When a workflow is absent from PostgreSQL, /data/workflows/ (or data/workflows/)
    MUST override substrate/workflow/workflows/.
    """
    wf_tag = "test_priority_untracked_wf"

    # 1. System default file in substrate/workflow/workflows/
    sys_file = SYSTEM_WORKFLOWS_DIR / f"{wf_tag}.json"
    sys_file.write_text(json.dumps({
        "workflow_id": f"wf_{wf_tag}_sys",
        "tag": wf_tag,
        "name": "System Git Tracked Default",
        "steps": [{"id": "s_sys", "type": "transform", "template": "System"}]
    }), encoding="utf-8")

    # 2. Untracked file in data/workflows/
    untracked_file = UNTRACKED_WORKFLOWS_DIR / f"{wf_tag}.json"
    untracked_file.write_text(json.dumps({
        "workflow_id": f"wf_{wf_tag}_runtime",
        "tag": wf_tag,
        "name": "Untracked Runtime Override",
        "steps": [{"id": "s_runtime", "type": "transform", "template": "Runtime Override"}]
    }), encoding="utf-8")

    try:
        # Mock DB returns None (not in DB)
        mock_db = AsyncMock()
        mock_db.query_one = AsyncMock(return_value=None)
        mock_db.query = AsyncMock(return_value=[])

        driver = DagEngineDriver(db=mock_db, db_socket_path="/tmp/non_existent.sock")
        wf = await driver._load_workflow_definition(wf_tag)

        # Assert Priority 2: Untracked won over git-tracked system default
        assert wf["name"] == "Untracked Runtime Override"
        assert wf["workflow_id"] == f"wf_{wf_tag}_runtime"
        assert wf["steps"][0]["id"] == "s_runtime"

    finally:
        if sys_file.exists():
            sys_file.unlink()
        if untracked_file.exists():
            untracked_file.unlink()


@pytest.mark.asyncio
async def test_priority_3_git_tracked_system_defaults():
    """
    Priority 3 Test:
    When absent from PostgreSQL and absent from data/workflows/,
    it resolves correctly from substrate/workflow/workflows/.
    """
    mock_db = AsyncMock()
    mock_db.query_one = AsyncMock(return_value=None)
    mock_db.query = AsyncMock(return_value=[])

    driver = DagEngineDriver(db=mock_db, db_socket_path="/tmp/non_existent.sock")

    # Load canonical cognitive_baseline from substrate/workflow/workflows/
    wf = await driver._load_workflow_definition("cognitive_baseline")
    assert wf["tag"] == "cognitive_baseline"
    assert wf["name"] == "Cognitive Baseline Workflow"
    assert isinstance(wf["steps"], list)
    assert len(wf["steps"]) > 0

    # Load canonical sanctuary_turn from substrate/workflow/workflows/
    wf_sanctuary = await driver._load_workflow_definition("sanctuary_turn")
    assert wf_sanctuary["tag"] == "sanctuary_turn"
    assert "Sanctuary" in wf_sanctuary["name"]


@pytest.mark.asyncio
async def test_workflow_not_found_raises_value_error():
    """
    Verify that querying a non-existent workflow raises ValueError with descriptive message.
    """
    mock_db = AsyncMock()
    mock_db.query_one = AsyncMock(return_value=None)
    mock_db.query = AsyncMock(return_value=[])

    driver = DagEngineDriver(db=mock_db, db_socket_path="/tmp/non_existent.sock")

    with pytest.raises(ValueError, match="not found in database or filesystem registries"):
        await driver._load_workflow_definition("completely_absent_wf_xyz")


def test_flock_directory_eradicated():
    """
    Audit Invariant:
    Verify that the `.flock/` directory is completely eliminated from:
      1. Working tree filesystem
      2. Git tracked index
      3. Python source files search paths
    """
    # 1. Filesystem check
    flock_dir = REPO_ROOT / ".flock"
    assert not flock_dir.exists(), f"Found forbidden .flock directory at {flock_dir}"

    # 2. Git index check
    git_res = subprocess.run(
        ["git", "ls-files", ".flock"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert git_res.stdout.strip() == "", f"Found tracked files in .flock: {git_res.stdout}"

    # 3. Source search paths check in dag_engine_driver.py
    driver_file = REPO_ROOT / "substrate" / "workflow" / "drivers" / "dag_engine_driver.py"
    driver_source = driver_file.read_text(encoding="utf-8")
    assert ".flock" not in driver_source, "dag_engine_driver.py must not contain references to .flock"


@pytest.mark.asyncio
async def test_async_non_blocking_task_dispatch_autonomous_task():
    """
    Verify that triggering 'autonomous_task' returns IMMEDIATELY with status 'running'
    and non-blocking execution via asyncio.create_task.
    """
    dag = {
        "workflow_id": "wf_autonomous_task",
        "tag": "autonomous_task",
        "render_mode": "status_card",
        "allowed_surfaces": ["uds", "cron"],
        "steps": [
            {
                "id": "step_bg_operation",
                "type": "transform",
                "template": "Background Operation Result: {{ run.context.query }}"
            }
        ]
    }
    mock_db = _make_mock_workflow_db({"autonomous_task": dag})
    # Serve via query_one so Priority 1 DB lookup overrides repo workflows/autonomous_task.json
    mock_db.query_one = AsyncMock(return_value={
        "workflow_id": "wf_autonomous_task",
        "class_path": "cognition.autonomous_task",
        "tag": "autonomous_task",
        "steps_json": dag["steps"],
        "allowed_surfaces": ["uds", "cron"],
        "render_mode": "status_card",
        "default_role": "member",
    })
    driver = DagEngineDriver(
        db=mock_db,
        db_socket_path="/tmp/non_existent.sock",
    )

    try:
        # Trigger run without awaiting step completion
        result = await driver.trigger_run(
            "autonomous_task",
            context={"query": "Deep Diagnostics"},
            caller="uds",
        )

        # Invariant: Calling turn receives immediate confirmation
        assert isinstance(result, dict)
        assert result["status"] == "running"
        assert "run_id" in result
        run_id = result["run_id"]
        assert run_id.startswith("run_")

        # Background task should complete asynchronously
        completed = False
        for _ in range(30):
            await asyncio.sleep(0.02)
            st = await driver.get_run_status(run_id)
            if st and st.get("status") == "completed":
                completed = True
                break

        assert completed, f"Background task {run_id} failed to complete asynchronously"
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_async_dispatch_on_system_cron_surfaces_or_background_flag():
    """
    Verify that workflows with 'cron' in allowed_surfaces,
    background=True on definition, or invoked with background=True dispatch asynchronously.
    """
    dag_cron = {
        "workflow_id": "wf_cron_maintenance",
        "tag": "cron_maintenance",
        "allowed_surfaces": ["cron"],
        "steps": [{"id": "s1", "type": "transform", "template": "Cron Done"}]
    }
    dag_boot = {
        "workflow_id": "wf_sys_cleanup",
        "tag": "sys_cleanup",
        "allowed_surfaces": ["boot"],
        "background": True,
        "steps": [{"id": "s1", "type": "transform", "template": "Boot BG Done"}]
    }
    dag_explicit = {
        "workflow_id": "wf_explicit_bg",
        "tag": "explicit_bg",
        "allowed_surfaces": ["uds"],
        "steps": [{"id": "s1", "type": "transform", "template": "Explicit Done"}]
    }

    driver = DagEngineDriver(
        db=_make_mock_workflow_db({
            "cron_maintenance": dag_cron,
            "sys_cleanup": dag_boot,
            "explicit_bg": dag_explicit,
        }),
        db_socket_path="/tmp/non_existent.sock",
    )

    try:
        # 1. Surface with 'cron'
        res_cron = await driver.trigger_run("cron_maintenance", context={}, caller="cron")
        assert res_cron["status"] == "running"

        # 2. Boot definition with background=True
        res_sys = await driver.trigger_run("sys_cleanup", context={}, caller="boot")
        assert res_sys["status"] == "running"

        # 3. Caller explicit background=True
        res_explicit = await driver.trigger_run(
            "explicit_bg",
            context={},
            caller="uds",
            background=True,
        )
        assert res_explicit["status"] == "running"
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_trigger_run_argument_normalization():
    """
    Verify that trigger_run accepts workflow target via multiple alias parameters:
      - tag_or_id
      - workflow_name
      - tag
      - workflow_id
    """
    test_dag = {
        "workflow_id": "wf_norm_target",
        "tag": "norm_target",
        "allowed_surfaces": ["uds"],
        "steps": [{"id": "s1", "type": "transform", "template": "Hello Normalization"}]
    }
    driver = DagEngineDriver(
        db=_make_mock_workflow_db({
            "norm_target": test_dag,
            "wf_norm_target": test_dag,
        }),
        db_socket_path="/tmp/non_existent.sock",
    )

    try:
        # 1. Positional tag_or_id
        r1 = await driver.trigger_run("norm_target", context={}, caller="uds")
        assert r1["status"] == "completed"

        # 2. Keyword workflow_name
        r2 = await driver.trigger_run(workflow_name="norm_target", context={}, caller="uds")
        assert r2["status"] == "completed"

        # 3. Keyword tag
        r3 = await driver.trigger_run(tag="norm_target", context={}, caller="uds")
        assert r3["status"] == "completed"

        # 4. Keyword workflow_id
        r4 = await driver.trigger_run(workflow_id="wf_norm_target", context={}, caller="uds")
        assert r4["status"] == "completed"

        # 5. Missing all target aliases
        with pytest.raises(InvalidParamsError, match="Missing target workflow identifier"):
            await driver.trigger_run()
    finally:
        await driver.close()
