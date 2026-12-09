"""Automatic MoNaLISA pattern detection: fast axis-aligned and general 2D.

The frames are rendered here with known lattices, so every check compares
the detected foci with the true ones in pixels.
"""

from __future__ import annotations

import numpy as np
import pytest

from imswitch.improcess.reconstructors.monalisa.lattice import Lattice, detect_lattice
from imswitch.improcess.reconstructors.monalisa.localization_settings import (
    DETECTION_AXIS_ALIGNED,
    DETECTION_GENERAL,
    LocalizationSettings,
    PeriodPrior,
)
from imswitch.improcess.reconstructors.monalisa.pattern_detection import (
    AxisAlignedGridError,
    detect_axis_aligned_grid,
    detect_pattern,
    refine_lattice,
)

from ._monalisa_synthetic import render_spots


def _rotated(period_x, period_y, angle_deg, offset):
    t = np.radians(angle_deg)
    return Lattice(
        a1=(period_x * np.cos(t), period_x * np.sin(t)),
        a2=(-period_y * np.sin(t), period_y * np.cos(t)),
        offset=offset,
    )


def _frame(lattice, shape, sigma=1.5, amplitude=None, background=40.0, seed=0):
    """Poisson frame of spots on ``lattice``; ``amplitude(x, y)`` per focus."""
    rows, cols = shape
    x, y = lattice.points_in_frame(rows, cols, margin=6 * sigma)
    amp = np.full(x.shape, 120.0) if amplitude is None else amplitude(x, y)
    clean = render_spots(shape, x, y, sigma, amp) + background
    return np.random.default_rng(seed).poisson(clean).astype(float)


def _worst_error(found, truth, shape, where=None):
    """Largest distance of a true focus from its nearest detected one, px."""
    x, y = truth.points_in_frame(*shape)
    if where is not None:
        keep = where(x, y)
        x, y = x[keep], y[keep]
    _, distance = found.indices_of(x, y)
    return float(distance.max())


# ----------------------------------------------------------- axis-aligned
@pytest.mark.parametrize("shape, periods", [
    ((384, 384), (11.05, 11.05)),
    ((256, 512), (9.3, 12.7)),      # non-square frame, anisotropic grid
    ((128, 128), (10.4, 10.4)),     # a dozen periods
])
def test_axis_aligned_detection_places_every_focus_to_a_few_hundredths(shape, periods):
    truth = Lattice.rectangular(*periods, xo=3.3, yo=5.1)
    image = _frame(truth, shape)
    found = detect_axis_aligned_grid(image)
    assert found.is_axis_aligned_rectangular(tol=1e-9)
    assert _worst_error(found, truth, shape) < 0.05


def test_axis_aligned_detection_uses_the_expected_period_band():
    truth = Lattice.rectangular(10.0, 10.0, 2.0, 4.0)
    image = _frame(truth, (256, 256))
    settings = LocalizationSettings(
        period_prior=PeriodPrior(enabled=True, expected_x_px=10.0,
                                 expected_y_px=10.0, tolerance_fraction=0.2),
    )
    low, high = settings.period_band_px()
    found = detect_axis_aligned_grid(image, min_period=low, max_period=high)
    assert _worst_error(found, truth, image.shape) < 0.05


@pytest.mark.parametrize("lattice, reason", [
    (_rotated(11.0, 11.0, 0.3, (3.0, 4.0)), "not aligned"),
    (_rotated(11.0, 11.0, 5.0, (3.0, 4.0)), "rotated"),
    (Lattice(a1=(11.0, 0.0), a2=(5.5, 11.0), offset=(3.0, 4.0)), "staggered"),
    (Lattice.hexagonal(11.0, offset=(3.0, 4.0)), "staggered"),
])
def test_axis_aligned_detection_refuses_what_it_cannot_represent(lattice, reason):
    image = _frame(lattice, (384, 384))
    with pytest.raises(AxisAlignedGridError, match=reason):
        detect_axis_aligned_grid(image)
    # Asked for the fast detector, the dispatcher falls back and says why.
    detection = detect_pattern(image, detection=DETECTION_AXIS_ALIGNED)
    assert detection.requested == DETECTION_AXIS_ALIGNED
    assert detection.method == DETECTION_GENERAL
    assert detection.fell_back and reason in detection.note
    assert "fast detection refused" in detection.describe()
    assert _worst_error(detection.lattice, lattice, image.shape) < 0.1


