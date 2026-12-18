"""Dynamic contrast: spectra, colour map, SOFI2, chunking, frame rate."""

import colorsys

import numpy as np
import pytest

from imswitch.improcess.analysis.dynamic_contrast import (
    dynamic_contrast_hsv,
    dynamic_contrast_maps,
)
from imswitch.improcess.model.array_result import ArrayProcessingResult
from imswitch.improcess.processors.dynamic_contrast import DynamicContrastProcessor

FS = 100.0
T = 256
A = (slice(4, 20), slice(4, 20))
B = (slice(4, 20), slice(40, 56))
C = (slice(40, 56), slice(4, 20))
BG = (slice(40, 56), slice(40, 56))


def _stack(seed=1):
    rng = np.random.default_rng(seed)
    t = np.arange(T) / FS
    mean = np.full((T, 64, 64), 30.0)
    mean[(slice(None), *A)] = 400.0 * (1 + 0.3 * np.sin(2 * np.pi * 2.0 * t))[:, None, None]
    mean[(slice(None), *B)] = 400.0 * (1 + 0.3 * np.sin(2 * np.pi * 15.0 * t))[:, None, None]
    mean[(slice(None), *C)] = 400.0
    return rng.poisson(mean).astype(np.float32)


@pytest.fixture(scope="module")
def maps():
    return dynamic_contrast_maps(_stack(), FS, segment=64)


def _mean(array, region):
    return float(np.mean(array[region]))


def test_mean_frequency_is_found_within_one_bin(maps):
    one_bin = FS / 64
    assert abs(_mean(maps.mean_frequency_hz, A) - 2.0) < one_bin
    assert abs(_mean(maps.mean_frequency_hz, B) - 15.0) < one_bin


def test_slow_region_is_bluer_than_fast_region(maps):
    hsv = dynamic_contrast_hsv(maps)
    hue_a, hue_b = _mean(hsv[..., 0], A), _mean(hsv[..., 0], B)
    assert hue_a > hue_b
    assert colorsys.hsv_to_rgb(hue_a, 1, 1)[2] > colorsys.hsv_to_rgb(hue_b, 1, 1)[2]


def test_static_bright_region_has_low_value_and_sofi2_suppresses_shot_noise(maps):
    value = dynamic_contrast_hsv(maps)[..., 2]
    assert _mean(value, C) < 0.35 * _mean(value, A)
    std_c = _mean(maps.std, C)
    assert std_c > 5.0  # shot noise of ~400 counts is ~20: not zero
    assert abs(_mean(maps.sofi2, C)) < 0.02 * _mean(maps.sofi2, A)
    assert abs(_mean(maps.sofi2, C)) < 0.02 * _mean(maps.sofi2, B)
    # std sees exactly the Poisson noise of 400 counts (sqrt(400) = 20); SOFI2 does not
    assert std_c == pytest.approx(20.0, rel=0.1)


def test_speckle_contrast_is_std_over_mean(maps):
    assert _mean(maps.speckle_contrast, A) > _mean(maps.speckle_contrast, C)
    assert _mean(maps.speckle_contrast, BG) > 0  # background: noise only


def test_white_noise_has_low_and_a_tone_high_saturation():
    rng = np.random.default_rng(3)
    t = np.arange(512) / FS
    noise = rng.normal(100, 5, (512, 16, 16)).astype(np.float32)
    tone = (100 + 5 * np.sin(2 * np.pi * 10.0 * t))[:, None, None] * np.ones((1, 16, 16))
    sat_noise = dynamic_contrast_maps(noise, FS).saturation.mean()
    sat_tone = dynamic_contrast_maps(tone.astype(np.float32), FS).saturation.mean()
    assert sat_noise < 0.2
    assert sat_tone > 0.7


def test_linear_bleaching_is_not_dynamics_with_detrend():
    t = np.arange(T)
    stack = (1000.0 * np.exp(-t / 3000.0))[:, None, None] * np.ones((T, 8, 8))
    stack = stack.astype(np.float32) * np.linspace(1.0, 0.5, T)[:, None, None]
    raw = dynamic_contrast_maps(stack, FS, detrend="none").std.mean()
    flat = dynamic_contrast_maps(np.linspace(1000, 600, T)[:, None, None] * np.ones((T, 8, 8)),
                                 FS, detrend="linear").std.mean()
    assert flat < 1e-3
    assert raw > 1.0


def test_chunked_equals_unchunked():
    stack = _stack()[:, :24, :]
    whole = dynamic_contrast_maps(stack, FS, chunk_rows=24)
    parts = dynamic_contrast_maps(stack, FS, chunk_rows=5)
    for name in ("std", "mean_frequency_hz", "bandwidth_hz", "sofi2", "speckle_contrast", "saturation"):
        np.testing.assert_allclose(getattr(parts, name), getattr(whole, name), rtol=1e-6, atol=1e-6)


