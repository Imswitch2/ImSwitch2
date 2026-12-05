"""A parameter written in a workflow file is used as written.

``prepare_params`` is handed the plugin's defaults merged with the step's
``params``, so a written value equal to the default used to look like one
left out, and a reconstructor that takes ``pixel_size_nm`` from its input
(MoNaLISA, the lattice reconstructor) replaced it. The runner now hands
``prepare_params`` an ``ExplicitParams``: the keys the step wrote. Only a key
left out is filled from the input.
"""

import os

import h5py
import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.model.array_result import ArrayProcessingResult  # noqa: E402
from imswitch.improcess.model.provenance import graph_of  # noqa: E402
from imswitch.improcess.model.provenance_io import read_provenance  # noqa: E402
from imswitch.improcess.model.result_source import data_obj_from_result  # noqa: E402
from imswitch.improcess.reconstructors.base import (  # noqa: E402
    ExplicitParams,
    Reconstructor,
    params_from_attrs,
)
from imswitch.improcess.workflows import (  # noqa: E402
    Control,
    Fold,
    Map,
    Reconstruct,
    Save,
    Source,
    Workflow,
    bootstrap_registry,
    run,
    workflow_from_file,
)

DEFAULT = 77.0
FROM_INPUT = 200.0
KEYS = ("pixel_size_nm",)


class Probe(Reconstructor):
    """Takes ``pixel_size_nm`` from its input the way MoNaLISA does; writes
    the value it ran with into its result's attributes."""

    name = "probe"
    id = "probe"
    core_dims_in = ("Y", "X")

    @classmethod
    def default_params(cls):
        return {"pixel_size_nm": DEFAULT, "gain": 1.0}

    def make_param_widget(self, parent):
        return None

    def make_metadata_dialog(self, parent):
        return None

    def prepare_params(self, data_obj, params):
        return params_from_attrs(self, data_obj, params, ("pixel_size_nm",))

    def process(self, data_obj, params, context=None):
        data = np.asarray(data_obj.data_handle[...], dtype=np.float32) * params["gain"]
        result = ArrayProcessingResult("probe", data, list(data_obj.axis_labels))
        result.attrs = {"ran_with_pixel_size_nm": float(params["pixel_size_nm"])}
        return result


class Plain(Probe):
    """A third-party style plugin: no ExplicitParams knowledge, plain dict."""

    id = "plain"

    def prepare_params(self, data_obj, params):
        return params_from_attrs(self, data_obj, dict(params), ("pixel_size_nm",))


@pytest.fixture(scope="module")
def registry():
    registry = bootstrap_registry(user_plugins=False)
    registry.register_reconstructor(Probe())
    registry.register_reconstructor(Plain())
    return registry


def _recording(path, *, frames=3, size=8, pixel_size=FROM_INPUT, axes="TYX"):
    data = np.random.default_rng(1).random((frames, size, size)).astype(np.float32) * 10
    with h5py.File(str(path), "w") as handle:
        dataset = handle.create_dataset("data", data=data)
        dataset.attrs["axes"] = axes
        if pixel_size is not None:
            dataset.attrs["pixel_size_nm"] = pixel_size
    return path


@pytest.fixture
def raw(tmp_path):
    return _recording(tmp_path / "raw.h5")


def _ran_with(report, step_id):
    return float(report.result(step_id).attrs["ran_with_pixel_size_nm"])


def _recorded(report, step_id):
    graph = graph_of(report.result(step_id))
    return next(node["params"]["pixel_size_nm"] for node in graph["nodes"].values()
                if node.get("plugin_id") == "probe")


def _chain(raw, params, plugin="probe", **extra):
    return Workflow("chain", [
        Source("raw", path=str(raw)),
        Reconstruct("probe", plugin, dict(params), inputs=["raw"]), *extra.get("tail", []),
    ], controls=extra.get("controls") or [])


# -- a workflow run ------------------------------------------------------------------

def test_a_written_value_equal_to_the_default_wins(registry, raw, tmp_path):
    with run(_chain(raw, {"pixel_size_nm": DEFAULT}), registry=registry, out_dir=tmp_path) as report:
        assert _ran_with(report, "probe") == DEFAULT
        assert _recorded(report, "probe") == DEFAULT         # the provenance says what ran


def test_a_value_left_out_is_taken_from_the_input(registry, raw, tmp_path):
    with run(_chain(raw, {"gain": 2.0}), registry=registry, out_dir=tmp_path) as report:
        assert _ran_with(report, "probe") == FROM_INPUT
        assert _recorded(report, "probe") == FROM_INPUT


def test_a_written_value_that_differs_from_the_default_wins(registry, raw, tmp_path):
    with run(_chain(raw, {"pixel_size_nm": 65.0}), registry=registry, out_dir=tmp_path) as report:
        assert _ran_with(report, "probe") == 65.0


