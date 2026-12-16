import threading
from weakref import WeakKeyDictionary, WeakSet

from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_OFF, simulationOf)
from .LaserManager import LaserManager
from imswitch.imcontrol.model.devices.graph import (
    HardwareDeviceId, sharedRs232ComponentSpec,
)
from imswitch.imcontrol.model.devices.lifecycle import (
    DeviceLifecycleAction,
    DeviceLifecycleCapabilities,
    DeviceLifecycleNotSupportedError,
    DeviceLifecycleResult,
)
from imswitch.imcontrol.model.devices.status import (
    DeviceConnectionState, DeviceFailureKind, DeviceId, DeviceNotConnectedError,
    DeviceRuntimeMode,
)


# One physical CoolLED controller can be represented by several laser-channel
# managers. Probe and lifecycle state are both shared per RS232 manager.
_COOLLED_PROBE_CACHE = WeakKeyDictionary()
_COOLLED_LIFECYCLE_CACHE = WeakKeyDictionary()


def _probe_coolled_controller(rs232manager, *, force=False):
    if force:
        _COOLLED_PROBE_CACHE.pop(rs232manager, None)

    cached = _COOLLED_PROBE_CACHE.get(rs232manager)
    if cached is not None:
        return cached

    mode = getattr(rs232manager, "runtimeMode", DeviceRuntimeMode.REAL)
    transport_state = getattr(
        rs232manager, "connectionState", DeviceConnectionState.UNKNOWN
    )
    if mode is DeviceRuntimeMode.MOCK or transport_state in {
        DeviceConnectionState.ERROR, DeviceConnectionState.DISCONNECTED
    }:
        result = (
            DeviceConnectionState.ERROR,
            mode,
            "CoolLED transport unavailable",
            getattr(rs232manager, "connectionStatusDetails", None),
            getattr(
                rs232manager, "connectionFailureKind", DeviceFailureKind.CONNECTION_ERROR
            ) or DeviceFailureKind.CONNECTION_ERROR,
        )
    else:
        try:
            reply = rs232manager.query("CSS?")
            if reply is None or not str(reply).strip():
                raise RuntimeError("CoolLED CSS? returned no response")
            result = (
                DeviceConnectionState.CONNECTED,
                DeviceRuntimeMode.REAL,
                "CoolLED controller responded to CSS?",
                None,
                None,
            )
        except Exception as exc:
            result = (
                DeviceConnectionState.ERROR,
                DeviceRuntimeMode.REAL,
                "CoolLED controller did not respond to CSS?",
                str(exc),
                DeviceFailureKind.CONNECTION_ERROR,
            )

    _COOLLED_PROBE_CACHE[rs232manager] = result
    return result


