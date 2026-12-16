"""The COMET drift-correction processor (optional ``comet-smlm`` package)."""

import os
import sys
import types

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.imcommon.model.cancellation import (
    CancelToken,
    OperationCancelled,
    clearCurrentCancelToken,
    setCurrentCancelToken,
)
from imswitch.improcess.analysis.smlm_comet import FiducialCandidate
from imswitch.improcess.model import LocalizationResult, localizations_from_columns
from imswitch.improcess.processors import available_processor_ids
from imswitch.improcess.processors.smlm_drift import DriftCorrectedLocalizationResult
from imswitch.improcess.processors.smlm_drift_comet import (
    INSTALL_HINT,
    TARGET_SIGMA_NM,
    SmlmCometDriftProcessor,
    comet_installed,
    comet_problem,
)
from imswitch.improcess.processors.smlm_drift_comet.processor import (
    PAIR_WARNING_THRESHOLD,
    ProgressReporter,
    summarize_run,
)

N_EMITTERS = 60


@pytest.fixture(scope="module")
def qapp():
    from qtpy import QtWidgets

    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def roomy_machine(monkeypatch):
    """A machine with memory to spare, so no test depends on the one it runs on."""
    from imswitch.improcess.analysis import smlm_comet

    monkeypatch.setattr(smlm_comet, "system_memory", lambda: (64 * 10**9, 10**9))


def _small_machine(monkeypatch, physical_gb=1.0, resident_gb=0.2):
    from imswitch.improcess.analysis import smlm_comet

    monkeypatch.setattr(
        smlm_comet, "system_memory", lambda: (int(physical_gb * 1e9), int(resident_gb * 1e9))
    )


def _drifting_cloud(n_frames=40, drift_per_frame=(4.0, -3.0, 0.0), seed=0, with_z=False):
    """A fixed emitter pattern re-observed every frame under linear drift."""
    rng = np.random.default_rng(seed)
    base_x = rng.uniform(0, 4000, N_EMITTERS)
    base_y = rng.uniform(0, 4000, N_EMITTERS)
    base_z = rng.uniform(-400, 400, N_EMITTERS) if with_z else np.zeros(N_EMITTERS)
    frames = np.repeat(np.arange(n_frames), N_EMITTERS)
    columns = {
        "frame": frames,
        "x_nm": np.tile(base_x, n_frames) + frames * drift_per_frame[0],
        "y_nm": np.tile(base_y, n_frames) + frames * drift_per_frame[1],
        "z_nm": np.tile(base_z, n_frames) + frames * drift_per_frame[2],
        "photons": np.full(frames.size, 1000.0),
    }
    return localizations_from_columns(columns)


def _result(locs, name="storm", **kwargs):
    return LocalizationResult(name, locs, pixel_size_nm=100.0, **kwargs)


#: Eight windows over the 40-frame cloud, on the CPU kernel so the test does
#: not depend on what GPU the machine has.
_PARAMS = {"window_mode": "windows", "window_size": 8, "backend": "cpu"}


def _slope(trace, frames):
    span = frames[-1] - frames[0]
    return (trace[-1] - trace[0]) / span


def _fake_comet(captured: dict, n_frames=40, estimated_pairs=1234, knot_drift=(0.0, 0.0, 0.0)):
    """A stand-in ``comet`` module that records what it was called with.

    Its ``comet_run_kd`` reports a few progress stages the way the real one
    does before returning a flat drift.
    """

    class Details:
        frame_range = (0, n_frames - 1)
        backend = "cpu"
        n_pairs = 1234
        sigma_accepted_nm = TARGET_SIGMA_NM
        auto_downsampled = False
        timings_s = {"pairs": 0.1, "optimization": 0.2}
        knot_frames = np.linspace(2.0, n_frames - 3.0, 8)
        knot_drift_nm = np.tile(np.asarray(knot_drift, dtype=float), (8, 1))
        segmentation = None

    def comet_run_kd(dataset, **kwargs):
        captured.update(kwargs)
        captured["dataset"] = np.array(dataset, copy=True)
        progress = kwargs.get("progress")
        if progress is not None:
            progress("segmentation", {"n_segments": 8, "n_locs_valid": len(dataset),
                                      "median_locs_per_segment": 300.0})
            progress("pairs_start", {"n_locs_valid": len(dataset), "radius_nm": 300.0})
            progress("pairs_done", {"n_pairs": 1234, "auto_downsampled": False,
                                    "max_locs_per_segment": None})
            progress("run_start", {"run": 1, "sigma_nm": 100.0, "n_failures": 0})
            for count in range(1, 51):
                progress("evaluation", {"run": 1, "sigma_nm": 100.0,
                                        "n_evaluations": count, "cost": -1.5})
            progress("run_end", {"run": 1, "sigma_nm": 100.0, "success": True,
                                 "nit": 12, "nfev": 50, "accepted": True})
            progress("interpolation", {"n_valid_segments": 8})
            progress("apply", {"n_locs": len(dataset)})
        drift = np.zeros((n_frames, 4))
        drift[:, 3] = np.arange(n_frames)
        return drift, Details()

    fake = types.ModuleType("comet")
    fake.comet_run_kd = comet_run_kd
    fake.estimate_pairs = lambda coordinates, radius: estimated_pairs
    fake.available_backends = lambda: ["cpu"]
    fake.__version__ = "fake"
    return fake


# --- no package needed ---------------------------------------------------------


def test_comet_processor_is_registered_and_accepts_only_localizations():
    assert "smlm-drift-comet" in available_processor_ids()
    processor = SmlmCometDriftProcessor()
    assert processor.accepts(_result(_drifting_cloud()))

    from imswitch.improcess.model.result import ProcessingResult

    image = ProcessingResult(name="img", data=np.zeros((4, 4)), axis_labels=["Y", "X"])
    assert not processor.accepts(image)


def test_the_panel_defaults_to_500_localizations_per_window():
    defaults = SmlmCometDriftProcessor.default_params()
    assert defaults["window_mode"] == "localizations"
    assert defaults["window_size"] == 500
    # The former advanced group is gone from the contract; the two settings a
    # script may still want are accepted without being offered.
    assert set(defaults) == {
        "window_mode", "window_size", "max_drift_nm", "backend", "stage",
        "input_mode", "group_radius_nm", "group_dark_frames", "keep_percent",
        "exclude_discs_nm", "allow_over_budget",
    }
    assert defaults["stage"] == "run"
    assert SmlmCometDriftProcessor.param_keys() == set(defaults) | {"max_locs_per_window", "seed"}


