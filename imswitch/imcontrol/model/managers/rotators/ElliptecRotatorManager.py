"""Manager for Thorlabs ELL14/ELL14K Elliptec rotation mounts."""

from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.devices import (
    DeviceId,
    DeviceLifecycleAction,
    DeviceLifecycleCapabilities,
    DeviceLifecycleNotSupportedError,
    DeviceLifecycleResult,
    DeviceManagerStatusMixin,
    DeviceNotConnectedError,
    HardwareDeviceId,
)
from imswitch.imcontrol.model.interfaces.elliptecbus import (
    _SharedElliptecBus,
    isElliptecCommunicationError,
)
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_ON_FAILURE, simulationOf)
from .RotatorManager import RotatorCapabilities, RotatorManager


class _ElliptecRotatorLifecycle:
    """Lifecycle for one Elliptec mount backed by a shared COM resource."""

    capabilities = DeviceLifecycleCapabilities(reconnect=True)

    def __init__(self, manager):
        self._manager = manager
        self._hardware_id = HardwareDeviceId(
            category="rotator", key=f"rotator:{manager.name}"
        )

    @property
    def hardware_id(self):
        return self._hardware_id

    def _unsupported(self, action):
        raise DeviceLifecycleNotSupportedError(
            f"Elliptec lifecycle does not yet support {action.value}."
        )

    def connect(self):
        return self._unsupported(DeviceLifecycleAction.CONNECT)

    def disconnect(self):
        return self._unsupported(DeviceLifecycleAction.DISCONNECT)

    def probe(self):
        return self._unsupported(DeviceLifecycleAction.PROBE)

    def shutdown(self):
        return self._unsupported(DeviceLifecycleAction.SHUTDOWN)

    def reconnect(self):
        manager = self._manager
        outcome = manager._bus.reconnect()
        affected = tuple(
            DeviceId("rotator", candidate.name)
            for candidate in manager._bus.registered_managers()
        )
        success = outcome.succeeded(manager._addr)
        details = outcome.error_for(manager._addr)

        if success:
            summary = f"Elliptec rotator {manager.name} reconnected"
        else:
            summary = (
                f"Elliptec rotator {manager.name} reconnect failed; "
                + ("mock fallback active" if manager._useMockOnFailure
                   else "rotator not connected")
            )

        return DeviceLifecycleResult(
            hardware_id=self.hardware_id,
            action=DeviceLifecycleAction.RECONNECT,
            success=success,
            summary=summary,
            details=details,
            affected_device_ids=affected,
        )


