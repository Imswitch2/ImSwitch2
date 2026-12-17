"""ultrack as a reproducible ImProcess step: the role model for running a
napari plugin's algorithm headless with its provenance.

Most tests replace ultrack by a fake run (CI does not install it); the last
ones run the real ultrack where it is installed (``pip install
'imswitch2[ultrack]'``) and check what a run must guarantee: the configuration
ultrack held is the intended one, the solver is named, two runs give the same
tracks, and the provenance node can say all of it.
"""

import numpy as np
import pytest

from imswitch.imcommon.model.tool_environment import array_digest
from imswitch.improcess.analysis import ultrack_tracking as kernel
from imswitch.improcess.model import provenance as prov
from imswitch.improcess.model.labels_result import LabelsResult
from imswitch.improcess.model.tracks_result import TracksResult
from imswitch.improcess.processors import track_ultrack
from imswitch.improcess.processors.base import normalize_processor_output
from imswitch.improcess.processors.track_ultrack.processor import UltrackTrackingProcessor

#: ultrack 0.8's own defaults, in its section names (what the fake hands the kernel).
BASE = {
    "segmentation": {"min_area": 100, "max_area": 1_000_000, "n_workers": 4, "min_frontier": 0.0,
                     "threshold": 0.5},
    "linking": {"max_distance": 15.0, "n_workers": 4, "max_neighbors": 5},
    "tracking": {"solver_name": "", "appear_weight": -0.001, "disappear_weight": -0.001,
                 "division_weight": -0.001, "n_threads": -1, "time_limit": 36000, "solution_gap": 0.001},
    "data": {"n_workers": 4, "working_dir": ".", "database": "sqlite"},
}


def _movie():
    labels = np.zeros((5, 64, 64), np.int32)
    for t in range(5):
        labels[t, 10 + 2 * t:20 + 2 * t, 10:20] = 1      # moves down
        labels[t, 40:50, 30 + 3 * t:40 + 3 * t] = 2      # moves right
    return LabelsResult("cells", labels, axis_labels=["T", "Y", "X"], axis_scales=[1.0, 0.5, 0.5],
                        scale_unit="µm")


def _fake_track(labels, params, *, overrides=None, poll=lambda: None, **_):
    poll()
    config = kernel.effective_config(params, BASE, overrides)
    rows = [[1, t, 15 + 2 * t, 15] for t in range(5)] + [[2, t, 45, 35 + 3 * t] for t in range(5)]
    return kernel.UltrackOutput(tracks=np.array(rows, float), graph={}, segments=np.asarray(labels),
                                config=config, wall_s=0.5, stages_s={"track": 0.4}, log="Using Coin-OR")


@pytest.fixture
def fake_ultrack(monkeypatch):
    monkeypatch.setattr(kernel, "ultrack_problem", lambda: "")
    monkeypatch.setattr(kernel, "track_labels", _fake_track)


def _run(source, params=None):
    processor = UltrackTrackingProcessor()
    params = dict(processor.default_params(), **(params or {}))
    out = processor.apply(source, params)
    return normalize_processor_output(out, source, processor, params, ())


# -- the configuration ---------------------------------------------------------

def test_the_solver_is_always_named_and_the_run_is_pinned_to_one_thread():
    config = kernel.effective_config({}, BASE)
    assert config["tracking"]["solver_name"] == "CBC"       # ultrack's "" means Gurobi-if-installed
    assert config["tracking"]["n_threads"] == 1
    assert config["segmentation"]["n_workers"] == config["linking"]["n_workers"] == 1
    assert config["tracking"]["time_limit"] == 600


def test_every_default_is_in_the_recorded_configuration():
    config = kernel.effective_config({"max_distance": 30.0}, BASE)
    assert config["linking"]["max_distance"] == 30.0
    assert config["segmentation"]["threshold"] == 0.5        # not exposed, still recorded


