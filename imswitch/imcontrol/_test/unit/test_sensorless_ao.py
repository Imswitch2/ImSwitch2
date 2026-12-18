"""Sensorless adaptive optics: the modal search, its metrics, and the
virtual microscope's aberrated camera it is tested against."""
import math

import numpy as np
import pytest

from imswitch.imcommon.model import zernike as shared
from imswitch.imcontrol.model import sensorless_ao as ao
from imswitch.imcontrol.model.virtual_microscope.camera import (
    CameraOptics, FrameState, VirtualCamera,
)
from imswitch.imcontrol.model.virtual_microscope.psf import aberrated_kernel, widefield_sigma
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample


class Corrector:
    """A corrector in front of a known aberration, with a model metric."""

    def __init__(self, aberration, width_nm=80.0, shape="gaussian"):
        self.aberration = dict(aberration)
        self.width = width_nm
        self.shape = shape
        self.applied = []

    def apply(self, coeffs):
        self.applied.append(dict(coeffs))

    def residual(self):
        last = self.applied[-1] if self.applied else {}
        modes = set(self.aberration) | set(last)
        return {j: self.aberration.get(j, 0.0) + last.get(j, 0.0) for j in modes}

    def measure(self):
        r2 = sum(c * c for c in self.residual().values()) / self.width ** 2
        if self.shape == "lorentzian":
            return 1.0 / (1.0 + r2)
        return math.exp(-r2)


# -- the vertex -------------------------------------------------------------

def test_a_gaussian_metric_puts_the_vertex_exactly():
    for true in (-25.0, 0.0, 17.0, 40.0):
        m = [math.exp(-((x - true) / 70.0) ** 2) for x in (-50.0, 0.0, 50.0)]
        offset, how = ao.parabola_vertex(50.0, *m)
        assert how == "vertex" and offset == pytest.approx(true, abs=1e-9)


def test_no_maximum_between_the_trials_is_not_fitted():
    assert ao.parabola_vertex(50.0, 1.0, 1.0, 1.0) == (None, "best")
    assert ao.parabola_vertex(50.0, 2.0, 1.0, 2.0) == (None, "best")
    assert ao.parabola_vertex(50.0, 0.0, 1.0, 0.5) == (None, "best")


# -- the search ---------------------------------------------------------------

def test_the_search_reaches_minus_the_aberration_and_leaves_it_applied():
    aberration = {5: 35.0, 6: -50.0, 8: 20.0, 11: -15.0}
    c = Corrector(aberration)
    result = ao.run_modal_search(c.apply, c.measure, ao.ModalSearch(modes=(5, 6, 7, 8, 11),
                                                                    bias_nm=40.0, rounds=2))
    for j, a in aberration.items():
        assert result.correction_nm[j] == pytest.approx(-a, abs=1.0)
    assert c.applied[-1] == result.correction_nm
    assert result.final_metric > 0.999 > result.start_metric
    assert all(step.how == "vertex" or step.how.startswith("shifted") for step in result.steps)


def test_an_aberration_beyond_the_bias_is_bracketed_not_extrapolated():
    # Three biases away, with a metric that falls off slower than a
    # Gaussian: a vertex extrapolated from one side overshoots.
    c = Corrector({6: 150.0}, width_nm=60.0, shape="lorentzian")
    search = ao.ModalSearch(modes=(6,), bias_nm=50.0, rounds=2)
    result = ao.run_modal_search(c.apply, c.measure, search)
    assert result.correction_nm[6] == pytest.approx(-150.0, abs=3.0)
    assert result.steps[0].how.startswith("shifted")
    assert all(not step.how.startswith(("clamped", "best")) for step in result.steps)


def test_a_flat_metric_leaves_the_corrector_where_it_was():
    applied = []
    result = ao.run_modal_search(applied.append, lambda: 0.0,
                                 ao.ModalSearch(modes=(5, 6), bias_nm=60.0, rounds=2))
    assert result.correction_nm == {5: 0.0, 6: 0.0}
    assert all(step.how == "flat" for step in result.steps)
    assert applied[-1] == {5: 0.0, 6: 0.0}


def test_no_mode_moves_further_than_the_step_limit():
    c = Corrector({6: 400.0}, width_nm=60.0, shape="lorentzian")
    search = ao.ModalSearch(modes=(6,), bias_nm=50.0, rounds=1, max_step_nm=120.0)
    result = ao.run_modal_search(c.apply, c.measure, search)
    assert abs(result.correction_nm[6]) <= 120.0
    assert result.steps[0].how == "clamped"


def test_modes_not_searched_keep_their_start_value():
    c = Corrector({5: 30.0})
    result = ao.run_modal_search(c.apply, c.measure, ao.ModalSearch(modes=(5,), bias_nm=40.0),
                                 start_nm={11: 12.0})
    assert result.correction_nm[11] == 12.0
    assert result.correction_nm[5] == pytest.approx(-30.0, abs=1.0)


