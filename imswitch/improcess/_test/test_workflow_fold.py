"""The ``fold`` step: a loop whose indices hand a value to the next.

A fold runs its body once per index of an axis, strictly in order, as a map
does, and stacks ``output`` the way a map stacks it. The body also reads
``$carry``: at the first index ``carry.init`` (``$item``, the first slice, or
an earlier step's result), afterwards what ``carry.next`` made at the index
before. The last carried value is the fold's second port, ``carry``.

Covered here: every ``init`` form and the first-index rule; carried images,
labels, points and values; kind and shape refused before or during the run
with a message that says what to change; the order; the stack equal to a
map's; the carry port; cancel and progress; the provenance node, the graph
through HDF5 and OME-TIFF and a bit-for-bit replay; the rules shared with
map (bypass, controls, Save in a body, a file-reading reconstructor); reading
a bypassed step, ``carry.init`` included; auto-indexing in the body; the
nesting rule; the editor; the command line; the three snippets in the
guide; the drift example.
"""

import os
import re
from pathlib import Path

import h5py
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess._test.test_auto_indexing import PlaneSum  # noqa: E402
from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.points_result import PointsResult  # noqa: E402
from imswitch.improcess.model.provenance import graph_of, output_node, validate_graph  # noqa: E402
from imswitch.improcess.model.provenance_io import read_provenance  # noqa: E402
from imswitch.improcess.model.value_result import ValueResult  # noqa: E402
from imswitch.improcess.processors.base import Processor  # noqa: E402
from imswitch.improcess.workflows import (  # noqa: E402
    Control,
    Fold,
    Map,
    Process,
    Reconstruct,
    RunError,
    Save,
    Source,
    Workflow,
    WorkflowError,
    bootstrap_registry,
    prepare_run,
    run,
    validate,
    workflow_from_file,
)
from imswitch.improcess.workflows.replay import ReplayError  # noqa: E402
from imswitch.improcess.workflows.steps import step_from_dict  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "docs" / "improcess-workflows.rst"

#: carry_t = 2 * carry_(t-1) + item_t: a result that depends on the order.
RUNNING = "out = make_result(data + 2.0 * inputs[1], axes=axes)\n"
DOUBLE = "out = make_result(data * 2.0, axes=axes)\n"
PASS = "out = make_result(data, axes=axes)\n"


class Accumulate(Processor):
    """A running total as a value: the carried total plus this slice's mean."""

    name = "Accumulate"
    id = "test-accumulate"
    kinds = ("image", "value")
    output_kind = "value"
    min_inputs = 2
    max_inputs = 2

    @classmethod
    def default_params(cls):
        return {}

    def make_param_widget(self, parent):
        return None

    @property
    def applies_to(self):
        return lambda result: True

    def apply(self, result, params):
        item, total = params["results"]
        return ValueResult("total", float(total.value) + float(np.mean(item.data)))


class Trail(Processor):
    """A growing point list: the carried points plus this slice's brightest pixel."""

    name = "Trail"
    id = "test-trail"
    kinds = ("image", "points")
    output_kind = "points"
    min_inputs = 2
    max_inputs = 2

    @classmethod
    def default_params(cls):
        return {}

    def make_param_widget(self, parent):
        return None

    @property
    def applies_to(self):
        return lambda result: True

    def apply(self, result, params):
        item, trail = params["results"]
        peak = np.unravel_index(int(np.argmax(item.data)), np.shape(item.data))
        return PointsResult("trail", np.vstack([np.asarray(trail.data), [peak]]), frame=trail.frame)


class Opaque(Processor):
    """Records a parameter it says it cannot write down losslessly."""

    name = "Opaque"
    id = "test-fold-opaque"
    kinds = ("image",)

    @classmethod
    def default_params(cls):
        return {"factor": 1.0}

    def make_param_widget(self, parent):
        return None

    @property
    def applies_to(self):
        return lambda result: True

    def encode_params(self, params):
        return {"factor": params.get("factor", 1.0)}, ["test: this setting is not recorded losslessly"]

    def apply(self, result, params):
        return ArrayProcessingResult(f"{result.name}*", np.asarray(result.data) * params["factor"],
                                     list(result.axis_labels))


@pytest.fixture(scope="module")
def registry():
    registry = bootstrap_registry(user_plugins=False)
    for plugin in (Accumulate(), Trail(), Opaque(), PlaneSum()):
        registry.register_processor(plugin)
    return registry


def _stack(path, data, axes="TYX"):
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=np.asarray(data, dtype=np.float32))
        dataset.attrs["axes"] = axes
    return path


@pytest.fixture
def stack(tmp_path):
    data = np.random.default_rng(3).random((4, 3, 5)).astype(np.float32) * 10
    return _stack(tmp_path / "stack.h5", data), data


