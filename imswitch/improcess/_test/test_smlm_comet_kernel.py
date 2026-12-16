"""The Qt-free COMET kernel: input, drift model and its files, memory, progress."""

import numpy as np
import pytest

from imswitch.improcess.analysis.smlm_comet import (
    BYTES_PER_PAIR,
    DriftModel,
    MemoryEstimate,
    RunProgress,
    additional_bytes,
    correct_localizations,
    drift_file_format,
    estimate_memory,
    exclusion_mask,
    group_means,
    load_drift,
    normalize_discs,
    prepare_input,
    run_schedule,
    save_drift,
    subsample,
    subsample_rows,
)
from imswitch.improcess.model import localizations_from_columns

GB = 1024**3


def _model(**kwargs):
    knots = np.array([10.0, 30.0, 50.0, 70.0])
    drift = np.column_stack([knots * 2.0, knots * -1.0, knots * 0.5])
    return DriftModel(knots, drift, frame_range=(0.0, 80.0), **kwargs)


# --- input ---------------------------------------------------------------------


def test_prepare_input_stacks_coordinates_and_frames_and_names_what_is_wrong():
    data = prepare_input(np.ones((3, 3)), [0, 1, 2])
    assert data.shape == (3, 4) and data.dtype == np.float64
    with pytest.raises(ValueError, match="empty"):
        prepare_input(np.zeros((0, 3)), [])
    with pytest.raises(ValueError, match="finite"):
        prepare_input([[np.nan, 0, 0], [0, 0, 0]], [0, 1])
    with pytest.raises(ValueError, match="whole"):
        prepare_input(np.zeros((2, 3)), [0, 1.5])
    with pytest.raises(ValueError, match="two distinct"):
        prepare_input(np.zeros((2, 3)), [4, 4])
    with pytest.raises(ValueError, match=r"\(N, 3\)"):
        prepare_input(np.zeros((2, 2)), [0, 1])


def test_a_subsample_repeats_for_its_seed_and_keeps_the_order():
    first = subsample_rows(1000, 25, seed=3)
    assert len(first) == 250
    assert np.all(np.diff(first) > 0)
    np.testing.assert_array_equal(first, subsample_rows(1000, 25, seed=3))
    assert not np.array_equal(first, subsample_rows(1000, 25, seed=4))
    assert subsample_rows(1000, 100) is None
    data = np.arange(40.0).reshape(10, 4)
    assert subsample(data, 100) is data
    assert len(subsample(data, 1)) == 2  # never fewer than two rows
    with pytest.raises(ValueError, match="between 1 and 100"):
        subsample_rows(10, 0)


def test_the_exclusion_mask_is_lateral_discs():
    xy = np.array([[0.0, 0.0], [50.0, 0.0], [200.0, 0.0], [1000.0, 1000.0]])
    mask = exclusion_mask(xy, [[0, 0, 60], [1000, 1000, 1]])
    np.testing.assert_array_equal(mask, [True, True, False, True])
    assert not exclusion_mask(xy, []).any()
    assert normalize_discs(None) == ()
    with pytest.raises(ValueError, match="x_nm, y_nm, radius_nm"):
        normalize_discs([[1, 2]])


def test_group_means_merge_a_blinking_emitter_into_one_row():
    # Two emitters, each seen in five consecutive frames.
    frames = np.tile(np.arange(5), 2)
    x = np.repeat([100.0, 900.0], 5) + np.tile([0, 1, -1, 2, -2], 2)
    locs = localizations_from_columns(
        {"frame": frames, "x_nm": x, "y_nm": np.zeros(10), "photons": np.ones(10)}
    )
    coords, times = group_means(locs, radius_nm=30.0, max_dark_frames=0)
    assert coords.shape == (2, 3)
    np.testing.assert_allclose(sorted(coords[:, 0]), [100.0, 900.0], atol=1e-3)
    np.testing.assert_array_equal(times, [0, 0])


# --- drift model ---------------------------------------------------------------


def test_the_model_is_anchored_at_the_start_unless_told_and_clamps_outside_its_range():
    model = _model()
    np.testing.assert_allclose(model.evaluate([0.0]), [[0.0, 0.0, 0.0]], atol=1e-9)
    # A straight line through the knots: 2, -1, 0.5 nm per frame.
    np.testing.assert_allclose(model.evaluate([40.0]), [[80.0, -40.0, 20.0]], atol=1e-9)
    np.testing.assert_allclose(model.evaluate([500.0]), model.evaluate([80.0]))
    np.testing.assert_allclose(model.evaluate([-5.0]), model.evaluate([0.0]))
    assert model.clamped_rows([-1, 0, 40, 80, 81]) == 2

    raw = _model(anchor_nm=np.zeros(3))
    np.testing.assert_allclose(raw.evaluate([40.0]), [[80.0, -40.0, 20.0]], atol=1e-9)
    np.testing.assert_allclose(raw.evaluate([0.0]), [[0.0, 0.0, 0.0]], atol=1e-9)
    frames, drift = raw.per_frame()
    assert frames[0] == 0 and frames[-1] == 80 and drift.shape == (81, 3)


