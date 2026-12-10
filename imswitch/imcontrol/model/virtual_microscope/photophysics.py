"""How fluorophores answer light: saturation, depletion, switching,
bleaching.

:class:`Photophysics` -- emission saturates as I / (I + I_sat), a saturated
focus is wider, the background (scatter, autofluorescence) grows with the
light and does not saturate. :class:`Bleaching` -- photobleaching accumulated
where and as the sample was exposed. :func:`defocus` -- what a defocus does
to a Gaussian focus.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Mapping, Optional

import numpy as np

from .specimen import BACKGROUND, FIELD_HALF_UM

#: Default Rayleigh range (z at which the PSF is sqrt(2) wider), µm.
RAYLEIGH_UM = 0.4


@dataclass(frozen=True)
class Photophysics:
    """How the fluorophores and the background answer the excitation.

    In force when ``excitation`` names lasers; without it the sample is lit
    at a fixed level as before. ``saturationPower`` (I_sat; default 0.2 for
    a point scan, 0.3 for the camera, whose readout light is spread) is
    the intensity, in :meth:`Laser.intensity` units (1: a laser of
    efficiency 1 at the top of its range), at which a fluorophore emits half
    its most; null turns saturation off. ``scatterBackground`` (default
    0.12) is the background the light adds at intensity 1, relative to the
    brightest structure, on top of the sample's autofluorescence
    (:data:`BACKGROUND`); background does not saturate. Emission is scaled to
    1 at intensity 1, so a laser at the top of its range shows the sample at
    its nominal brightness. ``saturationPower: null, scatterBackground: 0``
    is the linear response of the plain ``excitation`` gating.
    """

    saturation: Optional[float] = 0.2
    scatter: float = 0.12

    @classmethod
    def from_property(cls, value, saturation=None) -> Optional['Photophysics']:
        if not isinstance(value, Mapping) or not value.get('excitation'):
            return None
        if saturation is None:
            saturation = cls.saturation
        saturation = value.get('saturationPower', saturation)
        physics = cls(saturation=None if saturation is None else float(saturation),
                      scatter=float(value.get('scatterBackground', cls.scatter)))
        if (physics.saturation is not None and physics.saturation <= 0) or physics.scatter < 0:
            raise ValueError('mockSample "saturationPower" must be positive and '
                             '"scatterBackground" not negative')
        return physics

    def emission(self, intensity):
        """Emission per fluorophore at the focus centre; 1 at intensity 1."""
        intensity = np.maximum(np.asarray(intensity, dtype=float), 0.0)
        if self.saturation is None:
            return intensity
        x = intensity / self.saturation
        full = 1.0 / self.saturation
        return (x / (1.0 + x)) * ((1.0 + full) / full)

    def widening(self, intensity):
        """Factor on the excitation PSF sigma that saturation causes.

        A saturated Gaussian focus I g(r) excites s(I g), s(x) = x / (1 + x):
        flat-topped and wider. The Gaussian of the same peak and the same
        volume has its sigma^2 times (1 + x) ln(1 + x) / x, x = I / I_sat --
        exact in volume (what a uniform region collects), approximate in
        shape.
        """
        intensity = np.maximum(np.asarray(intensity, dtype=float), 0.0)
        if self.saturation is None:
            return np.ones_like(intensity)
        x = intensity / self.saturation
        safe = np.where(x > 1e-6, x, 1.0)
        factor = np.where(x > 1e-6, (1.0 + safe) * np.log1p(safe) / safe, 1.0)
        return np.sqrt(factor)

    def background(self, intensity):
        """Background at this intensity: autofluorescence and scatter."""
        return (BACKGROUND + self.scatter) * np.asarray(intensity, dtype=float)


def defocus(z_um, sigma_um, rayleigh_um):
    """PSF sigma and excitation peak (relative to in focus) at defocus ``z``.

    A Gaussian beam: sigma grows as sqrt(1 + (z / zR)^2) and, the power
    being the same, the peak falls as the square of that.
    """
    widening = 1.0 + (np.asarray(z_um, dtype=float) / rayleigh_um) ** 2
    return sigma_um * np.sqrt(widening), 1.0 / widening


class Bleaching:
    """Photobleaching of the sample, accumulated where it was exposed.

    Dose is seconds of emission at the nominal brightness (a laser of
    efficiency 1 at full range, or as much light emitted), on a 100 nm grid
    over the field; the fraction of fluorophores left is 2^(-dose / half
    life). More power bleaches faster, as the fluorophores emit more, up to
    their saturation. It is applied to the blurred sample at the exposed
    position -- a simplification: the dose is not itself spread by the PSF,
    so this grid is the resolution of the bleaching pattern.
    """

    CELL_UM = 0.1

    def __init__(self, half_life_s: float):
        self.half_life_s = float(half_life_s)
        n = int(round(2 * FIELD_HALF_UM / self.CELL_UM)) + 1
        self._dose = np.zeros((n, n), dtype=np.float64)
        #: Dose every point got (light that reaches the whole field).
        self._everywhere = 0.0
        self._lock = threading.Lock()

    def _cells(self, x_um, y_um):
        """The grid cell of each position (nearest), and which are inside."""
        n = self._dose.shape[0]
        c = np.rint((np.asarray(x_um, dtype=float).ravel() + FIELD_HALF_UM) / self.CELL_UM)
        r = np.rint((np.asarray(y_um, dtype=float).ravel() + FIELD_HALF_UM) / self.CELL_UM)
        inside = (c >= 0) & (c < n) & (r >= 0) & (r < n)
        return np.where(inside, r * n + c, 0).astype(np.intp), inside

    def survival(self, x_um, y_um) -> np.ndarray:
        """Fraction of fluorophores left at these positions."""
        x, y = np.broadcast_arrays(np.asarray(x_um, float), np.asarray(y_um, float))
        index, inside = self._cells(x, y)
        with self._lock:
            dose = self._dose.ravel()[index]
            everywhere = self._everywhere
        left = np.exp2(-(np.where(inside, dose, 0.0) + everywhere) / self.half_life_s)
        return left.reshape(x.shape)

    def expose_everywhere(self, seconds) -> None:
        """Add ``seconds`` at every point of the field (light that reaches
        all of it, such as an OFF pattern a scan moves over it)."""
        seconds = float(seconds)
        if seconds > 0:
            with self._lock:
                self._everywhere += seconds

    def expose(self, x_um, y_um, seconds) -> None:
        """Add ``seconds`` at full excitation at these positions."""
        x, y = np.broadcast_arrays(np.asarray(x_um, float), np.asarray(y_um, float))
        index, inside = self._cells(x, y)
        seconds = np.broadcast_to(np.asarray(seconds, dtype=float), x.shape).ravel()
        added = np.bincount(index, np.where(inside, seconds, 0.0), minlength=self._dose.size)
        with self._lock:
            self._dose += added.reshape(self._dose.shape)


def parse_bleach_half_life(value) -> Optional[float]:
    """The block's ``bleachHalfLifeS``: None (no bleaching) or a positive time."""
    halfLife = value.get('bleachHalfLifeS')
    if halfLife is None:
        return None
    if float(halfLife) <= 0:
        raise ValueError('mockSample "bleachHalfLifeS" must be positive')
    return float(halfLife)



__all__ = ['Bleaching', 'Photophysics', 'RAYLEIGH_UM', 'defocus', 'parse_bleach_half_life']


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