def test_a_stop_leaves_the_correction_reached_applied():
    c = Corrector({5: 30.0, 6: 30.0})
    calls = iter([False, True])
    result = ao.run_modal_search(c.apply, c.measure, ao.ModalSearch(modes=(5, 6), bias_nm=40.0),
                                 should_stop=lambda: next(calls, True))
    assert result.cancelled
    assert [s.mode for s in result.steps] == [5]
    assert c.applied[-1] == result.correction_nm


def test_a_failed_measurement_still_leaves_the_corrector_at_the_reported_correction():
    c = Corrector({5: 30.0})
    count = {"n": 0}

    def measure():
        count["n"] += 1
        if count["n"] == 3:
            raise RuntimeError("camera gone")
        return c.measure()

    with pytest.raises(RuntimeError):
        ao.run_modal_search(c.apply, measure, ao.ModalSearch(modes=(5,), bias_nm=40.0))
    assert c.applied[-1] == {5: 0.0}


def test_the_search_counts_its_images():
    c = Corrector({5: 10.0})
    images = {"n": 0}

    def measure():
        images["n"] += 1
        return c.measure()

    search = ao.ModalSearch(modes=(5, 6), bias_nm=40.0, rounds=2, repeats=2)
    ao.run_modal_search(c.apply, measure, search)
    assert images["n"] == search.measurements


@pytest.mark.parametrize("kw", [dict(modes=()), dict(modes=(0,)), dict(bias_nm=0),
                                dict(rounds=0), dict(repeats=0), dict(max_step_nm=-1),
                                dict(max_shifts=-1)])
def test_a_search_that_cannot_run_is_refused(kw):
    with pytest.raises(ValueError):
        ao.ModalSearch(**kw)


# -- the metrics --------------------------------------------------------------

def _spots(sigma_px, brightness=1000.0, n=64):
    y, x = np.mgrid[:n, :n]
    image = np.zeros((n, n))
    for cy, cx in ((16, 20), (40, 44), (30, 12), (50, 30)):
        image += brightness * np.exp(-((y - cy) ** 2 + (x - cx) ** 2) / (2 * sigma_px ** 2))
    return image + 100.0


@pytest.mark.parametrize("name", ["fourier", "sharpness"])
def test_a_sharper_image_scores_higher_whatever_its_brightness(name):
    metric = ao.METRICS[name]
    sharp, blurred = metric(_spots(1.2)), metric(_spots(2.5))
    assert sharp > 1.5 * blurred
    assert metric(_spots(1.2, brightness=3000.0)) == pytest.approx(sharp, rel=0.05)


def test_a_metric_takes_one_plane():
    with pytest.raises(ValueError):
        ao.fourier_band_metric(np.zeros((2, 8, 8)))


# -- the shared basis -------------------------------------------------------

def test_processing_and_control_use_one_zernike_basis():
    from imswitch.improcess.analysis import psf_aberrations

    assert psf_aberrations.zernike is shared.zernike
    assert psf_aberrations.noll_to_nm is shared.noll_to_nm
    rho, theta = np.meshgrid(np.linspace(0, 1, 400), np.linspace(0, 2 * np.pi, 400, endpoint=False))
    weight = rho  # area element on the unit disk
    for j in (4, 6, 8, 11):
        z = shared.zernike(j, rho, theta)
        assert (z * z * weight).sum() / weight.sum() == pytest.approx(1.0, rel=0.02)


# -- the virtual microscope's aberrated camera -------------------------------

def test_an_aberration_lowers_the_peak_by_the_marechal_strehl_and_keeps_the_light():
    sigma = widefield_sigma(0.52, 1.4)
    plain = aberrated_kernel((), 0.52, 1.4, 0.02, sigma)
    for nm in (30.0, 60.0):
        blurred = aberrated_kernel(((6, nm),), 0.52, 1.4, 0.02, sigma)
        strehl = math.exp(-(2 * math.pi * nm / 520.0) ** 2)
        assert blurred.max() / plain.max() == pytest.approx(strehl, rel=0.1)
        assert blurred.sum() == pytest.approx(plain.sum(), rel=0.03)
    # Flux matches the camera's Gaussian path, peak near 1 without aberration.
    assert plain.sum() * 0.02 ** 2 == pytest.approx(2 * math.pi * sigma ** 2, rel=0.05)
    assert plain.max() == pytest.approx(1.0, abs=0.1)


def test_a_coarse_texel_still_resolves_the_pupil():
    sigma = widefield_sigma(0.52, 1.4)
    fine = aberrated_kernel(((6, 60.0),), 0.52, 1.4, 0.02, sigma)
    coarse = aberrated_kernel(((6, 60.0),), 0.52, 1.4, 0.2, sigma)
    assert coarse.sum() * 0.2 ** 2 == pytest.approx(fine.sum() * 0.02 ** 2, rel=0.03)