def test_a_model_refuses_what_is_not_a_drift():
    with pytest.raises(ValueError, match="two knots"):
        DriftModel([1.0], np.zeros((1, 3)))
    with pytest.raises(ValueError, match="strictly increasing"):
        DriftModel([2.0, 1.0], np.zeros((2, 3)))
    with pytest.raises(ValueError, match="enclose"):
        DriftModel([0.0, 10.0], np.zeros((2, 3)), frame_range=(2.0, 10.0))
    with pytest.raises(ValueError, match="clock or interpolation"):
        DriftModel([0.0, 10.0], np.zeros((2, 3)), interpolation="quintic")


def test_a_trace_becomes_a_linear_model_that_returns_it():
    frames = np.arange(5, 15)
    model = DriftModel.from_trace(frames, frames * 1.0, frames * -2.0)
    assert model.interpolation == "linear" and not model.has_z
    np.testing.assert_allclose(model.evaluate(frames)[:, 0], frames * 1.0)
    np.testing.assert_allclose(model.evaluate([7.5])[0], [7.5, -15.0, 0.0])
    one = DriftModel.from_trace([3], [1.0], [2.0], [3.0])
    np.testing.assert_allclose(one.evaluate([0, 3, 99]), [[1.0, 2.0, 3.0]] * 3)
    assert one.has_z


def test_the_hdf5_file_has_napari_storms_layout_and_reads_back(tmp_path):
    import h5py

    model = _model(provenance={"pairs": np.int64(12), "parameters": {"window": 60}})
    path = model.save(tmp_path / "drift.h5")
    with h5py.File(path, "r") as f:
        assert f.attrs["napari_storm_drift_schema"] == 2
        assert f.attrs["clock"] == "frame" and f.attrs["interpolation"] == "cubic"
        assert set(f["drift"]) == {"center_frames", "drift_per_segment_nm", "anchor_nm", "frame_range"}
    back = DriftModel.load(path)
    np.testing.assert_array_equal(back.knots, model.knots)
    np.testing.assert_array_equal(back.displacements_nm, model.displacements_nm)
    np.testing.assert_array_equal(back.anchor_nm, model.anchor_nm)
    assert back.frame_range == model.frame_range
    assert back.provenance == {"pairs": 12, "parameters": {"window": 60}}
    np.testing.assert_allclose(back.evaluate(np.arange(100)), model.evaluate(np.arange(100)))


def test_a_file_comet_wrote_reads_as_frames_and_skips_flagged_windows(tmp_path):
    import h5py

    path = tmp_path / "details.h5"
    with h5py.File(path, "w") as f:
        g = f.create_group("drift")
        g["center_frames"] = np.array([0.0, 10.0, 20.0, 30.0])
        values = np.arange(12.0).reshape(4, 3)
        values[2] = np.nan
        g["drift_per_segment_nm"] = values
    model = DriftModel.load(path)
    assert model.clock == "frame" and len(model.knots) == 3
    with pytest.raises(ValueError, match="no clock"):
        DriftModel.load(path, legacy_clock=None)
    other = tmp_path / "table.h5"
    with h5py.File(other, "w") as f:
        f["localizations"] = np.zeros(3)
    with pytest.raises(ValueError, match="not a drift file"):
        DriftModel.load(other)


