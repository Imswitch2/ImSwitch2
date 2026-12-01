"""The virtual sample's specimen -- moved to :mod:`imswitch.imcontrol.model.virtual_microscope`.

Kept so existing imports keep working; new code imports the package.
"""

from imswitch.imcontrol.model.virtual_microscope.presets import (  # noqa: F401
    BEAD_DIAMETERS_UM, GRATING_PERIODS_UM, PAIR_SEPARATIONS_UM,
)
from imswitch.imcontrol.model.virtual_microscope.sample import MockSample  # noqa: F401
from imswitch.imcontrol.model.virtual_microscope.specimen import (  # noqa: F401
    BACKGROUND, FIELD_HALF_UM, FWHM_PER_SIGMA, PRESETS, PSF_SIGMA_UM, TEXEL_UM, View,
    _blur_gaussian, _cacheLock, _views,
)
from imswitch.imcontrol.model.virtual_microscope.specimen import (  # noqa: F401
    _specimens as _densities,  # the built specimens: clearing it rebuilds them
)


def _blur(density, sigma_um):
    """A procedural-field density map under a peak-normalised Gaussian."""
    return _blur_gaussian(density, TEXEL_UM, (-FIELD_HALF_UM, -FIELD_HALF_UM), sigma_um, False)


__all__ = ['MockSample', 'BACKGROUND', 'FIELD_HALF_UM', 'PRESETS', 'PSF_SIGMA_UM',
           'FWHM_PER_SIGMA', 'TEXEL_UM']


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
