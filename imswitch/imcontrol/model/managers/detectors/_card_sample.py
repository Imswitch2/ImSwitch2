"""An APD on the simulated Time Tagger rig imaging the card's own sample.

The mock Time Tagger card draws its sample on the scan's pixel grid (a
``timeTagger.mockSample`` preset: beads of two lifetimes, ...). An APD
scanning alongside it shows the same structure when its ``mockSample``
names that preset (``"timeTaggerSample": "beads_two_lifetimes"``): every
detector sample reads the card's photon rate at the pixel the galvos are
in -- placed by the scan's frame geometry -- relative to its brightest,
times the light of the block's ``excitation`` lasers. The FLIM image's
photons and the APD image are then the same beads in the same pixels.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from imswitch.imcontrol.model.virtual_microscope.illumination import (
    axis_um, laser_light, parse_lasers,
)

KEY = 'timeTaggerSample'


def card_sample_preset(block) -> Optional[str]:
    """The card preset an APD's ``mockSample`` names, or None."""
    if isinstance(block, dict) and block.get(KEY):
        return str(block[KEY])
    return None


class CardSampleSignal:
    """The card's sample under the beam at every detector sample of one
    scan (the interface of :class:`.virtual_microscope.pointscan.PointScanSignal`)."""

    def __init__(self, block, signalDict, scanInfoDict, samples_per_scan_sample: int,
                 states=None):
        from imswitch.imcontrol.model.interfaces.timetagger_mock import SAMPLE_PRESETS, _beads_sample
        from imswitch.imcontrol.model.scan_frame import frame_geometry_from_scan_info
        from imswitch.imcontrol.model.virtual_microscope.sample import MockSample

        self._per = max(1, int(samples_per_scan_sample))
        axes = MockSample.from_property(block).axes
        self._xy = [axis_um(signalDict, axis) for axis in axes[:2]]
        dims = [int(v) for v in (scanInfoDict or {}).get('img_dims', [])[:2]]
        nx, ny = (dims + [1, 1])[:2]
        sample = SAMPLE_PRESETS.get(card_sample_preset(block), _beads_sample)()
        rate = np.asarray(sample.rate_map(max(ny, 1), max(nx, 1)), dtype=np.float64)
        self._map = rate / rate.max() if rate.size and rate.max() > 0 else rate
        self._geometry = frame_geometry_from_scan_info(scanInfoDict)
        self._devices = [axis[0] for axis in axes[:2]]
        n = max((p.size for p in self._xy if p is not None), default=0)
        self._n = n
        lasers = parse_lasers(block.get('excitation'), 'excitation')
        self._light = laser_light(signalDict, lasers, n, states=states) if n else None

    @property
    def usable(self) -> bool:
        return any(p is not None for p in self._xy) and self._map.size > 0

    @property
    def unlit(self) -> bool:
        return self._light is not None and not np.any(self._light > 0)

    def prebuild(self) -> None:
        pass

    def describe(self) -> Optional[str]:
        return None

    def _pixel(self, values, column: int, size: int) -> np.ndarray:
        """Pixel index along one image axis for galvo positions (µm)."""
        geometry = self._geometry
        device = self._devices[column] if column < len(self._devices) else None
        if geometry is not None:
            for axis in geometry.axes:
                if axis.device == device and axis.step_um:
                    return np.rint((values - axis.first_um) / axis.step_um).astype(int)
        # No geometry: the scan's own range is the image.
        low, high = float(np.min(values)), float(np.max(values))
        if high <= low or size <= 1:
            return np.zeros(values.shape, dtype=int)
        return np.rint((values - low) / (high - low) * (size - 1)).astype(int)

    def __call__(self, start: int, count: int) -> np.ndarray:
        count = int(count)
        if count <= 0 or not self.usable:
            return np.zeros(max(count, 0))
        index = np.arange(int(start), int(start) + count) // self._per
        rows, cols = self._map.shape
        x, y = (np.zeros(count) if p is None else p[np.minimum(index, p.size - 1)]
                for p in (self._xy + [None])[:2])
        col = self._pixel(np.asarray(x, float), 0, cols)
        row = self._pixel(np.asarray(y, float), 1, rows)
        inside = (row >= 0) & (row < rows) & (col >= 0) & (col < cols)
        out = np.zeros(count)
        out[inside] = self._map[row[inside], col[inside]]
        if self._light is not None:
            out *= self._light[np.minimum(index, self._light.size - 1)]
        return out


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