def test_a_non_positive_window_size_is_refused_before_the_package_is_needed(monkeypatch):
    monkeypatch.setitem(sys.modules, "comet", None)
    with pytest.raises(ValueError, match="positive count"):
        SmlmCometDriftProcessor().apply(
            _result(_drifting_cloud()), {"window_size": 0, "backend": "cpu"}
        )


def test_missing_package_fails_with_the_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "comet", None)
    assert comet_installed() is False
    assert INSTALL_HINT in comet_problem()
    with pytest.raises(RuntimeError, match="comet-smlm") as info:
        SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), _PARAMS)
    assert INSTALL_HINT in str(info.value)


def test_a_broken_install_is_reported_as_broken_not_missing(monkeypatch):
    import importlib

    original = importlib.import_module

    def explode(name, package=None):
        if name == "comet":
            raise OSError("numba could not load its DLL")
        return original(name, package)

    monkeypatch.setattr(importlib, "import_module", explode)
    problem = comet_problem()
    assert "installed but cannot be imported" in problem
    assert "numba could not load its DLL" in problem
    assert INSTALL_HINT in problem


def test_check_inputs_refuses_a_run_without_the_package(monkeypatch):
    monkeypatch.setitem(sys.modules, "comet", None)
    ok, reason = SmlmCometDriftProcessor().check_inputs([_result(_drifting_cloud())])
    assert ok is False
    assert "comet-smlm" in reason

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    assert SmlmCometDriftProcessor().check_inputs([_result(_drifting_cloud())]) == (True, "")


def test_the_widget_says_so_and_disables_its_controls_without_the_package(monkeypatch, qapp):
    from qtpy import QtWidgets

    monkeypatch.setitem(sys.modules, "comet", None)
    widget = SmlmCometDriftProcessor().make_param_widget(None)
    labels = [label.text() for label in widget.findChildren(QtWidgets.QLabel)]
    assert any("comet-smlm" in text for text in labels)
    assert widget.problem
    assert not widget.form.isEnabled()
    assert widget.installEdit.text() == INSTALL_HINT
    # The declared defaults are what the (disabled) controls hold; the stage
    # is the panel's own business (estimate first) and declared volatile.
    values = widget.get_values()
    assert values.pop("stage") == "estimate"
    defaults = SmlmCometDriftProcessor.default_params()
    defaults.pop("stage")
    assert values == defaults


def test_check_again_enables_the_widget_once_the_package_appears(monkeypatch, qapp):
    monkeypatch.setitem(sys.modules, "comet", None)
    widget = SmlmCometDriftProcessor().make_param_widget(None)
    changes = []
    widget.sigRunStateChanged.connect(lambda: changes.append(True))

    widget.recheck()
    assert widget.problem and not widget.form.isEnabled()
    assert changes == []  # still missing: nothing to re-decide

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    widget.recheck()
    assert widget.problem == ""
    assert widget.form.isEnabled()
    assert widget.availabilityBox.isHidden()
    assert changes == [True]


def test_the_panel_keeps_run_off_until_the_package_is_found(monkeypatch, qapp):
    from imswitch.improcess.view.ResultProcessorWidget import ResultProcessorWidget

    monkeypatch.setitem(sys.modules, "comet", None)
    panel = ResultProcessorWidget(SmlmCometDriftProcessor())
    panel.setCurrentResult(_result(_drifting_cloud()))
    assert not panel.runButton.isEnabled()
    assert "comet-smlm" in panel.statusLabel.text()

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    panel.paramWidget.recheck()
    assert panel.runButton.isEnabled()
    assert "comet-smlm" not in panel.statusLabel.text()


def test_apply_hands_comet_the_fixed_target_sigma_and_its_own_defaults(monkeypatch):
    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured))

    corrected = SmlmCometDriftProcessor().apply(
        _result(_drifting_cloud()), SmlmCometDriftProcessor.default_params()
    )

    assert captured["segmentation_mode"] == 1  # localizations per window
    assert captured["segmentation_var"] == 500
    assert captured["max_drift_nm"] == 300.0
    assert captured["target_sigma_nm"] == TARGET_SIGMA_NM == 10.0
    assert captured["mode"] is None  # auto
    # Not passed, so COMET's own: initial sigma = max drift / 3, no boxcar,
    # cubic interpolation.
    for key in ("initial_sigma_nm", "boxcar_width", "interpolation_method"):
        assert key not in captured
    assert captured["max_locs_per_segment"] is None
    assert captured["random_state"] is None
    assert corrected.metadata["drift_target_sigma_nm"] == 10.0
    assert corrected.metadata["drift_windows"] == 8


def test_the_extra_keys_reach_comet_without_being_in_the_panel(monkeypatch):
    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured))
    SmlmCometDriftProcessor().apply(
        _result(_drifting_cloud()),
        {**_PARAMS, "max_locs_per_window": 100, "seed": 7},
    )
    assert captured["max_locs_per_segment"] == 100
    assert captured["random_state"] == 7


def test_the_pair_estimate_and_the_progress_are_printed_for_the_panel(monkeypatch, capsys):
    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured))

    corrected = SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), _PARAMS)

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Estimated pairs within 300 nm: 1,234"
    assert not any(line.startswith("Warning") for line in lines)
    assert "8 windows over 2,400 localizations (median 300 per window)" in lines
    assert "Searching pairs within 300 nm..." in lines
    assert "1,234 pairs found" in lines
    assert "Optimizer step 1: kernel 100 nm" in lines
    # Fifty evaluations thinned to two lines, not fifty.
    assert [line for line in lines if "evaluations, cost" in line] == [
        "  step 1: 25 evaluations, cost -1.5",
        "  step 1: 50 evaluations, cost -1.5",
    ]
    assert "  step 1 done at 100 nm: accepted after 12 iterations (50 evaluations)" in lines
    assert "Correcting 2,400 localizations" in lines
    assert corrected.metadata["drift_pairs_estimated"] == 1234


def test_a_huge_pair_estimate_is_warned_about_before_the_run(monkeypatch, capsys):
    huge = PAIR_WARNING_THRESHOLD + 1
    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}, estimated_pairs=huge))
    warnings = []
    processor = SmlmCometDriftProcessor()
    monkeypatch.setattr(processor._logger, "warning", lambda message, *a: warnings.append(message))

    corrected = processor.apply(_result(_drifting_cloud()), _PARAMS)

    out = capsys.readouterr().out
    assert f"Warning: {huge:,} pairs is very many" in out
    assert len(warnings) == 1 and "max drift" in warnings[0]
    assert corrected.metadata["drift_pairs_estimated"] == huge


