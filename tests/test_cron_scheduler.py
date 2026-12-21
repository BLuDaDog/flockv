# SPDX-License-Identifier: Apache-2.0
"""Unit tests for 5-field cron evaluator and zero-default DagEngineDriver._run_cron_tick."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from substrate.workflow.drivers.cron_eval import CronExpressionError, cron_matches, parse_cron_expression
from substrate.workflow.drivers.dag_engine_driver import DagEngineDriver


def test_cron_eval_valid_expressions():
    # Every minute
    assert cron_matches("* * * * *", datetime(2026, 11, 19, 8, 17, tzinfo=timezone.utc))

    # */5 step
    assert cron_matches("*/5 * * * *", datetime(2026, 11, 19, 8, 0, tzinfo=timezone.utc))
    assert cron_matches("*/5 * * * *", datetime(2026, 11, 19, 8, 15, tzinfo=timezone.utc))
    assert not cron_matches("*/5 * * * *", datetime(2026, 11, 19, 8, 16, tzinfo=timezone.utc))

    # Ranges and stepped ranges
    assert cron_matches("10-30/5 1-5 * * *", datetime(2026, 11, 19, 3, 25, tzinfo=timezone.utc))
    assert not cron_matches("10-30/5 1-5 * * *", datetime(2026, 11, 19, 3, 26, tzinfo=timezone.utc))
    assert not cron_matches("10-30/5 1-5 * * *", datetime(2026, 11, 19, 6, 25, tzinfo=timezone.utc))

    # Comma lists
    assert cron_matches("0,15,30,45 * * * *", datetime(2026, 11, 19, 12, 30, tzinfo=timezone.utc))
    assert not cron_matches("0,15,30,45 * * * *", datetime(2026, 11, 19, 12, 31, tzinfo=timezone.utc))

    # Sunday: 0 and 7 normalized to 0; 2026-11-22 is a Sunday
    sunday = datetime(2026, 11, 22, 9, 0, tzinfo=timezone.utc)
    monday = datetime(2026, 11, 23, 9, 0, tzinfo=timezone.utc)
    assert cron_matches("0 9 * * 0", sunday)
    assert cron_matches("0 9 * * 7", sunday)
    assert cron_matches("0 9 * * 5-7", sunday)
    assert not cron_matches("0 9 * * 0", monday)

    # POSIX DOM/DOW OR semantics when BOTH dom and dow are non-wildcard:
    # 2026-11-19 is Thursday (dow=4, dom=19).
    thursday_19 = datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc)
    assert cron_matches("0 10 15 * 4", thursday_19)  # matches dow=4
    assert cron_matches("0 10 19 * 0", thursday_19)  # matches dom=19
    assert not cron_matches("0 10 15 * 0", thursday_19)  # matches neither


@pytest.mark.parametrize(
    "bad_expr",
    [
        "",
        "   ",
        "* * * *",
        "* * * * * *",
        "*/0 * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * 32 * *",
        "* * * 13 *",
        "* * * * 8",
        "20-10 * * * *",
        "bad * * * *",
        "1,,2 * * * *",
    ],
)
def test_cron_eval_rejects_empty_and_invalid(bad_expr):
    with pytest.raises(CronExpressionError):
        parse_cron_expression(bad_expr)


@pytest.mark.asyncio
async def test_dag_engine_run_cron_tick_enforces_schedule_and_zero_default(monkeypatch, caplog):
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:6379/0")
    driver = DagEngineDriver()
    driver.trigger_run = AsyncMock(return_value={"run_id": "r_1", "status": "completed"})

    rows = [
        {"node_id": "wf_every_5", "class_path": "system.substrate.sync_manifests", "tag": "sync_manifests", "cron_expression": "*/5 * * * *"},
        {"node_id": "wf_every_1", "class_path": "room.context.decay", "tag": "decay", "cron_expression": "*/1 * * * *"},
        {"node_id": "wf_empty", "class_path": "test.empty.cron", "tag": "empty", "cron_expression": ""},
        {"node_id": "wf_invalid", "class_path": "test.bad.cron", "tag": "bad", "cron_expression": "99 * * * *"},
    ]

    mock_client = MagicMock()
    mock_client.call = AsyncMock(return_value={"data": rows})
    mock_client.close = AsyncMock()

    with patch("sdk.ipc.client.UdsClient", return_value=mock_client):
        with caplog.at_level("WARNING"):
            # Tick 1: 08:05:00Z matches both */5 and */1; empty & invalid skipped
            t1 = await driver._run_cron_tick(now=datetime(2026, 11, 19, 8, 5, 0, tzinfo=timezone.utc))
            assert t1 == ["system.substrate.sync_manifests", "room.context.decay"]
            assert driver.trigger_run.await_count == 2

            # Tick 2: same minute 08:05:30Z -> deduplicated, nothing re-fires
            t2 = await driver._run_cron_tick(now=datetime(2026, 11, 19, 8, 5, 30, tzinfo=timezone.utc))
            assert t2 == []
            assert driver.trigger_run.await_count == 2

            # Tick 3: 08:06:00Z -> only */1 matches, */5 skipped
            t3 = await driver._run_cron_tick(now=datetime(2026, 11, 19, 8, 6, 0, tzinfo=timezone.utc))
            assert t3 == ["room.context.decay"]
            assert driver.trigger_run.await_count == 3

            # Empty and invalid expressions logged warnings cleanly (once each, no spam)
            warns = [r.message for r in caplog.records if "test.empty.cron" in r.message or "test.bad.cron" in r.message]
            assert len(warns) == 2, f"Expected 2 zero-default cron warnings, got: {warns}"
