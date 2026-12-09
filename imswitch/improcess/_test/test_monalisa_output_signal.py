"""Output scaling remains independent of fitting mode and source ownership."""

from types import SimpleNamespace

import numpy as np
import pytest

from imswitch.improcess.reconstructors.monalisa.signal_normalization import (
    apply_result_output_signal,
    output_signal_factor,
    scaled_preview_image,
)
from imswitch.improcess.reconstructors.monalisa.params import (
    PRESET_DLL, PRESET_FAST, PRESET_FULL, apply_preset, default_params,
)


def test_global_default_survives_all_presets_and_legacy_missing_key():
    params = default_params()
    assert params["output_signal"] == "integrated"
    for preset in (PRESET_FAST, PRESET_FULL, PRESET_DLL, PRESET_FAST):
        params = apply_preset(params, preset)
        assert params["output_signal"] == "integrated"
    params["output_signal"] = "amplitude"
    for preset in (PRESET_FULL, PRESET_DLL, PRESET_FAST):
        params = apply_preset(params, preset)
        assert params["output_signal"] == "amplitude"


@pytest.mark.parametrize("mode", ["amplitude", "integrated"])
def test_output_factor_and_inplace_result(mode):
    sigma = 1.5
    factor = 1.0 if mode == "amplitude" else 2.0 * np.pi * sigma**2
    original = np.arange(12, dtype=np.float32).reshape(3, 4)
    sharpened = original.copy() + 2
    background = original.copy() + 10
    pinholes = original.copy() + 20
    result = SimpleNamespace(
        data=original.copy(), sharpened=sharpened.copy(),
        background=background.copy(), pinholes=pinholes.copy(),
        display_levels=(0.0, 11.0),
    )
    assert apply_result_output_signal(result, mode, sigma) == pytest.approx(factor)
    np.testing.assert_allclose(result.data, original * factor, rtol=1e-6)
    np.testing.assert_allclose(result.sharpened, sharpened * factor, rtol=1e-6)
    np.testing.assert_array_equal(result.background, background)
    np.testing.assert_array_equal(result.pinholes, pinholes)
    assert result.display_levels == pytest.approx((0.0, 11.0 * factor))
    # Re-stamping the same result cannot multiply it twice.
    assert apply_result_output_signal(result, mode, sigma) == pytest.approx(factor)
    np.testing.assert_allclose(result.data, original * factor, rtol=1e-6)


def test_live_preview_does_not_modify_reused_multiplane_buffer():
    source = np.ones((2, 5, 7), dtype=np.float32)
    scaled = scaled_preview_image(source, "integrated", 2.0)
    assert not np.shares_memory(source, scaled)
    np.testing.assert_array_equal(source, np.ones_like(source))
    np.testing.assert_allclose(scaled, 8*np.pi)
    scaled_again = scaled_preview_image(source, "integrated", 2.0)
    np.testing.assert_allclose(scaled_again, scaled)
    assert scaled_preview_image(source, "amplitude", 2.0) is source


def test_output_factor_rejects_invalid_mode_or_width():
    assert output_signal_factor("amplitude", None) == 1.0
    with pytest.raises(ValueError, match="Unknown"):
        output_signal_factor("bogus", 2.0)
    with pytest.raises(ValueError, match="positive"):
        output_signal_factor("integrated", np.nan)
    with pytest.raises(ValueError, match="positive"):
        output_signal_factor("integrated", 0)
