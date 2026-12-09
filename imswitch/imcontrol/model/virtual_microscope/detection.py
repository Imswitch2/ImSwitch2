"""How the detectors turn the light that reaches them into numbers.

:class:`CameraNoise` -- a camera pixel: quantum efficiency, Poisson photon
noise, dark current, the gain register of an EMCCD (its excess noise),
Gaussian read noise, an offset, the analog-to-digital gain, the full well
and the converter's range. An sCMOS has per-pixel offset, read noise and gain
(fixed-pattern maps, seeded, so a camera keeps its hot pixels), as in Huang
et al., Nat. Methods 10, 653 (2013); an EMCCD multiplies each photoelectron
by a gamma-distributed gain, doubling the shot-noise variance at high gain
(Hirsch et al., PLoS ONE 8, e53671 (2013)).

:func:`dead_time` -- the count rate a single-photon detector with a dead
time reports (non-paralysable).

The defaults are the plain sCMOS the MoNaLISA mock camera always had: unit
quantum efficiency and gain, offset 100, read noise 1.5 counts, no pattern.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional, Tuple

import numpy as np

CAMERA_KINDS = ('scmos', 'emccd', 'ccd')


@dataclass(frozen=True)
class CameraNoise:
    """A camera's pixel, from photons to counts (``mockCamera`` keys in brackets).

    ``kind`` (``"cameraType"``): ``scmos``, ``emccd`` or ``ccd``.
    """

    kind: str = 'scmos'
    #: Photoelectrons per photon (``quantumEfficiency``).
    qe: float = 1.0
    #: Mean counts with no light (``offsetCounts``).
    offset_counts: float = 100.0
    #: Gaussian read noise, counts (``readNoiseCounts``).
    read_noise_counts: float = 1.5
    #: Counts per photoelectron (``countsPerElectron``), after any EM gain.
    gain: float = 1.0
    #: EM gain of an EMCCD (``emGain``).
    em_gain: float = 1.0
    #: Dark current, electrons per pixel per second (``darkCurrent``).
    dark_current: float = 0.0
    #: Full well, electrons (``fullWellElectrons``); None: no clipping.
    full_well_e: Optional[float] = None
    #: Converter bits (``bitDepth``): counts clip at 2**bits - 1.
    bit_depth: int = 16
    #: sCMOS fixed pattern (``pixelVariation``): relative spread of the
    #: per-pixel offset, read noise and gain; 0 none.
    pixel_variation: float = 0.0
    seed: Optional[int] = None
    _maps: dict = field(default_factory=dict, compare=False, repr=False, hash=False)

    @classmethod
    def from_property(cls, value: Optional[Mapping], **defaults) -> 'CameraNoise':
        """From a ``mockSample`` block (camera keys), over ``defaults``."""
        value = value or {}
        kw = dict(defaults)
        keys = {'cameraType': 'kind', 'quantumEfficiency': 'qe', 'offsetCounts': 'offset_counts',
                'readNoiseCounts': 'read_noise_counts', 'countsPerElectron': 'gain',
                'emGain': 'em_gain', 'darkCurrent': 'dark_current',
                'fullWellElectrons': 'full_well_e', 'bitDepth': 'bit_depth',
                'pixelVariation': 'pixel_variation'}
        for key, attr in keys.items():
            if value.get(key) is not None:
                kw[attr] = value[key]
        kind = str(kw.get('kind', cls.kind)).lower()
        if kind not in CAMERA_KINDS:
            raise ValueError(f'mockSample "cameraType" is one of {", ".join(CAMERA_KINDS)}, '
                             f'not {kind!r}')
        kw['kind'] = kind
        for attr in ('qe', 'offset_counts', 'read_noise_counts', 'gain', 'em_gain',
                     'dark_current', 'pixel_variation'):
            if attr in kw:
                kw[attr] = float(kw[attr])
        if 'full_well_e' in kw and kw['full_well_e'] is not None:
            kw['full_well_e'] = float(kw['full_well_e'])
        if 'bit_depth' in kw:
            kw['bit_depth'] = int(kw['bit_depth'])
        noise = cls(**kw)
        if not 0 < noise.qe <= 1:
            raise ValueError('mockSample "quantumEfficiency" is between 0 and 1')
        if noise.read_noise_counts < 0 or noise.dark_current < 0 or noise.pixel_variation < 0:
            raise ValueError('mockSample "readNoiseCounts", "darkCurrent" and '
                             '"pixelVariation" must not be negative')
        if noise.gain <= 0 or noise.em_gain < 1 or not 1 <= noise.bit_depth <= 32:
            raise ValueError('mockSample "countsPerElectron" must be positive, "emGain" at '
                             'least 1 and "bitDepth" 1 to 32')
        return noise

    @property
    def max_counts(self) -> int:
        return 2 ** self.bit_depth - 1

    def _pattern(self, shape) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Per-pixel (offset, read noise, gain) factors of an sCMOS (cached)."""
        key = tuple(int(v) for v in shape)
        maps = self._maps.get(key)
        if maps is None:
            rng = np.random.default_rng(self.seed if self.seed is not None else 12345)
            v = self.pixel_variation
            offset = (1.0 + v * 0.05 * rng.standard_normal(key)).astype(np.float32)
            # Read noise is log-normal across an sCMOS: most pixels quiet, a
            # tail of noisy ones.
            read = np.exp(v * rng.standard_normal(key) - 0.5 * v * v).astype(np.float32)
            gain = (1.0 + v * 0.02 * rng.standard_normal(key)).astype(np.float32)
            maps = (offset, read, gain)
            self._maps[key] = maps
        return maps

    def expected_counts(self, photons) -> np.ndarray:
        """Mean counts (no noise) for this mean of photons per pixel."""
        electrons = self.qe * np.asarray(photons, dtype=np.float64)
        return self.offset_counts + self.gain * self.em_gain * electrons

    def read(self, photons, rng: np.random.Generator, exposure_s: float = 0.0) -> np.ndarray:
        """A frame (uint16 or uint32 for more than 16 bits) from mean photons."""
        photons = np.asarray(photons, dtype=np.float64)
        mean_e = self.qe * photons
        if self.dark_current and exposure_s:
            mean_e = mean_e + self.dark_current * float(exposure_s)
        electrons = rng.poisson(np.maximum(mean_e, 0.0)).astype(np.float32)
        if self.full_well_e is not None:
            np.minimum(electrons, np.float32(self.full_well_e), out=electrons)
        if self.kind == 'emccd' and self.em_gain > 1:
            lit = electrons > 0
            amplified = np.zeros_like(electrons)
            amplified[lit] = rng.gamma(electrons[lit], self.em_gain).astype(np.float32)
            electrons = amplified
        counts = electrons * np.float32(self.gain)
        offset = np.float32(self.offset_counts)
        read = np.float32(self.read_noise_counts)
        if self.kind == 'scmos' and self.pixel_variation > 0:
            offsetMap, readMap, gainMap = self._pattern(counts.shape)
            counts *= gainMap
            if read:
                noise = rng.standard_normal(counts.shape, dtype=np.float32)
                noise *= read * readMap
                counts += noise
            counts += offset * offsetMap
        else:
            if read:
                noise = rng.standard_normal(counts.shape, dtype=np.float32)
                noise *= read
                counts += noise
            counts += offset
        np.rint(counts, out=counts)
        np.clip(counts, 0, self.max_counts, out=counts)
        return counts.astype(np.uint16 if self.bit_depth <= 16 else np.uint32)


def dead_time(rate_hz, dead_time_s: float):
    """Detected rate of a non-paralysable detector: r / (1 + r tau)."""
    rate = np.asarray(rate_hz, dtype=float)
    if not dead_time_s:
        return rate
    return rate / (1.0 + rate * float(dead_time_s))


__all__ = ['CAMERA_KINDS', 'CameraNoise', 'dead_time']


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