class _CoolLEDLifecycle:
    """Physical-device lifecycle for all channels on one CoolLED controller."""

    capabilities = DeviceLifecycleCapabilities(probe=True, reconnect=True)

    def __init__(self, rs232manager, rs232_name: str):
        self._rs232manager = rs232manager
        self._rs232_name = str(rs232_name)
        self._channels = WeakSet()
        self._lock = threading.RLock()
        self._hardware_id = HardwareDeviceId(
            category="laser", key=f"coolled:{self._rs232_name}"
        )

    @property
    def hardware_id(self):
        return self._hardware_id

    def registerChannel(self, manager) -> None:
        self._channels.add(manager)

    def _channelManagers(self):
        return tuple(sorted(self._channels, key=lambda manager: manager.name.casefold()))

    def _channelIds(self):
        return tuple(
            DeviceId("laser", manager.name) for manager in self._channelManagers()
        )

    def _unsupported(self, action: DeviceLifecycleAction):
        raise DeviceLifecycleNotSupportedError(
            f"CoolLED lifecycle does not yet support {action.value}."
        )

    def connect(self):
        return self._unsupported(DeviceLifecycleAction.CONNECT)

    def disconnect(self):
        return self._unsupported(DeviceLifecycleAction.DISCONNECT)

    def shutdown(self):
        return self._unsupported(DeviceLifecycleAction.SHUTDOWN)

    def _applyProbeToChannels(self, probe_result) -> None:
        for manager in self._channelManagers():
            manager._applyControllerProbe(probe_result)

    def probe(self):
        with self._lock:
            result = _probe_coolled_controller(
                self._rs232manager, force=True
            )
            self._applyProbeToChannels(result)
            state, _, summary, details, _ = result
            return DeviceLifecycleResult(
                hardware_id=self.hardware_id,
                action=DeviceLifecycleAction.PROBE,
                success=state is DeviceConnectionState.CONNECTED,
                summary=summary,
                details=details,
                affected_device_ids=self._channelIds(),
            )

    # Transport hooks (DeviceLifecycleService §4.3): the service reopens the
    # RS232 port once for every device on it and calls these.
    def transportSafeState(self, *, verified: bool):
        """All channels OFF. Before a reconnect: best effort, errors ignored.
        After: errors returned (never report OFF for a channel nobody
        switched off)."""
        errors = []
        for manager in self._channelManagers():
            if not verified and manager._isMock:
                continue
            try:
                manager.setEnabled(False)
            except Exception as exc:
                errors.append(f"{manager.name}: {exc}")
        return errors if verified else []

    def onTransportReconnected(self, real: bool):
        """Re-probe the controller and force every channel OFF; the errors
        found, if any."""
        with self._lock:
            channels = self._channelManagers()
            probe_result = _probe_coolled_controller(self._rs232manager, force=True)
            self._applyProbeToChannels(probe_result)
            state, _, summary, details, _ = probe_result
            if not real or state is not DeviceConnectionState.CONNECTED:
                return [summary + (f" ({details})" if details else "")]
            safe_off_errors = self.transportSafeState(verified=True)
            if safe_off_errors:
                error_details = "; ".join(safe_off_errors)
                for manager in channels:
                    manager._setConnectionError(
                        error_details,
                        summary="CoolLED reconnected but safe OFF initialization failed",
                    )
                return [f"safe OFF failed: {error_details}"]
            for manager in channels:
                manager._setConnected("CoolLED reconnected; all channels forced OFF")
            return []

    def reconnect(self):
        """Direct use (tests, scripts); the service path is the same steps
        with every other device on the port re-initialised too."""
        with self._lock:
            channel_ids = self._channelIds()
            self.transportSafeState(verified=False)
            real_transport = self._rs232manager.reconnectTransport()
            errors = self.onTransportReconnected(real_transport)
            if errors:
                return DeviceLifecycleResult(
                    hardware_id=self.hardware_id,
                    action=DeviceLifecycleAction.RECONNECT,
                    success=False,
                    summary=errors[0],
                    details="; ".join(errors[1:]) or None,
                    affected_device_ids=channel_ids,
                    deactivated_device_ids=channel_ids,
                )
            return DeviceLifecycleResult(
                hardware_id=self.hardware_id,
                action=DeviceLifecycleAction.RECONNECT,
                success=True,
                summary="CoolLED reconnected; all channels forced OFF",
                affected_device_ids=channel_ids,
                deactivated_device_ids=channel_ids,
            )