def test_a_comet_without_an_estimate_runs_without_one(monkeypatch, capsys):
    fake = _fake_comet({})
    del fake.estimate_pairs
    monkeypatch.setitem(sys.modules, "comet", fake)
    # The real package may already be imported in this process; its
    # estimator must not be found behind the stand-in's back.
    monkeypatch.setitem(sys.modules, "comet.core.pair_indices", None)

    corrected = SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), _PARAMS)

    assert "Estimated pairs" not in capsys.readouterr().out
    assert corrected.metadata["drift_pairs_estimated"] is None


def test_the_reporter_says_when_windows_were_capped_and_a_step_was_rejected():
    assert ProgressReporter.describe(
        "pairs_done", {"n_pairs": 5000, "auto_downsampled": True, "max_locs_per_segment": 900}
    ) == "5,000 pairs found; windows were capped to 900 localizations to fit in memory"
    assert ProgressReporter.describe(
        "run_end", {"run": 3, "sigma_nm": 10.0, "accepted": False, "nit": 4, "nfev": 9}
    ) == "  step 3 done at 10 nm: not accepted after 4 iterations (9 evaluations)"
    assert ProgressReporter.describe("done", {"details": None}) == ""


def test_the_widget_shows_what_the_run_prints(monkeypatch, qapp):
    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    widget = SmlmCometDriftProcessor().make_param_widget(None)
    widget.output_appended("Estimated pairs within 300 nm: 1,234\n")
    widget.output_appended("8 windows")
    assert widget.logView.toPlainText() == "Estimated pairs within 300 nm: 1,234\n8 windows"
    widget.before_run()
    assert widget.logView.toPlainText() == ""


def test_the_estimate_stage_counts_and_publishes_nothing_and_the_run_reuses_it(monkeypatch, capsys):
    from imswitch.improcess.processors.base import normalize_processor_output

    calls = []
    fake = _fake_comet({})
    fake.estimate_pairs = lambda coordinates, radius: calls.append(radius) or 1234
    monkeypatch.setitem(sys.modules, "comet", fake)
    processor = SmlmCometDriftProcessor()
    result = _result(_drifting_cloud())

    output = processor.apply(result, {**_PARAMS, "stage": "estimate"})

    assert normalize_processor_output(output) == ()
    assert processor.last_estimate.pairs == 1234
    assert processor.last_estimate.matches(result.result_uid, result.count, 300.0)
    out = capsys.readouterr().out
    assert "Estimated pairs within 300 nm: 1,234" in out
    assert "Pairs estimated; nothing was corrected." in out
    assert calls == [300.0]

    corrected = processor.apply(result, _PARAMS)
    assert calls == [300.0]  # the same table at the same radius: not counted again
    assert corrected.metadata["drift_pairs_estimated"] == 1234

    processor.apply(result, {**_PARAMS, "max_drift_nm": 200.0})
    assert calls == [300.0, 200.0]  # another radius: counted afresh


def test_the_panel_button_estimates_first_then_runs(monkeypatch, qapp):
    from imswitch.improcess.processors.base import normalize_processor_output
    from imswitch.improcess.view.ResultProcessorWidget import ResultProcessorWidget

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    processor = SmlmCometDriftProcessor()
    panel = ResultProcessorWidget(processor)
    result = _result(_drifting_cloud())
    panel.setCurrentResult(result)
    widget = panel.paramWidget

    assert panel.runButton.text() == "Estimate pairs"
    params = panel.parameterValues()
    assert params["stage"] == "estimate"

    # What the controller does with that click, in short.
    widget.before_run()
    assert normalize_processor_output(processor.apply(result, params)) == ()
    widget.after_run([], [])

    assert panel.runButton.text() == "Run COMET"
    assert panel.parameterValues()["stage"] == "run"
    assert widget.statusLabel.text() == "1,234 pairs within 300 nm."
    assert widget.no_results_status() == "Pairs estimated. Press Run COMET to correct the drift."

    # The count is only good for this table at this radius.
    widget.driftSpin.setValue(200.0)
    assert panel.runButton.text() == "Estimate pairs"
    assert widget.estimate is None
    widget.driftSpin.setValue(300.0)
    widget.after_run([], [])
    assert panel.runButton.text() == "Run COMET"
    panel.setCurrentResult(_result(_drifting_cloud(n_frames=10)))
    assert panel.runButton.text() == "Estimate pairs"


def test_a_huge_estimate_is_said_in_the_panel(monkeypatch, qapp):
    huge = PAIR_WARNING_THRESHOLD + 1
    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}, estimated_pairs=huge))
    processor = SmlmCometDriftProcessor()
    monkeypatch.setattr(processor._logger, "warning", lambda *a: None)
    widget = processor.make_param_widget(None)
    result = _result(_drifting_cloud())
    widget.setResult(result)

    processor.apply(result, {**_PARAMS, "stage": "estimate"})
    widget.after_run([], [])

    assert widget.statusLabel.text().startswith(f"{huge:,} pairs within 300 nm. Warning:")
    assert widget.run_label() == "Run COMET"


def test_a_count_made_for_another_table_is_not_adopted(monkeypatch, qapp):
    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    processor = SmlmCometDriftProcessor()
    widget = processor.make_param_widget(None)
    widget.setResult(_result(_drifting_cloud()))

    processor.apply(_result(_drifting_cloud(n_frames=10)), {**_PARAMS, "stage": "estimate"})
    widget.after_run([], [])

    assert widget.estimate is None
    assert widget.run_label() == "Estimate pairs"


def test_the_controller_shows_the_widgets_word_for_a_run_that_made_nothing():
    from types import SimpleNamespace

    from imswitch.improcess.controller.ResultProcessorController import finish_run

    statuses = []
    panel = SimpleNamespace(
        processor=SimpleNamespace(id="x"),
        paramWidget=SimpleNamespace(no_results_status=lambda: "Pairs estimated."),
        setStatusText=statuses.append,
        setCurrentResult=lambda r: None,
    )
    finish_run(panel, SimpleNamespace(), panel.processor, [object()], [], [], None)
    assert statuses == ["Pairs estimated."]

    panel.paramWidget = SimpleNamespace()
    finish_run(panel, SimpleNamespace(), panel.processor, [object()], [], [], None)
    assert statuses[-1] == "The processor produced no results."


def test_summarize_run_reads_the_recorded_metadata():
    line = summarize_run(
        {
            "drift_method": "comet",
            "drift_backend": "cpu",
            "drift_windows": 8,
            "drift_pairs": 97622,
            "drift_max_nm": 78.0,
            "drift_timings_s": {"pairs": 0.25, "optimization": 0.5},
        }
    )
    assert line == "cpu backend, 8 windows, 97622 pairs, max drift 78.0 nm, 0.8 s"
    assert summarize_run({}) == ""


