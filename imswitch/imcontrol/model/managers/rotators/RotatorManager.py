from imswitch.imcontrol.model.devices.status import DeviceManagerStatusMixin
from abc import ABC, abstractmethod

from dataclasses import dataclass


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
