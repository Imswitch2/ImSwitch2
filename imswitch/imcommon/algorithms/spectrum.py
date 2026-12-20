"""Log-magnitude Fourier spectrum of camera frames, on the CPU or a GPU.

:class:`LogMagnitudeSpectrum` computes ``fftshift(log10(|fft2(frame)|))`` --
what the FFT panel shows -- with NumPy, or with PyTorch on a GPU when
:func:`imswitch.imcommon.compute.resolve` offers one. The GPU result is
float32 (the CPU's is float64); for a display the difference is invisible.
If the GPU fails on a frame, that frame and every later one are computed on
the CPU, and the reason is kept in :attr:`LogMagnitudeSpectrum.note`.
"""

from __future__ import annotations

import logging

import numpy as np

from imswitch.imcommon.compute import GpuUnavailable, device_lock, resolve, torch_module


def log_magnitude_cpu(image) -> np.ndarray:
    """``fftshift(log10(|fft2(image)|))`` with NumPy (float64)."""
    with np.errstate(divide="ignore"):
        return np.fft.fftshift(np.log10(np.abs(np.fft.fft2(image))))


def log_magnitude_torch(image, device: str) -> np.ndarray:
    """The same on a PyTorch device, in float32."""
    torch = torch_module()
    with device_lock(device), torch.inference_mode():
        frame = torch.as_tensor(np.ascontiguousarray(image, dtype=np.float32), device=device)
        spectrum = torch.log10(torch.abs(torch.fft.fft2(frame)))
        return torch.fft.fftshift(spectrum, dim=(-2, -1)).cpu().numpy()


class LogMagnitudeSpectrum:
    """Callable that computes a frame's spectrum where ``device`` says."""

    def __init__(self, device: str = "auto"):
        self._device = device
        self._target = None
        self.note = ""

    @property
    def target(self):
        if self._target is None:
            try:
                self._target = resolve(self._device, needs=("fft",))
            except GpuUnavailable as error:
                logging.getLogger(__name__).warning("%s; the FFT panel uses the CPU", error)
                self._target = resolve("cpu")
                self.note = str(error)
            if not self.note:
                self.note = f"{self._target.label}: {self._target.reason}"
        return self._target

    def __call__(self, image) -> np.ndarray:
        target = self.target
        if target.is_gpu:
            try:
                return log_magnitude_torch(image, target.device)
            except Exception as error:
                self.note = (f"the {target.label} failed ({type(error).__name__}: {error}); "
                             f"the CPU is used from now on")
                logging.getLogger(__name__).warning("FFT panel: %s", self.note)
                self._target = resolve("cpu")
        return log_magnitude_cpu(image)


# Copyright (C) 2020-2026 ImSwitch developers
# This file is part of ImSwitch.
#
# ImSwitch is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ImSwitch is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
