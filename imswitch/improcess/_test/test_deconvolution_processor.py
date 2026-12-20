import numpy as np
import pytest
from scipy import fft

from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.processors import available_processor_ids
from imswitch.improcess.processors.deconvolution import (
    RichardsonLucyProcessor,
    richardson_lucy_2d,
    theoretical_otf,
)

PIXEL_NM = 65.0


@pytest.fixture(autouse=True)
def _cpu_unless_asked(monkeypatch):
    """The algorithm tests run on the CPU even where PyTorch finds a GPU;
    the tests of where it runs pass their device explicitly."""
    from imswitch.imcommon.compute import backend

    monkeypatch.setenv(backend.ENV_VAR, "cpu")
WAVELENGTH_NM = 520.0
NA = 1.4


def _otf_for(shape, model="airy", **kwargs):
    return theoretical_otf(
        (2 * shape[0], 2 * shape[1]), (PIXEL_NM, PIXEL_NM), model=model,
        wavelength_nm=WAVELENGTH_NM, na=NA, **kwargs,
    )


def _blur(image, otf):
    """Forward model the processor assumes: reflective convolution."""
    h, w = image.shape
    mirrored = np.concatenate([image, image[::-1]], axis=0)
    mirrored = np.concatenate([mirrored, mirrored[:, ::-1]], axis=1)
    blurred = fft.irfft2(fft.rfft2(mirrored) * otf, s=mirrored.shape)
    return blurred[:h, :w]


def _beads(shape=(64, 64)):
    image = np.full(shape, 1.0, dtype=np.float32)
    image[20, 20] = image[40, 44] = image[40, 47] = 1000.0
    return image


def _calibrated(data, labels=("Y", "X")):
    return ArrayProcessingResult(
        name="beads", data=data, axis_labels=list(labels),
        axis_scales=[1.0] * (data.ndim - 2) + [PIXEL_NM / 1000.0] * 2, scale_unit="um",
    )


def test_registered():
    assert "deconvolve-rl" in available_processor_ids()


@pytest.mark.parametrize("model", ["airy", "gaussian"])
def test_psf_is_unit_sum_non_negative_and_symmetric(model):
    otf = _otf_for((32, 32), model=model)
    psf = fft.irfft2(otf, s=(64, 64))

    assert abs(otf[0, 0] - 1.0) < 1e-5
    assert psf.min() > -1e-6
    # Point-symmetric about the origin on the periodic grid, so it is its own adjoint.
    np.testing.assert_allclose(psf, np.roll(psf[::-1, ::-1], (1, 1), axis=(0, 1)), atol=1e-6)


def test_airy_cutoff_matches_two_na_over_lambda():
    """Beyond 2 NA / lambda the pupil passes nothing (the pixel sinc aside)."""
    shape = (256, 256)
    otf = np.abs(theoretical_otf(shape, (20.0, 20.0), wavelength_nm=WAVELENGTH_NM, na=NA))
    fx = fft.rfftfreq(shape[1], d=20.0)
    cutoff = 2 * NA / WAVELENGTH_NM
    # Small residue from making the truncated kernel non-negative.
    assert otf[0, fx > cutoff * 1.02].max() < 1e-2
    assert otf[0, fx < cutoff * 0.5].min() > 0.2


def test_measured_fwhm_sets_the_gaussian_width():
    otf = theoretical_otf((128, 128), (10.0, 10.0), model="gaussian", fwhm_nm=300.0)
    psf = np.fft.fftshift(fft.irfft2(otf, s=(128, 128)))
    profile = psf[64]
    above = np.flatnonzero(profile >= profile.max() / 2)
    assert (above[-1] - above[0] + 1) * 10.0 == pytest.approx(300.0, abs=20.0)


def test_rl_sharpens_and_keeps_flux():
    truth = _beads()
    otf = _otf_for(truth.shape)
    observed = _blur(truth, otf).astype(np.float32)

    restored = richardson_lucy_2d(observed, otf, 30)

    assert restored.sum() == pytest.approx(observed.sum(), rel=1e-3)
    assert restored[20, 20] > 2 * observed[20, 20]
    assert np.abs(restored - truth).sum() < np.abs(observed - truth).sum()
    # Two beads 3 px (195 nm) apart, just above lambda / 2NA (186 nm): the blur
    # merges them, deconvolution opens a dip between them.
    def dip(image):
        return image[40, 45:47].mean() / image[40, [44, 47]].mean()

    assert dip(observed) > 0.95
    assert dip(restored) < 0.6


def test_more_iterations_converge_further():
    truth = _beads()
    otf = _otf_for(truth.shape)
    observed = _blur(truth, otf).astype(np.float32)

    errors = [np.abs(richardson_lucy_2d(observed, otf, n) - truth).sum() for n in (1, 5, 25)]
    assert errors[0] > errors[1] > errors[2]


def test_flat_image_stays_flat_including_edges():
    plane = np.full((40, 30), 7.0, dtype=np.float32)
    restored = richardson_lucy_2d(plane, _otf_for(plane.shape), 10)
    np.testing.assert_allclose(restored, 7.0, rtol=1e-4)