def test_a_drift_round_trips_through_napari_storm(tmp_path):
    """The file is napari-storm's: saved here it loads there, and back."""
    drift = pytest.importorskip("napari_storm.postprocessing.drift")
    frames = np.linspace(-20, 120, 57)

    ours = _model(provenance={"comet_version": "1.2.0"})
    theirs = drift.DriftModel.load(ours.save(tmp_path / "ours.h5"))
    np.testing.assert_allclose(theirs.evaluate(frames), ours.evaluate(frames), atol=1e-12)
    assert theirs.provenance == ours.provenance and theirs.frame_range == ours.frame_range

    # Unanchored, as an ImSwitch2 COMET run keeps it: the zero anchor travels.
    raw = _model(anchor_nm=np.zeros(3))
    np.testing.assert_allclose(
        drift.DriftModel.load(raw.save(tmp_path / "raw.h5")).evaluate(frames),
        raw.evaluate(frames), atol=1e-12,
    )

    made_there = drift.DriftModel(
        np.array([5.0, 25.0, 60.0]), np.array([[0.0, 1, 2], [3, 5, 8], [13, 21, 34]]),
        frame_range=(0.0, 100.0), interpolation="linear", provenance={"pairs": 7},
    )
    made_there.save(tmp_path / "theirs.h5")
    back = DriftModel.load(tmp_path / "theirs.h5")
    np.testing.assert_allclose(back.evaluate(frames), made_there.evaluate(frames), atol=1e-12)
    assert back.interpolation == "linear" and back.provenance == {"pairs": 7}


def test_the_picasso_file_is_one_row_per_frame_in_pixels(tmp_path):
    model = _model(anchor_nm=np.zeros(3))
    path = model.save_picasso(tmp_path / "drift.txt", pixel_size_nm=100.0, n_frames=90)
    raw = path.read_bytes()
    assert raw.count(b"\r\n") == 90 and b"\r\r\n" not in raw
    rows = np.loadtxt(path, delimiter=" ")  # as picasso.io.load_drift reads it
    assert rows.shape == (90, 3)
    expected = model.evaluate(np.arange(90))
    np.testing.assert_allclose(rows[:, 0] * 100.0, expected[:, 0], atol=1e-9)
    np.testing.assert_allclose(rows[:, 2], expected[:, 2], atol=1e-9)  # z stays in nm

    back = DriftModel.load_picasso(path, pixel_size_nm=100.0)
    np.testing.assert_allclose(back.evaluate(np.arange(90)), expected, atol=1e-9)
    # Lateral only: two columns, as Picasso expects for a 2D table.
    flat = DriftModel.from_trace(np.arange(4), [0, 1, 2, 3], [0, 0, 0, 0])
    assert np.loadtxt(flat.save_picasso(tmp_path / "flat.txt", pixel_size_nm=50.0)).shape == (4, 2)
    with pytest.raises(ValueError, match="pixel size"):
        model.save_picasso(tmp_path / "no.txt", pixel_size_nm=None)
    with pytest.raises(ValueError, match="pixel size"):
        DriftModel.load_picasso(path, pixel_size_nm=0)


def test_the_two_formats_carry_the_same_drift(tmp_path):
    model = _model(anchor_nm=np.zeros(3))
    frames = np.arange(81)
    save_drift(model, tmp_path / "a.hdf5")
    save_drift(load_drift(tmp_path / "a.hdf5"), tmp_path / "b.txt", pixel_size_nm=130.0)
    save_drift(load_drift(tmp_path / "b.txt", pixel_size_nm=130.0), tmp_path / "c.h5")
    np.testing.assert_allclose(
        load_drift(tmp_path / "c.h5").evaluate(frames), model.evaluate(frames), atol=1e-6
    )
    assert drift_file_format("x.H5") == "hdf5" and drift_file_format("x.txt") == "picasso"
    with pytest.raises(ValueError, match="Unknown drift file type"):
        drift_file_format("x.csv")
    with pytest.raises(ValueError, match="not found"):
        load_drift(tmp_path / "missing.h5")


def test_correcting_subtracts_the_drift_from_every_row_and_copies():
    frames = np.arange(0, 80, 2)
    locs = localizations_from_columns({
        "frame": frames, "x_nm": 1000.0 + frames * 2.0, "y_nm": 500.0 - frames * 1.0,
        "z_nm": 10.0 + frames * 0.5, "photons": np.ones(len(frames)),
    })
    before = locs.x_nm.copy()
    corrected = correct_localizations(locs, _model())
    np.testing.assert_array_equal(locs.x_nm, before)
    np.testing.assert_allclose(corrected.x_nm, 1000.0, atol=1e-3)
    np.testing.assert_allclose(corrected.y_nm, 500.0, atol=1e-3)
    np.testing.assert_allclose(corrected.z_nm, 10.0, atol=1e-3)
    lateral = correct_localizations(locs, _model(), with_z=False)
    np.testing.assert_array_equal(lateral.z_nm, locs.z_nm)
    trace = DriftModel([0.0, 1.0], np.zeros((2, 3)), clock="trace")
    with pytest.raises(ValueError, match="trace clock"):
        correct_localizations(locs, trace)


# --- memory --------------------------------------------------------------------


