from imswitch.imcommon.model import initLogger
from ._PiezoconceptZSerialMixin import PiezoconceptZSerialMixin
from .PositionerManager import PositionerManager
from imswitch.imcontrol.model.devices.graph import rs232BackedPrimarySpec
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_ON_FAILURE, simulationOf)


class PiezoconceptZManager2(PiezoconceptZSerialMixin, PositionerManager):
    """Improved PositionerManager for control of a Piezoconcept Z-piezo through RS232
    communication. Adapted to new Firmware as of 2026.

    Manager properties:

    - ``rs232device`` -- name of the defined rs232 communication channel
      through which the communication should take place
    - ``rangeUm`` -- travel ``[minUm, maxUm]`` in micrometres (a single number
      ``x`` means ``[0, x]``). Moves outside it are refused, and at start-up the
      stage moves once to the centre of the range, ``(min + max) // 2`` (the one
      move this manager makes by itself). Without it there is neither a range
      check nor the centring move.

    ``simulate`` (device setting): ``"off"`` (default) leaves a stage whose
    RS232 device is missing unbuilt; ``"onFailure"`` uses a simulated stage
    then; ``"always"`` uses it without looking for the RS232 device.
    """

    def __init__(self, positionerInfo, name, *args, **lowLevelManagers):
        if len(positionerInfo.axes) != 1:
            raise RuntimeError(f'{self.__class__.__name__} only supports one axis,'
                               f' {len(positionerInfo.axes)} provided.')

        super().__init__(positionerInfo, name, initialPosition={
            axis: 0 for axis in positionerInfo.axes
        })
        self.__logger = initLogger(self, instanceName=name)
        self._initPiezoconceptSerial(self.__logger)
        using_mock_fallback = False
        simulate = simulationOf(positionerInfo)
        configured_mock = simulate == SIMULATE_ALWAYS
        try:
            if configured_mock:
                raise LookupError('simulation configured')
            self._rs232Manager = lowLevelManagers['rs232sManager'][
                positionerInfo.managerProperties['rs232device']
            ]
        except Exception as e:
            # A stage that is not there is absent, never a simulated stage the user
            # could believe has moved: the mock is an explicit opt-in.
            if simulate not in (SIMULATE_ON_FAILURE, SIMULATE_ALWAYS):
                raise RuntimeError(
                    f"RS232 device {e} is not available. Define it in rs232devices, "
                    f"or set simulate to \"onFailure\" for a simulated stage.") from e
            if not configured_mock:
                self.__logger.warning(
                    f'Failed to initialize rs232sManager, falling back to mock mode: {e}'
                )
            from imswitch.imcontrol.model.interfaces.RS232Driver_mock import MockRS232Driver
            self._rs232Manager = MockRS232Driver(name='mock', settings={'port': 'Mock'})
            using_mock_fallback = True
            if configured_mock:
                self._setMockActive('Piezoconcept stage: simulation configured')
            else:
                self._setConnectionError(
                    e,
                    summary="Piezoconcept RS232 backend unavailable; mock fallback active",
                    mock_active=True,
                )
        # Try to retrieve range and move to center! The centring at start-up
        # is wanted (maintainer, 2026-12-13): the piezo then has travel in
        # both directions. It is the one move this manager makes by itself.
        self._rangeUm = None
        try:
            lo, hi = positionerInfo.managerProperties['rangeUm']
            self._rangeUm = [lo, hi]
            self.setPosition((lo + hi)//2, None)
            if not using_mock_fallback:
                self._setConnected("Piezoconcept Z piezo responding")
        except KeyError as e:
            self.__logger.warning(f"PiezoconceptZManager2 init error: {e}")
        except Exception as e:
            self.__logger.warning(f"PiezoconceptZManager2 init error: {e}")
            if not using_mock_fallback:
                self._setConnectionError(e, summary="Piezoconcept Z piezo initialization failed")




    def getDeviceDescriptorSpec(self):
        rs232_name = (self._positionerInfo.managerProperties or {}).get('rs232device')
        return rs232BackedPrimarySpec(
            category='positioner',
            rs232_name=str(rs232_name),
        )

    def _refusesTarget(self, target) -> bool:
        """Whether ``target`` (µm, absolute) lies outside the travel given by
        ``rangeUm``; says so in the log. Nothing is sent for such a target
        and the stage stays where it is. Without ``rangeUm`` there is no
        range to check against."""
        travel = self._rangeUm
        if travel is None:
            return False
        try:
            inside = float(travel[0]) <= float(target) <= float(travel[1])
        except (TypeError, ValueError):
            inside = False
        if not inside:
            self.__logger.error(
                f'Position {target} µm is outside the travel of this piezo '
                f'({travel[0]} to {travel[1]} µm); not moved.')
        return not inside

    def move(self, value, _):
        if self._refusesTarget(self._position[self.axes[0]] + float(value)):
            return
        if float(value) > 0:
            cmd = 'MOVRZ +' + str(round(float(value), 3))[0:6] + 'u'
        elif float(value) < 0:
            cmd = 'MOVRZ -' + str(round(float(value), 3))[1:7] + 'u'
        else:
            return
        with self._piezoconceptSerialLock:
            self._queryPiezoconceptMove(cmd)
            self._position[self.axes[0]] = self._position[self.axes[0]] + value

    def setPosition(self, value, _):
        if self._refusesTarget(value):
            return
        cmd = 'MOVEZ ' + str(round(float(value), 3)) + 'u'
        with self._piezoconceptSerialLock:
            self._queryPiezoconceptMove(cmd)
            self._position[self.axes[0]] = value

    @property
    def position(self):
        _ = self.get_abs()
        return self._position

    def get_abs(self, axis=None):
        cmd = 'GET_Z'
        with self._piezoconceptSerialLock:
            reply = self._queryPiezoconceptPosition(cmd)
            if reply is None:
                return self._position[self.axes[0]]
            self._position[self.axes[0]] = reply
            return reply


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