def head(path):
    return [Source("raw", path=str(path)), Reconstruct("view", "view-only", inputs=["raw"])]


def body(code=RUNNING, inputs=("$item", "$carry"), step_id="acc"):
    return [{"step": "process", "id": step_id, "processor": "python", "params": {"code": code},
             "inputs": list(inputs)}]


def fold(init="$item", nxt="acc", code=RUNNING, inputs=("$item", "$carry"), **extra):
    return Fold("acc_t", "view", "T", body=body(code, inputs), carry={"init": init, "next": nxt}, **extra)


def running(data, first):
    """What RUNNING folds to, index by index, from ``first``."""
    carry, out = first, []
    for item in data:
        carry = item + 2.0 * carry
        out.append(carry)
    return np.stack(out), carry


def _results(workflow, registry, tmp_path, **options):
    with run(workflow, registry=registry, out_dir=tmp_path, **options) as report:
        return {key: value for key, value in report.results.items()}, report


# -- the first index ---------------------------------------------------------------------------

def test_init_item_starts_from_the_first_slice(registry, stack, tmp_path):
    path, data = stack
    results, _ = _results(Workflow("f", [*head(path), fold()]), registry, tmp_path)
    expected, last = running(data, data[0])
    np.testing.assert_allclose(np.asarray(results["acc_t.out"].data), expected, rtol=1e-6)
    np.testing.assert_allclose(np.asarray(results["acc_t.carry"].data), last, rtol=1e-6)


def test_init_from_an_earlier_step(registry, stack, tmp_path):
    path, data = stack
    seed = Process("seed", "python", {"code": "out = make_result(data[0] * 0 + 1.5, axes=axes[1:])\n"},
                   inputs=["view"])
    workflow = Workflow("f", [*head(path), seed, fold(init="seed")])
    assert validate(workflow, registry) == []
    assert [str(ref) for ref in workflow.step("acc_t").inputs] == ["view", "seed"]
    results, _ = _results(workflow, registry, tmp_path)
    expected, _ = running(data, np.full(data.shape[1:], 1.5, np.float32))
    np.testing.assert_allclose(np.asarray(results["acc_t.out"].data), expected, rtol=1e-6)


def test_a_fold_without_init_loads_and_validation_says_what_to_write(registry, stack):
    path, _ = stack
    loaded = step_from_dict({"step": "fold", "id": "acc_t", "input": "view", "over": "T",
                             "body": body(), "carry": {"next": "acc"}})
    assert loaded.carry == {"init": None, "next": "acc"}
    issues = validate(Workflow("f", [*head(path), loaded]), registry)
    assert len(issues) == 1
    assert "carry.init is not set" in issues[0].message
    assert "'init: $item'" in issues[0].message and "'init: <step>'" in issues[0].message
    with pytest.raises(WorkflowError, match="carry.init is not set"):
        run(Workflow("f", [*head(path), loaded]), registry=registry)


@pytest.mark.parametrize("carry, message", [
    ({"init": "$item"}, "carry needs 'next'"),
    ({"init": "$item", "next": "$item"}, "carry.next cannot be \\$item"),
    ({"init": "$carry", "next": "acc"}, "at the first index there is no \\$carry yet"),
    ({"init": "$item", "next": "acc", "first": 1}, "carry has only 'init' and 'next'"),
])
def test_a_malformed_carry_is_refused_when_the_file_loads(carry, message):
    with pytest.raises(WorkflowError, match=message):
        step_from_dict({"step": "fold", "id": "f", "input": "view", "over": "T", "body": body(), "carry": carry})


@pytest.mark.parametrize("carry, message", [
    ({"init": "$item", "next": "ghost"}, "carry.next 'ghost' is not a step of its body"),
    ({"init": "acc", "next": "acc"}, "carry.init 'acc' is a step of its body"),
    ({"init": "nowhere", "next": "acc"}, "references Ref(step='nowhere'"),
])
def test_a_carry_that_cannot_run_is_reported_before_running(registry, stack, carry, message):
    path, _ = stack
    step = Fold("acc_t", "view", "T", body=body(), carry=carry)
    issues = validate(Workflow("f", [*head(path), step]), registry)
    assert any(message in issue.message for issue in issues), issues


def test_next_carry_keeps_the_first_value(registry, stack, tmp_path):
    path, data = stack
    workflow = Workflow("f", [*head(path), fold(nxt="$carry", code="out = make_result(data - inputs[1], axes=axes)\n")])
    assert validate(workflow, registry) == []
    results, _ = _results(workflow, registry, tmp_path)
    np.testing.assert_allclose(np.asarray(results["acc_t.out"].data), data - data[0], rtol=1e-6)
    np.testing.assert_allclose(np.asarray(results["acc_t.carry"].data), data[0])


# -- what may be carried -----------------------------------------------------------------------