# --- what the drift is estimated from, and what it is applied to ---------------


def _blinking_cloud(n_emitters=50, n_frames=30, seed=3):
    """Emitters that each light up for two consecutive frames, at random times."""
    rng = np.random.default_rng(seed)
    x = rng.uniform(0, 20000, n_emitters)
    y = rng.uniform(0, 20000, n_emitters)
    start = rng.integers(0, n_frames - 1, n_emitters)
    start[:2] = (0, n_frames - 2)
    frames = np.concatenate([start, start + 1])
    order = np.argsort(frames, kind="stable")
    return localizations_from_columns(
        {
            "frame": frames[order],
            "x_nm": np.concatenate([x, x + 1.0])[order],
            "y_nm": np.concatenate([y, y - 1.0])[order],
            "z_nm": np.zeros(2 * n_emitters),
            "photons": np.full(2 * n_emitters, 1000.0),
        }
    )


def test_a_share_is_estimated_from_and_every_row_is_corrected(monkeypatch, capsys):
    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured, knot_drift=(5.0, -2.0, 0.0)))
    result = _result(_drifting_cloud())

    corrected = SmlmCometDriftProcessor().apply(result, {**_PARAMS, "keep_percent": 25})

    first = captured["dataset"]
    assert len(first) == 600  # a quarter of the 2400 rows went to COMET
    assert corrected.count == result.count == 2400  # and all of them were corrected
    np.testing.assert_allclose(corrected.locs.x_nm, result.locs.x_nm - 5.0, atol=1e-3)
    np.testing.assert_allclose(corrected.locs.y_nm, result.locs.y_nm + 2.0, atol=1e-3)
    meta = corrected.metadata
    assert meta["drift_keep_percent"] == 25.0
    assert meta["drift_seed"] == 0
    assert meta["drift_input_rows"] == 600
    assert (
        "Estimating from 600 of 2,400 localizations (a random 25 % kept); "
        "the drift is applied to all of them."
    ) in capsys.readouterr().out
    assert "estimated from 600 localizations" in summarize_run(meta)

    # The same share every time; another seed draws another.
    SmlmCometDriftProcessor().apply(result, {**_PARAMS, "keep_percent": 25})
    np.testing.assert_array_equal(captured["dataset"], first)
    seeded = SmlmCometDriftProcessor().apply(result, {**_PARAMS, "keep_percent": 25, "seed": 7})
    assert not np.array_equal(captured["dataset"], first)
    assert seeded.metadata["drift_seed"] == 7
    assert captured["random_state"] == 7


def test_keep_percent_outside_1_to_100_is_refused(monkeypatch):
    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    for bad in (0, 101):
        with pytest.raises(ValueError, match="keep_percent"):
            SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), {**_PARAMS, "keep_percent": bad})


def test_group_means_are_estimated_from_and_every_row_is_corrected(monkeypatch):
    captured = {}
    monkeypatch.setitem(
        sys.modules, "comet", _fake_comet(captured, n_frames=30, knot_drift=(3.0, 0.0, 0.0))
    )
    result = _result(_blinking_cloud())

    corrected = SmlmCometDriftProcessor().apply(
        result, {**_PARAMS, "input_mode": "groups", "group_radius_nm": 20.0}
    )

    assert len(captured["dataset"]) == 50  # one mean per emitter, not its two rows
    assert corrected.count == 100
    np.testing.assert_allclose(corrected.locs.x_nm, result.locs.x_nm - 3.0, atol=1e-3)
    assert corrected.metadata["drift_input_mode"] == "groups"
    assert corrected.metadata["drift_input_groups"] == 50
    assert corrected.metadata["drift_input_rows"] == 50
    assert "estimated from 50 group means" in summarize_run(corrected.metadata)

    with pytest.raises(ValueError, match="Unknown input mode"):
        SmlmCometDriftProcessor().apply(result, {**_PARAMS, "input_mode": "clusters"})


def test_an_excluded_disc_leaves_the_estimate_and_is_corrected_all_the_same(monkeypatch):
    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured, knot_drift=(5.0, 0.0, 0.0)))
    locs = _drifting_cloud(drift_per_frame=(0.0, 0.0, 0.0))
    result = _result(locs)
    disc = [float(locs.x_nm[0]), float(locs.y_nm[0]), 1.0]  # one emitter: 40 rows

    corrected = SmlmCometDriftProcessor().apply(result, {**_PARAMS, "exclude_discs_nm": [disc]})

    assert len(captured["dataset"]) == 2400 - 40
    assert not np.any(
        np.hypot(captured["dataset"][:, 0] - disc[0], captured["dataset"][:, 1] - disc[1]) <= 1.0
    )
    assert corrected.count == 2400
    np.testing.assert_allclose(corrected.locs.x_nm, locs.x_nm - 5.0, atol=1e-3)  # the bead too
    assert corrected.metadata["drift_excluded_rows"] == 40
    assert corrected.metadata["drift_exclude_discs_nm"] == [disc]

    with pytest.raises(ValueError, match="excluded disc"):
        SmlmCometDriftProcessor().apply(result, {**_PARAMS, "exclude_discs_nm": [[0.0, 0.0]]})
    with pytest.raises(ValueError, match="Every localization lies inside"):
        SmlmCometDriftProcessor().apply(
            result, {**_PARAMS, "exclude_discs_nm": [[2000.0, 2000.0, 1e6]]}
        )


def test_a_count_is_only_good_for_the_rows_it_was_made_from(monkeypatch):
    calls = []
    fake = _fake_comet({})
    fake.estimate_pairs = lambda coordinates, radius: calls.append(len(coordinates)) or 1234
    monkeypatch.setitem(sys.modules, "comet", fake)
    processor = SmlmCometDriftProcessor()
    result = _result(_drifting_cloud())

    processor.apply(result, {**_PARAMS, "stage": "estimate", "keep_percent": 50})
    processor.apply(result, {**_PARAMS, "keep_percent": 50})
    assert calls == [1200]  # the run reused the count of the same share
    processor.apply(result, _PARAMS)
    assert calls == [1200, 2400]  # all of them: counted afresh


# --- memory --------------------------------------------------------------------