def test_an_input_without_the_attribute_leaves_the_default(registry, tmp_path):
    bare = _recording(tmp_path / "bare.h5", pixel_size=None)
    with run(_chain(bare, {}), registry=registry, out_dir=tmp_path) as report:
        assert _ran_with(report, "probe") == DEFAULT


def test_the_steps_own_params_are_not_changed_by_the_run(registry, raw, tmp_path):
    workflow = _chain(raw, {})
    with run(workflow, registry=registry, out_dir=tmp_path):
        pass
    assert workflow.step("probe").params == {}


# -- a control or --set -------------------------------------------------------------------

def test_a_control_set_to_the_default_wins(registry, raw, tmp_path):
    workflow = _chain(raw, {"pixel_size_nm": 100.0}, controls=[Control("pix", ["probe.pixel_size_nm"])])
    with run(workflow, registry=registry, out_dir=tmp_path, controls={"pix": DEFAULT}) as report:
        assert _ran_with(report, "probe") == DEFAULT


def test_set_on_the_command_line_wins(registry, raw, tmp_path, monkeypatch):
    from imswitch.improcess.workflows import __main__ as cli

    workflow = _chain(raw, {"pixel_size_nm": 100.0}, controls=[Control("pix", ["probe.pixel_size_nm"])],
                      tail=[Save("out", input="probe", fmt="tiff")])
    path = workflow.save(tmp_path / "wf.yaml")
    monkeypatch.setattr(cli, "_registry", lambda args: registry)
    assert cli.main(["run", str(path), "--input", str(raw), "--out", str(tmp_path / "res"),
                     "--set", f"pix={DEFAULT}"]) == 0
    saved = next((tmp_path / "res").glob("*.ome.tif"))
    nodes = read_provenance(saved).graph["nodes"].values()
    assert [n["params"]["pixel_size_nm"] for n in nodes if n.get("plugin_id") == "probe"] == [DEFAULT]


# -- loops ------------------------------------------------------------------------------

def test_an_auto_indexed_step_uses_the_written_value_at_every_index(registry, raw, tmp_path):
    with run(_chain(raw, {"pixel_size_nm": DEFAULT}), registry=registry, out_dir=tmp_path) as report:
        node = next(n for n in graph_of(report.result("probe"))["nodes"].values() if n.get("plugin_id") == "probe")
        assert node["iterated_over"] == {"T": 3} and node["params"]["pixel_size_nm"] == DEFAULT
        assert _ran_with(report, "probe") == DEFAULT
    with run(_chain(raw, {}), registry=registry, out_dir=tmp_path) as report:
        assert _ran_with(report, "probe") == FROM_INPUT


def _body(params):
    return [{"step": "reconstruct", "id": "p", "reconstructor": "probe", "params": dict(params),
             "inputs": ["$item"]}]


@pytest.mark.parametrize("written, expected", [({"pixel_size_nm": DEFAULT}, DEFAULT), ({}, FROM_INPUT)])
def test_a_map_body(registry, raw, tmp_path, written, expected):
    workflow = Workflow("m", [Source("raw", path=str(raw)), Reconstruct("view", "view-only", inputs=["raw"]),
                              Map("per_t", "view", "T", body=_body(written), output="p")])
    with run(workflow, registry=registry, out_dir=tmp_path) as report:
        assert _ran_with(report, "per_t") == expected


@pytest.mark.parametrize("written, expected", [({"pixel_size_nm": DEFAULT}, DEFAULT), ({}, FROM_INPUT)])
def test_a_fold_body(registry, raw, tmp_path, written, expected):
    # The carry is not read by the probe; it only has to be a legal fold.
    workflow = Workflow("f", [Source("raw", path=str(raw)), Reconstruct("view", "view-only", inputs=["raw"]),
                              Fold("acc", "view", "T", body=_body(written), output="p",
                                   carry={"init": "$item", "next": "$carry"})])
    with run(workflow, registry=registry, out_dir=tmp_path) as report:
        assert _ran_with(report, "acc") == expected


# -- replay ---------------------------------------------------------------------------------

@pytest.mark.parametrize("written", [{"pixel_size_nm": DEFAULT}, {}])
def test_a_replay_reproduces_the_value_that_ran(registry, raw, tmp_path, written):
    workflow = _chain(raw, written, tail=[Save("out", input="probe", fmt="tiff")])
    with run(workflow, registry=registry, out_dir=tmp_path / "a") as report:
        original = np.asarray(report.result("probe").data)
        ran = _ran_with(report, "probe")
        saved = report.receipts[0].primary
    replay = workflow_from_file(saved, registry=registry)
    # The replayed file writes the recorded value explicitly, even when it is the default.
    step = next(s for s in replay.workflow.steps if isinstance(s, Reconstruct) and s.reconstructor == "probe")
    assert step.params["pixel_size_nm"] == ran
    with run(replay.workflow, registry=registry, out_dir=tmp_path / "b", mode="replay") as again:
        assert _ran_with(again, step.id) == ran
        np.testing.assert_array_equal(np.asarray(again.result(step.id).data), original)