def test_a_value_is_carried(registry, stack, tmp_path):
    path, data = stack
    workflow = Workflow("f", [
        *head(path),
        Process("zero", "python", {"code": "out = make_value(0.0)\n", "ports": "out:value"}, inputs=["view"]),
        Fold("total", "view", "T", body=[
            {"step": "process", "id": "add", "processor": "test-accumulate", "inputs": ["$item", "$carry"]},
        ], carry={"init": "zero", "next": "add"}),
    ])
    assert validate(workflow, registry) == []
    results, _ = _results(workflow, registry, tmp_path)
    carried = results["total.carry"]
    assert carried.kind == "value"
    assert carried.value == pytest.approx(float(sum(np.mean(frame) for frame in data)), rel=1e-6)


def test_points_are_carried_and_may_grow(registry, stack, tmp_path):
    path, data = stack
    workflow = Workflow("f", [
        *head(path),
        Process("none", "python", {"code": "out = make_points(np.zeros((1, 2)), 'pixels')\n", "ports": "out:points"},
                inputs=["view"]),
        Fold("track", "view", "T", body=[
            {"step": "process", "id": "peak", "processor": "test-trail", "inputs": ["$item", "$carry"]},
            {"step": "process", "id": "img", "processor": "python", "params": {"code": PASS}, "inputs": ["$item"]},
        ], output="img", carry={"init": "none", "next": "peak"}),
    ])
    assert validate(workflow, registry) == []
    results, _ = _results(workflow, registry, tmp_path)
    trail = results["track.carry"]
    peaks = [np.unravel_index(int(np.argmax(frame)), frame.shape) for frame in data]
    np.testing.assert_array_equal(np.asarray(trail.data), np.vstack([[0, 0], peaks]))
    assert trail.kind == "points" and trail.frame == "pixels"


def test_labels_are_carried(registry, stack, tmp_path):
    path, data = stack
    code = "out = make_labels(np.maximum(inputs[1], (data > 5).astype(np.uint8)), axes=axes)\n"
    workflow = Workflow("f", [*head(path), Process("blank", "python", {
        "code": "out = make_labels(np.zeros(data.shape[1:], np.uint8), axes=axes[1:])\n"}, inputs=["view"]),
        fold(init="blank", code=code)])
    results, _ = _results(workflow, registry, tmp_path)
    assert results["acc_t.carry"].kind == "labels"
    np.testing.assert_array_equal(np.asarray(results["acc_t.carry"].data), (data > 5).any(axis=0))


def test_a_declared_kind_mismatch_is_refused_at_validation(registry, stack):
    path, _ = stack
    step = Fold("acc_t", "view", "T", body=[
        {"step": "process", "id": "acc", "processor": "python",
         "params": {"code": "out = make_value(data.mean())\n", "ports": "out:value"}, "inputs": ["$item", "$carry"]},
    ], carry={"init": "$item", "next": "acc"})
    issues = validate(Workflow("f", [*head(path), step]), registry)
    assert any("$carry starts as image (the first slice) but carry.next 'acc' makes value results" in i.message
               for i in issues), issues


def test_a_step_that_cannot_read_the_carried_kind_is_refused_at_validation(registry, stack):
    path, _ = stack
    workflow = Workflow("f", [
        *head(path),
        Process("zero", "python", {"code": "out = make_value(0.0)\n", "ports": "out:value"}, inputs=["view"]),
        Fold("total", "view", "T", body=[
            {"step": "process", "id": "add", "processor": "test-accumulate", "inputs": ["$item", "$carry"]},
            {"step": "process", "id": "look", "processor": "python", "params": {"code": PASS},
             "inputs": ["$carry"]},
        ], output="add", carry={"init": "zero", "next": "add"}),
    ])
    issues = validate(workflow, registry)
    assert any("in the body, look: 'python' does not accept value results, which $carry holds" in i.message
               for i in issues), issues


def test_an_undeclared_kind_change_stops_the_run_naming_the_index(registry, stack, tmp_path):
    path, _ = stack
    code = "out = make_value(data.mean())\n"          # ports 'out': declared 'any', so only the run can tell
    workflow = Workflow("f", [*head(path), fold(code=code, inputs=("$item",))])
    assert validate(workflow, registry) == []
    with pytest.raises(RunError, match=r"at T=1/4, carry.next 'acc' made a value result, but \$carry holds "
                                       r"image results"):
        run(workflow, registry=registry, out_dir=tmp_path)


def test_a_shape_change_stops_the_run_with_what_to_do(registry, stack, tmp_path):
    path, _ = stack
    code = "out = make_result(data[1:], axes=axes)\n"
    with pytest.raises(RunError, match=r"at T=1/4, carry.next 'acc' changed the shape of \$carry from \(3, 5\) "
                                       r"to \(2, 5\).*crop or pad"):
        run(Workflow("f", [*head(path), fold(code=code, inputs=("$item",))]), registry=registry, out_dir=tmp_path)


