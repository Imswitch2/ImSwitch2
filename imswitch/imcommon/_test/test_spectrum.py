"""The FFT panel's spectrum (imswitch.imcommon.algorithms.spectrum)."""

import numpy as np
import pytest

from imswitch.imcommon.algorithms import spectrum as spectrum_module
from imswitch.imcommon.algorithms.spectrum import LogMagnitudeSpectrum, log_magnitude_cpu
from imswitch.imcommon.compute import backend


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv(backend.ENV_VAR, raising=False)
    backend._reset_for_tests()
    yield
    backend._reset_for_tests()


def _frame():
    return np.random.default_rng(2).poisson(100, (64, 80)).astype(np.uint16)


def test_cpu_is_what_the_panel_always_computed():
    frame = _frame()
    expected = np.fft.fftshift(np.log10(abs(np.fft.fft2(frame))))
    np.testing.assert_array_equal(log_magnitude_cpu(frame), expected)
    np.testing.assert_array_equal(LogMagnitudeSpectrum("cpu")(frame), expected)


def test_pytorch_matches_numpy():
    pytest.importorskip("torch")
    frame = _frame()
    got = spectrum_module.log_magnitude_torch(frame, "cpu")
    assert got.dtype == np.float32
    np.testing.assert_allclose(got, log_magnitude_cpu(frame), rtol=1e-5, atol=1e-5)


def test_without_a_gpu_auto_uses_numpy_and_says_why(monkeypatch):
    monkeypatch.setattr(backend, "_torch", False)
    spectrum = LogMagnitudeSpectrum("auto")
    frame = _frame()
    np.testing.assert_array_equal(spectrum(frame), log_magnitude_cpu(frame))
    assert spectrum.note.startswith("CPU: auto: PyTorch is not installed")


def test_a_gpu_failure_moves_the_panel_to_the_cpu_for_good(monkeypatch):
    monkeypatch.setattr(spectrum_module, "resolve", lambda choice, needs=("fft",):
                        backend.Target(choice, "cpu" if choice == "cpu" else "mps", "test"))
    calls = []

    def broken(image, device):
        calls.append(device)
        raise RuntimeError("MPS backend out of memory")
    monkeypatch.setattr(spectrum_module, "log_magnitude_torch", broken)
    spectrum = LogMagnitudeSpectrum("auto")
    frame = _frame()
    for _ in range(3):
        np.testing.assert_array_equal(spectrum(frame), log_magnitude_cpu(frame))
    assert calls == ["mps"]
    assert "failed (RuntimeError: MPS backend out of memory)" in spectrum.note
