"""Positioner manager for Thorlabs KDC101 single-axis motor controllers."""

from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.devices.status import backend_attribute
from imswitch.imcontrol.model.setup_migration import SIMULATE_ALWAYS, simulationOf
from .PositionerManager import PositionerManager


class _MockKDC101:
    """The configured mock for a ``MOCK_`` port: remembers where it was told to go."""

    def __init__(self):
        self.status = {'position': 0}
        self.jogparams = {'step_size': 0, 'acceleration': 0, 'max_velocity': 0}
        self.velparams = {'acceleration': 0, 'max_velocity': 0}

    def move_absolute(self, position):
        self.status['position'] = position

    def move_velocity(self, forward):
        pass

    def stop(self):
        pass

    def home(self):
        self.status['position'] = 0

    def close(self):
        pass

    def set_jog_params(self, step_size, acceleration, max_velocity):
        self.jogparams.update(step_size=step_size, acceleration=acceleration,
                              max_velocity=max_velocity)

    def set_velocity_params(self, acceleration, max_velocity):
        self.velparams.update(acceleration=acceleration, max_velocity=max_velocity)


class KDC101PositionerManager(PositionerManager):
    """PositionerManager for a Thorlabs KDC101-backed single-axis actuator.

    Manager properties:
        - port (str, required): Serial port, e.g. "COM15".
        - countsPerUnit (float, required): Encoder counts per ImSwitch position unit.
        - velocityCountsPerUnit (float, optional): Encoder velocity conversion
          factor; only the ``set*Velocity*InUnits`` setters need it (they raise
          ``ValueError`` without it).
        - accelerationCountsPerUnit (float, optional): Encoder acceleration
          conversion factor; only the ``set*Acceleration*InUnits`` setters need it.
        - positionUnit (str, default "um"): Unit label shown in the positioner UI.
        - homeOnInit (bool, default False): If true, home during construction
          (only when the stage is connected then; a reconnect never homes).

    ``simulate`` (device setting): ``"off"`` (default) leaves a stage that
    cannot be opened (``thorlabs_apt_device`` missing, the port held by
    another program) absent: reported not connected, every command refused
    with its name, reconnectable from Hardware status. ``"onFailure"`` runs a
    reported mock then; ``"always"`` runs the mock without touching the port
    (``port`` is then only a label).
    """

    def __init__(self, positionerInfo, name: str, **lowLevelManagers):
        if len(positionerInfo.axes) != 1:
            raise RuntimeError(
                f'{self.__class__.__name__} only supports one axis, '
                f'{len(positionerInfo.axes)} provided.'
            )

        axis = positionerInfo.axes[0]
        super().__init__(
            positionerInfo,
            name,
            initialPosition={axis: 0.0},
        )
        self.__logger = initLogger(self, instanceName=name)

        self._axis = axis
        properties = positionerInfo.managerProperties
        self.positionUnit = properties.get('positionUnit', 'um')
        self._simulate = simulationOf(positionerInfo)
        self._port = properties.get('port', '') if self._simulate == SIMULATE_ALWAYS \
            else properties['port']
        self._posConvFac = float(properties['countsPerUnit'])
        velocity = properties.get('velocityCountsPerUnit')
        acceleration = properties.get('accelerationCountsPerUnit')
        self._velConvFac = None if velocity is None else float(velocity)
        self._accConvFac = None if acceleration is None else float(acceleration)

        if self._posConvFac == 0:
            raise ValueError('countsPerUnit must be non-zero.')

        self._installBackend(
            lambda: self._getDeviceObj(self._port), _MockKDC101,
            label=f'KDC101 positioner {name} on {self._port}',
            simulate=self._simulate,
            close=lambda device: device.close() if hasattr(device, 'close') else None,
        )

        if not self.backendHolder.backend:
            return                      # not connected: nothing to home or read

        if properties.get('homeOnInit', False):
            self.__logger.info('Homing KDC101 positioner %s on %s', name, self._port)
            self.device.home()

        self.updatePosition()

    #: The vendor device, read from the backend holder: a reconnect replaces it.
    device = backend_attribute()

    @property
    def _device(self):
        return self.device

    def _lifecycleReinitialise(self) -> None:
        self.updatePosition()           # a fresh read; a reconnect never moves

    def move(self, dist: float, axis: str) -> None:
        """Move by a relative displacement in ImSwitch position units."""
        self._validate_axis(axis)
        target = self._position[axis] + dist
        self._move_to_units(target)
        self.updatePosition()

    def setPosition(self, position: float, axis: str) -> None:
        """Move to an absolute position in ImSwitch position units."""
        self._validate_axis(axis)
        self._move_to_units(position)
        self.updatePosition()

    def updatePosition(self) -> None:
        """Refresh cached position from the KDC101 status packet."""
        self._position[self._axis] = self._toPositionInUnits(
            self.device.status['position']
        )

    def jog_start(self, axis: str, sign: int) -> None:
        """Start continuous jogging when a consumer supports continuous motion."""
        self._validate_axis(axis)
        self.device.move_velocity(sign >= 0)

    def jog_stop(self, axis: str) -> None:
        """Stop continuous jogging and refresh the cached position."""
        self._validate_axis(axis)
        self.device.stop()
        self.updatePosition()

    def setJogDistanceInUnits(self, distInUnits: float) -> None:
        """Compatibility helper matching the legacy RS232 KDC101 manager."""
        self.device.set_jog_params(
            self._toEncPosition(distInUnits),
            self.device.jogparams['acceleration'],
            self.device.jogparams['max_velocity'],
        )

    def setJogAccelerationInUnits(self, accInUnits: float) -> None:
        self.device.set_jog_params(
            self.device.jogparams['step_size'],
            self._toEncAcceleration(accInUnits),
            self.device.jogparams['max_velocity'],
        )

    def setJogVelocityInUnits(self, velInUnits: float) -> None:
        self.device.set_jog_params(
            self.device.jogparams['step_size'],
            self.device.jogparams['acceleration'],
            self._toEncVelocity(velInUnits),
        )

    def setMoveVelocityInUnits(self, velInUnits: float) -> None:
        self.device.set_velocity_params(
            self.device.velparams['acceleration'],
            self._toEncVelocity(velInUnits),
        )

    def setMoveAccelerationInUnits(self, accInUnits: float) -> None:
        self.device.set_velocity_params(
            self._toEncAcceleration(accInUnits),
            self.device.velparams['max_velocity'],
        )

    def finalize(self) -> None:
        self.backendHolder.close(suppress_errors=True)
        self._setFinalizedStatus()

    def _move_to_units(self, position: float) -> None:
        self.device.move_absolute(self._toEncPosition(position))

    def _validate_axis(self, axis: str) -> None:
        if axis != self._axis:
            raise ValueError(f'Unknown axis "{axis}" for KDC101 positioner "{self.name}".')

    def _toEncPosition(self, units: float) -> int:
        return int(units * self._posConvFac)

    def _toPositionInUnits(self, encPosition: float) -> float:
        return encPosition / self._posConvFac

    def _velocityFactor(self) -> float:
        if self._velConvFac is None:
            raise ValueError('velocityCountsPerUnit is not set for this positioner.')
        return self._velConvFac

    def _accelerationFactor(self) -> float:
        if self._accConvFac is None:
            raise ValueError('accelerationCountsPerUnit is not set for this positioner.')
        return self._accConvFac

    def _toEncVelocity(self, unitsPerS: float) -> int:
        return int(unitsPerS * self._velocityFactor())

    def _toVelocityInUnits(self, encVelocity: float) -> float:
        return encVelocity / self._velocityFactor()

    def _toEncAcceleration(self, unitsPerSS: float) -> int:
        return int(unitsPerSS * self._accelerationFactor())

    def _toAccelerationInUnits(self, encAcceleration: float) -> float:
        return encAcceleration / self._accelerationFactor()

    def _getDeviceObj(self, port: str):
        """Open the vendor device; raises when it cannot be opened (the
        backend holder records that as the device not being connected).
        With ``simulate`` ``"always"`` (the shipped no-hardware setups) it is
        a stateful in-process stand-in, reported as a mock, and the port is
        never opened."""
        if self._simulate == SIMULATE_ALWAYS:
            return _MockKDC101()
        try:
            from thorlabs_apt_device.devices.kdc101 import KDC101
        except ImportError:
            self.__logger.error(
                'thorlabs_apt_device is not installed. Install it with: '
                'pip install thorlabs-apt-device'
            )
            raise

        try:
            device = KDC101(serial_port=port)
        except Exception:
            self.__logger.error(
                'Failed to initialize KDC101 positioner on %s. If the port is '
                'denied, check that no other manager in the setup file (or a '
                'second ImSwitch instance, or Kinesis) already holds it.', port,
                exc_info=True
            )
            raise
        self.__logger.info('Initialized KDC101 positioner on %s', port)
        return device


# Copyright (C) 2026 ImSwitch developers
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
