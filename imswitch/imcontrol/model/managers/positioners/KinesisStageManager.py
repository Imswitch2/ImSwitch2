"""Manager for Thorlabs MLS203 Kinesis XY motorized stages."""

from imswitch.imcontrol.model.devices.status import backend_attribute
from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.setup_migration import SIMULATE_ALWAYS, simulationOf
from .PositionerManager import PositionerManager


class KinesisStageManager(PositionerManager):
    """PositionerManager for Thorlabs MLS203 two-axis motorized stages.
    
    Supports both real hardware (via pylablib) and headless mock operation.
    Implements continuous jogging for interactive positioning.
    
    Manager properties:
        - snr (str, required): Device serial number.
        - scale (str, default "MLS203"): Stage scale identifier.
        - isRackSystem (bool, default True): Whether the device is rack-mounted.
        - homeOnInit (bool, default False): If True, home both axes on init.
        - driverUnitsPerPositionUnit (float, default 1.0): Conversion factor
          between ImSwitch position units and the raw values reported/accepted
          by the pylablib driver. Use this only when pylablib falls back to
          internal encoder counts. The manager does not reinterpret ImSwitch's
          position unit; it preserves the existing PositionerManager contract.

    ``simulate`` (device setting): ``"off"`` (default) leaves a stage that
    cannot be opened not connected; ``"onFailure"`` runs a reported mock
    then; ``"always"`` runs the mock without touching the hardware (``snr``
    is then only a label).
    """

    def __init__(self, positionerInfo, name: str, **lowLevelManagers):
        super().__init__(positionerInfo, name, initialPosition={
            axis: 0.0 for axis in positionerInfo.axes
        })
        self.__logger = initLogger(self, instanceName=name)

        if positionerInfo is None:
            return

        self._snr = positionerInfo.managerProperties['snr']
        self._scale = positionerInfo.managerProperties.get('scale', 'MLS203')
        self._is_rack_system = positionerInfo.managerProperties.get('isRackSystem', True)
        home_on_init = positionerInfo.managerProperties.get('homeOnInit', False)
        self._driver_units_per_position_unit = self._read_driver_units_per_position_unit(
            positionerInfo.managerProperties
        )

        simulate = simulationOf(positionerInfo)
        self._simulate = simulate
        open_stage = lambda: self._getStageObj(self._snr, self._scale, self._is_rack_system)
        self._installBackend(
            open_stage,
            # A configured mock is opened by the same factory (which returns
            # the mock for it); the fallback mock is separate.
            open_stage if simulate == SIMULATE_ALWAYS else (
                lambda: self._getMockStageObj(self._snr, self._scale, self._is_rack_system)),
            label=f'Kinesis stage {self._snr}',
            simulate=simulate,
            transient=bool(getattr(positionerInfo, 'transient', False)),
            connect_on_startup=bool(getattr(positionerInfo, 'connectOnStartup', False)),
        )

        if not self.backendHolder.backend:
            return                      # not connected: nothing to home or read
        if home_on_init:
            self.__logger.info(f'Homing Kinesis stage {self._snr}')
            for axis in self.axes:
                channel = self._axis_to_channel(axis)
                self._stage.home(channel=channel)

        self._update_position()

    def move(self, dist: float, axis: str) -> None:
        """Move by a relative displacement in ImSwitch position units.

        Args:
            dist: Relative displacement in ImSwitch position units.
            axis: The axis to move ('X' or 'Y').
        """
        channel = self._axis_to_channel(axis)
        self._stage.move_by(
            dist * self._driver_units_per_position_unit,
            channel=channel,
        )
        self._update_position()

    def setPosition(self, position: float, axis: str) -> None:
        """Move to an absolute position in ImSwitch position units.

        Args:
            position: Target position in ImSwitch position units.
            axis: The axis to move ('X' or 'Y').
        """
        channel = self._axis_to_channel(axis)
        self._stage.move_to(
            position * self._driver_units_per_position_unit,
            channel=channel,
        )
        self._update_position()

    def jog_start(self, axis: str, sign: int) -> None:
        """Start continuous jogging on the specified axis.
        
        Args:
            axis: The axis to jog ('X' or 'Y').
            sign: Direction of motion: +1 for positive, -1 for negative.
        """
        channel = self._axis_to_channel(axis)
        direction = '+' if sign > 0 else '-'
        self._stage.jog(direction, channel=channel, kind='continuous')
        self.__logger.debug(f'Started jogging {axis} in direction {direction}')

    def jog_stop(self, axis: str) -> None:
        """Stop continuous jogging on the specified axis.
        
        Args:
            axis: The axis to stop jogging on.
        """
        channel = self._axis_to_channel(axis)
        self._stage.stop(channel=channel)
        self._update_position()
        self.__logger.debug(f'Stopped jogging {axis}')

    def _axis_to_channel(self, axis: str) -> int:
        """Map axis name to hardware channel number.
        
        Args:
            axis: Axis name ('X' or 'Y').
        
        Returns:
            Channel number (1 for X, 2 for Y).
        
        Raises:
            ValueError: If axis is not 'X' or 'Y'.
        """
        if axis == 'X':
            return 1
        elif axis == 'Y':
            return 2
        else:
            raise ValueError(f'Unknown axis: {axis}. Must be X or Y.')

    def _update_position(self) -> None:
        """Read current positions from hardware and update internal state."""
        for axis in self.axes:
            channel = self._axis_to_channel(axis)
            raw = self._stage.get_position(channel=channel)
            self._position[axis] = raw / self._driver_units_per_position_unit

    def updatePosition(self) -> None:
        """Refresh cached widget/API positions in ImSwitch position units."""
        self._update_position()

    def _read_driver_units_per_position_unit(self, manager_properties: dict) -> float:
        """Return the configured raw-driver scaling factor."""
        value = manager_properties.get(
            'driverUnitsPerPositionUnit',
            manager_properties.get('unitsPerUm', 1.0),
        )
        scale = float(value)
        if scale == 0:
            raise ValueError('driverUnitsPerPositionUnit must be non-zero.')
        if 'unitsPerUm' in manager_properties:
            self.__logger.warning(
                'KinesisStageManager manager property "unitsPerUm" is deprecated; '
                'use "driverUnitsPerPositionUnit" instead.'
            )
        return scale

    #: The driver, read from the backend holder: a reconnect replaces it.
    _stage = backend_attribute()

    def _getStageObj(self, snr: str, scale: str, is_rack_system: bool):
        """Open the real stage driver; raises when the hardware is absent.
        The backend holder decides what happens then (not connected, or a
        mock when ``simulate`` is ``"onFailure"``). With ``"always"`` it is the
        mock and the hardware is never touched."""
        if self._simulate == SIMULATE_ALWAYS:
            return self._getMockStageObj(snr, scale, is_rack_system)
        from imswitch.imcontrol.model.interfaces.kinesisstage import KinesisStage
        stage = KinesisStage(snr, scale=scale, is_rack_system=is_rack_system)
        self.__logger.info(f'Initialized Thorlabs Kinesis stage {snr}')
        return stage

    @staticmethod
    def _getMockStageObj(snr: str, scale: str, is_rack_system: bool):
        from imswitch.imcontrol.model.interfaces.kinesisstage import MockKinesisStage
        return MockKinesisStage(snr, scale=scale, is_rack_system=is_rack_system)

    def _lifecycleReinitialise(self) -> None:
        self._update_position()

    def _lifecycleProbe(self):
        """Check: a fresh position read (Hardware status -> Check)."""
        self._update_position()
        position = ', '.join(f'{axis} {self.position[axis]:.2f}' for axis in self.axes)
        return f'Kinesis stage {self._snr} answers: {position}'

    def finalize(self) -> None:
        """Close the stage connection."""
        self.backendHolder.close(suppress_errors=False)
        self._setFinalizedStatus()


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