# -- running -----------------------------------------------------------------------------------

def test_the_indices_run_in_order(registry, tmp_path):
    # A sum carried as carry * 10 + item reads the order back as digits.
    data = np.arange(1, 6, dtype=np.float32).reshape(5, 1, 1) * np.ones((5, 2, 2), np.float32)
    path = _stack(tmp_path / "digits.h5", data)
    code = "out = make_result(inputs[1] * 10 + data, axes=axes)\n"
    zero = Process("zero", "python", {"code": "out = make_result(data[0] * 0, axes=axes[1:])\n"}, inputs=["view"])
    workflow = Workflow("f", [*head(path), zero, fold(init="zero", code=code)])
    results, _ = _results(workflow, registry, tmp_path)
    assert np.asarray(results["acc_t.carry"].data)[0, 0] == 12345
    assert [float(v) for v in np.asarray(results["acc_t.out"].data)[:, 0, 0]] == [1, 12, 123, 1234, 12345]


def test_a_body_that_ignores_carry_stacks_exactly_like_a_map(registry, stack, tmp_path):
    path, _ = stack
    mapped = Workflow("m", [*head(path), Map("acc_t", "view", "T", body=body(DOUBLE, ("$item",)))])
    folded = Workflow("f", [*head(path), fold(code=DOUBLE, inputs=("$item",))])
    with run(mapped, registry=registry, out_dir=tmp_path / "m") as a, \
            run(folded, registry=registry, out_dir=tmp_path / "f") as b:
        one, two = a.result("acc_t"), b.result("acc_t")
        np.testing.assert_array_equal(np.asarray(one.data), np.asarray(two.data))
        assert np.asarray(one.data).dtype == np.asarray(two.data).dtype
        assert (one.axis_labels, list(one.axis_scales), one.name) == (two.axis_labels, list(two.axis_scales), two.name)
        assert one.attrs == two.attrs
        assert type(one) is type(two)


def test_the_carry_port_is_declared_saved_and_recorded(registry, stack, tmp_path):
    path, data = stack
    workflow = Workflow("f", [*head(path), fold(), Save("last", input="acc_t.carry", fmt="tiff")])
    assert validate(workflow, registry) == []
    bad = Workflow("f", [*head(path), fold(), Save("last", input="acc_t.nope", fmt="tiff")])
    assert any("port 'nope' is not one 'acc_t' produces (out, carry)" in i.message for i in validate(bad, registry))
    with run(workflow, registry=registry, out_dir=tmp_path) as report:
        carried = report.result("acc_t.carry")
        node = output_node(carried)
        assert graph_of(carried)["output"]["port"] == "carry"
        assert graph_of(carried)["output"]["node"] == graph_of(report.result("acc_t"))["output"]["node"]
        assert node["op"] == "fold" and node["outputs"] == ["out", "carry"]
        saved = report.receipts[0].primary
    _, last = running(data, data[0])
    replay = workflow_from_file(saved, registry=registry)
    assert str(replay.workflow.steps[-1].input).endswith(".carry")
    with run(replay.workflow, registry=registry, out_dir=tmp_path / "again", mode="replay") as again:
        step = next(s for s in replay.workflow.steps if isinstance(s, Fold))
        np.testing.assert_array_equal(np.asarray(again.result(f"{step.id}.carry").data),
                                      np.asarray(carried.data))
    np.testing.assert_allclose(np.asarray(carried.data), last, rtol=1e-6)


def test_progress_reads_like_a_map(registry, stack, tmp_path):
    path, _ = stack
    seen = []
    with run(Workflow("f", [*head(path), fold()]), registry=registry, out_dir=tmp_path,
             progress=lambda _i, _n, text: seen.append(text)):
        pass
    assert [text for text in seen if text.startswith("acc_t [")] == [f"acc_t [T={i}/4]" for i in range(1, 5)]


def test_a_cancel_between_indices_leaves_no_half_result(registry, stack, tmp_path):
    path, _ = stack
    seen = []

    def cancel():
        return len([text for text in seen if text.startswith("acc_t [")]) >= 2

    with pytest.raises(RunError, match="cancelled") as caught:
        run(Workflow("f", [*head(path), fold()]), registry=registry, out_dir=tmp_path,
            progress=lambda _i, _n, text: seen.append(text), cancel=cancel)
    report = caught.value.report
    assert report.failed_step == "acc_t"
    assert not [key for key in report.results if key.startswith("acc_t.")]
    report.close()


# -- provenance and replay ---------------------------------------------------------------------

