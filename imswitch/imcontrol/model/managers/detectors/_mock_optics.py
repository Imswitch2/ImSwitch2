"""What the simulated detectors see of the virtual sample during a scan --
moved to :mod:`imswitch.imcontrol.model.virtual_microscope`.

Kept so existing imports keep working; new code imports the package.
"""

from imswitch.imcontrol.model.virtual_microscope.illumination import (  # noqa: F401
    Laser, LaserState, LaserStates, axis_um, laser_light, parse_lasers,
)
from imswitch.imcontrol.model.virtual_microscope.photophysics import (  # noqa: F401
    RAYLEIGH_UM, Bleaching, Photophysics, defocus, parse_bleach_half_life,
)
from imswitch.imcontrol.model.virtual_microscope.pointscan import (  # noqa: F401
    PointScanOptics, PointScanSignal, unlit_message,
)

__all__ = ['Bleaching', 'Laser', 'LaserState', 'LaserStates', 'Photophysics',
           'PointScanOptics', 'PointScanSignal', 'RAYLEIGH_UM', 'axis_um', 'defocus',
           'laser_light', 'parse_bleach_half_life', 'parse_lasers', 'unlit_message']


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