def test_overrides_reach_any_setting_and_a_typo_is_refused():
    config = kernel.effective_config({}, BASE, {"segmentation": {"threshold": 0.3}})
    assert config["segmentation"]["threshold"] == 0.3
    with pytest.raises(ValueError, match="unknown ultrack setting segmentation.treshold"):
        kernel.effective_config({}, BASE, {"segmentation": {"treshold": 0.3}})
    with pytest.raises(ValueError, match="unknown ultrack configuration section 'segmentation_config'"):
        kernel.effective_config({}, BASE, {"segmentation_config": {"threshold": 0.3}})


def test_an_unknown_solver_is_refused():
    with pytest.raises(ValueError, match="solver must be one of"):
        kernel.effective_config({"solver": "glpk"}, BASE)


# -- the step --------------------------------------------------------------------

def test_a_run_gives_tracks_and_track_labelled_segments_on_the_input_grid(fake_ultrack):
    source = _movie()
    tracks, segments = _run(source)
    assert isinstance(tracks, TracksResult) and tracks.n_tracks == 2
    assert tracks.coordinate_scale == [0.5, 0.5] and tracks.axis_names == ["t", "y", "x"]
    assert isinstance(segments, LabelsResult)
    assert segments.coordinate_space_uid == source.coordinate_space_uid


def test_the_node_records_parameters_software_and_digests(fake_ultrack):
    source = _movie()
    tracks, segments = _run(source, {"max_distance": 25.0})
    node = prov.output_node(tracks)
    assert node["plugin_id"] == "track-ultrack" and node["replayable"] is True
    assert node["params"]["max_distance"] == 25.0 and node["params"]["solver"] == "CBC"
    assert set(node["environment"]["packages"]) == {"ultrack", "mip", "gurobipy"}
    assert node["digests"]["inputs"] == [array_digest(source.data)]
    assert node["digests"]["outputs"] == {"tracks": array_digest(tracks.tracks),
                                          "labels": array_digest(segments.data)}
    assert tracks.metadata["ultrack_config"]["linking"]["max_distance"] == 25.0


def test_labels_without_a_leading_time_axis_are_refused_with_the_reason(fake_ultrack):
    flat = LabelsResult("one frame", np.zeros((32, 32), np.int32), axis_labels=["Y", "X"])
    ok, why = UltrackTrackingProcessor().check_inputs([flat])
    assert not ok and "axes T, Y, X" in why


def test_without_ultrack_the_panel_says_how_to_install_it(monkeypatch):
    monkeypatch.setattr(kernel, "ultrack_problem", lambda: "needs the optional 'ultrack' package")
    ok, why = UltrackTrackingProcessor().check_inputs([_movie()])
    assert not ok and "ultrack" in why


def test_a_cancelled_run_keeps_nothing_and_says_so():
    def executor(target, args, *, poll, timeout_s):
        poll()

    def cancel():
        raise KeyboardInterrupt("cancel")

    with pytest.raises(kernel.TrackingCancelled, match="nothing was kept"):
        kernel.track_labels(_movie().data, {}, poll=cancel, base_config=BASE, executor=executor)


def test_a_child_that_dies_is_reported_not_mistaken_for_an_empty_result():
    with pytest.raises(RuntimeError, match="ended without a result"):
        kernel.track_labels(_movie().data, {}, base_config=BASE, executor=lambda *a, **k: None)


def test_the_package_exports_the_processor():
    assert track_ultrack.UltrackTrackingProcessor is UltrackTrackingProcessor


def test_label_ids_that_int32_cannot_hold_are_refused_not_wrapped():
    labels = np.zeros((2, 8, 8), np.int64)
    labels[:, 0:2, 0:2] = 5
    labels[:, 5:7, 5:7] = 2**32 + 5          # int32 would make it 5: two cells merged

    def executor(*_args, **_kwargs):
        raise AssertionError("nothing may run on these labels")

    with pytest.raises(ValueError, match="relabel them first"):
        kernel.track_labels(labels, {}, base_config=BASE, executor=executor)
    with pytest.raises(ValueError, match="relabel them first"):
        kernel.track_labels(-labels, {}, base_config=BASE, executor=executor)