def test_the_estimate_says_the_memory_and_a_run_over_budget_is_refused(monkeypatch, capsys):
    from imswitch.improcess.processors.base import ProcessorInputError

    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured))
    _small_machine(monkeypatch)  # 1 GB: the 256 MiB floor alone leaves no reserve
    processor = SmlmCometDriftProcessor()
    result = _result(_drifting_cloud())

    processor.apply(result, {**_PARAMS, "stage": "estimate"})
    assert processor.last_memory.verdict == "possible"
    assert "over the comfortable memory budget" in capsys.readouterr().out

    with pytest.raises(ProcessorInputError) as refused:
        processor.apply(result, _PARAMS)
    message = str(refused.value)
    assert "over the comfortable memory budget" in message
    assert "Keep localizations" in message and "allow_over_budget" in message
    assert "dataset" not in captured  # COMET was never started

    corrected = processor.apply(result, {**_PARAMS, "allow_over_budget": True})
    assert corrected.count == result.count
    assert corrected.metadata["drift_memory_verdict"] == "possible"
    assert corrected.metadata["drift_memory_gb"] > 0.25


def test_more_than_the_machine_has_is_said_and_can_still_be_overridden(monkeypatch):
    from imswitch.improcess.processors.base import ProcessorInputError

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    _small_machine(monkeypatch, physical_gb=0.1, resident_gb=0.05)
    processor = SmlmCometDriftProcessor()
    result = _result(_drifting_cloud())

    with pytest.raises(ProcessorInputError, match="more than this machine's 0.1 GB"):
        processor.apply(result, _PARAMS)
    assert processor.last_memory.verdict == "impossible"
    assert processor.apply(result, {**_PARAMS, "allow_over_budget": True}).count == result.count


def test_within_budget_runs_and_without_psutil_nothing_is_refused(monkeypatch):
    from imswitch.improcess.analysis import smlm_comet

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    corrected = SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), _PARAMS)
    assert corrected.metadata["drift_memory_verdict"] == "fits"

    monkeypatch.setattr(smlm_comet, "system_memory", lambda: None)
    corrected = SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), _PARAMS)
    assert corrected.metadata["drift_memory_verdict"] is None
    assert corrected.metadata["drift_memory_gb"] is None


def test_no_pairs_at_all_is_refused_before_comet_starts(monkeypatch):
    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured, estimated_pairs=0))
    with pytest.raises(ValueError, match="No two localizations lie within 300 nm"):
        SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), _PARAMS)
    assert "dataset" not in captured


def test_the_panel_asks_before_a_run_over_budget(monkeypatch, qapp):
    from imswitch.improcess.view.ResultProcessorWidget import ResultProcessorWidget

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    _small_machine(monkeypatch)
    processor = SmlmCometDriftProcessor()
    panel = ResultProcessorWidget(processor)
    result = _result(_drifting_cloud())
    panel.setCurrentResult(result)
    widget = panel.paramWidget
    requested = []
    panel.sigRunRequested.connect(lambda inputs, params: requested.append(params))
    questions = []

    # The estimate itself is never questioned.
    widget.ask = lambda text: questions.append(text) or False
    panel._run()
    assert [params["stage"] for params in requested] == ["estimate"] and questions == []
    widget.before_run()
    processor.apply(result, requested[-1])
    widget.after_run([], [])

    assert widget.memory.verdict == "possible"
    assert "over the comfortable memory budget" in widget.memoryLabel.text()
    assert not widget.memoryLabel.isHidden()
    assert panel.runButton.text() == "Run COMET"

    panel._run()  # answered no: nothing runs
    assert len(requested) == 1 and len(questions) == 1
    assert "Run anyway?" in questions[0]
    assert widget.statusLabel.text() == "Not run: over the memory budget."
    assert widget.get_values()["allow_over_budget"] is False

    widget.ask = lambda text: questions.append(text) or True
    panel._run()  # answered yes: the run is asked for, allowed over budget
    assert len(requested) == 2
    assert requested[-1]["stage"] == "run" and requested[-1]["allow_over_budget"] is True

    # A yes is for that estimate only.
    widget.keepSlider.setValue(50)
    assert widget.get_values()["allow_over_budget"] is False
    assert panel.runButton.text() == "Estimate pairs"
    assert widget.memoryLabel.isHidden()


def test_within_budget_the_panel_does_not_ask(monkeypatch, qapp):
    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    processor = SmlmCometDriftProcessor()
    widget = processor.make_param_widget(None)
    result = _result(_drifting_cloud())
    widget.setResult(result)
    widget.ask = lambda text: pytest.fail("asked within budget")

    processor.apply(result, {**widget.get_values(), "backend": "cpu"})
    widget.after_run([], [])

    assert widget.memory.fits and "within budget" in widget.memoryLabel.text()
    assert widget.confirm_run() is True


def test_what_is_estimated_from_voids_the_count_in_the_panel(monkeypatch, qapp):
    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    processor = SmlmCometDriftProcessor()
    widget = processor.make_param_widget(None)
    result = _result(_drifting_cloud())
    widget.setResult(result)
    widget.keepSlider.setValue(50)
    assert widget.keepLabel.text() == "50 %"

    def estimate():
        processor.apply(result, {**widget.get_values(), "backend": "cpu"})
        widget.after_run([], [])
        assert widget.run_label() == "Run COMET"

    estimate()
    assert widget.estimate.input_key[2] == (50.0, 0)
    widget.keepSlider.setValue(40)
    assert widget.run_label() == "Estimate pairs"
    estimate()
    widget.inputCombo.setCurrentIndex(widget.inputCombo.findData("groups"))
    assert widget.run_label() == "Estimate pairs"
    assert not widget.groupRow.isHidden()
    widget.inputCombo.setCurrentIndex(widget.inputCombo.findData("localizations"))
    assert widget.groupRow.isHidden()
    estimate()
    widget.setFiducials([FiducialCandidate(1.0, 2.0, 30.0, 400)])
    assert widget.run_label() == "Estimate pairs"


# --- progress ------------------------------------------------------------------


def test_a_run_reports_its_step_kernel_width_and_fraction_to_the_panel(monkeypatch, qapp):
    from imswitch.improcess.processors.execution import execute_run
    from imswitch.improcess.view.ResultProcessorWidget import ResultProcessorWidget

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    processor = SmlmCometDriftProcessor()
    assert processor.reports_progress
    events = []

    outcome = execute_run(
        processor, [_result(_drifting_cloud())], dict(_PARAMS), None,
        on_output=lambda text: None, on_progress=events.append,
    )

    assert len(outcome.results) == 1 and not outcome.failures
    texts = [event.text for event in events]
    # Max drift 300 nm to the 10 nm target: about 7 steps, 13 at the most.
    assert "Step 1 of ~7 (≤ 13) · σ 100.0 nm" in texts
    assert texts[-1] == "Done" and events[-1].completed == events[-1].total == 1000
    fractions = [event.fraction for event in events]
    assert fractions == sorted(fractions)
    # Fifty evaluations of one step move nothing: they are one event, not fifty.
    assert len(events) < 15

    panel = ResultProcessorWidget(processor)
    panel.setRunning(True)
    assert panel.progressLabel.text() == "Starting…"
    step = next(event for event in events if event.text.startswith("Step 1"))
    panel.setProgressEvent(step)
    assert panel.progressLabel.text() == step.text
    assert panel.progressBar.maximum() == 1000 and panel.progressBar.value() == step.completed
    panel.setRunning(False)


