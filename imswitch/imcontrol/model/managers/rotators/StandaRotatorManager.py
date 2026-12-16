from threading import RLock

from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.resources import (
    get_resource_registry, rotator_key, ResourceReservedError, ReservationExpiredError,
)
from imswitch.imcontrol.model.devices.status import backend_attribute
from imswitch.imcontrol.model.setup_migration import simulationOf
from .RotatorManager import RotatorCapabilities, RotatorManager


class StandaRotatorManager(RotatorManager):
    """ StandaMotorManager that deals with a Standa-branded motor controller,
    for example 8SMC5 for a motorized rotation mount.

    ``simulate`` (device setting): ``"off"`` (default) leaves a motor that
    cannot be opened not connected; ``"onFailure"`` runs a reported mock
    then; ``"always"`` runs the mock without touching the library or the
    controller.
    """
    capabilities = RotatorCapabilities(
        positionReadback=True, setZero=True, setSpeed=True,
        continuousRotation=True, syncInMovement=True,
    )

    def __init__(self, rotatorInfo, name, *args, **kwargs):
        super().__init__(rotatorInfo, name, *args, **kwargs)
        self.__logger = initLogger(self)
        self._continuousLock = RLock()
        self._continuousHold = None

        if rotatorInfo is None:
            return
        self._device_id = rotatorInfo.managerProperties['motorListIndex']
        self._lib_loc = rotatorInfo.managerProperties['ximcLibLocation']
        self._steps_per_turn = rotatorInfo.managerProperties['stepsPerTurn']
        self._microsteps_per_step = rotatorInfo.managerProperties['microstepsPerStep']

        self._installBackend(
            lambda: self._getMotorObj(self._device_id, self._lib_loc,
                                      self._steps_per_turn, self._microsteps_per_step),
            lambda: self._getMockMotorObj(self._lib_loc),
            label=f'Standa motor {self._device_id}',
            simulate=simulationOf(rotatorInfo),
            transient=bool(getattr(rotatorInfo, 'transient', False)),
            connect_on_startup=bool(getattr(rotatorInfo, 'connectOnStartup', False)),
        )
        if self.backendHolder.backend:
            # Read, do not wait: a motor still rotating from an earlier
            # session (or waiting on its sync input) must not hold start-up.
            self.get_pos(wait=False)

    def readPosition(self):
        """Fresh position at rest; unknown during commanded continuous rotation."""
        with self._continuousLock:
            if self.isContinuouslyRotating:
                return None
            read_if_idle = getattr(self._motor, 'get_pos_if_idle', None)
            if callable(read_if_idle):
                angle = read_if_idle()
                if angle is None:
                    return None
                self._position = angle
            else:
                self.get_pos()
            return self._position

    #: The driver, read from the backend holder: a reconnect replaces it.
    _motor = backend_attribute()

    @property
    def isSimulated(self) -> bool:
        """ True unless a real controller is connected: a mock, an absent
        device, and also libximc's virtual controller (opened silently when
        no controller is found) or a library that did not load -- none of
        them moves a real mount. """
        if not self.backendIsReal:
            return True
        motor = self._motor
        return bool(getattr(motor, 'emulated', False)
                    or not getattr(motor, '_imported', True))

    def get_info(self):
        info = self._motor.test_info()
        for info_piece in info:
            self.__logger.debug(f'{info_piece}: {info[info_piece]}')

    def get_pos(self, wait=True):
        """ Refresh the position. ``wait``: wait first until the motor has
        stopped, for at most the driver's limit; False reads it as it is. """
        try:
            self._position = self._motor.get_pos(wait=wait)
        except TypeError:       # a driver object without the argument
            self._position = self._motor.get_pos()

    def move_rel(self, move_dist):
        self._motor.moverel(move_dist)
        self.get_pos()

    def move_abs(self, move_pos):
        self._motor.moveabs(move_pos)
        self.get_pos()

    def set_zero_pos(self):
        if self.getNamedPositions():
            self.__logger.warning('Redefining zero may invalidate named position calibration; recalibrate as needed.')
        self._motor.set_zero_pos()
        self.get_pos()

    def set_rot_speed(self, speed):
        self._motor.set_rot_speed(speed)

    @property
    def isContinuouslyRotating(self):
        return self._continuousHold is not None

    def start_cont_rot(self, *, owner=None):
        # Unlike a synchronous move, the command remains in flight after Start
        # returns. An exclusive hold prevents moves, reconnect and reservations.
        with self._continuousLock:
            registry = get_resource_registry()
            ticket = registry.admit(rotator_key(self.name), owner,
                                    label='continuous rotation',
                                    reentrant=False, exclusive=True)
            try:
                start = self._motor.start_cont_rot  # absent backend raises before sending
            except Exception:
                registry.release_ticket(ticket)
                raise
            self._continuousHold = (registry, ticket)
            # A failed vendor call can leave motion uncertain. Retain the hold
            # until a successful Stop rather than assume the motor is idle.
            start()

    def stop_cont_rot(self, *, owner=None):
        with self._continuousLock:
            if self._continuousHold is None:
                with get_resource_registry().command(rotator_key(self.name), owner,
                                                     label='stop rotation'):
                    self._motor.stop_cont_rot()
                return
            registry, ticket = self._continuousHold
            holder = registry.holder(ticket.key)
            if owner is not None and not registry.is_active(owner):
                raise ReservationExpiredError(f'reservation {owner} has ended')
            if holder is not None and holder.token != owner:
                raise ResourceReservedError(f'{ticket.key} is reserved by {holder.owner}')
            if ticket.token is not None and registry.is_active(ticket.token) and owner != ticket.token:
                raise ResourceReservedError(f'{ticket.key} continuous rotation belongs to another owner')
            # Stop must remain possible even if a reservation is pending on
            # the running command. Only release after the motor has stopped.
            self._motor.stop_cont_rot()
            self._continuousHold = None
            registry.release_ticket(ticket)

    # These two commands implement admission themselves to retain the ticket.
    start_cont_rot.__resource_guarded__ = True
    stop_cont_rot.__resource_guarded__ = True

    def set_sync_in_set(self, abs_pos_deg, rel_shift, enabled):
        self._motor.set_sync_in_settings(abs_pos_deg, rel_shift, enabled)

    def _getMotorObj(self, device_id, lib_loc, steps_per_turn, microsteps_per_step):
        """Open the real motor; raises when the library or controller is
        absent (check that ``ximcLibLocation`` is reachable -- often a
        network drive)."""
        from imswitch.imcontrol.model.interfaces.standamotor import StandaMotor
        motor = StandaMotor(device_id, lib_loc, steps_per_turn, microsteps_per_step)
        if not getattr(motor, '_imported', True):
            motor.close()
            raise RuntimeError(f'pyximc did not load from {lib_loc!r}')
        self.__logger.info(f'Initialized Standa motor {device_id}')
        return motor

    @staticmethod
    def _getMockMotorObj(lib_loc):
        from imswitch.imcontrol.model.interfaces.standamotor import MockStandaMotor
        return MockStandaMotor(lib_loc)

    def _lifecycleReinitialise(self) -> None:
        self.get_pos(wait=False)     # as at start-up: read, never wait

    def _lifecycleProbe(self):
        """Check: a fresh position read (Hardware status -> Check)."""
        if self.isContinuouslyRotating:
            raise RuntimeError('Stop continuous rotation before checking position')
        self.get_pos()
        return f'Standa motor {self._device_id} answers: {self._position:.2f} deg'

    def finalize(self):
        with self._continuousLock:
            if self.isContinuouslyRotating:
                self.stop_cont_rot()
            if self.backendHolder is not None:
                self.backendHolder.close(suppress_errors=False)
            self._setFinalizedStatus()

    def close(self):
        self.finalize()


# Copyright (C) 2020-2023 ImSwitch developers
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
