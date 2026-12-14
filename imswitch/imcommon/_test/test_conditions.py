"""The one condition that smart pipeline gates read (and workflow steps will)."""

import numpy as np
import pytest

from imswitch.imcommon.model.conditions import CONDITION_PARAMS, evaluate_condition, normalise_condition
from imswitch.imcommon.model.smartpipeline import Event, Gate, Points, Value
from imswitch.imcommon.model.workflow.steps import WorkflowError


def test_the_module_imports_first_in_a_fresh_interpreter():
    """It is read by the smart pipeline package and reads that package's value
    readers: importing it before anything else must not be a circular import."""
    import subprocess
    import sys

    code = ("from imswitch.imcommon.model.conditions import evaluate_condition; "
            "assert evaluate_condition(3.0, {'min': 1.0})[0]")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_points_pass_when_there_are_at_least_min_count_of_them():
    none, two = Points(np.zeros((0, 2))), Points([[1.0, 2.0], [3.0, 4.0]])
    assert evaluate_condition(two) == (True, "2 point(s), need 1")
    assert evaluate_condition(none) == (False, "0 point(s), need 1")
    assert evaluate_condition(two, {"min_count": 3})[0] is False
    assert evaluate_condition(none, {"min_count": 0})[0] is True


def test_a_value_passes_within_its_bounds_and_an_open_end_is_no_bound():
    assert evaluate_condition(Value(5.0), {"min": 1.0, "max": 10.0}) == (True, "5 in [1.0, 10.0]")
    assert evaluate_condition(Value(5.0), {"min": 6.0})[0] is False
    assert evaluate_condition(Value(5.0), {"max": 4.0})[0] is False
    assert evaluate_condition(Value(5.0), {})[0] is True
    assert evaluate_condition(5.0, {"min": 5.0, "max": 5.0})[0] is True   # a bare number, ends included


def test_an_event_passes_when_it_fired_and_anything_else_when_it_is_there():
    assert evaluate_condition(Event(True)) == (True, "fired")
    assert evaluate_condition(Event(False)) == (False, "not fired")
    assert evaluate_condition(object())[0] is True
    assert evaluate_condition(None)[0] is False


def test_invert_turns_the_answer_round_and_says_so():
    assert evaluate_condition(Event(False), {"invert": True}) == (True, "inverted: not fired")
    assert evaluate_condition(Value(5.0), {"min": 1.0, "invert": True})[0] is False


def test_normalise_puts_the_keys_in_their_types_and_leaves_the_rest():
    params = {"min": "1", "max": 2, "min_count": -3, "invert": 1, "seconds": "x"}
    assert normalise_condition(params) is params
    assert params == {"min": 1.0, "max": 2.0, "min_count": 0, "invert": True, "seconds": "x"}
    assert set(CONDITION_PARAMS) == {"min", "max", "min_count", "invert"}


def test_a_bound_that_is_not_a_number_is_refused_with_the_owner_named():
    with pytest.raises(ValueError, match="g: min must be a number"):
        normalise_condition({"min": "bright"}, owner="g")
    with pytest.raises(WorkflowError, match="g: max must be a number"):
        Gate("g", "condition", {"max": "dim"}, inputs=["x"])


def test_the_gate_keeps_its_condition_in_the_shared_form():
    gate = Gate("g", "condition", {"min": "2", "invert": 0}, inputs=["x"])
    assert gate.params == {"min": 2.0, "invert": False}