def test_the_reporter_gives_an_eta_from_the_second_step_on():
    from imswitch.improcess.analysis.smlm_comet import RunProgress

    ticks = iter([0.0, 10.0, 10.0, 20.0])
    events = []
    reporter = ProgressReporter(
        write=lambda line: None,
        tracker=RunProgress(300.0, TARGET_SIGMA_NM, clock=lambda: next(ticks)),
        emit=events.append,
    )
    reporter("run_start", {"run": 1, "sigma_nm": 100.0})
    reporter("run_end", {"run": 1, "sigma_nm": 100.0, "accepted": True})
    reporter("run_start", {"run": 2, "sigma_nm": 66.7})
    assert events[0].eta_s is None
    assert events[-1].text == "Step 2 of ~7 (≤ 13) · σ 66.7 nm · ETA 60 s"
    assert events[-1].eta_s == pytest.approx(60.0)


# --- fiducials -----------------------------------------------------------------


_CANDIDATES = (
    FiducialCandidate(1000.0, 2000.0, 80.0, 600, "accepted"),
    FiducialCandidate(5000.0, 500.0, 120.0, 90, "needs_review"),
)


def test_the_fiducials_stage_lists_candidates_and_publishes_nothing(monkeypatch, capsys):
    from imswitch.improcess.processors.base import normalize_processor_output
    from imswitch.improcess.processors.smlm_drift_comet import processor as module

    captured = {}
    monkeypatch.setitem(sys.modules, "comet", _fake_comet(captured))
    seen = {}

    def detect(coords, frames, max_drift_nm, progress=None):
        seen.update(rows=len(frames), max_drift_nm=max_drift_nm)
        return list(_CANDIDATES)

    monkeypatch.setattr(module, "detect_fiducials", detect)
    processor = SmlmCometDriftProcessor()
    result = _result(_drifting_cloud())

    output = processor.apply(result, {**_PARAMS, "stage": "fiducials", "keep_percent": 10})

    assert normalize_processor_output(output) == ()
    assert seen == {"rows": 2400, "max_drift_nm": 300.0}  # the whole table, never a share
    assert processor.last_fiducials.candidates == _CANDIDATES
    assert processor.last_fiducials.matches(result.result_uid, 2400)
    assert "dataset" not in captured
    out = capsys.readouterr().out
    assert "2 fiducial candidate(s)" in out and "(1 accepted, 1 to review)" in out
    assert "(1,000, 2,000) nm · r 80 nm · 600 locs" in out


def test_detect_is_a_run_of_its_own_and_ticked_candidates_become_excluded_discs(monkeypatch, qapp):
    from imswitch.improcess.processors.smlm_drift_comet import processor as module
    from imswitch.improcess.view.ResultProcessorWidget import ResultProcessorWidget

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}))
    monkeypatch.setattr(module, "detect_fiducials", lambda *a, **k: list(_CANDIDATES))
    processor = SmlmCometDriftProcessor()
    panel = ResultProcessorWidget(processor)
    result = _result(_drifting_cloud())
    panel.setCurrentResult(result)
    widget = panel.paramWidget
    requested = []
    panel.sigRunRequested.connect(lambda inputs, params: requested.append(params))
    assert widget.fiducialBox.isHidden()  # folded away until asked for

    widget.detectButton.click()

    assert [params["stage"] for params in requested] == ["fiducials"]
    # The main button still does what it did.
    assert panel.parameterValues()["stage"] == "estimate"

    widget._pendingStage = "fiducials"  # as it is while the controller starts the run
    widget.before_run()
    widget._pendingStage = None
    processor.apply(result, requested[-1])
    assert widget.no_results_status().startswith("Fiducials detected.")
    widget.after_run([], [])

    assert not widget.fiducialBox.isHidden()
    assert widget.fiducialList.count() == 2
    assert widget.fiducialList.item(0).text() == "(1,000, 2,000) nm · r 80 nm · 600 locs"
    assert widget.fiducialList.item(1).text().endswith("· review")
    # Accepted ones start ticked, the ones to review do not.
    assert widget.get_values()["exclude_discs_nm"] == [[1000.0, 2000.0, 80.0]]
    assert "2 fiducial candidate(s)" in widget.statusLabel.text()

    from qtpy import QtCore

    widget.fiducialList.item(1).setCheckState(QtCore.Qt.Checked)
    assert widget.get_values()["exclude_discs_nm"] == [
        [1000.0, 2000.0, 80.0], [5000.0, 500.0, 120.0],
    ]
    widget.fiducialList.item(0).setCheckState(QtCore.Qt.Unchecked)
    widget.fiducialList.item(1).setCheckState(QtCore.Qt.Unchecked)
    assert widget.get_values()["exclude_discs_nm"] == []

    # Candidates belong to their table.
    panel.setCurrentResult(_result(_drifting_cloud(n_frames=10)))
    assert widget.fiducialList.count() == 0


# --- the drift as a file -------------------------------------------------------


def test_save_drift_writes_the_drift_of_the_last_run(monkeypatch, qapp, tmp_path):
    from imswitch.improcess.analysis.smlm_comet import load_drift
    from imswitch.improcess.processors.smlm_drift import save_dialog

    monkeypatch.setitem(sys.modules, "comet", _fake_comet({}, knot_drift=(5.0, -2.0, 0.0)))
    processor = SmlmCometDriftProcessor()
    widget = processor.make_param_widget(None)
    result = _result(_drifting_cloud())
    widget.setResult(result)
    assert not widget.saveDriftButton.isEnabled()  # a plain table has no drift to save

    corrected = processor.apply(result, _PARAMS)
    widget.after_run([corrected], [])
    assert widget.saveDriftButton.isEnabled() and widget.drift_result() is corrected

    target = tmp_path / "bead drift"
    monkeypatch.setattr(
        save_dialog.QtWidgets.QFileDialog, "getSaveFileName",
        lambda *args: (str(target), "napari-storm drift (*.h5 *.hdf5)"),
    )
    widget.saveDriftButton.click()

    written = tmp_path / "bead drift.h5"  # the filter's suffix was added
    assert widget.statusLabel.text() == f"Drift saved to {written}"
    np.testing.assert_allclose(load_drift(written).evaluate([0, 20, 39]), [[5.0, -2.0, 0.0]] * 3)

    picasso = tmp_path / "drift.txt"
    monkeypatch.setattr(
        save_dialog.QtWidgets.QFileDialog, "getSaveFileName",
        lambda *args: (str(picasso), "Picasso drift (*.txt)"),
    )
    widget.saveDriftButton.click()
    rows = np.loadtxt(picasso)
    assert rows.shape == (40, 2)  # one row per frame, x and y in camera pixels
    np.testing.assert_allclose(rows, [[0.05, -0.02]] * 40)

    # A drift-corrected result that is selected is the one saved.
    widget.setResult(corrected)
    assert widget.drift_result() is corrected
    monkeypatch.setattr(
        save_dialog.QtWidgets.QFileDialog, "getSaveFileName", lambda *args: ("", "")
    )
    widget.saveDriftButton.click()  # dismissed: nothing happens