def test_the_estimate_fits_is_possible_or_is_neither():
    def estimate(pairs, resident=2 * GB):
        return estimate_memory(pairs, 1000, total_rows=1000, frame_count=100,
                               memory=(16 * GB, resident))

    small = estimate(1000)
    assert small.verdict == "fits" and small.fits and small.possible
    assert small.additional_bytes == additional_bytes(1000, 1000, total_rows=1000, frame_count=100)
    assert small.additional_bytes >= 1000 * BYTES_PER_PAIR + 256 * 1024**2
    assert small.reserve_bytes == int(0.1 * 16 * GB)
    assert "within budget" in small.describe()

    # 13 GB of pairs on top of 2 GB in use and a 1.6 GB reserve: over 16 GB.
    tight = estimate(13 * GB // BYTES_PER_PAIR)
    assert tight.verdict == "possible" and not tight.fits and tight.possible
    assert "over the comfortable memory budget" in tight.describe()

    huge = estimate(17 * GB // BYTES_PER_PAIR)
    assert huge.verdict == "impossible" and not huge.possible
    assert "more than this machine's" in huge.describe()


def test_the_suggested_share_falls_with_the_square_root_of_the_overshoot():
    estimate = MemoryEstimate(pairs=10, additional_bytes=40 * GB, resident_bytes=4 * GB,
                              physical_bytes=16 * GB, reserve_bytes=2 * GB)
    # 10 GB of room for 40 GB wanted: a quarter of the pairs, half the rows.
    assert estimate.suggested_keep_percent(100) == 50
    assert estimate.suggested_keep_percent(50) == 25
    full = MemoryEstimate(10, 40 * GB, 15 * GB, 16 * GB, 2 * GB)
    assert full.suggested_keep_percent(100) == 1


def test_without_psutil_there_is_no_estimate(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "psutil", None)
    assert estimate_memory(1000, 1000) is None


def test_the_real_machine_gives_a_verdict():
    estimate = estimate_memory(1000, 1000)
    assert estimate is not None and estimate.physical_bytes > 0 and estimate.resident_bytes > 0


# --- progress ------------------------------------------------------------------


def test_the_schedule_counts_the_steps_from_a_third_of_the_drift_to_the_target():
    sigma0, expected, most = run_schedule(300.0, 10.0)
    assert sigma0 == 100.0
    assert expected == 7  # 100 / 1.5^6 is under 10
    assert most == 13 and most >= expected
    assert run_schedule(30.0, 10.0)[1] == 1
    with pytest.raises(ValueError, match="at least 3 nm"):
        run_schedule(2.0, 10.0)


def test_progress_is_a_fraction_a_sentence_and_an_eta():
    now = [0.0]
    progress = RunProgress(300.0, 10.0, clock=lambda: now[0])

    event = progress.update("segmentation", {"n_segments": 8})
    assert event.text == "Windows…" and event.fraction == 0.0 and event.eta_s is None
    assert progress.update("pairs_done", {"n_pairs": 1234}).text.startswith("1,234 pairs · ")

    first = progress.update("run_start", {"run": 1, "sigma_nm": 100.0})
    assert first.text == "Step 1 of ~7 (≤ 13) · σ 100.0 nm"
    assert first.fraction == pytest.approx(0.1) and first.eta_s is None
    half = progress.update("evaluation", {"run": 1, "sigma_nm": 100.0, "n_evaluations": 3})
    assert half.fraction == pytest.approx(0.1 + 0.85 * 0.5 / 7)

    now[0] = 4.0
    progress.update("run_end", {"run": 1, "sigma_nm": 100.0})
    second = progress.update("run_start", {"run": 2, "sigma_nm": 66.7})
    # One step took 4 s; six of the seven expected remain.
    assert second.eta_s == pytest.approx(24.0)
    assert second.text == "Step 2 of ~7 (≤ 13) · σ 66.7 nm · ETA 24 s"
    assert second.fraction == pytest.approx(0.1 + 0.85 / 7)
    assert (second.completed, second.total) == (round(1000 * second.fraction), 1000)

    # More steps than expected: the bar waits at 95 %, the ETA at zero.
    now[0] = 40.0
    late = progress.update("run_start", {"run": 9, "sigma_nm": 3.9})
    assert late.fraction == pytest.approx(0.95) and late.eta_s == 0.0
    assert progress.update("interpolation", {}).fraction == 0.96
    assert progress.update("apply", {}).fraction == 0.98
    assert progress.update("done", {}).fraction == 1.0
    assert progress.update("something new", {}).fraction == 1.0  # unknown stages change nothing
