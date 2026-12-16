"""*Apply drift from…* (``smlm-drift-apply``): a drift estimated elsewhere, subtracted here."""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from imswitch.improcess.analysis.smlm_comet import (
    DriftModel,
    correct_localizations,
    load_drift,
)
from imswitch.improcess.model import LocalizationResult, localizations_from_columns
from imswitch.improcess.processors import available_processor_ids
from imswitch.improcess.processors.base import ProcessorInputError
from imswitch.improcess.processors.run import run_processor
from imswitch.improcess.processors.smlm_drift import (
    DriftCorrectedLocalizationResult,
    SmlmDriftProcessor,
)
from imswitch.improcess.processors.smlm_drift_apply import (
    SmlmApplyDriftProcessor,
    drift_roles,
)

N_FRAMES = 40
DRIFT_PER_FRAME = (4.0, -3.0, 2.0)


@pytest.fixture(scope="module")
def qapp():
    from qtpy import QtWidgets

    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class _Logger:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def _channel(seed, n_emitters=60, first_frame=0, n_frames=N_FRAMES, with_z=False):
    """One channel: its own emitters, under the drift every channel shares."""
    rng = np.random.default_rng(seed)
    x, y = rng.uniform(0, 4000, n_emitters), rng.uniform(0, 4000, n_emitters)
    z = rng.uniform(-300, 300, n_emitters) if with_z else np.zeros(n_emitters)
    frames = np.repeat(np.arange(first_frame, first_frame + n_frames), n_emitters)
    return localizations_from_columns(
        {
            "frame": frames,
            "x_nm": np.tile(x, n_frames) + frames * DRIFT_PER_FRAME[0],
            "y_nm": np.tile(y, n_frames) + frames * DRIFT_PER_FRAME[1],
            "z_nm": np.tile(z, n_frames) + (frames * DRIFT_PER_FRAME[2] if with_z else 0.0),
            "photons": np.full(frames.size, 1000.0),
        }
    )


def _result(locs, name="green", **kwargs):
    kwargs.setdefault("pixel_size_nm", 100.0)
    return LocalizationResult(name, locs, **kwargs)


def _known_model(with_z=False):
    """The drift the channels were made with, as three knots."""
    knots = np.array([0.0, 20.0, 39.0])
    drift = np.outer(knots, DRIFT_PER_FRAME if with_z else (*DRIFT_PER_FRAME[:2], 0.0))
    return DriftModel(knots, drift, interpolation="linear", anchor_nm=np.zeros(3),
                      provenance={"method": "known"})


def _corrected(locs, model, name="red (drift-corrected)", with_z=False):
    """A drift-corrected result that carries ``model``, as a COMET run leaves one."""
    frames, drift = model.per_frame(int(locs.frame.min()), int(locs.frame.max()))
    return DriftCorrectedLocalizationResult(
        name, correct_localizations(locs, model, with_z=with_z),
        drift_frames=frames, drift_x_nm=drift[:, 0], drift_y_nm=drift[:, 1],
        drift_z_nm=drift[:, 2] if with_z else None, drift_model=model, pixel_size_nm=100.0,
    )


def _spread(locs, column="x_nm", n_emitters=60):
    return np.asarray(locs[column]).reshape(-1, n_emitters).std(axis=0).mean()


def _apply(inputs, **params):
    processor = SmlmApplyDriftProcessor()
    results, failures = run_processor(
        processor, inputs, {**processor.default_params(), **params}, _Logger()
    )
    assert failures == [], failures
    assert len(results) == 1
    return results[0]


def _refused(inputs, **params) -> str:
    processor = SmlmApplyDriftProcessor()
    with pytest.raises(ProcessorInputError) as refused:
        processor.apply(inputs[0], {**processor.default_params(), **params, "results": inputs})
    return str(refused.value)


# --- the contract --------------------------------------------------------------


def test_the_processor_is_registered_and_takes_a_table_and_at_most_one_source():
    assert "smlm-drift-apply" in available_processor_ids()
    processor = SmlmApplyDriftProcessor()
    assert (processor.min_inputs, processor.max_inputs) == (1, 2)
    assert processor.kinds == ("localization",) and processor.output_kind == "localization"
    assert processor.default_params() == {"drift_file": "", "correct_z": True}

    green = _result(_channel(1))
    red = _corrected(_channel(2), _known_model())
    assert processor.check_inputs([green]) == (True, "")
    assert processor.check_inputs([green, red]) == (True, "")
    assert processor.check_inputs([red, green]) == (True, "")
    ok, reason = processor.check_inputs([green, _result(_channel(3), name="blue")])
    assert not ok
    assert reason.startswith("Neither 'green' nor 'blue' is a drift-corrected result")