def _seeded(path):
    return Workflow("f", [
        *head(path),
        Process("seed", "python", {"code": "out = make_result(data.mean(axis=0), axes=axes[1:])\n"}, inputs=["view"]),
        Process("offset", "python", {"code": PASS}, inputs=["view"]),
        Fold("acc_t", "view", "T", body=[
            {"step": "process", "id": "acc", "processor": "python",
             "params": {"code": "out = make_result(data + 2.0 * inputs[1] - inputs[2].mean(), axes=axes)\n"},
             "inputs": ["$item", "$carry", "offset"]},
        ], carry={"init": "seed", "next": "acc"}),
    ])


def test_the_node_records_the_body_the_carry_and_what_it_read(registry, stack, tmp_path):
    path, _ = stack
    with run(_seeded(path), registry=registry, out_dir=tmp_path) as report:
        graph = graph_of(report.result("acc_t"))
        node = output_node(report.result("acc_t"))
        validate_graph(graph)
        inputs = node["inputs"]
        assert node["op"] == "fold" and node["label"] == "fold over T"
        assert node["iterated_over"] == {"T": 4} and node["replayable"] is True
        assert node["params"] == {"over": "T", "output": "acc"}
        assert node["carry"] == {"init": "seed", "next": "acc", "init_input": 2}
        assert node["broadcast"] == {"offset": 1}
        assert node["body"][0]["inputs"] == ["$item", "$carry", "offset"]
        assert node["body_steps"]["acc"]["plugin_id"] == "python"
        # The inputs: what was folded over, the broadcast read, carry.init -- each a node in the graph.
        ids = {"view": output_node(report.result("view")), "offset": output_node(report.result("offset")),
               "seed": output_node(report.result("seed"))}
        assert [graph["nodes"][ref["node"]] for ref in inputs] == [ids["view"], ids["offset"], ids["seed"]]
        # One node for the loop; the body's own nodes stay out of the graph.
        assert [n["op"] for n in graph["nodes"].values()].count("fold") == 1
        assert sum(1 for n in graph["nodes"].values() if n.get("plugin_id") == "python") == 2     # seed, offset


@pytest.mark.parametrize("fmt", ["tiff", "hdf5"])
@pytest.mark.parametrize("init", ["$item", "seed"])
def test_the_graph_survives_the_file_and_replays_bit_for_bit(registry, stack, tmp_path, fmt, init):
    path, _ = stack
    workflow = _seeded(path)
    workflow.step("acc_t").carry["init"] = init
    workflow.steps.append(Save("out", input="acc_t", fmt=fmt))
    with run(workflow, registry=registry, out_dir=tmp_path / "a") as report:
        original = np.asarray(report.result("acc_t").data)
        in_memory = graph_of(report.result("acc_t"))
        saved = report.receipts[0].primary
    from_file = read_provenance(saved).graph
    strip = lambda g: {k: {kk: vv for kk, vv in v.items() if kk != "time"} for k, v in g["nodes"].items()}  # noqa: E731
    assert strip(from_file) == strip(in_memory) and from_file["output"] == in_memory["output"]
    validate_graph(from_file)
    replay = workflow_from_file(saved, registry=registry)
    assert validate(replay.workflow, registry) == [] and not replay.warnings
    step = next(s for s in replay.workflow.steps if isinstance(s, Fold))
    assert step.carry["next"] == "acc"
    if init == "$item":
        assert step.carry["init"] == "$item"
    else:
        init_step = step.carry["init"].split(".")[0]
        assert init_step in {s.id for s in replay.workflow.steps} and init_step != "seed"
    with run(replay.workflow, registry=registry, out_dir=tmp_path / "b", mode="replay") as again:
        np.testing.assert_array_equal(np.asarray(again.result(step.id).data), original)


def test_a_body_step_that_cannot_be_replayed_makes_the_fold_unreplayable(registry, stack, tmp_path):
    path, _ = stack
    workflow = Workflow("f", [*head(path), Fold("acc_t", "view", "T", body=[
        {"step": "process", "id": "scale", "processor": "test-fold-opaque", "params": {"factor": 2.0},
         "inputs": ["$carry"]},
    ], carry={"init": "$item", "next": "scale"}), Save("out", input="acc_t", fmt="tiff")])
    with run(workflow, registry=registry, out_dir=tmp_path) as report:
        node = output_node(report.result("acc_t"))
        saved = report.receipts[0].primary
    assert node["replayable"] is False
    assert any("body step 'scale'" in reason for reason in node["reasons"])
    with pytest.raises(ReplayError, match="body step 'scale'.*not recorded losslessly"):
        workflow_from_file(saved, registry=registry)


# -- rules shared with map ---------------------------------------------------------------------

def test_a_fold_and_its_body_cannot_be_bypassed(stack):
    payload = fold().to_dict()
    with pytest.raises(WorkflowError, match="only process and save steps can be bypassed"):
        step_from_dict({**payload, "bypass": True})
    payload["body"][0]["bypass"] = True
    with pytest.raises(WorkflowError, match="body step 'acc' cannot be bypassed"):
        step_from_dict(payload)


