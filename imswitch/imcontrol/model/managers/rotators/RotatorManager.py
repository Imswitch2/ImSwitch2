from imswitch.imcontrol.model.devices.status import DeviceManagerStatusMixin
from abc import ABC, abstractmethod

from dataclasses import dataclass, fields, replace
from contextlib import contextmanager
import math
import time
from imswitch.imcontrol.model.SetupInfo import (
    DeviceInfo, RotatorInfo, validateRotatorPositions,
)
from imswitch.imcontrol.model.devices.status import device_usable



@dataclass(frozen=True)
class RotatorCapabilities:
    """Optional operations, explicitly declared by each manager."""

    positionReadback: bool = False
    setZero: bool = False
    setSpeed: bool = False
    continuousRotation: bool = False
    syncInMovement: bool = False


class RotatorManager(DeviceManagerStatusMixin, ABC):
    """ Abstract base class for managers that control rotators. Each type of
    rotator corresponds to a manager derived from this class. """

    #: Mutating commands admitted through the resource registry
    #: (``imcontrol/model/resources.py``): refused while another owner
    #: reserves this device; ``owner=<token>`` passes a reservation.
    capabilities = RotatorCapabilities()

    _GUARDED_METHODS = (
        'move_abs', 'move_rel', 'set_zero_pos', 'set_rot_speed',
        'start_cont_rot', 'stop_cont_rot', 'set_sync_in_set',
    )

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        from imswitch.imcontrol.model.resources import guard_methods, rotator_key
        guard_methods(cls, _resource_key_for(rotator_key), cls._GUARDED_METHODS)

    @abstractmethod
    def __init__(self, rotatorInfo, name: str, *args, **kwargs):
        """
        Args:
            rotatorInfo: See setup file documentation.
            name: The unique name that the device is identified with in the
              setup file.
        """
        self._rotatorInfo = rotatorInfo
        self._position = 0
        self.__name = name

    @property
    def positionToleranceDeg(self):
        return getattr(self._rotatorInfo, 'positionToleranceDeg', 0.1)

    def getNamedPositions(self):
        """Return only explicitly configured named positions, never workflow aliases."""
        return dict(getattr(self._rotatorInfo, 'namedPositions', None) or {})

    def matchNamedPosition(self, angle):
        """Unique match in native (not modulo 360) angular coordinates."""
        matches = self.matchingNamedPositionIds(angle)
        return matches[0] if len(matches) == 1 else None

    def matchingNamedPositionIds(self, angle):
        """All matches, including ambiguity; callers must not pick the first."""
        if angle is None or not math.isfinite(angle):
            return ()
        return tuple(key for key, pos in self.getNamedPositions().items()
                     if pos.matchByAngle and self._withinTolerance(angle, pos.angleDeg))

    def _withinTolerance(self, measured, target):
        error = abs(measured - target)
        tolerance = self.positionToleranceDeg
        return error <= tolerance or math.isclose(error, tolerance, rel_tol=1e-12)

    @contextmanager
    def namedPositionTransaction(self, owner=None):
        """Keep movement, verification or calibration commit under one reservation."""
        from imswitch.imcontrol.model.resources import get_resource_registry, rotator_key
        registry = get_resource_registry()
        key = rotator_key(self.name)
        reservation = None
        if owner is None:
            reservation = registry.reserve([key], f'Rotator {self.name} named position')
            owner = reservation.token
        try:
            # An explicit token must own this rotator, not merely be active.
            holder = registry.holder(key)
            if holder is None or holder.token != owner:
                raise RuntimeError(f'Owner does not reserve rotator {self.name}')
            ticket = registry.admit(key, owner, label='named position transaction', reentrant=False)
            try:
                yield owner
            finally:
                registry.release_ticket(ticket)
        finally:
            if reservation is not None:
                registry.release(reservation.token)

    def _requirePhysicalPosition(self):
        if not device_usable(self) or self.isSimulated:
            raise RuntimeError(f'Rotator {self.name}: real hardware unavailable')
        if not self.capabilities.positionReadback or self.isContinuouslyRotating:
            raise RuntimeError(f'Rotator {self.name}: stationary position readback unavailable')

    def readCalibrationAngle(self):
        self._requirePhysicalPosition()
        angle = self.readPosition()
        self._requirePhysicalPosition()
        if angle is None or not math.isfinite(angle):
            raise RuntimeError(f'Rotator {self.name}: no valid measured angle')
        return float(angle)

    def getCurrentNamedPosition(self, *, owner=None):
        try:
            with self.namedPositionTransaction(owner):
                return self.matchNamedPosition(self.readCalibrationAngle())
        except Exception:
            return None

    def readVerifiedAngle(self, *, owner=None):
        """Fresh physical observation under the same admission rules as calibration."""
        with self.namedPositionTransaction(owner):
            return self.readCalibrationAngle()

    def moveToVerifiedAngle(self, angle, *, owner=None):
        """Absolute movement with physical verification, also for unnamed targets."""
        with self.namedPositionTransaction(owner) as token:
            return self._moveVerifiedAngle(angle, token)

    def moveToNamedPosition(self, positionId, *, owner=None):
        with self.namedPositionTransaction(owner) as token:
            target = self.getNamedPositions()[positionId].angleDeg
            return self._moveVerifiedAngle(target, token)

    def _moveVerifiedAngle(self, target, token):
        if isinstance(target, bool) or not isinstance(target, (int, float)) or not math.isfinite(target):
            raise ValueError('Angle must be a finite number')
        self._requirePhysicalPosition()
        self.move_abs(target, owner=token)
        # Drivers normally complete synchronously. Bounded retry for delayed readback.
        deadline = time.monotonic() + 2.0
        while True:
            self._requirePhysicalPosition()
            angle = self.readPosition()
            self._requirePhysicalPosition()
            if angle is not None and math.isfinite(angle) and self._withinTolerance(angle, target):
                return float(angle)
            if time.monotonic() >= deadline:
                raise RuntimeError(f'Rotator {self.name}: expected {target}°, measured {angle}°')
            time.sleep(0.05)

    def namedPositionInfo(self, positions):
        """Build a validated candidate without changing the active calibration."""
        positions = dict(positions)
        validateRotatorPositions(positions, self.positionToleranceDeg)
        info = self._rotatorInfo
        if not isinstance(info, RotatorInfo):
            info = RotatorInfo(**{f.name: getattr(info, f.name) for f in fields(DeviceInfo)})
        return replace(info, namedPositions=positions)

    def setNamedPositions(self, positions, *, owner=None):
        """Replace runtime calibration; persistence is the controller's responsibility."""
        with self.namedPositionTransaction(owner):
            self._rotatorInfo = self.namedPositionInfo(positions)

    @property
    def name(self) -> str:
        """ Unique rotator name, defined in the rotator's setup info. """
        return self.__name

    @property
    def position(self) -> float:
        """ The position. """
        return self._position

    @abstractmethod
    def move_rel(self, move_dist: float):
        """ Moves the rotator by the specified distance.
        Derived classes will update the position field manually.
        """
        pass

    @abstractmethod
    def move_abs(self, move_pos: float):
        """ Adjusts the rotator to the specified position.
        Derived classes will update the position field manually.
        """
        pass

    def readPosition(self):
        """ Fresh position read from the hardware (degrees), or ``None`` when
        this rotator cannot read back. Unlike :attr:`position`, never cached. """
        return None

    @property
    def isContinuouslyRotating(self) -> bool:
        return False

    def set_zero_pos(self, *, owner=None):
        raise NotImplementedError('This rotator does not support setting zero')

    def set_rot_speed(self, speed, *, owner=None):
        raise NotImplementedError('This rotator does not support setting speed')

    def start_cont_rot(self, *, owner=None):
        raise NotImplementedError('This rotator does not support continuous rotation')

    def stop_cont_rot(self, *, owner=None):
        raise NotImplementedError('This rotator does not support continuous rotation')

    def set_sync_in_set(self, abs_pos_deg, rel_shift, enabled, *, owner=None):
        raise NotImplementedError('This rotator does not support sync-in movement')

    @property
    def isSimulated(self) -> bool:
        """ True unless real hardware is connected now (a configured mock,
        an absent device, a fallback). Calibration runs refuse simulated
        rotators. Managers with a backend holder get it for free. """
        if self.backendHolder is not None:
            return not self.backendIsReal
        return False

    def finalize(self) -> None:
        """ Close/cleanup rotator. """
        pass


def _resource_key_for(key_of_name):
    def key(manager):
        try:
            name = manager.name
        except Exception:
            name = f'{type(manager).__name__}@{id(manager):x}'
        return key_of_name(name)
    return key


# Copyright (C) 2020-2022 ImSwitch developers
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