def test_of_two_results_the_one_that_carries_a_drift_is_the_source():
    green = _result(_channel(1))
    red = _corrected(_channel(2), _known_model())
    other = _corrected(_channel(3), _known_model(), name="far red (drift-corrected)")
    assert drift_roles([green]) == (green, None)
    assert drift_roles([green, red]) == (green, red)
    assert drift_roles([red, green]) == (green, red)
    assert drift_roles([red, other]) == (red, other)  # both carry one: the second is the source
    with pytest.raises(ValueError, match="at most one drift source"):
        drift_roles([green, red, other])


# --- applying ------------------------------------------------------------------


def test_the_drift_of_one_channel_corrects_the_other_as_a_direct_correction_would():
    model = _known_model()
    green_locs = _channel(1)
    green = _result(green_locs)
    red = _corrected(_channel(2), model)
    x_before = green_locs.x_nm.copy()

    applied = _apply([green, red])

    assert isinstance(applied, DriftCorrectedLocalizationResult)
    assert applied.name == "green (drift applied)"
    assert applied.count == green.count
    np.testing.assert_array_equal(green.locs.x_nm, x_before)  # the input is left alone
    direct = correct_localizations(green_locs, model)
    np.testing.assert_array_equal(applied.locs.x_nm, direct.x_nm)
    np.testing.assert_array_equal(applied.locs.y_nm, direct.y_nm)
    # The known drift is gone: every emitter is back on one spot.
    assert _spread(applied.locs) < 1e-3 * _spread(green_locs)
    assert _spread(applied.locs, "y_nm") < 1e-3 * _spread(green_locs, "y_nm")

    np.testing.assert_allclose(applied.drift_x_nm, np.arange(N_FRAMES) * 4.0)
    assert applied.drift_z_nm is None
    meta = applied.metadata
    assert meta["drift_method"] == "applied"
    assert meta["drift_source"] == "red (drift-corrected)"
    assert meta["drift_source_kind"] == "result"
    assert meta["drift_source_method"] == "known"
    assert meta["drift_rows_outside_range"] == 0
    assert meta["drift_max_nm"] == pytest.approx(39 * 4.0)
    assert "results" not in meta["drift_params"]

    # Whichever of the two was checked first.
    swapped = _apply([red, green])
    np.testing.assert_array_equal(swapped.locs.x_nm, applied.locs.x_nm)


def test_the_built_in_corrections_drift_applies_to_a_second_table_too():
    red = _result(_channel(2), name="red")
    estimated = SmlmDriftProcessor().apply(red, {"segments": 8, "render_pixel_size_nm": 10.0})
    assert estimated.drift_model is None  # the cross-correlation only leaves a trace
    green_locs = _channel(1)

    applied = _apply([_result(green_locs), estimated])

    # Exactly what the trace says, row by row...
    expected = green_locs.x_nm.astype(np.float64) - np.interp(
        green_locs.frame, estimated.drift_frames, estimated.drift_x_nm
    )
    np.testing.assert_allclose(applied.locs.x_nm, expected, atol=1e-3)
    # ... and that takes the shared drift out of the second channel.
    assert _spread(applied.locs) < 0.1 * _spread(green_locs)
    assert applied.metadata["drift_source_method"] == "cross-correlation"


def test_a_comet_drift_applies_to_a_second_table():
    pytest.importorskip("comet", reason="needs the optional comet-smlm package")
    from imswitch.improcess.processors.smlm_drift_comet import SmlmCometDriftProcessor

    red = _result(_channel(2), name="red")
    estimated = SmlmCometDriftProcessor().apply(
        red, {"window_mode": "windows", "window_size": 8, "backend": "cpu"}
    )
    green_locs = _channel(1)

    applied = _apply([_result(green_locs), estimated])

    assert applied.drift_model is estimated.drift_model
    np.testing.assert_allclose(applied.drift_x_nm, estimated.drift_x_nm)
    direct = correct_localizations(green_locs, estimated.drift_model)
    np.testing.assert_array_equal(applied.locs.x_nm, direct.x_nm)
    assert _spread(applied.locs) < 0.05 * _spread(green_locs)
    assert applied.metadata["drift_source_method"] == "comet"
    assert applied.metadata["drift_interpolation"] == "cubic"