class CoolLEDLaserManager(LaserManager):
    """LaserManager for controlling one LED channel on a CoolLED controller.

    Manager properties:

    - ``rs232device`` -- configured RS232 communication resource
    - ``channel_index`` -- laser channel (A to H)

    ``simulate`` (device setting): ``"off"`` (default): a controller whose
    serial port did not open is reported as not connected, its commands are
    refused, and Hardware status reconnects it (all channels come back OFF).
    ``"onFailure"`` runs the channels as a reported mock instead;
    ``"always"`` runs that mock without looking for the controller.
    """

    def __init__(self, laserInfo, name, **lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)
        self._rs232manager = None
        self._rs232Name = laserInfo.managerProperties['rs232device']
        simulate = simulationOf(laserInfo)
        self._useMockOnFailure = simulate != SIMULATE_OFF

        if simulate == SIMULATE_ALWAYS:
            # The configured mock: the controller is not looked for.
            self._setMockActive('CoolLED: simulation configured')
            self.__channel_index = laserInfo.managerProperties.get('channel_index', 'A')
            self.__digital_mod = False
        else:
            try:
                self._rs232manager = lowLevelManagers['rs232sManager'][self._rs232Name]
                self.__channel_index = laserInfo.managerProperties['channel_index']
                self.__digital_mod = False
            except Exception as exc:
                if not self._useMockOnFailure:
                    raise RuntimeError(
                        f'CoolLED {name!r}: RS232 device {self._rs232Name!r} is not '
                        f'available ({exc}). Define it in rs232devices, or set '
                        f'simulate to "onFailure" for a mock.') from exc
                self.__logger.warning(
                    f'Failed to initialize CoolLED hardware, running in mock mode: {exc}'
                )
                self._rs232manager = None
                self._setConnectionError(
                    exc,
                    summary="CoolLED initialization failed; mock fallback active",
                    mock_active=True,
                )
                self.__channel_index = laserInfo.managerProperties.get('channel_index', 'A')
                self.__digital_mod = False

        frequencyRange = (
            laserInfo.freqRangeMin,
            laserInfo.freqRangeMax,
            laserInfo.freqRangeInit,
        )
        # Keep manager capability aligned with LaserModule: a zero/disabled
        # range must not advertise frequency-modulation controls.
        isModulated = all(
            value is not None and value > 0 for value in frequencyRange
        )

        super().__init__(
            laserInfo,
            name,
            isBinary=False,
            valueUnits='mW',
            valueDecimals=0,
            isModulated=isModulated,
        )

        if self._rs232manager is not None:
            self._applyControllerProbe(
                _probe_coolled_controller(self._rs232manager)
            )

    @property
    def _isMock(self):
        """An explicit mock (``simulate`` "onFailure" or "always") standing in for the
        controller; dynamic, so a reconnect can replace it with the real one."""
        if not self._useMockOnFailure:
            return False
        if self._rs232manager is None:
            return True
        return self._rs232manager.runtimeMode is DeviceRuntimeMode.MOCK

    def _requireTransport(self, what):
        """Refuse a command when the serial port did not open: the
        placeholder port that stands in for it would swallow it silently."""
        if (self._rs232manager is not None
                and self._rs232manager.runtimeMode is DeviceRuntimeMode.MOCK):
            raise DeviceNotConnectedError(
                f'{self.name}: {what} refused, CoolLED controller not connected '
                f'({self._rs232manager.connectionStatusSummary or "serial port not open"})')

    def _applyControllerProbe(self, result) -> None:
        state, mode, summary, details, failure_kind = result
        if mode is DeviceRuntimeMode.MOCK and not self._useMockOnFailure:
            mode = DeviceRuntimeMode.REAL   # a placeholder port is not a configured mock
        self._deviceRuntimeMode = mode
        self._setConnectionState(
            state,
            summary=summary,
            details=details,
            failure_kind=failure_kind,
        )

    def getDeviceDescriptorSpec(self):
        rs232_name = self._rs232Name
        return sharedRs232ComponentSpec(
            category='laser',
            family='coolled',
            display_name='CoolLED controller',
            rs232_name=str(rs232_name),
        )

    def getDeviceLifecycle(self):
        """Return the shared physical lifecycle without performing hardware I/O."""
        if self._rs232manager is None:
            return None
        lifecycle = _COOLLED_LIFECYCLE_CACHE.get(self._rs232manager)
        if lifecycle is None:
            lifecycle = _CoolLEDLifecycle(
                self._rs232manager, self._rs232Name
            )
            _COOLLED_LIFECYCLE_CACHE[self._rs232manager] = lifecycle
        lifecycle.registerChannel(self)
        return lifecycle

    def setEnabled(self, enabled):
        """Turn on (N) or off (F) laser emission."""
        if self._isMock:
            self.__logger.debug(f'Mock mode: setEnabled({enabled}) ignored')
            return
        self._requireTransport('switching emission')

        value = "N" if enabled else "F"
        cmd = "C" + self.__channel_index + value
        self._rs232manager.query(cmd)

    def setValue(self, power, enabled=True, for_scanning=False):
        """Set the channel intensity."""
        if self._isMock:
            self.__logger.debug(f'Mock mode: setValue({power}) ignored')
            return
        self._requireTransport('setting power')

        cmd = "C" + self.__channel_index + "IX" + "{0:03.0f}".format(power)
        self.__logger.debug(cmd)
        self._rs232manager.query(cmd)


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