def test_a_control_cannot_target_a_fold_or_its_body(registry, stack):
    path, _ = stack
    for target, message in (("acc_t.over", "is a fold step; a control sets parameters"),
                            ("acc.code", "'acc' is a step in the body of 'acc_t'")):
        workflow = Workflow("f", [*head(path), fold()], controls=[Control("knob", [target])])
        issues = validate(workflow, registry)
        assert any(message in issue.message for issue in issues), (target, issues)


def test_a_save_is_not_allowed_in_the_body(registry, stack):
    path, _ = stack
    step = Fold("acc_t", "view", "T", body=[*body(), {"step": "save", "id": "s", "input": "acc"}],
                output="acc", carry={"init": "$item", "next": "acc"})
    issues = validate(Workflow("f", [*head(path), step]), registry)
    assert any("a save step ('s') is not allowed in a body" in issue.message for issue in issues)


def test_a_file_reading_reconstructor_refuses_carry(registry, stack):
    from imswitch.improcess.reconstructors.base import recording_file_refusal

    path, _ = stack
    step = Fold("acc_t", "view", "T", body=[
        {"step": "reconstruct", "id": "lapse", "reconstructor": "time-lapse", "inputs": ["$carry"]},
        *body(),
    ], output="acc", carry={"init": "$item", "next": "acc"})
    issues = validate(Workflow("f", [*head(path), step]), registry)
    refusal = recording_file_refusal(registry.get_reconstructor("time-lapse"))
    assert any(issue.message == f"in the body, lapse: {refusal}" for issue in issues), issues


def test_carry_in_a_map_body_is_refused_with_the_fix(registry, stack):
    path, _ = stack
    issues = validate(Workflow("m", [*head(path), Map("acc_t", "view", "T", body=body())]), registry)
    assert any("body step 'acc' reads $carry, which only a fold has" in issue.message for issue in issues)


def test_a_fold_reads_through_a_bypassed_step_carry_init_included(registry, stack, tmp_path):
    path, data = stack
    halve = "out = make_result(data * 0.5, axes=axes)\n"
    seed = "out = make_result(data[0] * 0 + 1.0, axes=axes[1:])\n"

    def workflow(bypass):
        return Workflow("f", [
            *head(path),
            Process("half", "python", {"code": halve}, inputs=["view"], bypass=bypass),
            Process("seed", "python", {"code": seed}, inputs=["half"]),
            Process("skip", "python", {"code": DOUBLE}, inputs=["seed"], bypass=bypass),
            Fold("acc_t", "half", "T", body=[
                {"step": "process", "id": "acc", "processor": "python",
                 "params": {"code": "out = make_result(data + 2.0 * inputs[1] + 0 * inputs[2].mean(), axes=axes)\n"},
                 "inputs": ["$item", "$carry", "half"]},
            ], carry={"init": "skip", "next": "acc"}),
        ])

    prepared = prepare_run(workflow(True), registry=registry)
    step = prepared.workflow.step("acc_t")
    assert str(step.input) == "view" and step.carry["init"] == "seed"
    assert [str(ref) for ref in step.body[0].inputs] == ["_item", "_carry", "view"]
    results, report = _results(workflow(True), registry, tmp_path / "a")
    assert report.bypassed == ["half", "skip"]
    expected, _ = running(data, np.ones(data.shape[1:], np.float32))
    np.testing.assert_allclose(np.asarray(results["acc_t.out"].data), expected, rtol=1e-6)
    # Switched on, both steps matter: the input halved and the start doubled.
    results, _ = _results(workflow(False), registry, tmp_path / "b")
    expected, _ = running(data * 0.5, np.full(data.shape[1:], 2.0, np.float32))
    np.testing.assert_allclose(np.asarray(results["acc_t.out"].data), expected, rtol=1e-6)


# -- auto-indexing and nesting -----------------------------------------------------------------

def test_a_body_step_still_auto_indexes_over_the_axes_its_slice_has(registry, tmp_path):
    data = np.arange(3 * 2 * 4 * 4, dtype=np.float32).reshape(3, 2, 4, 4)
    path = _stack(tmp_path / "tcyx.h5", data, axes="TCYX")
    PlaneSum.calls = 0
    workflow = Workflow("f", [*head(path), Fold("acc_t", "view", "T", body=[
        {"step": "process", "id": "plus", "processor": "test-plane-counter", "params": {"offset": 1.0},
         "inputs": ["$carry"]},
    ], carry={"init": "$item", "next": "plus"})])
    assert validate(workflow, registry) == []
    with run(workflow, registry=registry, out_dir=tmp_path) as report:
        made = report.result("acc_t")
        assert PlaneSum.calls == 3 * 2
        assert made.axis_labels == ["T", "C", "Y", "X"]
        # The carry is frame 0 plus one per index.
        np.testing.assert_allclose(np.asarray(made.data), np.stack([data[0] + t + 1 for t in range(3)]))
        assert output_node(made)["body_steps"]["plus"]["iterated_over"] == {"C": 2}


