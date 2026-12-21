# SPDX-License-Identifier: Apache-2.0
"""Unit tests for StepStringOutput in dag_engine_driver."""

import copy
import pickle
import pytest

from substrate.workflow.drivers.dag_engine_driver import StepStringOutput, DagEngineDriver


def test_step_string_output_basic():
    s = StepStringOutput("test_value")
    assert isinstance(s, str)
    assert s == "test_value"
    assert len(s) == 10
    assert s.upper() == "TEST_VALUE"
    with pytest.raises(AttributeError):
        _ = s.nonexistent_attribute


def test_step_string_output_with_parent():
    parent_dict = {"status": "completed", "code": 200, "extra": {"nested": "val"}}
    s = StepStringOutput("main_result", parent_dict)
    assert isinstance(s, str)
    assert s == "main_result"
    assert s.status == "completed"
    assert s.code == 200
    assert s["code"] == 200
    assert s.extra == {"nested": "val"}

    with pytest.raises(AttributeError):
        _ = s.unknown_key


def test_step_string_output_deepcopy():
    parent_dict = {"container_id": "abc12345", "exit_code": 0}
    s = StepStringOutput("success", parent_dict)
    
    cloned = copy.deepcopy(s)
    assert isinstance(cloned, StepStringOutput)
    assert cloned == "success"
    assert cloned.container_id == "abc12345"
    assert cloned.exit_code == 0
    assert cloned["container_id"] == "abc12345"

    # Mutating original parent does not affect cloned
    parent_dict["container_id"] = "modified"
    assert cloned.container_id == "abc12345"


def test_step_string_output_pickle():
    parent_dict = {"ip": "127.0.0.1", "port": 26900}
    s = StepStringOutput("running", parent_dict)

    data = pickle.dumps(s)
    loaded = pickle.loads(data)
    assert isinstance(loaded, StepStringOutput)
    assert loaded == "running"
    assert loaded.ip == "127.0.0.1"
    assert loaded.port == 26900


def test_step_string_output_condition_evaluation():
    driver = DagEngineDriver(state_url="redis://localhost:6379/0")
    parent = {"status": "ready", "container_name": "game_container_1"}
    step_output = StepStringOutput("container_id_xyz", parent)
    parent["output"] = step_output

    context = {
        "steps": {
            "spawn_box": parent
        }
    }

    # Evaluate condition where steps.spawn_box.output is accessed
    cond1 = "steps.spawn_box.output == 'container_id_xyz'"
    assert driver._evaluate_condition(cond1, context) is True

    cond2 = "steps.spawn_box.output.container_name == 'game_container_1'"
    assert driver._evaluate_condition(cond2, context) is True

    cond3 = "steps.spawn_box.output.status == 'ready' and steps.spawn_box.output == 'container_id_xyz'"
    assert driver._evaluate_condition(cond3, context) is True

    cond_false = "steps.spawn_box.output.status == 'failed'"
    assert driver._evaluate_condition(cond_false, context) is False
