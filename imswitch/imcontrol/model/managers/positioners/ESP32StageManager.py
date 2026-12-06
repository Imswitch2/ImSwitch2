from imswitch.imcommon.model import initLogger
from .PositionerManager import PositionerManager


class ESP32StageManager(PositionerManager):
    """ PositionerManager for XYZ stages driven by a UC2/ESP32 board via
    the UC2-REST interface (uc2rest library).

    Manager properties:

    - ``rs232device`` -- name of the defined RS232/ESP32 communication channel
    - ``SPEED`` -- optional motor speed (default 1000)
    - ``PHYS_FACTOR`` -- optional steps-per-unit conversion factor (default 1)

    ``setPosition`` (an absolute move) is sent as a relative move by the
    difference to the tracked position, non-blocking like ``move``.
    """

    SPEED = 1000
    PHYS_FACTOR = 1

    def __init__(self, positionerInfo, name, **lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)
        super().__init__(positionerInfo, name, initialPosition={
            axis: 0 for axis in positionerInfo.axes
        })
        self._rs232manager = lowLevelManagers['rs232sManager'][
            positionerInfo.managerProperties['rs232device']
        ]
        self.SPEED = positionerInfo.managerProperties.get('SPEED', self.SPEED)
        self.PHYS_FACTOR = positionerInfo.managerProperties.get('PHYS_FACTOR', self.PHYS_FACTOR)

    def move(self, value, axis):
        if axis == 'X':
            moved = self._rs232manager.move_x(value * self.PHYS_FACTOR, self.SPEED, is_blocking=False)
        elif axis == 'Y':
            moved = self._rs232manager.move_y(value * self.PHYS_FACTOR, self.SPEED, is_blocking=False)
        elif axis == 'Z':
            moved = self._rs232manager.move_z(value * self.PHYS_FACTOR, self.SPEED, is_blocking=False)
        else:
            self.__logger.error(f'Unknown axis "{axis}", must be X, Y or Z')
            return
        if moved is False:
            return
        self._position[axis] = self._position[axis] + value

    def setPosition(self, value, axis):
        # The board takes relative moves only: go there by the difference, so
        # the tracked position stays what move() records.
        delta = value - self._position[axis]
        if delta == 0:
            return
        self.move(delta, axis)

    def closeEvent(self):
        pass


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