@pytest.mark.parametrize("outer, inner", [("fold", "map"), ("map", "fold"), ("fold", "fold")])
def test_maps_and_folds_do_not_nest(registry, stack, outer, inner):
    path, _ = stack
    nested = {"step": inner, "id": "inner", "input": "$item", "over": "Y", "body": body(PASS, ("$item",))}
    if inner == "fold":
        nested["carry"] = {"init": "$item", "next": "acc"}
    payload = {"step": outer, "id": "outer", "input": "view", "over": "T", "body": [nested]}
    if outer == "fold":
        payload["carry"] = {"init": "$item", "next": "inner"}
    issues = validate(Workflow("n", [*head(path), step_from_dict(payload)]), registry)
    assert any(f"a {inner} step ('inner') is not allowed in a body: maps and folds do not nest" in issue.message
               for issue in issues), issues


# -- the editor --------------------------------------------------------------------------------

def _document(registry, workflow):
    from imswitch.improcess.model.workfloweditor import WorkflowDocument, build_catalog

    return WorkflowDocument(workflow, catalog=build_catalog(registry))


def test_the_editor_shows_what_a_fold_carries(registry, stack, tmp_path):
    from imswitch.improcess.model.workfloweditor import WorkflowDocument, build_catalog
    from imswitch.improcess.model.workfloweditor.nodes import node_infos

    path, _ = stack
    file = tmp_path / "wf.yaml"
    _seeded(path).save(file)
    document = WorkflowDocument.load(file, catalog=build_catalog(registry))
    assert document.issues() == []
    info = node_infos(document)["acc_t"]
    assert info.title == "Fold over T" and info.step_kind == "fold"
    assert info.summary == ("each T: acc", "output acc", "carries acc → $carry, first seed")
    assert [slot.ref for slot in info.outputs] == ["acc_t", "acc_t.carry"]
    assert [slot.label for slot in info.inputs] == ["", "", "carry.init"]
    offered = {(option.step, option.port) for option in document.port_options(None)}
    assert offered >= {("acc_t", None), ("acc_t", "carry")}
    document.workflow.step("acc_t").carry["init"] = "$item"
    assert node_infos(document)["acc_t"].summary[-1] == "carries acc → $carry, first the first slice"


def test_a_rename_reaches_the_input_the_body_and_carry_init(registry, stack, tmp_path):
    path, _ = stack
    document = _document(registry, _seeded(path))
    document.rename_step("seed", "start")
    document.rename_step("offset", "shift")
    document.rename_step("view", "frames")
    step = document.step("acc_t")
    assert str(step.input) == "frames" and step.carry["init"] == "start"
    assert step.to_dict()["body"][0]["inputs"] == ["$item", "$carry", "shift"]
    assert document.issues() == []
    document.save(tmp_path / "renamed.yaml")
    again = Workflow.load(tmp_path / "renamed.yaml").step("acc_t")
    assert again.to_dict() == step.to_dict()


def test_deleting_what_a_fold_reads_leaves_a_file_that_loads_and_is_reported(registry, stack, tmp_path):
    path, _ = stack
    document = _document(registry, _seeded(path))
    document.delete_step("seed")
    step = document.step("acc_t")
    assert step.carry["init"] is None
    assert any("carry.init is not set" in issue.message for issue in document.issues_for("acc_t"))
    document.delete_step("view")
    assert step.input is None
    assert any("needs an input" in issue.message for issue in document.issues_for("acc_t"))
    document.save(tmp_path / "left.yaml")
    left = Workflow.load(tmp_path / "left.yaml").step("acc_t")
    assert left.input is None and left.carry == {"init": None, "next": "acc"}


def test_the_editor_runs_a_fold(registry, stack, tmp_path):
    from imswitch.improcess.model.workfloweditor.session import RunSession, execute

    path, data = stack
    document = _document(registry, Workflow("f", [*head(path), fold()]))
    session = RunSession(registry)
    try:
        plan = session.plan(document)
        session.begin(plan)
        report, error = execute(plan, registry, on_step=session.step_done)
        session.finish(report, error, document=document)
        assert error is None, error
        expected, last = running(data, data[0])
        np.testing.assert_allclose(np.asarray(session.result(document, "acc_t").data), expected, rtol=1e-6)
        np.testing.assert_allclose(np.asarray(session.result(document, "acc_t", "carry").data), last, rtol=1e-6)
        # A changed carry is a changed step.
        before = session.fingerprints(document)["acc_t"]
        document.step("acc_t").carry["next"] = "$carry"
        assert session.fingerprints(document)["acc_t"] != before
    finally:
        session.close()