def test_a_saved_drift_applies_from_either_file_format(tmp_path, capsys):
    model = _known_model()
    red = _corrected(_channel(2), model)
    green_locs = _channel(1)
    green = _result(green_locs)
    from_result = _apply([green, red])

    hdf5 = red.save_drift(tmp_path / "red_drift.h5")
    from_hdf5 = _apply([green], drift_file=str(hdf5))
    np.testing.assert_array_equal(from_hdf5.locs.x_nm, from_result.locs.x_nm)
    assert from_hdf5.metadata["drift_source"] == str(hdf5)
    assert from_hdf5.metadata["drift_source_kind"] == "file"
    assert f"Applied the drift of {hdf5} to 2,400 localizations (max 156.0 nm, x y)" in (
        capsys.readouterr().out
    )

    # Picasso's file is in camera pixels; the table's pixel size (100 nm) brings it back.
    picasso = red.save_drift(tmp_path / "red_drift.txt")
    rows = np.loadtxt(picasso)
    assert rows.shape == (N_FRAMES, 2)
    np.testing.assert_allclose(rows[10], [0.4, -0.3])
    from_picasso = _apply([green], drift_file=str(picasso))
    np.testing.assert_allclose(from_picasso.locs.x_nm, from_result.locs.x_nm, atol=1e-3)
    np.testing.assert_allclose(from_picasso.locs.y_nm, from_result.locs.y_nm, atol=1e-3)

    # What was applied can be saved again, and is the same drift.
    again = load_drift(from_hdf5.save_drift(tmp_path / "again.h5"))
    np.testing.assert_allclose(again.evaluate([0, 7, 39]), model.evaluate([0, 7, 39]))


def test_a_checked_source_wins_over_a_file_and_says_so(tmp_path, capsys):
    red = _corrected(_channel(2), _known_model())
    other = tmp_path / "other.h5"
    DriftModel.from_trace([0, 39], [0.0, 1.0], [0.0, 1.0]).save(other)

    applied = _apply([_result(_channel(1)), red], drift_file=str(other))

    assert applied.metadata["drift_source_kind"] == "result"
    assert "the drift file is not used" in capsys.readouterr().out


def test_z_is_corrected_when_the_drift_has_one_unless_told_not_to():
    model = _known_model(with_z=True)
    red = _corrected(_channel(2, with_z=True), model, with_z=True)
    green_locs = _channel(1, with_z=True)
    green = _result(green_locs, dims="3D")

    applied = _apply([green, red])
    assert applied.metadata["drift_z_corrected"] is True
    assert _spread(applied.locs, "z_nm") < 1e-3 * _spread(green_locs, "z_nm")
    np.testing.assert_allclose(applied.drift_z_nm, np.arange(N_FRAMES) * 2.0)
    assert {series.name for series in applied.plot_payloads()[0].series} == {
        "X drift", "Y drift", "Z drift",
    }

    lateral = _apply([green, red], correct_z=False)
    assert lateral.metadata["drift_z_corrected"] is False
    np.testing.assert_array_equal(lateral.locs.z_nm, green_locs.z_nm)
    np.testing.assert_array_equal(lateral.locs.x_nm, applied.locs.x_nm)
    assert lateral.drift_z_nm is None

    # A lateral-only drift never touches z, whatever the box says.
    flat = _apply([green, _corrected(_channel(2), _known_model())])
    assert flat.metadata["drift_z_corrected"] is False
    np.testing.assert_array_equal(flat.locs.z_nm, green_locs.z_nm)


# --- frames outside the drift --------------------------------------------------


def test_rows_past_the_drifts_range_take_its_end_and_are_counted(capsys):
    red = _corrected(_channel(2), _known_model())
    longer = _channel(1, n_frames=50)  # ten frames more than the drift covers

    applied = _apply([_result(longer), red])

    assert applied.metadata["drift_rows_outside_range"] == 600
    assert applied.metadata["drift_frame_range"] == [0.0, 39.0]
    assert "Warning: 600 of 3,000 localizations lie outside the frames" in capsys.readouterr().out
    late = longer.frame >= 40
    np.testing.assert_allclose(
        applied.locs.x_nm[late], longer.x_nm[late] - 39 * 4.0, atol=1e-3
    )
    assert applied.drift_frames[-1] == 49


def test_a_table_on_another_frame_range_altogether_is_refused():
    red = _corrected(_channel(2), _known_model())
    elsewhere = _result(_channel(1, first_frame=1000), name="later")
    message = _refused([elsewhere, red])
    assert "'later' spans frames 1000 to 1039" in message
    assert "outside the range the drift was estimated over (0 to 39)" in message


