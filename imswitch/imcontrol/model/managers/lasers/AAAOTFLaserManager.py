from imswitch.imcommon.model import initLogger
from imswitch.imcontrol.model.calibrations import CalibrationRangeError
from imswitch.imcontrol.model.devices.status import DeviceNotConnectedError, DeviceRuntimeMode
from imswitch.imcontrol.model.setup_migration import (
    SIMULATE_ALWAYS, SIMULATE_ON_FAILURE, simulationOf)
from .LaserManager import LaserManager, RawDriveError
from imswitch.imcontrol.model.devices.graph import sharedRs232ComponentSpec
from .aa_aotf_protocols import DEFAULT_PROFILE_ID, build_profiles
from .aa_aotf_protocols.frequency_startup import validate_frequency_mhz
from ._protocol import DeviceInitializationError, ProtocolError


class AAAOTFLaserManager(LaserManager):
    """ LaserManager for controlling one channel of an AA Opto-Electronic
    acousto-optic modulator/tunable filter through RS232 communication.

    Vendor command strings live in ``aa_aotf_protocols``. This manager owns
    configuration, the calibration lookup, the ImSwitch value conversion, and
    the internal/external control policy, and drives the channel through named
    profile operations rather than command strings.

    Manager properties:

    - ``rs232device`` -- name of the defined rs232 communication channel
      through which the communication should take place
    - ``channel`` -- index of the channel in the acousto-optic device that
      should be controlled (indexing starts at 1)
    - ``protocolProfile`` -- command profile to use. Omitted means
      ``"aa.compatibility"``, the field-proven behavior; the AA controller has
      no safe read-only dialect query, so nothing is auto-discovered
    - ``frequencyMHz`` -- optional fixed RF frequency restored at startup.
      Requires the ``"aa.frequency-startup"`` profile. When omitted, startup
      behavior is exactly the same as for existing configurations
    - ``toggleTrueExternal`` -- bool describing if the channel setting
      should use internal (False) or external (True) setting to be able
      to modify the laser power through ImSwitch. Default: False/null
    - ``ttlToggling`` -- bool describing if the channel should default to
      an extrenal control after setting a power value, to allow fast ttl
      toggling from another source.
    - ``calibCsvPath`` -- optional power calibration file (AOTF amplitude in
      column 0, measured power in column 1); the value is then a 0-100 %
      setpoint
    - ``calibrationId`` -- optional id of a calibration in the global store;
      takes precedence over ``calibCsvPath`` (``"raw"``: amplitude units)

    ``simulate`` (device setting): ``"off"`` (default): a controller that does
    not answer at startup is left not connected, with the error shown.
    ``"onFailure"``: continue with this channel in mock mode (nothing further
    is sent to it) instead; a best-effort channel OFF is sent first.
    ``"always"``: mock mode without talking to the controller at all.
    Configuration errors (unknown profile, bad channel or frequency) abort
    startup in every mode.
    """

    supportsPowerCalibration = True

    def __init__(self, laserInfo, name, **lowLevelManagers):
        self.__logger = initLogger(self, instanceName=name)
        #: True once the controller completed the startup exchange on the
        #: current port; the transport reconnect hook runs it again.
        self._controllerAnswered = False
        self._channel = self._parse_channel(
            laserInfo.managerProperties['channel'], name
        )
        self._rs232Name = laserInfo.managerProperties['rs232device']
        simulate = simulationOf(laserInfo)
        try:
            self._rs232manager = lowLevelManagers['rs232sManager'][self._rs232Name]
        except Exception:
            if simulate != SIMULATE_ALWAYS:
                raise
            self._rs232manager = None   # a configured mock needs no port
        # P-2 (device-reconnect-2.0.md): a controller that does not answer is
        # left not connected, with the error shown; a mock only on request.
        self._use_mock_on_failure = simulate in (SIMULATE_ON_FAILURE, SIMULATE_ALWAYS)

        self._profiles = build_profiles()
        requested = laserInfo.managerProperties.get('protocolProfile')
        requested = str(requested).strip() if requested else DEFAULT_PROFILE_ID
        self._protocol_profile = requested
        self._profile = self._profiles.get(requested)
        if self._profile is None:
            raise DeviceInitializationError(
                f'AA laser {name!r}: unknown protocolProfile {requested!r}. '
                f'Available profiles: {", ".join(sorted(self._profiles))}.'
            )

        configured_frequency = laserInfo.managerProperties.get('frequencyMHz')
        self._frequency_mhz = None
        # The setup editor represents an unset optional numeric field as 0.0.
        # Treat that value exactly like omission so generated legacy AOM
        # configurations retain their original wire trace.
        frequency_is_configured = configured_frequency not in (None, '')
        if frequency_is_configured:
            try:
                frequency_is_configured = float(configured_frequency) != 0
            except (TypeError, ValueError):
                pass  # The validation below provides the actionable error.
        if frequency_is_configured:
            try:
                self._frequency_mhz = validate_frequency_mhz(
                    configured_frequency
                )
            except ValueError as exc:
                raise DeviceInitializationError(
                    f'AA laser {name!r}: invalid frequencyMHz: {exc}'
                ) from None
            required_operations = (
                'prepare_frequency_programming',
                'set_channel_frequency',
            )
            missing = [
                operation for operation in required_operations
                if not callable(getattr(self._profile, operation, None))
            ]
            if missing:
                raise DeviceInitializationError(
                    f'AA laser {name!r}: protocolProfile '
                    f'{self._profile.profile_id!r} does not support '
                    f'frequencyMHz. Use "aa.frequency-startup".'
                )

        if 'toggleTrueExternal' in laserInfo.managerProperties:
            self._toggleTrueExternal = laserInfo.managerProperties['toggleTrueExternal']
        else:
            self._toggleTrueExternal = False
        if 'ttlToggling' in laserInfo.managerProperties:
            self._ttlToggling = laserInfo.managerProperties['ttlToggling']
        else:
            self._ttlToggling = False

        # Everything above is configuration and raises on a bad setup file.
        # From here on the controller is talked to, and a controller that does
        # not answer must not take ImSwitch down with it.
        if simulate == SIMULATE_ALWAYS:
            # The configured mock: nothing is sent, not even a channel OFF.
            self._setMockActive('AA AOTF: simulation configured')
        else:
            try:
                self._startupExchange()
            except ProtocolError as exc:
                self._startWithoutController(name, exc)

        # A calibration that does not load leaves the channel on amplitude
        # units, and the Laser panel then says so.
        self._resolvePowerCalibration(
            name, 'arb',
            calibCsvPath=laserInfo.managerProperties.get("calibCsvPath"),
            calibrationId=laserInfo.managerProperties.get("calibrationId"),
            wavelength=getattr(laserInfo, 'wavelength', None),
            logger=self.__logger,
        )

        super().__init__(laserInfo, name, isBinary=False, valueUnits='arb', valueDecimals=0)
        if self._controllerAnswered:
            self._setConnected("AA AOTF initialized")

    def _startupExchange(self):
        """Program the frequency (if configured) and set the control mode.
        Raises ``ProtocolError`` when the controller does not answer. Run at
        startup and again after the port was reconnected."""
        self._controllerAnswered = True     # _run sends only while this holds
        # The exchange talks to a real port: a mock installed by an earlier
        # failure (simulate "onFailure") must not swallow it; the caller restores
        # the mock if the exchange fails again.
        self._deviceRuntimeMode = DeviceRuntimeMode.REAL
        try:
            if self._frequency_mhz is not None:
                self._run('prepare_frequency_programming')
                self._run('set_channel_frequency', self._frequency_mhz)

            if self._toggleTrueExternal:
                if self._ttlToggling:
                    self.internalControl()
                else:
                    self.externalControl()
            else:
                if self._ttlToggling:
                    self.externalControl()
                else:
                    self.internalControl()
        except ProtocolError:
            self._controllerAnswered = False
            raise

    @property
    def _isMock(self):
        """A simulation stands in for the controller: the port is a mock, or
        the setup asked for a mock on failure and the startup exchange
        failed. Derived, never stored. A real controller that did not answer
        is *not* a mock: it is not connected, and commands raise."""
        if self.runtimeMode is DeviceRuntimeMode.MOCK:
            return True
        mode = getattr(self._rs232manager, 'runtimeMode', None)
        return getattr(mode, 'value', None) == 'mock'

    # Transport hooks (DeviceLifecycleService): the port was, or is about to
    # be, reopened in place.
    def _lifecycleSafeState(self, *, verified: bool):
        if not verified:
            self._bestEffortChannelOff()
            return []
        try:
            self.applyEnabled(False)
        except Exception as exc:
            return [f'channel OFF failed: {exc}']
        return []

    def _onTransportReconnected(self, real: bool):
        """Repeat the startup exchange on the reopened port, then channel
        OFF, verified; the errors found, if any."""
        if not real:
            self._controllerAnswered = False
            details = getattr(self._rs232manager, 'connectionStatusDetails', None)
            self._setConnectionError(
                details or 'transport unavailable',
                summary='AA AOTF transport did not reconnect'
                        + ('; mock fallback active' if self._use_mock_on_failure else ''),
                mock_active=self._use_mock_on_failure,
            )
            return [details or 'transport unavailable']
        try:
            self._startupExchange()
        except ProtocolError as exc:
            off_acknowledged = self._bestEffortChannelOff()
            self._setConnectionError(
                exc.message, summary='AA AOTF did not answer after reconnect',
                mock_active=self._use_mock_on_failure)
            return [f'{exc.message} (best-effort channel OFF '
                    f'{"acknowledged" if off_acknowledged else "NOT acknowledged"})']
        errors = self._lifecycleSafeState(verified=True)
        if errors:
            self._setConnectionError(errors[0], summary='AA AOTF reconnected but channel OFF failed')
            return errors
        self._setConnected('AA AOTF reconnected; channel OFF')
        return []

    @staticmethod
    def _parse_channel(value, name):
        """Validate the configured channel index at construction time."""
        try:
            channel = int(value)
        except (TypeError, ValueError):
            raise DeviceInitializationError(
                f'AA laser {name!r}: channel must be an integer, got '
                f'{value!r}.'
            ) from None
        if channel < 1:
            raise DeviceInitializationError(
                f'AA laser {name!r}: channel indexing starts at 1, got '
                f'{channel}.'
            )
        return channel

    def _run(self, operation_name: str, *args) -> bool:
        """Invoke a profile operation and report success as a bool.

        Transport failures are logged and then propagated, preserving the
        manager's existing behavior: the old direct ``query()`` calls also
        surfaced connection exceptions to their caller. Swallowing one here
        would let a failed hardware command look successful to the GUI.

        In mock mode nothing is sent: the controller did not answer at
        startup, and every further command would only wait out its own
        timeout.
        """
        if self._isMock:
            self.__logger.debug(
                f'Mock mode: AA channel {self._channel} {operation_name} '
                f'not sent.'
            )
            return True
        if not self._controllerAnswered:
            # Nothing is sent to a controller that never completed the
            # startup exchange on this port; reconnect it first.
            raise DeviceNotConnectedError(
                f'AA channel {self._channel}: {operation_name} refused, '
                f'{self.connectionStatusSummary or "not connected"}')
        operation = getattr(self._profile, operation_name, None)
        if operation is None:
            self.__logger.error(
                f'AA profile {self._profile.profile_id} does not implement '
                f'{operation_name}.'
            )
            return False
        try:
            operation(self._rs232manager, self._channel, *args)
        except ProtocolError as exc:
            self.__logger.error(
                f'AA channel {self._channel}: {operation_name} failed '
                f'({type(exc).__name__}): {exc.message}'
            )
            raise
        except ValueError as exc:
            self.__logger.error(
                f'AA channel {self._channel}: refusing {operation_name} with '
                f'an invalid value: {exc}'
            )
            return False
        return True

    def _startWithoutController(self, name, exc):
        """Continue in mock mode after the startup exchange failed.

        A timeout means the outcome is unknown, not that nothing arrived: a
        controller whose replies are lost -- a wrong receive termination, for
        one -- still executes what it is sent. So a channel OFF is attempted
        first, and its outcome is what the log reports. With
        ``simulate`` "off" this leaves the channel not connected instead.
        """
        off_acknowledged = self._bestEffortChannelOff()
        message = (
            f'AA laser {name!r}: the controller did not complete the startup '
            f'exchange ({type(exc).__name__}: {exc.message}). Best-effort '
            f'channel OFF '
            f'{"was acknowledged" if off_acknowledged else "was not acknowledged"}.'
        )
        log = self.__logger.warning if off_acknowledged else self.__logger.critical
        if self._use_mock_on_failure:
            log(
                f'{message} Continuing in mock mode: nothing more is sent to '
                f'channel {self._channel}.'
            )
        else:
            log(
                f'{message} Not connected: check the rs232device port and line '
                f'endings, then reconnect it from Hardware status.'
            )
        self._controllerAnswered = False
        self._setConnectionError(
            exc.message,
            summary=('AA AOTF startup exchange failed; mock fallback active'
                     if self._use_mock_on_failure else 'AA AOTF not connected'),
            mock_active=self._use_mock_on_failure,
        )

    def _bestEffortChannelOff(self) -> bool:
        """Send channel OFF directly, bypassing ``_run`` and its logging."""
        try:
            self._profile.set_channel_enabled(
                self._rs232manager, self._channel, False
            )
        except Exception:
            return False
        return True

    def _apply_ttl_control_mode(self, *, before_command: bool) -> None:
        """Switch control mode around a write, when ``ttlToggling`` is set.

        The channel is put into the mode ImSwitch needs to issue the command,
        then returned to the opposite mode so an external TTL source can drive
        it. A no-op when ``ttlToggling`` is off.
        """
        if not self._ttlToggling:
            return
        use_external = (self._toggleTrueExternal if before_command
                        else not self._toggleTrueExternal)
        if use_external:
            self.externalControl()
        else:
            self.internalControl()

    def calibrationDeviceIdentifier(self):
        return f'{self._rs232Name} channel {self._channel}'

    def getDeviceDescriptorSpec(self):
        return sharedRs232ComponentSpec(
            category='laser',
            family='aa-aotf',
            display_name='AA AOTF',
            rs232_name=str(self._rs232Name),
        )

    def setEnabled(self, enabled):
        """Turn emission on/off and report whether the command succeeded."""
        self._apply_ttl_control_mode(before_command=True)
        succeeded = self._run('set_channel_enabled', bool(enabled))
        self._apply_ttl_control_mode(before_command=False)
        return succeeded

    def setValue(self, power):
        """Handles output power.
        Sends a RS232 command to the laser specifying the new intensity.
        """
        amplitude = self._amplitude_for(power)
        if amplitude is None:
            return False
        self._apply_ttl_control_mode(before_command=True)
        succeeded = self._run('set_channel_amplitude', amplitude)
        self._apply_ttl_control_mode(before_command=False)
        return succeeded
        return True

    supportsRawDrive = True

    def applyRawDrive(self, value):
        """ Raw channel amplitude, bypassing the calibration LUT; raises when
        the controller is absent (mock mode) or the command fails. """
        amplitude = int(round(float(value)))
        if not (self.valueRangeMin <= amplitude <= self.valueRangeMax):
            raise RawDriveError(
                f'AA channel {self._channel}: amplitude {amplitude} outside '
                f'[{self.valueRangeMin:g}, {self.valueRangeMax:g}]')
        if self._isMock:
            raise RawDriveError(
                f'AA channel {self._channel}: the controller did not answer at '
                f'startup (mock mode); nothing can be sent')
        self._apply_ttl_control_mode(before_command=True)
        try:
            ok = self._run('set_channel_amplitude', amplitude)
        except Exception as exc:
            raise RawDriveError(f'AA channel {self._channel}: {exc}') from exc
        finally:
            self._apply_ttl_control_mode(before_command=False)
        if not ok:
            raise RawDriveError(
                f'AA channel {self._channel}: set_channel_amplitude {amplitude} failed')
        return float(amplitude)

    def applyEnabled(self, enabled):
        """ Channel emission; raises when the controller is absent (mock
        mode), refuses the command, or does not answer. """
        if self._isMock:
            raise RawDriveError(
                f'AA channel {self._channel}: the controller did not answer at '
                f'startup (mock mode); nothing can be sent')
        self._apply_ttl_control_mode(before_command=True)
        try:
            ok = self._run('set_channel_enabled', bool(enabled))
        except Exception as exc:
            raise RawDriveError(f'AA channel {self._channel}: {exc}') from exc
        finally:
            self._apply_ttl_control_mode(before_command=False)
        if not ok:
            raise RawDriveError(
                f'AA channel {self._channel}: set_channel_enabled {bool(enabled)} failed')
        return True

    def applyValue(self, value):
        """ The UI value through the calibration lookup (if loaded); raises
        like :meth:`applyRawDrive`. """
        amplitude = self._amplitude_for(value)
        if amplitude is None:
            raise RawDriveError(
                f'AA channel {self._channel}: {value!r} cannot be converted to an amplitude')
        return self.applyRawDrive(amplitude)

    def _amplitude_for(self, power):
        """Convert an ImSwitch value to a raw AOTF amplitude.

        Returns None when the value cannot be converted, in which case nothing
        is sent. Requests outside the calibrated range are rejected rather than
        clamped: silently turning an excessive request into the maximum measured
        amplitude would be an unsafe behavior change.
        """
        try:
            calibration = self.powerCalibration
            if calibration is not None:
                try:
                    converted = calibration.drive_for_percent(power)
                except CalibrationRangeError as exc:
                    self.__logger.error(
                        f'AA channel {self._channel}: {exc}; not sending an '
                        f'amplitude.'
                    )
                    return None
                return int(converted)
            return int(round(float(power)))
        except (TypeError, ValueError) as exc:
            self.__logger.error(
                f'AA channel {self._channel}: cannot convert value '
                f'{power!r} to an amplitude: {exc}'
            )
            return None

    #def blankingOnInternal(self):
    #    """Switch on the blanking of the channel, internal"""
    #    cmd = 'L' + str(self._channel) + 'O0'
    #    self._rs232manager.write(cmd)

    #def blankingOnExternal(self):
    #    """Switch on the blanking of the channel, external"""
    #    cmd = 'L' + str(self._channel) + 'O0'
    #    self._rs232manager.write(cmd)

    def setScanModeActive(self, active):
        """Arm/disarm the channel for TTL-gated triggering during a scan.

        When a scan starts the channel is switched to external control so
        the scanner's TTL line gates the diffracted beam on/off. When the
        scan ends it returns to internal control so ImSwitch governs the
        output again.

        Note: light is only produced while active if (1) the channel
        amplitude was set to a non-zero value via setValue, and (2) the
        scanner actually drives this channel's TTL line HIGH.
        """
        if active:
            self.externalControl()
        else:
            self.internalControl()

    def internalControl(self):
        """Switch the channel to internal control"""
        self._run('select_internal_control')

    def externalControl(self):
        """Switch the channel to external control"""
        self._run('select_external_control')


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