def _aberrated_camera(aberration, seed=1):
    block = {"preset": "beads", "modality": "widefield", "aberrationsNm": aberration,
             "peakCounts": 3000}
    sample = MockSample.from_property(block, require_axes=False)
    optics = CameraOptics.from_property(block, seed=seed)
    return VirtualCamera(sample, optics, 0.1, seed=seed), optics


def test_the_camera_reads_its_aberration_and_refuses_a_bad_one():
    _, optics = _aberrated_camera({"6": 40, "11": -20.5})
    assert optics.aberrations_nm == ((6, 40.0), (11, -20.5))
    for bad in ({"0": 10}, {"astigmatism": 10}, [1, 2]):
        with pytest.raises(ValueError):
            CameraOptics.from_property({"aberrationsNm": bad})


def test_the_opposite_correction_gives_the_unaberrated_image():
    camera, _ = _aberrated_camera({"6": 70, "8": -40})
    reference, _ = _aberrated_camera({})
    clean = reference.expected((64, 64), FrameState())
    blurred = camera.expected((64, 64), FrameState())
    assert blurred.max() < 0.75 * clean.max()
    camera.set_wavefront_correction({6: -70, 8: 40})
    assert camera.residual_aberration_nm() == {}
    corrected = camera.expected((64, 64), FrameState())
    # The pupil model, not the Gaussian: close to it, same light.
    assert corrected.max() == pytest.approx(clean.max(), rel=0.1)
    assert corrected.sum() == pytest.approx(clean.sum(), rel=0.03)
    camera.set_wavefront_correction({6: -70, 8: 30})
    assert camera.residual_aberration_nm() == {8: pytest.approx(-10.0)}


def test_a_camera_without_aberration_or_corrector_is_unchanged():
    plain, _ = _aberrated_camera({})
    block = {"preset": "beads", "modality": "widefield", "peakCounts": 3000}
    sample = MockSample.from_property(block, require_axes=False)
    before = VirtualCamera(sample, CameraOptics.from_property(block, seed=1), 0.1, seed=1)
    np.testing.assert_array_equal(plain.expected((48, 48), FrameState()),
                                  before.expected((48, 48), FrameState()))


def test_the_image_does_not_jump_as_the_residual_reaches_zero():
    camera, _ = _aberrated_camera({"6": 40})
    peaks = []
    for c in (-39.0, -39.6, -40.0):
        camera.set_wavefront_correction({6: c})
        peaks.append(camera.expected((48, 48), FrameState()).max())
    assert max(peaks) / min(peaks) < 1.01


def test_an_aberration_blurs_a_configured_wide_psf_too():
    block = {"preset": "beads", "modality": "widefield", "psfFwhmUm": 0.6,
             "aberrationsNm": {"6": 60}, "peakCounts": 3000}
    sample = MockSample.from_property(block, require_axes=False)
    camera = VirtualCamera(sample, CameraOptics.from_property(block, seed=1), 0.1, seed=1)
    blurred = camera.expected((64, 64), FrameState())
    camera.set_wavefront_correction({6: -60})
    corrected = camera.expected((64, 64), FrameState())
    assert corrected.max() > 1.05 * blurred.max()
    assert ao.fourier_band_metric(corrected) > ao.fourier_band_metric(blurred)


def test_far_out_of_focus_an_aberrated_camera_stays_cheap():
    import time

    block = {"preset": "beads", "modality": "widefield", "aberrationsNm": {"6": 60},
             "focusUm": 50.0}
    sample = MockSample.from_property(block, require_axes=False)
    camera = VirtualCamera(sample, CameraOptics.from_property(block, seed=1), 0.1, seed=1)
    t = time.perf_counter()
    frame = camera.expected((64, 64), FrameState())
    assert time.perf_counter() - t < 10.0
    assert np.isfinite(frame).all()


def test_the_search_corrects_the_virtual_microscope_from_its_noisy_images():
    aberration = {"5": -50, "6": 90, "7": 40, "8": -60, "11": 45}
    camera, optics = _aberrated_camera(aberration)
    rng = np.random.default_rng(3)

    def measure():
        photons = camera.expected((96, 96), FrameState())
        return ao.fourier_band_metric(optics.noise.read(photons, rng, 0.1))

    result = ao.run_modal_search(camera.set_wavefront_correction, measure,
                                 ao.ModalSearch(bias_nm=60.0, rounds=2))
    residual = math.sqrt(sum(c * c for c in camera.residual_aberration_nm().values()))
    start = math.sqrt(sum(c * c for c in aberration.values()))
    assert start > 130
    assert residual < 15
    assert result.final_metric > 2 * result.start_metric
