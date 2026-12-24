from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_ON_FAILURE, simulationOf)
from .LaserManager import LaserManager


class PulseStreamerLaserManager(LaserManager):
    """ LaserManager for controlling Pulse Streamer 8/2 from Swabian Instruments.

    Needs ``lowLevelManagers['pulseStreamerManager']``, which ImSwitch2's
    ``MasterController`` does not build; use ``PulseGeneratorLaserManager``
    for a pulse generator. Without that manager the laser is reported as not
    available (an error naming it) instead of silently becoming a mock.

    Manager properties:

    - ``digitalChannel`` -- streamer digital output (0 to 7)
    - ``analogChannel`` -- streamer analog output (0 to 1)

    ``simulate`` (device setting): ``"off"`` (default); ``"onFailure"`` runs a
    reported mock that drops commands when no pulse streamer manager is
    available; ``"always"`` runs that mock without looking for one.
    """

    def __init__(self, laserInfo, name, **lowLevelManagers):
        self._logger = initLogger(self, instanceName=name)
        self._isMock = False
        simulate = simulationOf(laserInfo)

        if simulate == SIMULATE_ALWAYS:
            self._isMock = True
            self._pulseStreamerManager = None
            self._digitalChannels = getattr(laserInfo, 'digitalLine', None)
            self._analogChannels = getattr(laserInfo, 'analogChannel', None)
            self._setMockActive('PulseStreamer laser: simulation configured')
            super().__init__(laserInfo, name, isBinary=self._analogChannels is None,
                             valueUnits="V", valueDecimals=1)
            return

        try:
            self._pulseStreamerManager = lowLevelManagers["pulseStreamerManager"]
            self._digitalChannels = laserInfo.digitalLine
            self._analogChannels = laserInfo.analogChannel
        except Exception as e:
            if simulate != SIMULATE_ON_FAILURE:
                raise RuntimeError(
                    f"Pulse Streamer laser {name!r} is not available: no "
                    f"pulseStreamerManager is built by this ImSwitch2 ({e!r}). Use "
                    f"PulseGeneratorLaserManager, or set simulate to \"onFailure\" "
                    f"for a mock.") from e
            self._isMock = True
            self._logger.warning(
                f'Failed to initialize PulseStreamer hardware, running in mock mode: {e}'
            )
            self._pulseStreamerManager = None
            self._setConnectionError(
                e,
                summary="PulseStreamer laser initialization failed; mock fallback active",
                mock_active=True,
            )
            self._digitalChannels = getattr(laserInfo, 'digitalLine', None)
            self._analogChannels = getattr(laserInfo, 'analogChannel', None)

        super().__init__(laserInfo, name, isBinary=self._analogChannels is None, valueUnits="V", valueDecimals=1)

    def setEnabled(self, enabled):
        """Turns ON/OFF the digital channel handled by the manager.
        """
        if self._isMock:
            self._logger.debug(f'Mock mode: setEnabled({enabled}) ignored')
            return

        self._pulseStreamerManager.setDigital(self._digitalChannels, enabled)

    def setValue(self, voltage):
        """Sets the output voltage of the analog channel selected by the manager.
        """
        if self._isMock:
            self._logger.debug(f'Mock mode: setValue({voltage}) ignored')
            return

        self._pulseStreamerManager.setAnalog(
            channel=self._analogChannels, voltage=voltage,
            min_val=self.valueRangeMin, max_val=self.valueRangeMax
        )


# Copyright (C) 2021 ImSwitch developers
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
