"""Colours for wavelengths: a laser's or a channel's colour in the GUI.

The colour of a wavelength is the CIE 1931 2° standard observer's response
(``imswitch/_data/cie1931_2deg_cmf.csv``, 1 nm steps, interpolated
linearly), in sRGB (D65, sRGB encoding), clipped to the gamut, then
brightened by ``** (1 / gamma)`` so that the ends of the spectrum stay
visible. This is what colour-science's ``wavelength_to_XYZ`` and
``XYZ_to_sRGB`` gave, within 1/255 per channel, without the dependency.
Like it, only 360-780 nm have a colour (the table goes on to 830 nm): a
785 nm or 808 nm laser stays white, as before, rather than near-black.
"""
import os
from functools import lru_cache

import numpy as np

from imswitch.imcommon.model import dirtools

#: Returned for a wavelength outside 360-780 nm, or not a number.
WHITE = '#ffffff'
#: The range colour-science's wavelength_to_XYZ accepted.
VISIBLE_NM = (360.0, 780.0)

# XYZ (D65) -> linear sRGB, IEC 61966-2-1.
_XYZ_TO_SRGB = np.array([[3.2406, -1.5372, -0.4986],
                         [-0.9689, 1.8758, 0.0415],
                         [0.0557, -0.2040, 1.0570]])


@lru_cache(maxsize=1)
def _cmfs():
    path = os.path.join(dirtools.DataFileDirs.Root, 'cie1931_2deg_cmf.csv')
    rows = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith('#') and line[0].isdigit():
                rows.append([float(v) for v in line.split(',')[:4]])
    table = np.array(rows)
    return table[:, 0], table[:, 1:4]


def _srgbEncode(linear):
    return np.where(linear <= 0.0031308, 12.92 * linear,
                    1.055 * np.power(np.maximum(linear, 0.0031308), 1 / 2.4) - 0.055)


def wavelengthToHex(wavelength: float, gamma: float = 2.4) -> str:
    """The colour of ``wavelength`` (nm) as ``'#rrggbb'``. White for a
    wavelength outside 360-780 nm or one that is not a number."""
    try:
        wavelength = float(wavelength)
    except (TypeError, ValueError):
        return WHITE
    nm, cmfs = _cmfs()
    if not np.isfinite(wavelength) or not VISIBLE_NM[0] <= wavelength <= VISIBLE_NM[1]:
        return WHITE
    xyz = np.array([np.interp(wavelength, nm, cmfs[:, k]) for k in range(3)])
    srgb = np.clip(_srgbEncode(_XYZ_TO_SRGB @ xyz), 0, 1)
    rgb = 255 * srgb ** (1 / gamma)
    return '#%02x%02x%02x' % tuple(int(v) for v in rgb)


# Copyright (C) 2020-2021 ImSwitch developers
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