class ElliptecRotatorManager(RotatorManager):
    """Rotator manager for Thorlabs ELL14/ELL14K multidrop mounts.

    Each configured mount remains an independent logical/physical rotator in
    ImSwitch, while all mounts on the same COM port share one stable bus
    resource.  The shared resource can replace its real pylablib connection
    with virtual state (and vice versa) without replacing this manager object.

    Manager properties:
        - port (str, required): Serial port name (e.g. "COM20").
        - address (int, required): Elliptec multidrop address.
        - scale (str or float, default "stage"): pylablib scale parameter.
        - homeOnInit (bool, default False): home during initial startup only
          (and only when the mount answers; a reconnect never homes).

    ``simulate`` (device setting): ``"off"`` (default) reports a mount that
    does not answer as not connected and refuses moves with its name
    (reconnect from Hardware status; the bus then re-reads positions and
    moves nothing). ``"onFailure"`` runs a reported mock that moves
    virtually instead. ``"always"`` runs that mock without opening the port
    (mounts naming the same port still share one simulated bus).
    """

    capabilities = RotatorCapabilities(positionReadback=True)

    def __init__(self, rotatorInfo, name: str, *args, **kwargs):
        super().__init__(rotatorInfo, name, *args, **kwargs)
        self.__logger = initLogger(self)
        self._bus = None
        self._lifecycle = None
        self._useMockOnFailure = False
        self._configuredMock = False

        if rotatorInfo is None:
            return
        simulate = simulationOf(rotatorInfo)
        self._useMockOnFailure = simulate in (SIMULATE_ON_FAILURE, SIMULATE_ALWAYS)
        # A configured mock (``simulate: always``) runs on virtual positions,
        # as a mock, without opening the port.
        self._configuredMock = simulate == SIMULATE_ALWAYS

        self._port = str(rotatorInfo.managerProperties["port"])
        self._addr = int(rotatorInfo.managerProperties["address"])
        self._scale = rotatorInfo.managerProperties.get("scale", "stage")
        home_on_init = bool(
            rotatorInfo.managerProperties.get("homeOnInit", False)
        )

        # Scale conflicts are configuration errors and intentionally propagate.
        # Hardware-open/address failures, by contrast, are absorbed by the
        # stable bus resource as mock fallback state.
        self._bus = _SharedElliptecBus.get_bus(
            self._port, self._scale, simulated=self._configuredMock)
        self._bus.acquire(self, self._addr)
        self._lifecycle = _ElliptecRotatorLifecycle(self)

        self._position = self._bus.initialize_address(self._addr)
        self._syncStatusFromBus()

        if home_on_init and not self._bus.is_real(self._addr) and not self._useMockOnFailure:
            self.__logger.warning(
                f"Not homing Elliptec rotator {name}: it does not answer on "
                f"{self._port} (reconnect it from Hardware status)"
            )
        elif home_on_init:
            self.__logger.info(
                f"Homing Elliptec rotator {name} "
                f"(port={self._port} addr={self._addr})"
            )
            try:
                self._bus.home(self._addr)
            except Exception as exc:
                if isElliptecCommunicationError(exc):
                    self._bus.fallback_to_mock(exc)
                    # Preserve historical headless behavior: startup homing of
                    # a mock device simply establishes virtual zero.
                    self._bus.home(self._addr)
                else:
                    raise
            self._position = self._bus.cached_position(self._addr)
            self._syncStatusFromBus()

    @property
    def isMock(self) -> bool:
        return self._bus is None or not self._bus.is_real(self._addr)

    def getDeviceLifecycle(self):
        return self._lifecycle

    def _requireMount(self, what: str) -> None:
        """A mount that does not answer refuses, by name, instead of moving a
        virtual position the user could mistake for the real one."""
        if (not self._useMockOnFailure and self._bus is not None
                and not self._bus.is_real(self._addr)):
            raise DeviceNotConnectedError(
                f"{self.name}: {what} refused, "
                f"{self.connectionStatusSummary or 'Elliptec mount not connected'}")

    def move_abs(self, pos_deg: float) -> None:
        self._requireMount('move')
        self._move_with_retry(float(pos_deg))
        self._update_position()

    def move_rel(self, d_deg: float) -> None:
        self._requireMount('move')
        target = self._position + float(d_deg)
        self._move_with_retry(target)
        self._update_position()

    def _move_with_retry(self, target_deg: float) -> None:
        """Retry transient Elliptec NAKs before considering bus fallback."""
        last_error = None
        for attempt in range(6):
            try:
                self._bus.move_to(self._addr, target_deg)
                self._position = self._bus.cached_position(self._addr)
                self._syncStatusFromBus()
                return
            except Exception as exc:
                last_error = exc
                self.__logger.warning(
                    f"Elliptec move failed (port={self._port} addr={self._addr}, "
                    f"attempt {attempt + 1}/6): {exc}"
                )

        if last_error is not None and isElliptecCommunicationError(last_error):
            self._bus.fallback_to_mock(last_error)
            self._syncStatusFromBus()
        # The command which discovers connection loss must still fail once;
        # subsequent commands use the mock resource normally.
        raise last_error

    def readPosition(self):
        self._update_position()
        return self._position

    @property
    def isSimulated(self) -> bool:
        """True unless this address is answered by real hardware now: the
        shared bus falls back to cached (mock) positions per address, at
        startup or after a communication error mid-run."""
        bus = getattr(self, '_bus', None)
        if bus is None:
            return True
        try:
            return not bus.is_real(self._addr)
        except Exception:
            return True

    def _update_position(self) -> None:
        try:
            self._position = self._bus.get_position(self._addr)
        except Exception as exc:
            if isElliptecCommunicationError(exc):
                self._bus.fallback_to_mock(exc)
                self._syncStatusFromBus()
            raise
        self._syncStatusFromBus()
        self.__logger.debug(
            f"Elliptec position (port={self._port} addr={self._addr}): "
            f"{self._position}°"
        )

    def _syncStatusFromBus(self) -> None:
        if self._bus is None:
            return
        if self._bus.is_real(self._addr):
            self._setConnected(
                f"Elliptec address {self._addr} connected on {self._port}"
            )
            return

        if self._configuredMock:
            self._setMockActive(f"Elliptec mock configured on {self._port}")
            return

        error = self._bus.error_for(self._addr)
        self._setConnectionError(
            error or f"Elliptec address {self._addr} unavailable",
            summary=(
                f"Elliptec address {self._addr} unavailable; mock fallback active"
                if self._useMockOnFailure
                else f"Elliptec address {self._addr} not connected on {self._port}"
            ),
            mock_active=self._useMockOnFailure,
        )

    def _onElliptecBusStateChanged(self) -> None:
        """Called by the shared bus after fallback/reconnect transitions."""
        self._position = self._bus.cached_position(self._addr)
        self._syncStatusFromBus()

    def finalize(self) -> None:
        if self._bus is not None:
            self._bus.release(self, self._addr)
            self.__logger.info(
                f"Released Elliptec rotator "
                f"(port={self._port} addr={self._addr})"
            )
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