def test_axis_aligned_detection_refuses_a_frame_without_a_pattern():
    image = np.random.default_rng(3).poisson(100.0, (256, 256)).astype(float)
    with pytest.raises(AxisAlignedGridError):
        detect_axis_aligned_grid(image)


# ------------------------------------------------------------- general 2D
def test_refinement_removes_the_spectral_bin_error_of_the_general_detector():
    """Bin-limited peak positions put the frame edges a fraction of a pixel
    off; the periodogram refinement places them to a few hundredths."""
    truth = _rotated(11.05, 11.05, 1.0, (3.3, 5.1))
    shape = (512, 512)
    image = _frame(truth, shape)
    coarse = detect_lattice(image)
    refined = refine_lattice(image, coarse)
    assert _worst_error(coarse, truth, shape) > 0.1
    assert _worst_error(refined, truth, shape) < 0.05
    detection = detect_pattern(image)  # general, refined by default
    assert detection.method == DETECTION_GENERAL and not detection.fell_back
    assert _worst_error(detection.lattice, truth, shape) < 0.05


def test_refinement_keeps_the_orientation_of_the_detected_basis():
    """Refinement leaves an axis vector with a rounding-sized off-axis part;
    reducing the basis again used to flip it to the opposite direction and
    reorder the pair."""
    yy, xx = np.indices((128, 160))
    image = np.cos(np.pi * (xx - 3.4) / 11.0) ** 6 * np.cos(np.pi * (yy - 6.1) / 13.0) ** 6
    coarse = detect_lattice(image)
    refined = refine_lattice(image, coarse)
    for before, after in zip(coarse._vectors(), refined._vectors()):
        cosine = np.dot(before, after) / (np.linalg.norm(before) * np.linalg.norm(after))
        assert cosine > 0.999
    np.testing.assert_allclose(refined.matrix, [[11.0, 0.0], [0.0, 13.0]], atol=2e-3)
    assert refined.contains_point(3.4, 6.1, tol=0.001)


def _cell_specimen(x, y):
    """Smooth structure with a diagonal ripple, clipped at zero like a cell."""
    field = np.sin(x / 37.0) * np.cos(y / 53.0) + 0.3 * np.sin((x + y) / 9.0)
    return 120.0 * np.clip(field, 0.0, None)


def test_specimen_satellites_next_to_the_vertical_lattice_peak_are_not_a_basis():
    """A specimen modulates the foci and surrounds each lattice peak with
    satellites. Those of the peak on the fx = 0 axis fold to the other side
    of it, where they used to escape the satellite test and win the basis:
    a lattice tilted by three degrees."""
    truth = Lattice.rectangular(11.05, 11.05, 7.0, 2.0)
    shape = (512, 512)
    image = _frame(truth, shape, sigma=1.6, amplitude=_cell_specimen, background=50.0)
    found = detect_lattice(image)
    assert found.axis_tilt_deg() < 0.5
    assert found.nearest_spacing() == pytest.approx(11.05, rel=0.01)
    lit = lambda x, y: _cell_specimen(x, y) > 0.2 * 120.0  # noqa: E731
    assert _worst_error(detect_pattern(image).lattice, truth, shape, where=lit) < 0.1


def test_a_nearly_commensurate_specimen_frequency_does_not_become_the_basis():
    """The ripple of the specimen is close to a fifth of a lattice diagonal.
    With one lattice peak it spans a fine grid that explains as many peaks
    as the lattice does, its own satellites included; it used to win on its
    smaller cell, a lattice of 15 px at 45 degrees. That grid predicts many
    peaks that are not there."""
    truth = Lattice.rectangular(11.05, 11.05, 3.3, 5.1)
    shape = (256, 256)
    image = _frame(truth, shape, sigma=1.6, amplitude=_cell_specimen, background=50.0)
    found = detect_lattice(image)
    assert found.nearest_spacing() == pytest.approx(11.05, rel=0.01)
    assert found.axis_tilt_deg() < 0.5


