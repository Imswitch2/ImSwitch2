from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_ON_FAILURE, simulationOf)
from .PositionerManager import PositionerManager



class _MockSquid:
    """The SQUID board calls this stage makes, accepted and logged; what the
    mock RS232 driver lacks, so a move on the mock path does not raise."""

    def __init__(self, logger):
        self._logger = logger

    def _move(self, axis, usteps):
        self._logger.info(f'Mock SQUID: move {axis} by {usteps} usteps')

    def move_x_usteps(self, usteps):
        self._move('X', usteps)

    def move_y_usteps(self, usteps):
        self._move('Y', usteps)

    def move_z_usteps(self, usteps):
        self._move('Z', usteps)

    def close(self):
        pass


class SQUIDStageManager(PositionerManager):
    """ PositionerManager for the SQUID XYZ stage (microstep moves through the
    RS232 manager's ``_squid`` board).

    ``setPosition`` (an absolute move) is sent as a relative move by the
    difference to the tracked position, rounded to whole microsteps like
    ``move``.
    """

    PHYS_FACTOR = 1

    def __init__(self, positionerInfo, name, **lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)
        super().__init__(positionerInfo, name, initialPosition={
            axis: 0 for axis in positionerInfo.axes
        })
        
        simulate = simulationOf(positionerInfo)
        if simulate == SIMULATE_ALWAYS:
            self._rs232manager = self._mockRS232()
            self._setMockActive('SQUID stage: simulation configured')
            return
        try:
            self._rs232manager = lowLevelManagers['rs232sManager'][
                positionerInfo.managerProperties['rs232device']
            ]
        except Exception as e:
            # A stage that is not there is absent, never a simulated stage the user
            # could believe has moved: the mock is an explicit opt-in.
            if simulate != SIMULATE_ON_FAILURE:
                raise RuntimeError(
                    f"RS232 device {e} is not available. Define it in rs232devices, "
                    f"or set simulate to \"onFailure\" for a simulated stage.") from e
            self.__logger.warning(
                f'Failed to initialize rs232sManager, falling back to mock mode: {e}'
            )
            self._rs232manager = self._mockRS232()
            self._setConnectionError(
                e,
                summary="SQUID RS232 backend unavailable; mock fallback active",
                mock_active=True,
            )

    def _mockRS232(self):
        from imswitch.imcontrol.model.interfaces.RS232Driver_mock import MockRS232Driver
        rs232 = MockRS232Driver(name='mock', settings={'port': 'Mock'})
        rs232._squid = _MockSquid(self.__logger)
        return rs232

    def move(self, value, axis):
        # The board moves in whole microsteps: send the nearest, and track the
        # distance it moves, not the one asked for, so the position does not
        # drift from the stage's over many small moves.
        usteps = round(value * self.PHYS_FACTOR)
        if axis == 'X':
            self._rs232manager._squid.move_x_usteps(usteps)
        elif axis == 'Y':
            self._rs232manager._squid.move_y_usteps(usteps)
        elif axis == 'Z':
            self._rs232manager._squid.move_z_usteps(usteps)
        else:
            self.__logger.error('Wrong axis, has to be "X" "Y" or "Z".')
            return
        self._position[axis] = self._position[axis] + usteps / self.PHYS_FACTOR

    def setPosition(self, value, axis):
        # Sent as a relative move by the difference, so the tracked position
        # stays what move() records (whole microsteps).
        delta = value - self._position[axis]
        if delta == 0:
            return
        self.move(delta, axis)

    def closeEvent(self):
        self._rs232manager._squid.close()



# Copyright (C) 2020, 2021 The imswitch developers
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