def test_a_channel_axis_is_not_tracked_as_z(monkeypatch):
    monkeypatch.setattr(kernel, "ultrack_problem", lambda: "")
    tcyx = LabelsResult("tcyx", np.zeros((3, 2, 8, 8), np.int32), axis_labels=["T", "C", "Y", "X"])
    ok, why = UltrackTrackingProcessor().check_inputs([tcyx])
    assert not ok and "T, Z, Y, X" in why


def test_the_parent_never_imports_ultrack_the_child_reads_its_defaults(monkeypatch):
    import json
    import sys

    monkeypatch.setitem(sys.modules, "ultrack", None)     # any import in this process would fail
    seen = {}

    def executor(target, args, *, poll, timeout_s):
        seen["spec"] = json.loads(args[1])

    with pytest.raises(RuntimeError, match="ended without a result"):
        kernel.track_labels(_movie().data, {"max_distance": 20.0}, overrides={"data": {"n_workers": 1}},
                            executor=executor)
    assert seen["spec"]["config"] is None
    assert seen["spec"]["params"] == {"max_distance": 20.0}
    assert seen["spec"]["overrides"] == {"data": {"n_workers": 1}}
    assert kernel.ultrack_problem() != ""                 # found, not imported: None in sys.modules
    with pytest.raises(ValueError, match="solver"):       # the exposed params are still checked here
        kernel.track_labels(_movie().data, {"solver": "glpk"}, executor=executor)


def test_a_division_written_as_a_bare_parent_id_is_one_parent():
    assert kernel._parents(3) == [3] and kernel._parents(np.int64(3)) == [3] and kernel._parents([1, 2]) == [1, 2]
    rows = np.array([[1, 0, 5, 5], [1, 1, 5, 5], [2, 2, 3, 5], [3, 2, 7, 5]], float)
    tracks = TracksResult(name="division", tracks=rows, graph={2: 1, 3: np.int64(1)}, axis_names=["t", "y", "x"])
    assert tracks.graph == {2: [1], 3: [1]}


# -- the real ultrack ----------------------------------------------------------------

real = pytest.mark.skipif(kernel.ultrack_problem() != "", reason="ultrack is not installed")


@real
def test_real_ultrack_tracks_two_cells_and_repeats_exactly():
    source = _movie()
    first_tracks, first_segments = _run(source)
    second_tracks, second_segments = _run(source)
    assert first_tracks.n_tracks == 2
    assert sorted(np.unique(first_segments.data).tolist()) == [0, 1, 2]
    node = prov.output_node(first_tracks)
    assert node["environment"]["packages"]["ultrack"]
    assert node["digests"]["outputs"] == prov.output_node(second_tracks)["digests"]["outputs"]
    assert first_tracks.metadata["ultrack_config"]["tracking"]["solver_name"] == "CBC"


@real
def test_real_ultrack_refuses_a_configuration_it_would_ignore():
    from ultrack import MainConfig

    base = MainConfig().model_dump(mode="json", by_alias=True)
    with pytest.raises(ValueError, match="unknown ultrack setting"):
        kernel.effective_config({}, base, {"tracking": {"solver": "CBC"}})


@real
def test_real_ultrack_follows_a_cell_that_divides():
    labels = np.zeros((6, 64, 64), np.int32)
    for t in range(3):
        labels[t, 20:36, 20:36] = 1
    for t in range(3, 6):
        labels[t, 10:22, 22:34] = 1
        labels[t, 36:48, 22:34] = 2
    source = LabelsResult("dividing", labels, axis_labels=["T", "Y", "X"])
    tracks, segments = _run(source, {"min_area": 20, "max_distance": 30.0})
    assert tracks.n_tracks >= 2
    assert all(parents for parents in tracks.graph.values())
    assert segments.data.shape == labels.shape


@real
def test_real_ultrack_reports_an_override_it_does_not_know():
    with pytest.raises(RuntimeError, match="unknown ultrack setting tracking.solver"):
        kernel.track_labels(_movie().data, {}, overrides={"tracking": {"solver": "CBC"}}, timeout_s=300)