# --- with the package ---------------------------------------------------------


comet = pytest.importorskip("comet")


def test_processor_recovers_linear_drift_and_leaves_the_input_alone():
    locs = _drifting_cloud()
    result = _result(locs)
    x_before = result.locs.x_nm.copy()

    corrected = SmlmCometDriftProcessor().apply(result, _PARAMS)

    assert isinstance(corrected, DriftCorrectedLocalizationResult)
    assert corrected.kind == "localization"
    assert corrected.count == result.count
    np.testing.assert_array_equal(result.locs.x_nm, x_before)

    assert _slope(corrected.drift_x_nm, corrected.drift_frames) == pytest.approx(4.0, rel=0.05)
    assert _slope(corrected.drift_y_nm, corrected.drift_frames) == pytest.approx(-3.0, rel=0.05)
    assert corrected.drift_frames[0] == 0 and corrected.drift_frames[-1] == 39
    assert corrected.drift_z_nm is None

    x_spread_before = locs.x_nm.reshape(-1, N_EMITTERS).std(axis=0).mean()
    x_spread_after = corrected.locs.x_nm.reshape(-1, N_EMITTERS).std(axis=0).mean()
    assert x_spread_after < 0.05 * x_spread_before

    meta = corrected.metadata
    assert meta["drift_method"] == "comet"
    assert meta["drift_backend"] == "cpu"
    assert meta["drift_windows"] == 8
    assert meta["drift_pairs"] > 0
    assert meta["drift_target_sigma_nm"] == TARGET_SIGMA_NM
    # COMET references the trace to the acquisition's centre, not its first
    # window: over 39 frames at 4 nm/frame the trace spans 156 nm, ±78 nm.
    assert corrected.drift_x_nm[-1] - corrected.drift_x_nm[0] == pytest.approx(39 * 4.0, rel=0.05)
    assert meta["drift_max_nm"] == pytest.approx(39 * 4.0 / 2, rel=0.05)
    assert meta["comet_version"] == comet.__version__
    assert meta["drift_params"]["window_size"] == 8
    payload = corrected.plot_payloads()[0]
    assert payload.title == "Estimated drift"
    assert {series.name for series in payload.series} == {"X drift", "Y drift"}


def test_a_real_estimate_counts_what_the_run_then_finds():
    from imswitch.improcess.processors.base import normalize_processor_output

    processor = SmlmCometDriftProcessor()
    result = _result(_drifting_cloud())
    assert normalize_processor_output(processor.apply(result, {**_PARAMS, "stage": "estimate"})) == ()
    counted = processor.last_estimate.pairs
    assert counted > 0

    corrected = processor.apply(result, _PARAMS)
    assert corrected.metadata["drift_pairs"] == counted
    assert corrected.metadata["drift_pairs_estimated"] == counted


def test_a_real_run_prints_its_pair_estimate_and_progress(capsys):
    corrected = SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), _PARAMS)

    out = capsys.readouterr().out
    assert out.startswith("Estimated pairs within 300 nm: ")
    assert "8 windows over 2,400 localizations" in out
    assert f"{corrected.metadata['drift_pairs']:,} pairs found" in out
    assert "Optimizer step 1: kernel 100 nm" in out
    assert "Correcting 2,400 localizations" in out
    # The estimate counts exactly what the search finds.
    assert corrected.metadata["drift_pairs_estimated"] == corrected.metadata["drift_pairs"]


def test_the_default_window_runs_on_a_real_cloud():
    # 60 emitters per frame over 40 frames: 500 localizations per window is
    # about eight frames per window, which resolves a linear drift.
    corrected = SmlmCometDriftProcessor().apply(
        _result(_drifting_cloud()), {**SmlmCometDriftProcessor.default_params(), "backend": "cpu"}
    )
    assert _slope(corrected.drift_x_nm, corrected.drift_frames) == pytest.approx(4.0, rel=0.1)
    assert corrected.metadata["drift_params"]["window_mode"] == "localizations"


def test_processor_corrects_z_on_a_3d_table():
    result = _result(_drifting_cloud(drift_per_frame=(4.0, -3.0, 2.0), with_z=True))
    assert result.dims == "3D"

    corrected = SmlmCometDriftProcessor().apply(result, _PARAMS)

    assert corrected.drift_z_nm is not None
    assert _slope(corrected.drift_z_nm, corrected.drift_frames) == pytest.approx(2.0, rel=0.05)
    z_before = result.locs.z_nm.reshape(-1, N_EMITTERS).std(axis=0).mean()
    z_after = corrected.locs.z_nm.reshape(-1, N_EMITTERS).std(axis=0).mean()
    assert z_after < 0.05 * z_before
    assert {series.name for series in corrected.plot_payloads()[0].series} == {
        "X drift", "Y drift", "Z drift",
    }


def test_trace_starts_at_the_first_frame_of_the_data():
    locs = _drifting_cloud()
    locs.frame += 100
    corrected = SmlmCometDriftProcessor().apply(_result(locs), _PARAMS)
    assert corrected.drift_frames[0] == 100
    assert corrected.drift_frames[-1] == 139
    assert len(corrected.drift_frames) == 40


def test_auto_backend_is_one_comet_offers():
    corrected = SmlmCometDriftProcessor().apply(
        _result(_drifting_cloud()), {**_PARAMS, "backend": "auto"}
    )
    assert corrected.metadata["drift_backend"] in comet.available_backends()


@pytest.mark.skipif(comet.cuda_available(), reason="CUDA is available here")
def test_unavailable_backend_is_refused_with_the_available_ones():
    with pytest.raises(RuntimeError, match="not available") as info:
        SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), {**_PARAMS, "backend": "cuda"})
    assert "cpu" in str(info.value)


