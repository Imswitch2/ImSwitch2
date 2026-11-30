"""Camera frames of the virtual sample under a MoNaLISA foci lattice --
moved to :mod:`imswitch.imcontrol.model.virtual_microscope.lattice`.

Kept so existing imports keep working; new code imports the package.
"""

from imswitch.imcontrol.model.virtual_microscope.lattice import (  # noqa: F401
    CAMERA_SATURATION, FrameConditions, MockLattice, MockLatticeFrames, Switching,
    trigger_conditions, trigger_positions_um,
)

__all__ = ['FrameConditions', 'MockLattice', 'MockLatticeFrames', 'Switching',
           'trigger_conditions', 'trigger_positions_um']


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