def test_rejects_bad_input():
    with pytest.raises(ValueError):
        dynamic_contrast_maps(np.zeros((8, 8)), FS)
    with pytest.raises(ValueError):
        dynamic_contrast_maps(np.zeros((8, 4, 4)), -1.0)
    with pytest.raises(ValueError):
        dynamic_contrast_maps(np.zeros((8, 4, 4)), FS, detrend="cubic")


# -- the processor -------------------------------------------------------------------------

def _result(scales=(1.0, 1.0, 1.0), metadata=None):
    return ArrayProcessingResult(
        name="stack", data=_stack()[:, :24, :24], axis_labels=["T", "Y", "X"],
        axis_scales=list(scales), metadata=metadata or {},
    )


def test_processor_returns_rgb_with_the_grid_of_the_input():
    out = DynamicContrastProcessor().apply(_result(), {"frame_rate_hz": FS})
    assert out.kind == "rgb"
    assert out.data.shape == (24, 24, 3) and out.data.dtype == np.uint8
    assert list(out.axis_labels) == ["Y", "X", "RGB"]


def test_processor_map_outputs_are_images():
    proc = DynamicContrastProcessor()
    for name in ("std", "mean_frequency_hz", "bandwidth_hz", "sofi2", "speckle_contrast"):
        out = proc.apply(_result(), {"frame_rate_hz": FS, "output": name})
        assert out.data.shape == (24, 24) and list(out.axis_labels) == ["Y", "X"]
        assert proc.output_spec({"output": name}).kind == "image"
    assert proc.output_spec({}).kind == "rgb"


def test_frame_rate_comes_from_metadata_before_the_parameter():
    proc = DynamicContrastProcessor()
    for result, expected, source in (
        (_result(metadata={"frame_interval_s": 0.02}), 50.0, "frame_interval_s"),
        (_result(metadata={"frame_rate_hz": 200.0}), 200.0, "frame_rate_hz"),
        (_result(scales=(0.01, 1.0, 1.0)), 100.0, "T axis scale"),
        (_result(), 25.0, "parameter"),
    ):
        fs, origin = proc.resolve_frame_rate(
            result, ["T", "Y", "X"], list(result.axis_scales), 0, {"frame_rate_hz": 25.0})
        assert (fs, origin) == (pytest.approx(expected), source)
    out = proc.apply(_result(metadata={"frame_interval_s": 0.02}), {"frame_rate_hz": 25.0, "output": "std"})
    assert out.metadata["frame_rate_hz"] == pytest.approx(50.0)


def test_processor_gate_wants_a_stack_in_time():
    proc = DynamicContrastProcessor()
    assert proc.accepts(_result())
    flat = ArrayProcessingResult(name="f", data=np.zeros((8, 8)), axis_labels=["Y", "X"])
    assert not proc.accepts(flat)


def test_a_z_stack_is_not_a_time_series_and_an_unlabelled_axis_is_not_seconds():
    proc = DynamicContrastProcessor()
    z_stack = ArrayProcessingResult(name="z", data=_stack()[:, :8, :8], axis_labels=["Z", "Y", "X"],
                                    axis_scales=[0.5, 0.1, 0.1])
    assert not proc.accepts(z_stack)
    fs, origin = proc.resolve_frame_rate(z_stack, ["dim0", "Y", "X"], [0.5, 0.1, 0.1], 0,
                                         {"frame_rate_hz": 100.0})
    assert (fs, origin) == (100.0, "parameter")


def test_the_parameter_can_override_the_recording():
    proc = DynamicContrastProcessor()
    result = _result(scales=(0.01, 1.0, 1.0), metadata={"frame_interval_s": 0.02})
    fs, origin = proc.resolve_frame_rate(result, ["T", "Y", "X"], [0.01, 1.0, 1.0], 0,
                                         {"frame_rate_hz": 30.0, "frame_rate_from": "parameter"})
    assert (fs, origin) == (30.0, "parameter")


def test_the_colour_map_records_its_frame_rate_and_resolution():
    out = DynamicContrastProcessor().apply(_result(metadata={"frame_interval_s": 0.01}), {})
    assert out.params["frame_rate_hz"] == pytest.approx(100.0)
    assert out.params["frame_rate_source"] == "frame_interval_s"
    assert out.params["frequency_resolution_hz"] == pytest.approx(100.0 / 64)


def test_a_lazy_stack_is_read_one_block_at_a_time():
    stack = _stack()

    class Lazy:
        shape, dtype, ndim = stack.shape, stack.dtype, 3
        rows = []

        def __getitem__(self, key):
            part = stack[key]
            self.rows.append(part.shape[1])
            return part

    lazy = Lazy()
    whole = dynamic_contrast_maps(stack, FS, chunk_rows=16)
    parts = dynamic_contrast_maps(lazy, FS, chunk_rows=16)
    assert max(lazy.rows) == 16 and len(lazy.rows) == stack.shape[1] // 16
    np.testing.assert_allclose(parts.std, whole.std)