def test_the_editor_window_draws_a_fold_node(registry, stack, tmp_path):
    from qtpy import QtWidgets

    from imswitch.improcess.model.workfloweditor import build_catalog
    from imswitch.improcess.model.workfloweditor.preferences import EditorPreferences
    from imswitch.improcess.view.workfloweditor import MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    path, _ = stack
    file = tmp_path / "wf.yaml"
    _seeded(path).save(file)
    window = MainWindow(build_catalog(registry), start_folder=tmp_path,
                        preferences=EditorPreferences(tmp_path / "options.json"))
    try:
        window.show()
        app.processEvents()
        assert window.open_file(str(file))
        assert window.scene.node("acc_t").info.title == "Fold over T"
        assert window.issues() == []
        window.document.save(tmp_path / "saved.yaml")
        assert Workflow.load(tmp_path / "saved.yaml").step("acc_t").to_dict() == _seeded(path).step("acc_t").to_dict()
    finally:
        window.document.dirty = False
        window.close()


# -- the command line --------------------------------------------------------------------------

def test_the_command_line_validates_runs_and_lists(stack, tmp_path, capsys):
    from imswitch.improcess.workflows.__main__ import main

    path, data = stack
    file = tmp_path / "fold.yaml"
    workflow = Workflow("folding", [Source("raw"), Reconstruct("view", "view-only", inputs=["raw"]), fold(),
                                    Save("last", input="acc_t.carry", fmt="tiff")])
    workflow.save(file)
    assert main(["--no-user-plugins", "validate", str(file)]) == 0
    assert "folding: OK (4 steps)" in capsys.readouterr().out
    assert main(["--no-user-plugins", "controls", str(file)]) == 0
    assert "folding: no controls" in capsys.readouterr().out
    assert main(["--no-user-plugins", "list"]) == 0
    capsys.readouterr()
    assert main(["--no-user-plugins", "run", str(file), "--input", str(path), "--out", str(tmp_path / "out")]) == 0
    written = sorted((tmp_path / "out").glob("*.ome.tif"))
    assert [p.name for p in written] == ["stack_last.ome.tif"]
    broken = Workflow("broken", [Source("raw"), Reconstruct("view", "view-only", inputs=["raw"]),
                                 Fold("acc_t", "view", "T", body=body(), carry={"next": "acc"})])
    broken.save(tmp_path / "broken.yaml")
    assert main(["--no-user-plugins", "validate", str(tmp_path / "broken.yaml")]) == 1
    assert "carry.init is not set" in capsys.readouterr().err


# -- the guide's snippets ---------------------------------------------------------------

def _guide_snippets():
    """Every YAML block of the guide that is a whole workflow named ``fold-…``."""
    import yaml

    text = GUIDE.read_text(encoding="utf-8")
    found = {}
    for block in re.findall(r"\.\. code-block:: yaml\n\n((?:(?:   .*)?\n)+)", text):
        lines = [line[3:] for line in block.splitlines()]
        payload = yaml.safe_load("\n".join(lines))
        if isinstance(payload, dict) and str(payload.get("name", "")).startswith("fold-"):
            found[payload["name"]] = payload
    return found


def test_the_guide_has_the_three_fold_snippets():
    assert sorted(_guide_snippets()) == ["fold-first-frame", "fold-running-background", "fold-running-reference"]


@pytest.mark.parametrize("name", ["fold-first-frame", "fold-running-background", "fold-running-reference"])
def test_each_snippet_in_the_guide_validates_and_runs(registry, tmp_path, name):
    import sys

    sys.path.insert(0, str(ROOT / "examples" / "improcess_workflows"))
    from _synthetic import write_drifting_stack

    path, _ = write_drifting_stack(tmp_path / "drifting.h5", frames=5, size=32)
    workflow = Workflow.from_dict(_guide_snippets()[name])
    assert validate(workflow, registry) == []
    with run(workflow, registry=registry, bindings={"raw": str(path)}, out_dir=tmp_path) as report:
        raw = np.asarray(report.result("view").data)
        folds = [step for step in workflow.steps if isinstance(step, Fold)]
        assert len(folds) == 1
        made = np.asarray(report.result(folds[0].id).data)
        assert made.shape == raw.shape
        if name == "fold-first-frame":
            # Every frame scaled to the first frame's mean.
            np.testing.assert_allclose(made.mean(axis=(1, 2)), raw[0].mean(), rtol=1e-4)
        elif name == "fold-running-background":
            background = np.asarray(report.result(f"{folds[0].id}.carry").data)
            expected = raw[0]
            for frame in raw:
                expected = 0.9 * expected + 0.1 * frame
            np.testing.assert_allclose(background, expected, rtol=1e-5)
            assert report.receipts