def test_too_coarse_a_window_surfaces_comets_own_reason():
    with pytest.raises(ValueError, match="Reduce segmentation_var"):
        SmlmCometDriftProcessor().apply(
            _result(_drifting_cloud()),
            {"window_mode": "frames", "window_size": 1000, "backend": "cpu"},
        )


def test_a_cancelled_run_stops_at_comets_first_report_and_changes_nothing():
    result = _result(_drifting_cloud())
    x_before = result.locs.x_nm.copy()
    token = CancelToken()
    token.requestStop()
    setCurrentCancelToken(token)
    try:
        with pytest.raises(OperationCancelled):
            SmlmCometDriftProcessor().apply(result, _PARAMS)
    finally:
        clearCurrentCancelToken()
    np.testing.assert_array_equal(result.locs.x_nm, x_before)


def test_a_seeded_capped_run_repeats_exactly():
    params = {**_PARAMS, "max_locs_per_window": 100, "seed": 7}
    first = SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), params)
    second = SmlmCometDriftProcessor().apply(_result(_drifting_cloud()), params)
    np.testing.assert_array_equal(first.drift_x_nm, second.drift_x_nm)
    assert first.metadata["drift_params"]["seed"] == 7


def test_the_model_on_the_result_is_the_drift_comet_itself_subtracts():
    """The window drifts, evaluated here, are COMET's own per-frame curve and correction."""
    locs = _drifting_cloud(with_z=True, drift_per_frame=(4.0, -3.0, 2.0))
    result = _result(locs, dims="3D")

    corrected = SmlmCometDriftProcessor().apply(result, _PARAMS)

    dataset = np.column_stack([locs.x_nm, locs.y_nm, locs.z_nm, locs.frame]).astype(np.float64)
    drift, comet_corrected = comet.comet_run_kd(
        dataset, segmentation_mode=0, segmentation_var=8, max_drift_nm=300.0,
        target_sigma_nm=TARGET_SIGMA_NM, mode="cpu", return_corrected_locs=True,
    )
    np.testing.assert_allclose(corrected.drift_x_nm, drift[:, 0], atol=1e-6)
    np.testing.assert_allclose(corrected.drift_z_nm, drift[:, 2], atol=1e-6)
    np.testing.assert_allclose(corrected.locs.x_nm, comet_corrected[:, 0], atol=1e-2)
    np.testing.assert_allclose(corrected.locs.z_nm, comet_corrected[:, 2], atol=1e-2)

    model = corrected.drift_model
    assert model is corrected.drift_as_model()
    assert model.interpolation == "cubic" and model.frame_range == (0.0, 39.0)
    np.testing.assert_allclose(model.evaluate(corrected.drift_frames)[:, 1], corrected.drift_y_nm)
    assert model.provenance["method"] == "comet"
    assert model.provenance["parameters"]["window"] == 8


def test_half_the_localizations_give_the_drift_for_all_of_them_and_the_same_each_time():
    locs = _drifting_cloud()
    result = _result(locs)
    params = {**_PARAMS, "keep_percent": 50}

    corrected = SmlmCometDriftProcessor().apply(result, params)

    assert corrected.count == result.count
    assert corrected.metadata["drift_input_rows"] == 1200
    assert _slope(corrected.drift_x_nm, corrected.drift_frames) == pytest.approx(4.0, rel=0.05)
    spread_before = locs.x_nm.reshape(-1, N_EMITTERS).std(axis=0).mean()
    spread_after = corrected.locs.x_nm.reshape(-1, N_EMITTERS).std(axis=0).mean()
    assert spread_after < 0.05 * spread_before  # every row, not only the half estimated from

    again = SmlmCometDriftProcessor().apply(result, params)
    np.testing.assert_array_equal(again.locs.x_nm, corrected.locs.x_nm)
    np.testing.assert_array_equal(again.drift_y_nm, corrected.drift_y_nm)


def _field_with_a_bead(n_frames=200, n_emitters=300, seed=0):
    """Sparse blinking emitters and one bead seen three times in every frame."""
    rng = np.random.default_rng(seed)
    x = rng.uniform(0, 20000, n_emitters)
    y = rng.uniform(0, 20000, n_emitters)
    columns = {"frame": [], "x_nm": [], "y_nm": []}
    for frame in range(n_frames):
        on = rng.random(n_emitters) < 0.05
        columns["frame"].append(np.full(on.sum() + 3, frame))
        columns["x_nm"].append(
            np.concatenate([x[on] + rng.normal(0, 10, on.sum()), 10000 + rng.normal(0, 5, 3)])
            + frame * 1.0
        )
        columns["y_nm"].append(
            np.concatenate([y[on] + rng.normal(0, 10, on.sum()), 10000 + rng.normal(0, 5, 3)])
        )
    flat = {key: np.concatenate(value) for key, value in columns.items()}
    flat["z_nm"] = np.zeros(len(flat["frame"]))
    flat["photons"] = np.full(len(flat["frame"]), 1000.0)
    return localizations_from_columns(flat)


def test_a_real_bead_is_found_and_left_out_of_the_estimate_but_corrected(qapp):
    locs = _field_with_a_bead()
    result = _result(locs)
    processor = SmlmCometDriftProcessor()
    widget = processor.make_param_widget(None)
    widget.setResult(result)

    processor.apply(result, {**_PARAMS, "stage": "fiducials"})
    widget._runningStage = "fiducials"
    widget.after_run([], [])

    candidates = processor.last_fiducials.candidates
    assert len(candidates) == 1 and candidates[0].status == "accepted"
    bead = candidates[0]
    assert bead.n_locs == 600  # three per frame over 200 frames
    assert abs(bead.x_nm - 10100.0) < 60 and abs(bead.y_nm - 10000.0) < 30
    discs = widget.get_values()["exclude_discs_nm"]
    assert discs == [bead.disc]

    corrected = processor.apply(result, {**_PARAMS, "window_size": 10, "exclude_discs_nm": discs})

    assert corrected.count == result.count
    # The disc is the bead cloud's 99th-percentile radius: all but a few of its rows.
    excluded = corrected.metadata["drift_excluded_rows"]
    assert 585 <= excluded <= 600
    assert corrected.metadata["drift_input_rows"] == result.count - excluded
    # The bead rows were not estimated from, and are corrected like the rest:
    # their 1 nm/frame smear is gone.
    is_bead = np.hypot(locs.x_nm - bead.x_nm, locs.y_nm - bead.y_nm) <= 2 * bead.radius_nm
    assert np.count_nonzero(is_bead) >= 600
    assert corrected.locs.x_nm[is_bead].std() < 0.25 * locs.x_nm[is_bead].std()