# -- the two real reconstructors ----------------------------------------------------------------

@pytest.mark.parametrize("plugin_id", ["monalisa", "monalisa-lattice"])
def test_monalisa_and_the_lattice_reconstructor(registry, plugin_id):
    plugin = registry.get_reconstructor(plugin_id)
    defaults = type(plugin).default_params()
    default = defaults["pixel_size_nm"]
    attrs = {"pixel_size_nm": FROM_INPUT}
    result = ArrayProcessingResult("deskewed", np.zeros((4, 8, 8), np.float32), ["Z", "Y", "X"])
    result.attrs = attrs
    data_obj = data_obj_from_result(result)

    written = plugin.prepare_params(data_obj, ExplicitParams(defaults, {"pixel_size_nm"}))
    assert written["pixel_size_nm"] == default                                   # as written
    left_out = plugin.prepare_params(data_obj, ExplicitParams(defaults, set()))
    assert left_out["pixel_size_nm"] == FROM_INPUT                               # from the input
    other = plugin.prepare_params(data_obj, ExplicitParams({**defaults, "pixel_size_nm": 65.0}, {"pixel_size_nm"}))
    assert other["pixel_size_nm"] == 65.0
    # Without the information (a plain dict: the GUI, or a copy) the old rule holds.
    assert plugin.prepare_params(data_obj, dict(defaults))["pixel_size_nm"] == FROM_INPUT
    assert plugin.prepare_params(data_obj, {**defaults, "pixel_size_nm": 65.0})["pixel_size_nm"] == 65.0


def test_the_walkthrough_chain_runs_with_the_input_s_voxel_size_when_it_writes_none(registry, tmp_path):
    from pathlib import Path
    import sys

    root = Path(__file__).resolve().parents[3] / "examples" / "improcess_workflows"
    sys.path.insert(0, str(root))
    try:
        from _synthetic import RECORDING_ATTRS, write_snouty_stack
    finally:
        sys.path.remove(str(root))
    stack = write_snouty_stack(tmp_path / "lapse.h5", timepoints=2, attrs=RECORDING_ATTRS)
    stack = stack[0] if isinstance(stack, tuple) else stack
    chain = Workflow.load(root / "walkthrough_chain.yaml")
    assert "pixel_size_nm" not in chain.step("mona").params
    with run(chain, registry=registry, out_dir=tmp_path / "a", bindings={"raw": str(stack)}) as report:
        recorded = [n["params"]["pixel_size_nm"] for n in graph_of(report.result("mona"))["nodes"].values()
                    if n.get("plugin_id") == "monalisa"]
    assert recorded == [200.0]
    chain.step("mona").params["pixel_size_nm"] = DEFAULT
    with run(chain, registry=registry, out_dir=tmp_path / "b", bindings={"raw": str(stack)}) as report:
        recorded = [n["params"]["pixel_size_nm"] for n in graph_of(report.result("mona"))["nodes"].values()
                    if n.get("plugin_id") == "monalisa"]
    assert recorded == [DEFAULT]                     # written, so used as written


# -- compatibility -----------------------------------------------------------------------------------

def test_a_third_party_call_without_the_information_behaves_as_before(registry):
    plugin = Plain()
    result = ArrayProcessingResult("r", np.zeros((4, 4), np.float32), ["Y", "X"])
    result.attrs = {"pixel_size_nm": FROM_INPUT}
    data_obj = data_obj_from_result(result)
    assert params_from_attrs(plugin, data_obj, {"pixel_size_nm": DEFAULT}, KEYS)["pixel_size_nm"] == FROM_INPUT
    assert params_from_attrs(plugin, data_obj, {}, KEYS)["pixel_size_nm"] == FROM_INPUT
    assert params_from_attrs(plugin, data_obj, {"pixel_size_nm": 65.0}, KEYS)["pixel_size_nm"] == 65.0
    assert params_from_attrs(plugin, data_obj, None, KEYS)["pixel_size_nm"] == FROM_INPUT


def test_a_plugin_that_copies_the_params_first_still_runs(registry, raw, tmp_path):
    # ``Plain`` drops the explicit set (dict(params)): today's rule, no error.
    with run(_chain(raw, {"pixel_size_nm": DEFAULT}, plugin="plain"), registry=registry, out_dir=tmp_path) as report:
        assert float(report.result("probe").attrs["ran_with_pixel_size_nm"]) == FROM_INPUT


def test_the_explicit_params_are_a_plain_dict_otherwise():
    params = ExplicitParams({"a": 1}, ["a"])
    assert params == {"a": 1} and isinstance(params, dict) and params.explicit == frozenset({"a"})
    assert dict(params) == {"a": 1} and not hasattr(dict(params), "explicit")