# --- what is refused, in words --------------------------------------------------


def test_no_drift_named_is_said(tmp_path):
    green = _result(_channel(1))
    assert _refused([green]).startswith("No drift to apply: name a drift file")
    assert "Drift file not found" in _refused([green], drift_file=str(tmp_path / "missing.h5"))
    unknown = tmp_path / "drift.csv"
    unknown.write_text("0 0\n")
    assert "Unknown drift file type '.csv'" in _refused([green], drift_file=str(unknown))
    not_a_drift = tmp_path / "table.txt"
    not_a_drift.write_text("1 2 3 4\n5 6 7 8\n")
    assert "is not a Picasso drift file" in _refused([green], drift_file=str(not_a_drift))


def test_a_failure_reaches_the_panel_as_one_line_not_a_traceback():
    processor = SmlmApplyDriftProcessor()
    results, failures = run_processor(
        processor, [_result(_channel(1))], processor.default_params(), _Logger()
    )
    assert results == []
    assert len(failures) == 1 and str(failures[0][1]).startswith("No drift to apply")


def test_a_trace_clock_drift_is_refused(tmp_path):
    path = tmp_path / "minflux.h5"
    DriftModel(
        [0.0, 10.0, 39.0], np.zeros((3, 3)), clock="trace", rank_times=[0.0, 1.0, 2.0]
    ).save(path)
    assert "trace clock (MINFLUX)" in _refused([_result(_channel(1))], drift_file=str(path))


def test_an_empty_table_is_refused():
    empty = _result(_channel(1)[:0], name="empty")
    red = _corrected(_channel(2), _known_model())
    assert _refused([empty, red]) == "Cannot correct an empty localization table"


# --- the panel -----------------------------------------------------------------


def test_the_panel_hands_over_the_file_and_the_z_box(monkeypatch, qapp, tmp_path):
    from imswitch.improcess.processors.smlm_drift_apply import processor as module

    widget = SmlmApplyDriftProcessor().make_param_widget(None)
    assert widget.get_values() == SmlmApplyDriftProcessor.default_params()

    chosen = tmp_path / "drift.h5"
    monkeypatch.setattr(
        module.QtWidgets.QFileDialog, "getOpenFileName", lambda *args: (str(chosen), "")
    )
    widget.browseButton.click()
    widget.zCheck.setChecked(False)
    assert widget.get_values() == {"drift_file": str(chosen), "correct_z": False}

    monkeypatch.setattr(module.QtWidgets.QFileDialog, "getOpenFileName", lambda *args: ("", ""))
    widget.browseButton.click()  # dismissed: the path stays
    assert widget.get_values()["drift_file"] == str(chosen)


def test_the_generic_panel_offers_it_with_a_list_of_inputs(qapp):
    from imswitch.improcess.view.ResultProcessorWidget import ResultProcessorWidget

    panel = ResultProcessorWidget(SmlmApplyDriftProcessor())
    assert panel.isMultiInput()
    assert panel.runButton.text() == "Apply drift"
    green = _result(_channel(1))
    red = _corrected(_channel(2), _known_model())
    panel.setAvailableResults([("green", green), ("red", red)], [("green", green), ("red", red)])
    assert panel.selectedInputs() == [green, red]
    assert panel.runButton.isEnabled()


# --- saving the drift of the built-in correction --------------------------------


def test_a_cross_correlation_result_saves_its_trace_as_a_drift(tmp_path):
    red = _result(_channel(2), name="red")
    estimated = SmlmDriftProcessor().apply(red, {"segments": 8, "render_pixel_size_nm": 10.0})

    model = load_drift(estimated.save_drift(tmp_path / "xc.h5"))

    assert model.interpolation == "linear"
    assert model.provenance["method"] == "cross-correlation"
    np.testing.assert_allclose(
        model.evaluate(estimated.drift_frames)[:, 0], estimated.drift_x_nm, atol=1e-9
    )
    assert not model.has_z

    rows = np.loadtxt(estimated.save_drift(tmp_path / "xc.txt"))
    assert rows.shape == (N_FRAMES, 2)
    np.testing.assert_allclose(rows[:, 0] * 100.0, estimated.drift_x_nm, atol=1e-6)

    with pytest.raises(ValueError, match="Unknown drift file type"):
        estimated.save_drift(tmp_path / "xc.csv")