def test_coarse_specimen_structure_does_not_hijack_the_basis():
    """Filaments put strong peaks into the period band at a few times the
    pattern's period; paired with one lattice peak they span a fine grid
    that can explain the other peaks by chance."""
    truth = _rotated(8.33, 8.33, 2.0, (3.0, 4.0))
    shape = (256, 256)
    rng = np.random.default_rng(7)
    lines = []
    for _ in range(12):
        point = rng.uniform(0, 256, 2)
        direction = rng.normal(size=2)
        lines.append((point, direction / np.linalg.norm(direction)))

    def specimen(x, y):
        value = np.zeros_like(x)
        for point, direction in lines:
            rel = np.stack([x - point[0], y - point[1]])
            distance = np.abs(rel[0] * direction[1] - rel[1] * direction[0])
            value += np.exp(-distance ** 2 / (2 * 4.0 ** 2))
        return 150.0 * value

    image = _frame(truth, shape, sigma=1.4, amplitude=specimen, background=20.0)
    detection = detect_pattern(image)
    assert detection.lattice.nearest_spacing() == pytest.approx(8.33, rel=0.02)
    lit = lambda x, y: specimen(x, y) > 0.2 * 150.0  # noqa: E731
    assert _worst_error(detection.lattice, truth, shape, where=lit) < 0.3


# --------------------------------------------------------------- settings
def test_detection_is_a_persisted_localization_setting():
    default = LocalizationSettings()
    assert default.detection == DETECTION_GENERAL
    # Old saved settings have no detection entry and keep the general one.
    assert LocalizationSettings.from_dict({"min_period_px": 4.0}).detection == DETECTION_GENERAL
    fast = LocalizationSettings(detection="fast")
    assert fast.detection == DETECTION_AXIS_ALIGNED
    assert LocalizationSettings.from_dict(fast.to_dict()) == fast
    with pytest.raises(ValueError, match="Unknown pattern detection"):
        LocalizationSettings(detection="psychic")


def test_fast_auto_localization_uses_the_selected_detector(monkeypatch):
    import imswitch.improcess.reconstructors.monalisa.pattern_detection as module
    from imswitch.improcess.reconstructors.monalisa.pipeline import (
        PipelineParams, find_localization,
    )

    truth = Lattice.rectangular(10.6, 10.6, 2.0, 6.0)
    image = _frame(truth, (256, 256))
    for name in ("detect_lattice", "detect_lattice_shared"):
        monkeypatch.setattr(
            module, name,
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("general detector used")),
        )
    params = PipelineParams(
        spot_sigma_px=1.5, localization_refinement="fast",
        localization_settings=LocalizationSettings(detection=DETECTION_AXIS_ALIGNED),
    )
    finding = find_localization(image, None, params)
    assert "axis-aligned detection" in finding.describe()
    assert _worst_error(finding.lattice, truth, image.shape) < 0.05


def test_live_session_localizes_with_the_fast_detector():
    from imswitch.improcess.reconstructors.monalisa.live_session import MonalisaLiveSession

    truth = Lattice.rectangular(11.05, 11.05, 3.3, 5.1)
    stack = np.stack([_frame(truth, (256, 320), seed=seed) for seed in range(4)])
    result = MonalisaLiveSession._resolve_localization(stack, {"localization_mode": "Auto"})
    found = Lattice.rectangular(result.xp, result.yp, result.xo, result.yo)
    assert _worst_error(found, truth, (256, 320)) < 0.05
    assert (result.num_rows, result.num_cols) == (256, 320)


def test_live_session_refuses_a_pattern_it_cannot_represent():
    from imswitch.improcess.reconstructors.monalisa.live_session import MonalisaLiveSession

    truth = _rotated(11.0, 11.0, 5.0, (3.0, 4.0))
    stack = _frame(truth, (256, 256))[None]
    with pytest.raises(ValueError, match="axis-aligned rectangular"):
        MonalisaLiveSession._resolve_localization(stack, {"localization_mode": "Auto"})


# ----------------------------------------------------------------- widget
def test_detection_choice_in_the_localization_panel(monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from qtpy import QtWidgets

    from imswitch.improcess.reconstructors.monalisa.params_widget import MonalisaParamsWidget

    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])  # noqa: F841
    widget = MonalisaParamsWidget()
    assert widget.get_values()["localization_settings"]["detection"] == DETECTION_GENERAL
    assert not widget.detectionCombo.isHidden()

    requested = []
    widget.sigLocalizeRequested.connect(lambda: requested.append(True))
    index = widget.detectionCombo.findData(DETECTION_AXIS_ALIGNED)
    widget.detectionCombo.setCurrentIndex(index)
    assert widget.get_values()["localization_settings"]["detection"] == DETECTION_AXIS_ALIGNED
    assert requested, "changing the detector re-localizes in Auto"

    manual = widget.localizationModeCombo.findData("Manual")
    widget.localizationModeCombo.setCurrentIndex(manual)
    assert widget.detectionCombo.isHidden()
