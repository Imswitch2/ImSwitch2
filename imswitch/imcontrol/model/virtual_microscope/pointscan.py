"""Point scanning: what an APD or PMT reads of the specimen during a scan.

:class:`PointScanOptics` is the point-scan side of a ``mockSample`` block;
:class:`PointScanSignal` turns a scan's signals -- where its scanner
waveforms put the beam (``axes``, ``zAxis``), which lasers light the sample
and how strongly (:mod:`.illumination`) -- into the relative brightness under
the beam at every detector sample, with saturation and photobleaching
(:mod:`.photophysics`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Tuple

import numpy as np

from .illumination import Laser, LaserStates, axis_um, laser_light, parse_lasers
from .photophysics import (
    RAYLEIGH_UM, Bleaching, Photophysics, defocus, parse_bleach_half_life,
)
from .sample import MockSample
from .specimen import BACKGROUND, FWHM_PER_SIGMA, PSF_SIGMA_UM


@dataclass(frozen=True)
class PointScanOptics:
    """The point-scan side of the ``mockSample`` block.

    ``psfFwhmUm`` (default 0.235), ``rayleighRangeUm`` (0.4), ``excitation``
    (lasers that excite the sample; all light when absent) with its
    :class:`Photophysics` (``saturationPower``, ``scatterBackground``),
    ``bleachHalfLifeS`` (none: no bleaching) and ``darkCountRate`` (counts
    per second, APD only; default 0).
    """

    psf_sigma_um: float = PSF_SIGMA_UM
    rayleigh_um: float = RAYLEIGH_UM
    excitation: Tuple[Laser, ...] = ()
    bleach_half_life_s: Optional[float] = None
    dark_count_rate: float = 0.0
    physics: Optional[Photophysics] = None

    @classmethod
    def from_property(cls, value) -> 'PointScanOptics':
        if not isinstance(value, Mapping):
            return cls()
        fwhm = value.get('psfFwhmUm')
        optics = cls(
            psf_sigma_um=PSF_SIGMA_UM if fwhm is None else float(fwhm) / FWHM_PER_SIGMA,
            rayleigh_um=float(value.get('rayleighRangeUm', RAYLEIGH_UM)),
            excitation=parse_lasers(value.get('excitation'), 'excitation'),
            bleach_half_life_s=parse_bleach_half_life(value),
            dark_count_rate=float(value.get('darkCountRate', 0.0)),
            physics=Photophysics.from_property(value),
        )
        if optics.psf_sigma_um <= 0 or optics.rayleigh_um <= 0 or optics.dark_count_rate < 0:
            raise ValueError('mockSample "psfFwhmUm" and "rayleighRangeUm" must be positive '
                             'and "darkCountRate" not negative')
        return optics


class PointScanSignal:
    """Relative brightness under the beam at every detector sample of one scan.

    Built from the scan's signals (and the lasers' set state, ``states``)
    when the scan is built; called with the detector samples a scan worker
    reads, in order. 1 is about the brightest structure in focus at nominal
    excitation; the background is :data:`BACKGROUND` (plus the scatter of
    :class:`Photophysics`, in proportion to the light).
    ``samples_per_scan_sample`` detector samples share one scan (waveform)
    sample.
    """

    def __init__(self, sample: MockSample, optics: PointScanOptics, signalDict,
                 samples_per_scan_sample: int, detector_rate_hz: float,
                 bleaching: Optional[Bleaching] = None,
                 states: Optional[LaserStates] = None):
        self.sample = sample
        self.optics = optics
        self._per = max(1, int(samples_per_scan_sample))
        self._dt = 1.0 / float(detector_rate_hz) if detector_rate_hz else 0.0
        self._bleaching = bleaching
        self._xy = [axis_um(signalDict, axis) for axis in sample.axes]
        if len(self._xy) == 1:
            self._xy.append(None)
        lengths = [p.size for p in self._xy if p is not None]
        self._n = max(lengths) if lengths else 0
        z = axis_um(signalDict, sample.z_axis)
        self._z = None if z is None else z - sample.focus_um
        if self._z is not None:
            self._n = max(self._n, self._z.size)
        self._light = (laser_light(signalDict, optics.excitation, self._n, states=states)
                       if self._n else None)

    @property
    def usable(self) -> bool:
        """Whether the scan moves the beam over the sample at all."""
        return any(p is not None for p in self._xy)

    @property
    def unlit(self) -> bool:
        """Whether no excitation light reaches the sample in this scan."""
        return self._light is not None and not np.any(self._light > 0)

    def prebuild(self) -> None:
        """Build the sample's views this scan will look at (one per distinct
        PSF width, as ``__call__`` takes them). The first view of a sample takes
        about a second; done when the scan is armed, it is not paid inside the
        run, where a Stop would have to wait for it. Cached for the process."""
        if not self._n:
            return
        index = np.arange(self._n)
        light = None
        if self._light is not None:
            light = self._light[np.minimum(index, self._light.size - 1)].astype(float)
        sigma = np.full(self._n, self.optics.psf_sigma_um)
        if self._z is not None:
            sigma, _ = defocus(self._z[np.minimum(index, self._z.size - 1)],
                               self.optics.psf_sigma_um, self.optics.rayleigh_um)
        if light is not None and self.optics.physics is not None:
            sigma = sigma * self.optics.physics.widening(light)
        for width in np.unique(np.round(sigma, 4)):
            self.sample.view(float(width))

    def __call__(self, start: int, count: int) -> np.ndarray:
        count = int(count)
        index = np.arange(int(start), int(start) + count) // self._per
        coords = []
        for positions in self._xy:
            if positions is None:
                coords.append(np.zeros(count))
            else:
                coords.append(positions[np.minimum(index, positions.size - 1)])
        x, y = coords
        light = None
        if self._light is not None:
            light = self._light[np.minimum(index, self._light.size - 1)].astype(float)
        physics = self.optics.physics if light is not None else None

        sigma = np.full(count, self.optics.psf_sigma_um)
        peak = 1.0
        if self._z is not None:
            z = self._z[np.minimum(index, self._z.size - 1)]
            sigma, excitation = defocus(z, self.optics.psf_sigma_um, self.optics.rayleigh_um)
            # The pinhole passes as much less of the defocused light as the
            # excitation peak fell: the confocal peak falls as its square.
            peak = excitation * excitation
        if physics is not None:
            # A saturated focus is wider (lit samples only; unlit read 0).
            sigma = sigma * physics.widening(light)
        signal = np.empty(count)
        if count == 0 or sigma.min() == sigma.max():
            signal[:] = self.sample.view(float(sigma[0]) if count else 1.0).sample(x, y)
        else:
            # One view per distinct PSF (one per plane and power, in practice).
            sigmas, which = np.unique(np.round(sigma, 4), return_inverse=True)
            for k, s in enumerate(sigmas):
                hit = which == k
                signal[hit] = self.sample.view(float(s)).sample(x[hit], y[hit])
        if self._bleaching is not None:
            signal *= self._bleaching.survival(x, y)

        if physics is not None:
            emitted = peak * physics.emission(light)
            signal = emitted * signal + physics.background(light)
        else:
            emitted = peak * (1.0 if light is None else light)
            signal = BACKGROUND + peak * signal
            if light is not None:
                signal *= light
        if self._bleaching is not None:
            self._bleaching.expose(x, y, np.broadcast_to(self._dt * emitted, x.shape))
        return signal


def unlit_message(lasers) -> str:
    """What the mock tells a user whose scan lights nothing."""
    names = ', '.join(f'"{laser.name}"' for laser in lasers)
    return (f'Mock sample: no excitation light reaches it in this scan -- {names} '
            f'off or at zero power. Lasers start off and at their lowest power, as '
            f'on the instrument: raise one in the Laser widget (or the scan\'s '
            f'channel power) to see the sample.')


__all__ = ['PointScanOptics', 'PointScanSignal', 'unlit_message']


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