def test_processor_deconvolves_each_plane_of_a_stack():
    plane = _blur(_beads(), _otf_for((64, 64))).astype(np.float32)
    stack = np.stack([plane, 2 * plane])
    source = _calibrated(stack, ("T", "Y", "X"))

    out = RichardsonLucyProcessor().apply(source, {**RichardsonLucyProcessor.default_params(), "iterations": 5})

    assert out.data.shape == stack.shape
    assert list(out.axis_labels) == ["T", "Y", "X"]
    np.testing.assert_allclose(out.data[1], 2 * out.data[0], rtol=1e-3, atol=1e-3)
    assert out.metadata["pixel_size_nm"] == [pytest.approx(PIXEL_NM)] * 2


def test_y_x_need_not_be_the_last_axes():
    plane = _blur(_beads(), _otf_for((64, 64))).astype(np.float32)
    params = {**RichardsonLucyProcessor.default_params(), "iterations": 3}
    last = RichardsonLucyProcessor().apply(_calibrated(plane[None], ("T", "Y", "X")), params)
    source = ArrayProcessingResult(
        name="yxc", data=plane[:, :, None], axis_labels=["Y", "X", "C"],
        axis_scales=[PIXEL_NM / 1000.0, PIXEL_NM / 1000.0, 1.0], scale_unit="um",
    )

    out = RichardsonLucyProcessor().apply(source, params)

    np.testing.assert_allclose(out.data[:, :, 0], last.data[0], rtol=1e-5)


def test_uncalibrated_result_needs_a_pixel_size():
    source = ArrayProcessingResult(name="raw", data=_beads(), axis_labels=["Y", "X"])
    params = dict(RichardsonLucyProcessor.default_params())

    with pytest.raises(ValueError, match="Pixel size"):
        RichardsonLucyProcessor().apply(source, params)

    out = RichardsonLucyProcessor().apply(source, {**params, "pixel_size_nm": PIXEL_NM, "iterations": 2})
    assert out.data.shape == (64, 64)


# -- where it runs ------------------------------------------------------------

from imswitch.imcommon.compute import backend as compute_backend  # noqa: E402
from imswitch.improcess.processors.deconvolution import processor as rl_module  # noqa: E402


@pytest.fixture
def _compute_reset(monkeypatch):
    monkeypatch.delenv(compute_backend.ENV_VAR, raising=False)
    compute_backend._reset_for_tests()
    yield
    compute_backend._reset_for_tests()


def _stack_with_an_empty_plane(shape=(53, 50)):
    rng = np.random.default_rng(3)
    planes = [_blur(_beads(shape), _otf_for(shape)) + rng.random(shape).astype(np.float32),
              np.zeros(shape, dtype=np.float32),
              rng.poisson(50, shape).astype(np.float32) - 5.0]   # some negative pixels
    return np.stack(planes).astype(np.float32)


def test_the_pytorch_path_matches_the_cpu_path_to_float32_rounding():
    pytest.importorskip("torch")
    stack = _stack_with_an_empty_plane()
    otf = _otf_for(stack.shape[-2:])
    cpu = np.stack([richardson_lucy_2d(plane, otf, 15) for plane in stack])
    for batch in (1, 2, 3):
        torch_out = rl_module.richardson_lucy_torch(stack, otf, 15, "cpu", batch=batch)
        np.testing.assert_allclose(torch_out, cpu, rtol=2e-4, atol=1e-6 * float(cpu.max()))
        assert torch_out.dtype == np.float32
    assert not np.any(rl_module.richardson_lucy_torch(stack, otf, 3, "cpu")[1])


def test_cpu_choice_runs_the_cpu_loop_and_records_it(_compute_reset):
    stack = _stack_with_an_empty_plane((48, 52))
    otf = _otf_for((48, 52))
    out, target = rl_module.richardson_lucy_stack(stack, otf, 4, "cpu")
    np.testing.assert_array_equal(out[0], richardson_lucy_2d(stack[0], otf, 4))
    assert target.provenance() == {"device": "CPU", "device_choice": "cpu", "device_reason": "asked for"}


def _pretend_gpu(monkeypatch, torch_run):
    target = compute_backend.Target("auto", "cuda", "auto: a GPU is available")
    monkeypatch.setattr(rl_module, "resolve", lambda choice, needs: compute_backend.Target(choice, "cuda", target.reason))
    monkeypatch.setattr(rl_module, "richardson_lucy_torch", torch_run)
    monkeypatch.setattr(compute_backend, "_cuda_name", lambda: "Fake RTX")


def test_auto_redoes_a_failed_gpu_run_on_the_cpu_and_says_so(monkeypatch, _compute_reset):
    def out_of_memory(*_args, **_kwargs):
        raise RuntimeError("CUDA out of memory")
    _pretend_gpu(monkeypatch, out_of_memory)
    stack = _stack_with_an_empty_plane((48, 52))
    out, target = rl_module.richardson_lucy_stack(stack, _otf_for((48, 52)), 2, "auto")
    assert target.device == "cpu" and target.label == "CPU"
    assert "run failed (RuntimeError: CUDA out of memory); ran on the CPU" in target.reason
    assert out.shape == stack.shape


def test_gpu_choice_reports_a_failed_gpu_run(monkeypatch, _compute_reset):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no kernel image")
    _pretend_gpu(monkeypatch, broken)
    with pytest.raises(RuntimeError, match="no kernel image"):
        rl_module.richardson_lucy_stack(np.ones((1, 8, 8), np.float32), _otf_for((8, 8)), 1, "gpu")


def test_a_cancellation_is_not_retried_on_the_cpu(monkeypatch, _compute_reset):
    from imswitch.imcommon.model.cancellation import OperationCancelled

    def cancelled(*_args, **_kwargs):
        raise OperationCancelled("stop")
    _pretend_gpu(monkeypatch, cancelled)
    with pytest.raises(OperationCancelled):
        rl_module.richardson_lucy_stack(np.ones((1, 8, 8), np.float32), _otf_for((8, 8)), 1, "auto")


def test_gpu_without_pytorch_says_how_to_get_it(monkeypatch, _compute_reset):
    monkeypatch.setattr(compute_backend, "_torch", False)
    with pytest.raises(compute_backend.GpuUnavailable, match=r"imswitch2\[gpu\]"):
        rl_module.richardson_lucy_stack(np.ones((1, 8, 8), np.float32), _otf_for((8, 8)), 1, "gpu")


def test_the_processor_records_where_it_ran(_compute_reset):
    result = RichardsonLucyProcessor().apply(_calibrated(_beads((64, 64))),
                                             {**RichardsonLucyProcessor.default_params(), "device": "cpu",
                                              "iterations": 2})
    assert result.metadata["device"] == "CPU" and result.metadata["device_choice"] == "cpu"
    assert RichardsonLucyProcessor.default_params()["device"] == "auto"


def test_gpu_batches_stay_within_their_budget():
    assert rl_module.gpu_batch_planes((2048, 2048)) == 1
    assert rl_module.gpu_batch_planes((4096, 4096)) == 0           # does not fit 1 GiB
    small = rl_module.gpu_batch_planes((256, 256))
    assert small > 1 and small * 4 * 256 * 256 * rl_module._GPU_BYTES_PER_MIRRORED_PIXEL <= rl_module.GPU_BATCH_BYTES


def test_a_plane_too_large_for_the_gpu_is_refused_before_any_work(monkeypatch):
    pytest.importorskip("torch")
    monkeypatch.setattr(rl_module, "memory_budget", lambda device, default: 1 << 20)
    with pytest.raises(MemoryError, match="GiB of GPU memory; 0.0 GiB is available"):
        rl_module.richardson_lucy_torch(np.ones((1, 256, 256), np.float32), _otf_for((256, 256)), 1, "cpu")


def test_a_batch_that_runs_out_of_memory_is_halved(monkeypatch):
    pytest.importorskip("torch")
    stack = _stack_with_an_empty_plane((48, 52))
    otf = _otf_for((48, 52))
    sizes = []
    real = rl_module._rl_torch_batch

    def tight(torch, chunk, *args):
        sizes.append(chunk.shape[0])
        if chunk.shape[0] > 1:
            raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
        return real(torch, chunk, *args)
    monkeypatch.setattr(rl_module, "_rl_torch_batch", tight)
    out = rl_module.richardson_lucy_torch(stack, otf, 3, "cpu", batch=3)
    assert sizes == [3, 1, 1, 1]          # 3 failed, halved to 1, then one plane each
    np.testing.assert_allclose(out, np.stack([richardson_lucy_2d(p, otf, 3) for p in stack]),
                               rtol=2e-4, atol=1e-3)


def test_a_wrong_gpu_result_fails_the_intensity_check(monkeypatch):
    pytest.importorskip("torch")
    monkeypatch.setattr(rl_module, "GPU_FLUX_TOLERANCE", -1.0)
    with pytest.raises(RuntimeError, match="intensity check"):
        rl_module.richardson_lucy_torch(_stack_with_an_empty_plane((48, 52)), _otf_for((48, 52)), 2, "cpu")


def test_the_richardson_lucy_self_check_passes_on_a_correct_device():
    torch = pytest.importorskip("torch")
    ok, detail = rl_module._rl_self_check(torch, "cpu")
    assert ok, detail
    assert "richardson-lucy" in compute_backend._CHECKS


def test_the_richardson_lucy_self_check_catches_a_wrong_device(monkeypatch):
    torch = pytest.importorskip("torch")
    real = rl_module.richardson_lucy_torch
    monkeypatch.setattr(rl_module, "richardson_lucy_torch", lambda *a, **k: real(*a, **k) * 1.01)
    ok, detail = rl_module._rl_self_check(torch, "cpu")
    assert not ok and "differs from the CPU" in detail
