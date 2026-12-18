import math
import numbers
from typing import List, Union, Dict, Any, Tuple

from imswitch.imcommon.model import APIExport
from imswitch.imcommon.framework import Signal
from imswitch.imcontrol.model import (
    LaserAcquisitionState,
    LaserPowerContext,
    LaserPowerMode,
    LaserScanPowerControl,
    LaserScanState,
    configfiletools,
    getWidgetStatePersistence,
    normalizeLaserPowerContext,
    normalizeLaserPowerMode,
    laserPowerModeFromSetup,
    normalizeLaserScanState,
)
from copy import deepcopy
from imswitch.imcontrol.view import guitools
from imswitch.imcontrol.model.devices.status import (
    DeviceNotConnectedError, DeviceRuntimeMode, _AbsentBackend, device_usable,
    not_connected_reason,
)
from ..setup_mode_bindings import (
    BindingItem, BindingSpec, ReferenceUnavailable, captureBinding,
    normalizeBinding, resolveBinding,
)
from ..setup_mode_diff import describe_state_changes
from ..setup_mode_apply_refusal import ComponentStateRefusal
from ..setup_mode_value_fields import formatCompoundValue
from ..basecontrollers import (
    ComponentStateApplyMode,
    ImConWidgetController,
    SetupModeApplyPriority,
    SetupModeStateItemSpec,
    StatefulComponentMixin,
)
from ._laser_calibration import LaserCalibrationMixin


def _laserValueRange(manager):
    """The (min, max, units) a power value may take, as the Laser panel shows
    it: 0..100 % for a laser driven through a calibration lookup table, else
    the configured value range. A bound that is not configured is None."""
    usesLookup = getattr(manager, 'usesCalibrationLookup', None)
    if callable(usesLookup) and usesLookup():
        return 0, 100, '%'
    bounds = []
    for name in ('valueRangeMin', 'valueRangeMax'):
        bound = getattr(manager, name, None)
        isNumber = isinstance(bound, numbers.Real) and not isinstance(bound, bool)
        bounds.append(bound if isNumber and math.isfinite(bound) else None)
    units = getattr(manager, 'valueUnits', '')
    return bounds[0], bounds[1], units if isinstance(units, str) else ''


def _neverConnected(manager) -> bool:
    """Whether ``manager`` has no device behind it at all (declared absent,
    or it never opened), as opposed to one that was connected and then
    failed. Only the former can be taken to be dark at shutdown."""
    if getattr(manager, 'runtimeMode', None) is DeviceRuntimeMode.ABSENT:
        return True
    if getattr(manager, '__dict__', {}).get('_absent', False):
        return True
    holder = getattr(manager, 'backendHolder', None)
    return holder is not None and isinstance(holder.backend, _AbsentBackend)


def _laserValueRefusal(laserName, manager, value):
    """Why ``value`` must not be sent to ``laserName`` ('' when it may).

    Presets, scripts and remote calls reach the hardware without the panel's
    spin box, so a stale preset (saved before valueRangeMax was lowered) or a
    typo would otherwise drive the laser beyond its configured range."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return f'power value {value!r} for laser "{laserName}" is not a number'
    if not math.isfinite(value):
        return f'power value {value!r} for laser "{laserName}" is not finite'
    low, high, units = _laserValueRange(manager)
    if (low is not None and value < low) or (high is not None and value > high):
        return (f'power value {value} for laser "{laserName}" is outside its '
                f'range {low}..{high} {units}').rstrip()
    return ''


class LaserController(LaserCalibrationMixin, ImConWidgetController, StatefulComponentMixin):
    """ Linked to LaserWidget."""

    # Semantic laser-state events. Context is emitted as the stable string
    # value (``live`` / ``scan``) so non-Qt consumers and future workflow
    # services do not depend on widget state or enum serialization.
    sigLaserPowerChanged = Signal(str, str, object)
    sigLaserPresetListChanged = Signal(str)
    sigLaserPresetLoaded = Signal(str, str)
    #: A laser's power calibration was swapped (laser name).
    sigLaserCalibrationChanged = Signal(str)

    # StatefulComponentMixin attributes
    componentName = 'Laser'
    stateSchemaVersion = 1
    legacyStateNames = ()
    setupModeCategory = 'excitation'
    setupModeApplyPriority = SetupModeApplyPriority.EXCITATION
    setupModeHardwareCritical = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.settingAttr = False
        self.is_scanning = False

        # Scan power remains software-only outside acquisition. Missing values
        # fall back dynamically to the current Live setpoint, preserving the
        # behaviour of existing setups until Scan power is explicitly edited or
        # loaded from a Scan preset.
        self._livePowerValues = {}
        self._scanPowerValues = {}
        self._powerMode = laserPowerModeFromSetup(self._setupInfo)
        self._currentPowerContext = LaserPowerContext.LIVE
        self._scanLaserState = {}
        self._laserDisplayMeta = {}
        self._selectedPresetByContext = {
            LaserPowerContext.LIVE: None,
            LaserPowerContext.SCAN: None,
        }
        self._selectedCoupledPreset = None
        self._setupModeController = None
        # Lasers this scan armed, so teardown touches exactly those and no
        # others (see scanDevicesResolved / _disarmScanLasers).
        self._scanArmedLasers = []
        # Run-level Live/Scan handoff state. Only lasers actually owned by
        # the resolved scan (selected gate plus any declared powerDevice) are
        # snapshotted/suppressed. Non-participating Live lasers deliberately
        # retain the immediate pre-work ImSwitch2 behaviour and are untouched.
        self._scanLiveEnabledSnapshot = None
        self._scanLiveSuppressed = False
        self._resumableLiveEnabledSnapshot = None
        self._scanPreparationFailed = None
        self._scanPowerWrittenLasers = []
        # The subset of _scanArmedLasers whose emission the arming itself
        # switched on (the declared power devices). These are what
        # scanPartDone pauses during the waits of a multi-part run.
        self._scanEnabledLasers = []
        self._scanLasersPaused = False

        # Lasers whose start-up initialisation failed -> the reason shown on
        # the greyed-out row. Later commands to them are refused.
        self._failedLasers = {}
        # Subset whose switch-off failed: their emission state is unknown.
        self._laserStateUnknown = set()
        # Runtime command acceptance, separate from the startup failure latch.
        self._lastAcceptedLaserEnabled = {}
        self._laserEnableUnverified = set()

        # Set up lasers
        for lName, lManager in self._master.lasersManager:
            # Percent only while a calibration is actually in force; a missing
            # or failed one leaves the manager's raw unit and range.
            (valueRangeMin, valueRangeMax, valueUnits, valueDecimals,
             valueRangeStep) = self._laserScale(lManager)

            self._laserDisplayMeta[lName] = (valueUnits, valueDecimals)
            self._widget.addLaser(
                lName, valueUnits, valueDecimals, lManager.wavelength,
                (valueRangeMin, valueRangeMax) if not lManager.isBinary else None,
                valueRangeStep if valueRangeStep is not None else None,
                (lManager.freqRangeMin, lManager.freqRangeMax, lManager.freqRangeInit) if lManager.isModulated else (0, 0, 0),
            )
            self._initialiseLaserHardware(lName, lManager, valueRangeMin)

            if lName not in self._laserStateUnknown:
                self.setSharedAttr(lName, _enabledAttr, self._widget.isLaserActive(lName))
            self.setSharedAttr(lName, _valueAttr, self._widget.getValue(lName))
            self._publishLaserValueContext(lName, lManager)
            self._afterLaserValueChanged(lName)
        self._refreshLaserUsability()

        # Configure setup-level power policy before populating contextual UI.
        # Coupled keeps the modern sticky preset header but presents one Live-like
        # hardware power view; separated exposes the full Live/Scan UI.
        setPowerMode = getattr(self._widget, 'setPowerMode', None)
        if callable(setPowerMode):
            setPowerMode(self._powerMode.value)
        if hasattr(self._widget, 'setPowerContext'):
            self._widget.setPowerContext(LaserPowerContext.LIVE.value, emitSignal=False)
        self._refreshPresetControls()
        self._refreshAllLaserRows()
        self._refreshResumeLiveAvailability()

        # Connect CommunicationChannel signals
        self._commChannel.sharedAttrs.sigAttributeSet.connect(self.attrChanged)
        self._commChannel.sigScanStarting.connect(lambda: self.scanChanged(True))
        # The scan's TTL device list, published before its execution backend
        # starts. This is where lasers are armed; sigScanBuilt is too late for
        # NI-DAQ writes and only a compatibility event for TriggerScope.
        self._commChannel.sigScanDevicesResolved.connect(self.scanDevicesResolved)
        # One part of a multi-part run finished (a timelapse timepoint; never
        # a repeat frame -- those re-arm without publishing). The run keeps
        # its lasers armed across the wait, so darkness between timepoints is
        # produced here by pausing the emission the arming switched on.
        self._commChannel.sigScanDone.connect(self.scanPartDone)
        self._commChannel.sigScanEnded.connect(lambda: self.scanChanged(False))

        # Connect LaserWidget signals
        self._widget.sigEnableChanged.connect(self.toggleLaser)
        self._widget.sigValueChanged.connect(self.valueChanged)

        self._widget.sigModEnabledChanged.connect(self.toggleModulation)
        self._widget.sigFreqChanged.connect(self.frequencyChanged)
        self._widget.sigDutyCycleChanged.connect(self.dutyCycleChanged)

        self._widget.sigPowerContextChanged.connect(self.powerContextChanged)
        self._widget.sigPresetSelected.connect(self.presetSelected)
        self._widget.sigUpdatePresetClicked.connect(self.updateSelectedPreset)
        self._widget.sigSavePresetAsClicked.connect(self.savePresetAs)
        self._widget.sigSavePresetToClicked.connect(self.saveCurrentValuesTo)
        self._widget.sigRenamePresetClicked.connect(self.renamePreset)
        self._widget.sigDeletePresetClicked.connect(self.deletePreset)
        self._widget.sigClearPresetClicked.connect(self.clearPresetSelection)
        resumeSignal = getattr(self._widget, 'sigResumeLiveClicked', None)
        if resumeSignal is not None:
            resumeSignal.connect(self.resumeLiveIllumination)

        # Scan participation/AO ownership is semantic workflow state, not
        # something LaserWidget infers by inspecting Advanced Scan widgets.
        scanWorkflow = getattr(self._commChannel, 'scanWorkflow', None)
        if scanWorkflow is not None:
            signal = getattr(scanWorkflow, 'sigLaserScanStateChanged', None)
            if signal is not None:
                signal.connect(self.scanLaserStateChanged)
            currentState = getattr(scanWorkflow, 'laser_scan_state', None)
            if callable(currentState):
                self.scanLaserStateChanged(currentState())


        # Lifecycle changes are published by the scoped device lifecycle
        # service, not the global CommunicationChannel. The callback may run on
        # a worker thread, so the handler marshals UI synchronization back onto
        # this controller's affinity thread.
        self._deviceLifecycleListener = None
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        if lifecycleService is not None:
            self._deviceLifecycleListener = self._deviceLifecycleChanged
            lifecycleService.addListener(self._deviceLifecycleListener)
        
        # Register for unified state persistence (canonical name)
        getWidgetStatePersistence().register('Laser', self)

    def setSetupModeController(self, setupModeController):
        """Inject setup-mode storage services without coupling Laser to files."""
        self._setupModeController = setupModeController

    def closeEvent(self):
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        listener = getattr(self, '_deviceLifecycleListener', None)
        if lifecycleService is not None and listener is not None:
            lifecycleService.removeListener(listener)
            self._deviceLifecycleListener = None
        # Every laser is asked to go dark, including one that failed at
        # start-up (a late success is fine); one laser raising must not stop
        # the others. A laser that is not usable is not asked, as before,
        # unless it is one whose switch-off failed or that we marked failed.
        failed = self.__dict__.get('_failedLasers', {})
        for name, manager in self._master.lasersManager:
            usable = device_usable(manager)
            if not usable and name not in failed and _neverConnected(manager):
                continue   # absent: dark
            actions = [lambda l: l.setScanModeActive(False),
                       lambda l: l.setValue(0),
                       lambda l: l.setEnabled(False)]
            # A laser that was connected and then lost its connection (one
            # serial timeout marks it unusable) may well be emitting, and
            # this is the only switch-off of a laser whose manager has no
            # finalize: it is asked too, emission off first. If that first
            # command does not get through, the rest is not tried (each
            # would wait for its own timeout on a port that is gone).
            doubtful = name in failed or not usable
            if doubtful:
                actions.reverse()   # the one that matters (emission off) first
            for index, action in enumerate(actions):
                try:
                    action(manager)
                except Exception as exc:
                    self._logger.error(
                        f'Laser {name}: could not be switched off at '
                        f'shutdown: {type(exc).__name__}: {exc}')
                    if index == 0 and not usable and name not in failed:
                        break

    def _initialiseLaserHardware(self, lName, lManager, valueRangeMin):
        """Ensure the laser/LED is off and at zero power on startup,
        regardless of hardware state left over from a previous session.

        One laser that fails here must not abort the others or the panel: it
        is recorded as failed (greyed out, named, reported) and the loop goes
        on. A laser that is not connected refuses this; it is greyed out
        instead."""
        try:
            self._master.lasersManager[lName].setEnabled(False)
        except DeviceNotConnectedError as exc:
            self._logger.info(f'Laser {lName} not connected at startup: {exc}')
            self._widget.setLaserActive(lName, False, emitSignal=False)
            return
        except Exception as exc:
            self._markLaserFailed(
                lName, lManager, 'switch off at start-up', exc, stateUnknown=True)
            return
        if lManager.isBinary:
            return
        try:
            self.valueChanged(lName, valueRangeMin)
        except DeviceNotConnectedError as exc:
            self._logger.info(f'Laser {lName} not connected at startup: {exc}')
            self._widget.setLaserActive(lName, False, emitSignal=False)
        except Exception as exc:
            self._markLaserFailed(
                lName, lManager, 'set minimum power at start-up', exc)

    def _markLaserFailed(self, lName, lManager, what, exc, stateUnknown=False):
        """Record that ``lName`` failed ``what``: one ERROR line, the row
        greyed with the reason, the manager marked so the hardware notice and
        Hardware status list it (and Reconnect applies)."""
        error = f'{type(exc).__name__}: {exc}'
        if stateUnknown:
            reason = (f'{lName} could not be switched off at start-up; its '
                      f'state is unknown ({error})')
        else:
            reason = f'{lName}: {what} failed ({error})'
        self._logger.error(f'Laser {lName}: {what} failed: {error}'
                           + ('. Could not be switched off at start-up; its '
                              'state is unknown.' if stateUnknown else '. '
                              'Laser left disabled.'))
        self._failedLasers[lName] = reason
        if stateUnknown:
            self._laserStateUnknown.add(lName)
        setError = getattr(lManager, '_setConnectionError', None)
        if callable(setError):
            try:
                setError(exc, summary=reason)
            except Exception:
                self._logger.warning(
                    f'Laser {lName}: could not record its connection error',
                    exc_info=True)
        # The checkbox shows the laser as not emitting; the tooltip says the
        # truth when that is not known.
        self._widget.setLaserActive(lName, False, emitSignal=False)

    def _refuseFailedLaser(self, laserName, what='command'):
        """True (and the command is refused, not raised) when ``laserName``
        failed at start-up and has not been reconnected."""
        reason = self.__dict__.get('_failedLasers', {}).get(laserName)
        if reason is None:
            return False
        self._logger.warning(f'Laser {laserName}: {what} refused: {reason}')
        if laserName not in self.__dict__.get('_laserStateUnknown', ()):
            self._widget.setLaserActive(laserName, False, emitSignal=False)
        self._refreshLaserUsability((laserName,))
        return True

    def _refreshLaserUsability(self, names=None):
        """Grey out lasers that are not connected (absent at startup,
        unplugged, faulted) and enable the ones that are."""
        for name, manager in self._master.lasersManager:
            if names is not None and name not in names:
                continue
            failed = self.__dict__.get('_failedLasers', {}).get(name)
            usable = failed is None and device_usable(manager)
            if usable:
                reason = ''
            elif failed is not None:
                reason = failed + '\nReconnect it from Hardware \u2192 Hardware status, or restart.'
            else:
                reason = not_connected_reason(manager)
            self._widget.setLaserUsable(name, usable, reason)

    def _refuseNotConnected(self, laserName, exc):
        """Grey the row without claiming that a disconnected laser is OFF."""
        self._markLaserEnableUnverified(laserName, str(exc))
        self._refreshLaserUsability((laserName,))

    def _markLaserEnableUnverified(self, laserName, reason):
        # The widget has already been toggled by the time its signal arrives.
        # Shared attributes can also be edited externally before attrChanged
        # runs. Prefer the last value published by the controller itself.
        accepted = self.__dict__.get('_lastAcceptedLaserEnabled')
        previous = accepted.get(laserName) if accepted is not None else None
        if accepted is None:
            try:
                previous = self._commChannel.sharedAttrs[(_attrCategory, laserName, _enabledAttr)]
            except KeyError:
                pass
        self.__dict__.setdefault('_laserEnableUnverified', set()).add(laserName)
        if isinstance(previous, bool):
            self._widget.setLaserActive(laserName, previous, emitSignal=False)
            self.setSharedAttr(laserName, _enabledAttr, previous, confirmed=False)
        self._showLaserEnableUnverified(laserName, True)
        self._logger.warning(
            f'Laser {laserName}: {reason}; emission state is unverified. '
            'Keeping the last accepted ON/OFF state, if known.')

    def _showLaserEnableUnverified(self, laserName, unverified):
        setter = getattr(self._widget, 'setLaserEnableUnverified', None)
        if callable(setter):
            setter(laserName, unverified)

    def _deviceLifecycleChanged(self, result):
        deactivated = tuple(
            device_id
            for device_id in getattr(result, 'deactivated_device_ids', ())
            if getattr(device_id, 'kind', None) == 'laser'
        )
        affected = tuple(
            device_id.name
            for device_id in getattr(result, 'affected_device_ids', ())
            if getattr(device_id, 'kind', None) == 'laser'
        )
        if not deactivated and not affected:
            return

        def apply():
            if deactivated:
                self._applyLifecycleDeactivation(deactivated)
            if affected:
                self._clearRecoveredLasers(affected)
                self._refreshLaserUsability(affected)
        self._invokeOnControllerThreadIfNeeded(apply)

    def _clearRecoveredLasers(self, names):
        """A lifecycle result (reconnect) for a laser that failed at start-up:
        once its manager is usable again it is in its safe (off) state, so
        the failure mark goes and its controls come back."""
        failed = self.__dict__.get('_failedLasers', {})
        managers = dict(self._master.lasersManager)
        for name in names:
            if name in failed and device_usable(managers.get(name)):
                del failed[name]
                self._laserStateUnknown.discard(name)
                self._widget.setLaserActive(name, False, emitSignal=False)
                self.setSharedAttr(name, _enabledAttr, False)

    def _applyLifecycleDeactivation(self, device_ids):
        knownLasers = {name for name, _ in self._master.lasersManager}
        deactivatedAny = False
        for device_id in device_ids:
            laserName = device_id.name
            if laserName not in knownLasers:
                continue
            deactivatedAny = True
            # The lifecycle adapter already forced the physical output OFF.
            # Synchronize desired/UI state without issuing another hardware
            # command from the controller.
            self._widget.setLaserActive(laserName, False, emitSignal=False)
            self.setSharedAttr(laserName, _enabledAttr, False)

        if deactivatedAny:
            # A reconnect/deactivation establishes a fresh safe-OFF baseline.
            # Do not let an old post-scan Resume snapshot re-enable a device
            # after lifecycle handling deliberately forced it dark.
            self._setResumableLiveEnabledSnapshot(None)

    def _isSeparatedPowerMode(self):
        return getattr(self, '_powerMode', LaserPowerMode.COUPLED) is LaserPowerMode.SEPARATED

    def _requireLaserEditsAllowed(self):
        """Reject mutations only for separated acquisition ownership.

        Coupled intentionally preserves the pre-work contract: power, modulation
        and non-participating controls remain editable while a scan is active.
        """
        if self._isSeparatedPowerMode() and getattr(self, 'is_scanning', False):
            raise RuntimeError(
                'Laser controls are read-only while a scan is active.'
            )

    def _refreshResumeLiveAvailability(self):
        """Reflect whether separated mode has an explicit post-scan Resume."""
        snapshot = getattr(self, '_resumableLiveEnabledSnapshot', None) or {}
        setter = getattr(self._widget, 'setResumeLiveAvailable', None)
        if callable(setter):
            setter(
                self._isSeparatedPowerMode()
                and any(bool(enabled) for enabled in snapshot.values())
            )

    def _setResumableLiveEnabledSnapshot(self, snapshot):
        if not self._isSeparatedPowerMode():
            snapshot = None
        self._resumableLiveEnabledSnapshot = (
            dict(snapshot) if snapshot and any(snapshot.values()) else None
        )
        self._refreshResumeLiveAvailability()

    def _invalidateResumeLive(self):
        if getattr(self, '_resumableLiveEnabledSnapshot', None) is None:
            return
        self._setResumableLiveEnabledSnapshot(None)

    def toggleLaser(self, laserName, enabled):
        """ Enable or disable laser (on/off)."""
        self._requireLaserEditsAllowed()
        # Any explicit Live ON/OFF action supersedes a pending post-scan
        # restoration. Power/preset/context edits deliberately do not.
        self._invalidateResumeLive()
        if self._refuseFailedLaser(laserName, 'switch on/off'):
            self._noteSetupModeLaserRefusal(laserName, 'Laser is unavailable')
            return
        try:
            applied = self._master.lasersManager[laserName].setEnabled(enabled)
        except DeviceNotConnectedError as exc:
            self._noteSetupModeLaserRefusal(laserName, str(exc))
            self._refuseNotConnected(laserName, exc)
            return
        except Exception as exc:
            self._markLaserEnableUnverified(laserName, str(exc))
            raise
        # False means the command was not accepted, not that emission is OFF.
        if applied is False:
            self._noteSetupModeLaserRefusal(laserName, "ON/OFF command was refused")
            self._markLaserEnableUnverified(laserName, 'ON/OFF command was refused')
            self._refreshLaserRow(laserName, updatePrimary=False)
            return
        self._widget.setLaserActive(laserName, enabled, emitSignal=False)
        self.setSharedAttr(laserName, _enabledAttr, enabled)
        self._refreshLaserRow(laserName, updatePrimary=False)

    def valueChanged(self, laserName, magnitude):
        """Change the primary power value in the currently displayed context."""
        self._requireLaserEditsAllowed()
        self.setLaserPowerSetting(laserName, magnitude, self._currentPowerContext)
    
    def toggleModulation(self, laserName, enabled):
        """ Enable or disable laser modulation (on/off). """
        self._requireLaserEditsAllowed()
        if self._refuseFailedLaser(laserName, 'modulation'):
            return
        self._master.lasersManager[laserName].setModulationEnabled(enabled)
        self.setSharedAttr(laserName, _freqEnAttr, enabled)

    def frequencyChanged(self, laserName, frequency):
        """ Change modulation frequency. """
        self._requireLaserEditsAllowed()
        if self._refuseFailedLaser(laserName, 'modulation frequency'):
            return
        self._master.lasersManager[laserName].setModulationFrequency(frequency)
        self._widget.setModulationFrequency(laserName, frequency)
        self.setSharedAttr(laserName, _freqAttr, frequency)
    
    def dutyCycleChanged(self, laserName, dutyCycle):
        """ Change modulation duty cycle. """
        self._requireLaserEditsAllowed()
        if self._refuseFailedLaser(laserName, 'modulation duty cycle'):
            return
        self._master.lasersManager[laserName].setModulationDutyCycle(dutyCycle)
        self._widget.setModulationDutyCycle(laserName, dutyCycle)
        self.setSharedAttr(laserName, _dcAttr, dutyCycle)

    def _rawPresetDefinition(self, name):
        return getattr(self._setupInfo, 'laserPresets', {}).get(name)

    def _normalizePresetPowers(self, rawPowers):
        """Normalize named presets without dropping a present but invalid entry."""
        if not isinstance(rawPowers, dict):
            return {}
        normalized = {}
        for name, info in rawPowers.items():
            entry = self._savedPowerEntry(info)
            normalized[str(name)] = guitools.LaserPresetInfo(
                value=entry.get('value'), calibration=entry.get('calibration'),
                calibrationRecorded='calibration' in entry,
                valueUnits=entry.get('valueUnits'))
        return normalized

    @staticmethod
    def _savedPowerEntry(info):
        """One lossless power payload; a legacy number has unknown provenance."""
        if isinstance(info, dict):
            return {key: deepcopy(info[key]) for key in ('value', 'valueUnits', 'calibration')
                    if key in info}
        if hasattr(info, 'value'):
            entry = {'value': info.value}
            if getattr(info, 'calibrationRecorded', False):
                entry['calibration'] = deepcopy(info.calibration)
            units = getattr(info, 'valueUnits', None)
            if units is not None:
                entry['valueUnits'] = units
            return entry
        return {'value': info}

    def _captureSavedLaserPower(self, name, value):
        manager = self._master.lasersManager[name]
        entry = {'value': value}
        units = getattr(manager, 'valueUnits', None)
        if isinstance(units, str):
            entry['valueUnits'] = units
        if value is not None and LaserCalibrationMixin._recordsCalibration(manager):
            entry['calibration'] = LaserCalibrationMixin._calibrationIdentityFor(self, name, value)
        return entry

    def _resolveSavedLaserPower(self, name, saved, *, what='Saved value'):
        """Return (numeric target, calibration notice, refusal). Never write.

        Resolve the recorded drive before testing the range of today's scale.
        An absent calibration key is distinct from a recorded raw setpoint.
        """
        try:
            manager = self._master.lasersManager[name]
        except KeyError:
            return None, None, f'Laser "{name}" is unavailable'
        if manager.isBinary:
            return None, None, f'Laser "{name}" is binary and has no power setpoint'
        entry = self._savedPowerEntry(saved)
        value = entry.get('value')
        if (isinstance(value, bool) or not isinstance(value, numbers.Real)
                or not math.isfinite(value)):
            return None, None, f'Laser {name}: power must be a finite number (got {value!r})'
        try:
            value, notice = LaserCalibrationMixin._calibrationAdjustedValue(
                self, name, value, entry, what=what)
        except (TypeError, ValueError, KeyError) as exc:
            return None, None, f'Invalid saved calibration for laser "{name}": {exc}'
        if value is None:
            return None, notice, str(notice or f'No resolved power for laser "{name}"')
        refusal = _laserValueRefusal(name, manager, value)
        return (None, notice, refusal) if refusal else (value, notice, None)

    def _presetDefinition(self, name):
        """Return ``(context|None, powers)`` for one global preset name."""
        raw = self._rawPresetDefinition(name)
        if raw is None:
            return None, None
        if isinstance(raw, dict) and 'context' in raw and 'powers' in raw:
            try:
                context = normalizeLaserPowerContext(raw.get('context'))
            except (TypeError, ValueError):
                self._logger.warning(
                    f'Laser preset "{name}" has invalid context {raw.get("context")!r}; '
                    'treating it as unspecified.'
                )
                context = None
            return context, self._normalizePresetPowers(raw.get('powers'))
        # Historical/raw shape: context unspecified and payload unchanged.
        return None, self._normalizePresetPowers(raw)

    @staticmethod
    def _serializePresetPowers(powers):
        return {str(name): LaserController._savedPowerEntry(info)
                for name, info in dict(powers or {}).items()}

    def _writePresetDefinition(self, name, powers, context):
        serialized = self._serializePresetPowers(powers)
        if context is None:
            payload = serialized
        else:
            context = normalizeLaserPowerContext(context)
            payload = {'context': context.value, 'powers': serialized}
        self._setupInfo.setLaserPreset(name, payload)

    def _presetContext(self, name):
        context, powers = self._presetDefinition(name)
        return context if powers is not None else None

    def _visiblePresetNames(self, context=None):
        names = list(getattr(self._setupInfo, 'laserPresets', {}).keys())
        if not self._isSeparatedPowerMode():
            return names
        context = normalizeLaserPowerContext(
            context if context is not None else self._currentPowerContext
        )
        visible = []
        for name in names:
            presetContext, powers = self._presetDefinition(name)
            if powers is None:
                continue
            if context is LaserPowerContext.LIVE:
                if presetContext is LaserPowerContext.LIVE:
                    visible.append(name)
            elif presetContext in (None, LaserPowerContext.SCAN):
                visible.append(name)
        return visible

    def _selectedPresetName(self, context=None):
        if not self._isSeparatedPowerMode():
            return getattr(self, '_selectedCoupledPreset', None)
        context = normalizeLaserPowerContext(
            context if context is not None else self._currentPowerContext
        )
        return getattr(self, '_selectedPresetByContext', {}).get(context)

    def _setSelectedPresetName(self, context, name):
        if not self._isSeparatedPowerMode():
            self._selectedCoupledPreset = name
            setCurrent = getattr(self._widget, 'setCurrentPreset', None)
            if callable(setCurrent):
                try:
                    setCurrent(name, emitSignal=False)
                except TypeError:
                    setCurrent(name)
            return
        context = normalizeLaserPowerContext(context)
        if not hasattr(self, '_selectedPresetByContext'):
            self._selectedPresetByContext = {}
        self._selectedPresetByContext[context] = name
        if context is getattr(self, '_currentPowerContext', LaserPowerContext.LIVE):
            setCurrent = getattr(self._widget, 'setCurrentPreset', None)
            if callable(setCurrent):
                try:
                    setCurrent(name, emitSignal=False)
                except TypeError:
                    setCurrent(name)

    def _refreshPresetControls(self):
        context = getattr(self, '_currentPowerContext', LaserPowerContext.LIVE)
        names = self._visiblePresetNames(context)
        selected = self._selectedPresetName(context)
        if selected not in names:
            selected = None
        setNames = getattr(self._widget, 'setPresetNames', None)
        if callable(setNames):
            setNames(names, selected=selected)
            return
        setCurrent = getattr(self._widget, 'setCurrentPreset', None)
        if callable(setCurrent):
            try:
                setCurrent(selected)
            except TypeError:
                pass

    def powerContextChanged(self, context):
        """Switch Live/Scan editing context in separated mode only."""
        self._requireLaserEditsAllowed()
        if not self._isSeparatedPowerMode():
            self._currentPowerContext = LaserPowerContext.LIVE
            setContext = getattr(self._widget, 'setPowerContext', None)
            if callable(setContext):
                setContext(LaserPowerContext.LIVE.value, emitSignal=False)
            return
        context = normalizeLaserPowerContext(context)
        self._currentPowerContext = context
        setContext = getattr(self._widget, 'setPowerContext', None)
        if callable(setContext):
            try:
                setContext(context.value, emitSignal=False)
            except TypeError:
                setContext(context.value)
        self._refreshPresetControls()
        self._refreshAllLaserRows()

    def presetSelected(self, presetName):
        """Combo selection immediately loads the selected global preset."""
        if presetName:
            self.loadLaserPreset(presetName, self._currentPowerContext)
            self._showPresetCalibrationWarnings(presetName)

    def loadPreset(self):
        presetToLoad = self._selectedPresetName(self._currentPowerContext)
        if not presetToLoad:
            getCurrent = getattr(self._widget, 'getCurrentPreset', None)
            presetToLoad = getCurrent() if callable(getCurrent) else None
        if presetToLoad:
            self.loadLaserPreset(presetToLoad, self._currentPowerContext)

    def updateSelectedPreset(self):
        name = self._selectedPresetName(self._currentPowerContext)
        if name:
            self.saveLaserPreset(name, self._currentPowerContext, select=True)

    def savePreset(self, name=None):
        if not name:
            name = self._selectedPresetName(self._currentPowerContext)
        if not name:
            getCurrent = getattr(self._widget, 'getCurrentPreset', None)
            name = getCurrent() if callable(getCurrent) else None
        if name:
            self.saveLaserPreset(name, self._currentPowerContext, select=True)

    def savePresetAs(self):
        self._requireLaserEditsAllowed()
        name = guitools.askForTextInput(
            self._widget, 'Add laser preset', 'Enter a name for this preset:'
        )
        if not name:
            return
        presets = getattr(self._setupInfo, 'laserPresets', {})
        add = True
        if name in presets:
            add = guitools.askYesNoQuestion(
                self._widget,
                'Laser preset already exists',
                f'A preset with the name "{name}" already exists. Do you want to overwrite it?'
            )
        if add:
            self.saveLaserPreset(name, self._currentPowerContext, select=True)

    def saveCurrentValuesTo(self, name):
        self._requireLaserEditsAllowed()
        if name:
            self.saveLaserPreset(name, self._currentPowerContext, select=False)

    def clearPresetSelection(self):
        self._requireLaserEditsAllowed()
        self._setSelectedPresetName(self._currentPowerContext, None)
        self._refreshPresetControls()

    def renamePreset(self):
        self._requireLaserEditsAllowed()
        oldName = self._selectedPresetName(self._currentPowerContext)
        if not oldName:
            return
        references = self._setupModePresetReferences(oldName)
        dialog = getattr(self._widget, 'showPresetRenameDialog', None)
        if callable(dialog):
            result = dialog(oldName, references)
            if result is None:
                return
            newName = result.get('name')
            updateReferences = bool(result.get('updateSetupModeReferences', True))
        else:
            newName = guitools.askForTextInput(
                self._widget, 'Rename laser preset', f'Enter a new name for "{oldName}":'
            )
            updateReferences = True
        if not newName or newName == oldName:
            return
        if newName in getattr(self._setupInfo, 'laserPresets', {}):
            overwrite = guitools.askYesNoQuestion(
                self._widget,
                'Laser preset already exists',
                f'A preset with the name "{newName}" already exists. Do you want to overwrite it?'
            )
            if not overwrite:
                return
        self.renameLaserPreset(
            oldName, newName, self._currentPowerContext,
            updateSetupModeReferences=updateReferences,
        )

    def deletePreset(self):
        self._requireLaserEditsAllowed()
        presetToDelete = self._selectedPresetName(self._currentPowerContext)
        if not presetToDelete:
            return
        references = self._setupModePresetReferences(presetToDelete)
        confirm = getattr(self._widget, 'confirmPresetDelete', None)
        if callable(confirm):
            confirmationResult = confirm(presetToDelete, references)
        else:
            confirmationResult = guitools.askYesNoQuestion(
                self._widget,
                'Delete laser preset?',
                f'Are you sure you want to delete the preset "{presetToDelete}"?'
            )
        if confirmationResult:
            self.deleteLaserPreset(presetToDelete, self._currentPowerContext)

    @APIExport(runOnUIThread=True)
    def getLaserPresetNames(self, context=LaserPowerContext.LIVE.value) -> List[str]:
        """Return preset names visible in the requested current policy/context."""
        return list(self._visiblePresetNames(context))

    @APIExport(runOnUIThread=True)
    def getLaserPreset(self, name: str, context=LaserPowerContext.LIVE.value) -> Union[Dict[str, Any], None]:
        """Return one global preset's normalized power mapping without applying it."""
        _storedContext, preset = self._presetDefinition(name)
        return dict(preset) if preset is not None else None

    @APIExport(runOnUIThread=True)
    def loadLaserPreset(self, name: str, context=LaserPowerContext.LIVE.value) -> bool:
        """ Applies the laser preset ``name`` and selects it in the Laser
        widget. In separated power mode the preset goes to ``context``
        (``'live'`` or ``'scan'``) and must be visible there; otherwise it
        sets the live powers. Returns False when there is no such preset. """
        self._requireLaserEditsAllowed()
        storedContext, preset = self._presetDefinition(name)
        if preset is None:
            return False
        if self._isSeparatedPowerMode():
            context = normalizeLaserPowerContext(context)
            if name not in self._visiblePresetNames(context):
                return False
            targetContext = context
        else:
            targetContext = LaserPowerContext.LIVE
        self._presetCalibrationWarnings = self.applyPreset(preset, context=targetContext, presetName=name) or []
        self._setSelectedPresetName(targetContext, name)
        self._emitLaserPresetLoaded(targetContext, name)
        return True

    @APIExport(runOnUIThread=True)
    def saveLaserPreset(self, name: str, context=LaserPowerContext.LIVE.value, select: bool = False) -> None:
        """Save current values into the single global preset namespace.

        New coupled presets are unspecified; new separated presets inherit the
        active Live/Scan context. Updating an existing preset preserves its
        stored context even when coupled mode can see every preset.
        """
        self._requireLaserEditsAllowed()
        if not isinstance(name, str) or not name.strip():
            raise ValueError('A laser preset needs a name')
        requestedContext = normalizeLaserPowerContext(context)
        existingContext, existingPowers = self._presetDefinition(name)
        isNew = existingPowers is None
        sourceContext = requestedContext if self._isSeparatedPowerMode() else LaserPowerContext.LIVE
        targetContext = (
            (requestedContext if self._isSeparatedPowerMode() else None)
            if isNew else existingContext
        )
        preset = self.makePreset(context=sourceContext)
        self._writePresetDefinition(name, preset, targetContext)
        configfiletools.saveSetupInfo(configfiletools.loadOptions()[0], self._setupInfo,
                                      sections=['laserPresets'])
        if select:
            if self._isSeparatedPowerMode() and sourceContext is LaserPowerContext.SCAN:
                for laserName, info in preset.items():
                    self._setScanPowerValue(laserName, info.value)
            self._setSelectedPresetName(sourceContext, name)
        if isNew:
            self._emitLaserPresetListChanged(sourceContext)
        self._refreshPresetControls()

    @APIExport(runOnUIThread=True)
    def deleteLaserPreset(self, name: str, context=LaserPowerContext.LIVE.value) -> bool:
        """ Deletes the laser preset ``name`` from the setup file. Returns
        False when there is no such preset. """
        self._requireLaserEditsAllowed()
        if name not in getattr(self._setupInfo, 'laserPresets', {}):
            return False
        self._setupInfo.removeLaserPreset(name)
        if getattr(self, '_selectedCoupledPreset', None) == name:
            self._selectedCoupledPreset = None
        for presetContext in (LaserPowerContext.LIVE, LaserPowerContext.SCAN):
            if self._selectedPresetByContext.get(presetContext) == name:
                self._selectedPresetByContext[presetContext] = None
        configfiletools.saveSetupInfo(configfiletools.loadOptions()[0], self._setupInfo,
                                      sections=['laserPresets'])
        self._emitLaserPresetListChanged(context)
        self._refreshPresetControls()
        return True

    @APIExport(runOnUIThread=True)
    def renameLaserPreset(
        self, oldName: str, newName: str, context=LaserPowerContext.LIVE.value,
        updateSetupModeReferences: bool = True,
    ) -> bool:
        """ Renames the laser preset ``oldName`` to ``newName`` in the setup
        file; a preset already called ``newName`` is replaced. Returns False
        when there is no preset ``oldName`` or ``newName`` is empty. """
        self._requireLaserEditsAllowed()
        presets = getattr(self._setupInfo, 'laserPresets', {})
        if oldName not in presets or not newName:
            return False
        raw = presets[oldName]
        self._setupInfo.setLaserPreset(newName, raw)
        if newName != oldName:
            self._setupInfo.removeLaserPreset(oldName)
        if getattr(self, '_selectedCoupledPreset', None) == oldName:
            self._selectedCoupledPreset = newName
        for presetContext in (LaserPowerContext.LIVE, LaserPowerContext.SCAN):
            if self._selectedPresetByContext.get(presetContext) == oldName:
                self._selectedPresetByContext[presetContext] = newName
        if updateSetupModeReferences and newName != oldName:
            self._rewriteSetupModePresetReferences(oldName, newName)
        configfiletools.saveSetupInfo(configfiletools.loadOptions()[0], self._setupInfo,
                                      sections=['laserPresets'])
        self._emitLaserPresetListChanged(context)
        self._refreshPresetControls()
        return True

    def makePreset(self, context=LaserPowerContext.LIVE):
        context = normalizeLaserPowerContext(context)
        powers = {name: self._captureSavedLaserPower(name, self.getLaserPowerSetting(name, context))
                  for name, manager in self._master.lasersManager if not manager.isBinary}
        return self._normalizePresetPowers(powers)

    def applyPreset(self, laserPreset, context=LaserPowerContext.LIVE, presetName=None):
        context = normalizeLaserPowerContext(context)
        if not self._isSeparatedPowerMode():
            context = LaserPowerContext.LIVE
        source = f'Laser preset "{presetName}"' if presetName else 'Laser preset'
        calibrationWarnings = []
        for name, entry in dict(laserPreset or {}).items():
            value, notice, refusal = self._resolveSavedLaserPower(name, entry, what='Laser preset')
            if notice is not None:
                calibrationWarnings.append(notice)
                self._logger.warning(notice)
            if refusal:
                self._logger.warning(f'{source}: {refusal}; skipped.')
                continue
            if self.setLaserPowerSetting(name, value, context) is False:
                self._logger.warning(f'{source}: Laser "{name}" refused the power.')
        return calibrationWarnings


    _AO_TOOLTIP = (
        'Power controlled through analog output by the scan configuration. '
        'Edit it in Advanced Scan → Power Level (%).'
    )

    def scanLaserStateChanged(self, stateByLaser):
        """Consume semantic scan participation/AO state from the workflow service."""
        normalized = {}
        for name, state in dict(stateByLaser or {}).items():
            try:
                normalized[str(name)] = normalizeLaserScanState(state)
            except (TypeError, ValueError):
                self._logger.warning(
                    f'Ignoring invalid scan-laser state for "{name}": {state!r}'
                )
        self._scanLaserState = normalized
        self._publishAllScanPowers()
        self._refreshAllLaserRows()

    def _scanStateFor(self, laserName):
        return getattr(self, '_scanLaserState', {}).get(laserName, LaserScanState())

    @APIExport(runOnUIThread=True)
    def getLaserScanStatus(self) -> Dict[str, Dict[str, Any]]:
        """Return the legacy scan-configuration status view for all lasers.

        This compatibility API intentionally reports the raw scan-published
        participation/AO state only. New code that needs the power actually
        used under the current laser power mode should call
        :meth:`getLaserAcquisitionState` instead.
        """
        return {
            name: {
                'active_for_scan': self._scanStateFor(name).active_for_scan,
                'power_control': self._scanStateFor(name).power_control.value,
            }
            for name, _ in self._master.lasersManager
        }

    def _laserAcquisitionState(self, laserName: str) -> LaserAcquisitionState:
        """Resolve the acquisition-power behavior for one laser path."""
        # Validate against the live manager collection first: public callers
        # should get the same KeyError they would get from the other laser APIs
        # for an unknown runtime device.
        self._master.lasersManager[laserName]

        scanState = self._scanStateFor(laserName)
        activeForScan = bool(scanState.active_for_scan)
        powerDevice = self._scanPowerTargetFor(laserName)
        powerManager = self._master.lasersManager[powerDevice]
        powerControl = self._scanPowerControlFor(powerDevice)
        powerMode = normalizeLaserPowerMode(
            getattr(self, '_powerMode', LaserPowerMode.COUPLED)
        )

        value = None
        valueContext = None
        usesFallback = False

        # Inactive paths are deliberately reported without an effective
        # scalar: the current acquisition will not own/apply their power.
        # AO-owned paths likewise have no single controller-side scalar.
        if (
            activeForScan
            and powerControl is LaserScanPowerControl.DIRECT
            and not powerManager.isBinary
        ):
            if powerMode is LaserPowerMode.COUPLED:
                value = self.getLaserPowerSetting(
                    powerDevice, LaserPowerContext.LIVE
                )
                valueContext = LaserPowerContext.LIVE
            else:
                scanValues = getattr(self, '_scanPowerValues', {})
                usesFallback = powerDevice not in scanValues
                valueContext = (
                    LaserPowerContext.LIVE
                    if usesFallback else LaserPowerContext.SCAN
                )
                value = self.getLaserPowerSetting(
                    powerDevice, LaserPowerContext.SCAN
                )

        return LaserAcquisitionState(
            active_for_scan=activeForScan,
            power_mode=powerMode,
            power_control=powerControl,
            power_device=powerDevice,
            value=value,
            value_context=valueContext,
            uses_fallback=usesFallback,
        )

    def _serializeLaserAcquisitionState(self, state: LaserAcquisitionState) -> Dict[str, Any]:
        powerManager = self._master.lasersManager[state.power_device]
        displayMeta = getattr(self, '_laserDisplayMeta', {}).get(state.power_device)
        if displayMeta is not None:
            valueUnits, valueDecimals = displayMeta
        else:
            valueUnits = getattr(powerManager, 'valueUnits', '')
            valueDecimals = getattr(powerManager, 'valueDecimals', None)
        return {
            'active_for_scan': state.active_for_scan,
            'power_mode': state.power_mode.value,
            'power_control': state.power_control.value,
            'power_device': state.power_device,
            'value': state.value,
            'value_units': str(valueUnits or ''),
            'value_decimals': valueDecimals,
            'value_context': (
                state.value_context.value
                if state.value_context is not None else None
            ),
            'uses_fallback': state.uses_fallback,
        }

    @APIExport(runOnUIThread=True)
    def getLaserAcquisitionState(self, laserName: str) -> Dict[str, Any]:
        """Return the power behavior the current acquisition would use.

        This resolves setup laser-category ``powerMode``, scan participation, AO
        ownership, gate -> ``powerDevice`` routing and separated-mode Scan
        fallback into one RPC-friendly state object. ``value`` is ``None``
        when the path is inactive or AO-owned because no controller-side
        scalar power is authoritative in those cases.
        """
        return self._serializeLaserAcquisitionState(
            self._laserAcquisitionState(laserName)
        )

    @APIExport(runOnUIThread=True)
    def getLaserAcquisitionStates(self) -> Dict[str, Dict[str, Any]]:
        """Return resolved acquisition-power state for every runtime laser."""
        return {
            name: self._serializeLaserAcquisitionState(
                self._laserAcquisitionState(name)
            )
            for name, _ in self._master.lasersManager
        }

    def _formatLaserPower(self, laserName, value):
        manager = self._master.lasersManager[laserName]
        displayMeta = getattr(self, '_laserDisplayMeta', {}).get(laserName)
        if displayMeta is not None:
            units, decimals = displayMeta
        else:
            units = getattr(manager, 'valueUnits', '')
            decimals = getattr(manager, 'valueDecimals', None)
        try:
            numeric = float(value)
            text = (
                f'{numeric:.{int(decimals)}f}'
                if decimals is not None else f'{numeric:g}'
            )
        except (TypeError, ValueError):
            text = str(value)
        units = str(units or '').strip()
        return f'{text} {units}'.strip()

    def _livePowerValue(self, laserName):
        values = getattr(self, '_livePowerValues', {})
        if laserName in values:
            return values[laserName]
        return self._widget.getValue(laserName)

    def _refreshAllLaserRows(self):
        if not hasattr(self, '_master') or not hasattr(self, '_widget'):
            return
        for laserName, _ in self._master.lasersManager:
            self._refreshLaserRow(laserName)

    def _refreshLaserRow(self, laserName, *, updatePrimary=True):
        """Render backend Live/Scan state into one row if the widget supports it."""
        manager = self._master.lasersManager[laserName]
        widgetType = type(self._widget)
        contextualWidget = any(
            callable(getattr(widgetType, methodName, None))
            for methodName in (
                'setLaserSecondaryStatus', 'setLaserAOOwned', 'setLaserScanActive'
            )
        )
        if not contextualWidget and not updatePrimary:
            return

        if not self._isSeparatedPowerMode():
            if not manager.isBinary and updatePrimary:
                setValue = getattr(self._widget, 'setValue', None)
                if callable(setValue):
                    value = self._livePowerValue(laserName)
                    try:
                        setValue(laserName, value, emitSignal=False)
                    except TypeError:
                        setValue(laserName, value)
            if contextualWidget:
                setAO = getattr(self._widget, 'setLaserAOOwned', None)
                setPowerEditable = getattr(self._widget, 'setLaserPowerEditable', None)
                setScanActive = getattr(self._widget, 'setLaserScanActive', None)
                setSecondary = getattr(self._widget, 'setLaserSecondaryStatus', None)
                if callable(setAO):
                    setAO(laserName, False)
                if callable(setPowerEditable) and not manager.isBinary:
                    setPowerEditable(laserName, True)
                if callable(setScanActive):
                    setScanActive(laserName, False)
                if callable(setSecondary):
                    setSecondary(laserName, '')
            return

        context = getattr(self, '_currentPowerContext', LaserPowerContext.LIVE)
        scanState = self._scanStateFor(laserName)
        activeForScan = bool(scanState.active_for_scan)
        aoOwned = scanState.power_control is LaserScanPowerControl.AO

        if not manager.isBinary:
            livePower = self._livePowerValue(laserName)
            scanPower = self.getLaserPowerSetting(laserName, LaserPowerContext.SCAN)
            if updatePrimary:
                value = livePower if context is LaserPowerContext.LIVE else scanPower
                setValue = getattr(self._widget, 'setValue', None)
                if callable(setValue):
                    try:
                        setValue(laserName, value, emitSignal=False)
                    except TypeError:
                        setValue(laserName, value)
        else:
            livePower = scanPower = None

        if not contextualWidget:
            return

        setAO = getattr(self._widget, 'setLaserAOOwned', None)
        setPowerEditable = getattr(self._widget, 'setLaserPowerEditable', None)
        setScanActive = getattr(self._widget, 'setLaserScanActive', None)
        setSecondary = getattr(self._widget, 'setLaserSecondaryStatus', None)

        if callable(setScanActive):
            setScanActive(laserName, activeForScan)

        if context is LaserPowerContext.LIVE:
            if callable(setAO):
                setAO(laserName, False)
            if callable(setPowerEditable) and not manager.isBinary:
                setPowerEditable(laserName, True)

            if callable(setSecondary):
                if manager.isBinary:
                    text = 'Scan active' if activeForScan else 'Scan inactive'
                elif aoOwned:
                    text = 'AO'
                else:
                    text = f'Scan: {self._formatLaserPower(laserName, scanPower)}'
                setSecondary(
                    laserName, text,
                    emphasized=activeForScan,
                    muted=not activeForScan,
                    tooltip=self._AO_TOOLTIP if aoOwned else '',
                    badge=aoOwned,
                )
            return

        # Scan view: Scan power is primary and Live state is compact/read-only.
        if callable(setAO):
            setAO(laserName, aoOwned, tooltip=self._AO_TOOLTIP)
        if callable(setPowerEditable) and not manager.isBinary:
            setPowerEditable(laserName, not aoOwned)
        if callable(setSecondary):
            liveOn = bool(self._widget.isLaserActive(laserName))
            if manager.isBinary:
                text = f'Live {"ON" if liveOn else "OFF"}'
            else:
                text = (
                    f'Live {"ON" if liveOn else "OFF"} · '
                    f'{self._formatLaserPower(laserName, livePower)}'
                )
            setSecondary(
                laserName, text,
                emphasized=False,
                muted=not activeForScan,
            )

    def _scanWorkflowPreparationError(self, message=None, *, clear=False):
        workflow = getattr(self._commChannel, 'scanWorkflow', None)
        if workflow is None:
            return
        if clear:
            method = getattr(workflow, 'clear_laser_scan_preparation_error', None)
            if callable(method):
                method()
            return
        method = getattr(workflow, 'set_laser_scan_preparation_error', None)
        if callable(method):
            method(message)

    def _prepareScanRun(self):
        """Reset run-level laser handoff state without touching hardware.

        Scan membership is not known at ``sigScanStarting``. To preserve the
        immediate pre-work ImSwitch2 behaviour, non-participating Live lasers
        are left completely untouched; suppression therefore happens later at
        ``sigScanDevicesResolved`` for scan-owned devices only.
        """
        if self._scanLiveEnabledSnapshot is not None:
            return

        self._scanWorkflowPreparationError(clear=True)
        self._scanPreparationFailed = None
        self._scanPowerWrittenLasers = []
        self._setResumableLiveEnabledSnapshot(None)
        self._scanLiveEnabledSnapshot = {}
        self._scanLiveSuppressed = False

    def _scanOwnedDevices(self, deviceList):
        """Return the unique gate/power devices whose hardware this scan owns."""
        owned = []
        for gateName in deviceList:
            if gateName not in self._setupInfo.lasers:
                continue
            for name in (gateName, self._powerDeviceFor(gateName)):
                if name is not None and name not in owned:
                    owned.append(name)
        return owned

    def _suppressParticipatingLiveForScan(self, deviceList):
        """Dark only scan-owned devices that were Live-ON before handoff."""
        if self._scanLiveSuppressed:
            return

        owned = self._scanOwnedDevices(deviceList)
        snapshot = {
            name: bool(self._widget.isLaserActive(name))
            for name in owned
        }
        self._scanLiveEnabledSnapshot = dict(snapshot)
        failures = []

        for name in owned:
            if (not snapshot.get(name, False)
                    and name not in self.__dict__.get('_laserEnableUnverified', ())):
                continue
            manager = self._master.lasersManager[name]
            try:
                applied = manager.setEnabled(False)
                if applied is False:
                    raise RuntimeError('manager rejected disable request')
            except Exception as e:
                failures.append(f'{name}: {e}')
                self._logger.error(
                    f'Failed to suppress Live illumination for scan-owned '
                    f'laser "{name}" before the scan: {e}',
                    exc_info=True,
                )
                continue
            self._widget.setLaserActive(name, False, emitSignal=False)
            self.setSharedAttr(name, _enabledAttr, False)

        self._logger.debug(
            '[LaserScan] scan-owned Live snapshot: %s; suppressed: %s',
            snapshot,
            [name for name, enabled in snapshot.items() if enabled],
        )

        if failures:
            message = (
                'Could not reliably suppress participating Live illumination '
                'before scan: ' + '; '.join(failures)
            )
            self._scanPreparationFailed = message
            self._scanWorkflowPreparationError(message)
            self._logger.error('[LaserScan] %s', message)
            raise RuntimeError(message)

        self._scanLiveSuppressed = True

    def scanChanged(self, isScanning):
        if self._isSeparatedPowerMode():
            return self._scanChangedSeparated(isScanning)
        return self._scanChangedCoupled(isScanning)

    def _scanChangedCoupled(self, isScanning):
        """Pre-work coupled run state: no Live/Scan handoff or global lock."""
        self.is_scanning = isScanning
        if isScanning:
            # Coupled never participates in the separated pre-arm veto/Resume
            # protocol. Clear stale service/UI state defensively without
            # touching laser hardware.
            self._scanWorkflowPreparationError(clear=True)
            self._setResumableLiveEnabledSnapshot(None)
            return
        self._disarmScanLasersCoupled()

    def scanDevicesResolved(self, deviceList):
        if self._isSeparatedPowerMode():
            return self._scanDevicesResolvedSeparated(deviceList)
        return self._scanDevicesResolvedCoupled(deviceList)

    def _scanDevicesResolvedCoupled(self, deviceList):
        """Arm scan TTL lasers with the exact pre-work coupled ownership policy."""
        if self._scanArmedLasers:
            self._resumeScanLasersForNextPartCoupled()
            return

        armed = []
        enabled = []
        for lName, _ in self._master.lasersManager:
            if lName not in deviceList:
                continue
            powerDevice = self._powerDeviceFor(lName)
            if (self._refuseFailedLaser(lName, 'arm for scan')
                    or (powerDevice is not None
                        and self._refuseFailedLaser(powerDevice, 'arm for scan'))):
                continue
            try:
                self._master.lasersManager[lName].setScanModeActive(True)
                if powerDevice is not None:
                    self._master.lasersManager[powerDevice].setEnabled(True)
                    self._widget.setLaserActive(
                        powerDevice, True, emitSignal=False
                    )
            except Exception as e:
                self._logger.error(
                    f'Failed to arm laser "{lName}" for the scan: {e}',
                    exc_info=True,
                )
                continue
            armed.append(lName)
            if powerDevice is not None and powerDevice not in armed:
                armed.append(powerDevice)
            if powerDevice is not None and powerDevice not in enabled:
                enabled.append(powerDevice)

        self._scanArmedLasers = list(armed)
        self._scanEnabledLasers = list(enabled)
        self._scanLasersPaused = False
        for lName in armed:
            self._widget.setLaserEnableEditable(lName, False)

        requested = [
            name for name in deviceList if name in dict(self._master.lasersManager)
        ]
        failed = [name for name in requested if name not in armed]
        detail = ', '.join(
            f'{gate} -> {self._powerDeviceFor(gate) or "no powerDevice declared"}'
            for gate in requested if gate in armed
        ) or 'none'
        self._logger.debug(
            f'Scan lasers armed: {detail}. Gates handed to the scan TTL; '
            f'declared power devices switched on at their current setpoint.'
        )
        if failed:
            self._logger.warning(
                f'Scan requested these lasers but they could not be armed and '
                f'will not emit: {", ".join(failed)}'
            )

    def scanPartDone(self):
        if self._isSeparatedPowerMode():
            return self._scanPartDoneSeparated()
        return self._scanPartDoneCoupled()

    def _scanPartDoneCoupled(self):
        if self._scanLasersPaused or not self._scanEnabledLasers:
            return
        self._scanLasersPaused = True
        for lName in self._scanEnabledLasers:
            try:
                self._master.lasersManager[lName].setEnabled(False)
                self._widget.setLaserActive(lName, False, emitSignal=False)
            except Exception as e:
                self._logger.error(
                    f'Failed to pause laser "{lName}" between scan parts: {e}',
                    exc_info=True,
                )

    def _resumeScanLasersForNextPart(self):
        if self._isSeparatedPowerMode():
            return self._resumeScanLasersForNextPartSeparated()
        return self._resumeScanLasersForNextPartCoupled()

    def _resumeScanLasersForNextPartCoupled(self):
        if not self._scanLasersPaused:
            return
        self._scanLasersPaused = False
        for lName in self._scanEnabledLasers:
            try:
                self._master.lasersManager[lName].setEnabled(True)
                self._widget.setLaserActive(lName, True, emitSignal=False)
            except Exception as e:
                self._logger.error(
                    f'Failed to switch laser "{lName}" back on for the next '
                    f'scan part: {e}', exc_info=True,
                )

    def _disarmScanLasers(self):
        if self._isSeparatedPowerMode():
            return self._disarmScanLasersSeparated()
        return self._disarmScanLasersCoupled()

    def _disarmScanLasersCoupled(self):
        """Return exactly the pre-work armed devices to their coupled idle state."""
        for lName in getattr(self, '_scanArmedLasers', ()):
            try:
                manager = self._master.lasersManager[lName]
                manager.setScanModeActive(False)
                manager.setEnabled(False)
                setpoint = self._widget.getValue(lName)
                if setpoint:
                    manager.setValue(setpoint)
            except Exception as e:
                self._logger.error(
                    f'Failed to disarm laser "{lName}" after the scan: {e}',
                    exc_info=True,
                )
            self._widget.setLaserActive(lName, False, emitSignal=False)
            self._widget.setLaserEnableEditable(lName, True)
        if self._scanArmedLasers:
            self._logger.debug(
                f'Scan lasers returned to idle and switched off: '
                f'{", ".join(self._scanArmedLasers)}'
            )
        self._scanArmedLasers = []
        self._scanEnabledLasers = []
        self._scanLasersPaused = False

    def _scanChangedSeparated(self, isScanning):
        """Track scan ownership and make the LaserWidget read-only in-run."""
        if isScanning:
            self.is_scanning = True
            setEditable = getattr(self._widget, 'setEditable', None)
            if callable(setEditable):
                setEditable(False)
            self._prepareScanRun()
            return

        try:
            self._disarmScanLasersSeparated()
        finally:
            self.is_scanning = False
            setEditable = getattr(self._widget, 'setEditable', None)
            if callable(setEditable):
                setEditable(True)

    def _scanPowerControlFor(self, laserName):
        return self._scanStateFor(laserName).power_control

    def _scanPowerTargetFor(self, gateName):
        return self._powerDeviceFor(gateName) or gateName

    def _applyDirectScanPowers(self, deviceList):
        """Apply direct Scan setpoints once after owned Live paths are dark."""
        targets = []
        for gateName in deviceList:
            if gateName not in self._setupInfo.lasers:
                continue
            target = self._scanPowerTargetFor(gateName)
            if target not in targets:
                targets.append(target)

        direct = {}
        ao = []
        failures = []
        for target in targets:
            manager = self._master.lasersManager[target]
            if manager.isBinary:
                continue
            if self._scanPowerControlFor(target) is LaserScanPowerControl.AO:
                ao.append(target)
                continue
            try:
                value = self.getLaserPowerSetting(target, LaserPowerContext.SCAN)
                # Zero is a real acquisition setpoint and must be written.
                if value is not None:
                    applied = manager.setValue(value)
                    if applied is False:
                        raise RuntimeError('manager rejected Scan power write')
                    direct[target] = value
                    if target not in self._scanPowerWrittenLasers:
                        self._scanPowerWrittenLasers.append(target)
            except Exception as e:
                failures.append(f'{target}: {e}')
                self._logger.error(
                    f'Failed to apply Scan power for laser "{target}": {e}',
                    exc_info=True,
                )

        # A lone dict argument is read as a %(name)s mapping: format it here.
        self._logger.debug(f'[LaserScan] direct Scan powers: {direct}')
        if ao:
            self._logger.debug('[LaserScan] AO-controlled powers: %s', ao)

        if failures:
            message = (
                'Could not apply all direct Scan powers before arming: '
                + '; '.join(failures)
            )
            self._scanPreparationFailed = message
            self._scanWorkflowPreparationError(message)
            raise RuntimeError(message)

    def _powerDeviceFor(self, laserName):
        """The device that sets ``laserName``'s emission power, if separate.

        Some beam paths split one physical laser in two: a bare digital-line
        entry the scan gates, plus an attenuator (an AOTF channel) that holds
        the power over serial. Only the gate carries a TTL line, so only the
        gate ever appears in the scan's device list — the power device has to
        be reached through this declared link or it is never switched on, and
        the laser emits only when the user enables it by hand.
        """
        info = self._setupInfo.lasers.get(laserName)
        powerDevice = getattr(info, 'powerDevice', None) if info else None
        if not powerDevice:
            return None
        if powerDevice not in self._setupInfo.lasers:
            self._logger.error(
                f'Laser "{laserName}" declares powerDevice "{powerDevice}", '
                f'which is not a configured laser; its power will not be '
                f'switched on for scans.'
            )
            return None
        return powerDevice

    def _scanDevicesResolvedSeparated(self, deviceList):
        """ Arm exactly the lasers the scan programs a TTL sequence for.

        ``deviceList`` is the scan's TTL device list — the rows the user ticks
        in the scan widget — and is the sole authority for participation. It is
        deliberately NOT the NI-DAQ AO/DO device list, which only contains
        devices owning an analog channel or digital line.

        Runs before the execution backend starts, so these writes reach the
        hardware. On NI-DAQ, ``sigScanBuilt`` is already inside the busy
        window; on TriggerScope it is only a compatibility boundary.

        For each new run:

        1. Snapshot and suppress Live emission only for scan-owned devices
           (selected gates plus declared ``powerDevice`` entries).
        2. Apply each DIRECT Scan setpoint to the actual power-bearing device.
           AO-owned lasers are deliberately skipped.
        3. Hand each gate over to its existing manager-specific scan mode.
        4. Switch on a declared ``powerDevice`` when the existing pairing
           contract requires serial enabling.

        Non-participating Live lasers are intentionally untouched, matching the
        immediate pre-work ImSwitch2 baseline. The LaserWidget is globally
        read-only during the run, so that preserved Live state cannot be edited
        while acquisition owns its participating devices.

        Direct Scan power is applied once per run, before manager arming, after
        participating Live emission has been suppressed. Repeat frames and later
        parts reuse that prepared state rather than issuing per-frame power writes.

        Arming happens once per scan RUN. Membership is republished for every
        repeat frame, and several managers issue blocking RS232 commands here,
        so re-arming each frame would stall a fast repeat scan. When the
        republish belongs to a later part of a multi-part run (a timelapse
        timepoint), it instead switches back on exactly the power devices
        ``scanPartDone`` paused during the preceding wait — this fires before
        the execution backend claims the hardware, so the writes get through.
        """
        # Defensive fallback for third-party scan sources that publish
        # membership without sigScanStarting. Normal ImSwitch runs reset the
        # handoff state at the run-level start signal.
        if self._scanLiveEnabledSnapshot is None:
            self.scanChanged(True)
        if self._scanPreparationFailed:
            raise RuntimeError(self._scanPreparationFailed)

        if self._scanArmedLasers:
            self._resumeScanLasersForNextPart()
            return

        self._suppressParticipatingLiveForScan(deviceList)
        self._applyDirectScanPowers(deviceList)

        armed = []
        enabled = []
        for lName, _ in self._master.lasersManager:
            if lName not in deviceList:
                continue
            powerDevice = self._powerDeviceFor(lName)
            if (self._refuseFailedLaser(lName, 'arm for scan')
                    or (powerDevice is not None
                        and self._refuseFailedLaser(powerDevice, 'arm for scan'))):
                continue
            try:
                self._master.lasersManager[lName].setScanModeActive(True)
                if powerDevice is not None:
                    self._master.lasersManager[powerDevice].setEnabled(True)
            except Exception as e:
                self._logger.error(
                    f'Failed to arm laser "{lName}" for the scan: {e}',
                    exc_info=True,
                )
                continue
            armed.append(lName)
            if powerDevice is not None and powerDevice not in armed:
                armed.append(powerDevice)
            if powerDevice is not None and powerDevice not in enabled:
                enabled.append(powerDevice)

        self._scanArmedLasers = list(armed)
        self._scanEnabledLasers = list(enabled)
        self._scanLasersPaused = False
        requested = [name for name in deviceList
                     if name in dict(self._master.lasersManager)]
        failed = [name for name in requested if name not in armed]
        # Name the pairing explicitly. A gate reported as "no powerDevice
        # declared" when one is expected means the setup link is not being
        # read, which shows up on the rig as "I still have to press ON".
        detail = ', '.join(
            f'{gate} -> {self._powerDeviceFor(gate) or "no powerDevice declared"}'
            for gate in requested if gate in armed
        ) or 'none'
        self._logger.debug(
            f'Scan lasers armed: {detail}. Gates handed to the scan TTL; '
            f'declared power devices switched on at prepared Scan setpoints.'
        )
        if failed:
            self._logger.warning(
                f'Scan requested these lasers but they could not be armed and '
                f'will not emit: {", ".join(failed)}'
            )

    def _scanPartDoneSeparated(self):
        """ One part of a multi-part scan run finished (a timelapse timepoint).

        The run is not over — ``sigScanEnded`` is deliberately withheld for
        non-final parts so the run-level reservation survives — which means
        the armed lasers stay armed straight through the wait until the next
        timepoint. Hardware whose TTL input really gates emission is dark
        anyway (the gate lines park low between parts), but a power device
        switched on over serial would keep emitting into the sample for the
        whole wait.

        So pause exactly the serial emission the arming switched on, and
        nothing else. Pre-scan Live state for scan-owned devices remains
        suppressed for the whole run; non-participating Live lasers remain
        untouched. ``scanDevicesResolved`` switches the paused power devices
        back on when the next part republishes membership.

        This also fires once when a single scan completes; the pause is then
        immediately followed by the full teardown, which switches the same
        lasers off anyway.
        """
        if self._scanLasersPaused or not self._scanEnabledLasers:
            return
        self._scanLasersPaused = True
        for lName in self._scanEnabledLasers:
            try:
                self._master.lasersManager[lName].setEnabled(False)
                self._widget.setLaserActive(lName, False, emitSignal=False)
            except Exception as e:
                self._logger.error(
                    f'Failed to pause laser "{lName}" between scan parts: '
                    f'{e}',
                    exc_info=True,
                )

    def _resumeScanLasersForNextPartSeparated(self):
        """ Switch the lasers ``scanPartDone`` paused back on. """
        if not self._scanLasersPaused:
            return
        self._scanLasersPaused = False
        for lName in self._scanEnabledLasers:
            try:
                self._master.lasersManager[lName].setEnabled(True)
            except Exception as e:
                self._logger.error(
                    f'Failed to switch laser "{lName}" back on for the next '
                    f'scan part: {e}',
                    exc_info=True,
                )

    def _disarmScanLasersSeparated(self):
        """End scan ownership, restore Live setpoints, and keep owned paths dark.

        Only devices actually owned/prepared by this scan are touched.
        Non-participating Live lasers preserve their pre-scan hardware state.
        Manager-specific ``setScanModeActive(False)`` sequencing remains
        authoritative for every armed laser. No path here restores Live ON.
        """
        armed = list(getattr(self, '_scanArmedLasers', ()))
        snapshot = dict(getattr(self, '_scanLiveEnabledSnapshot', None) or {})
        written = list(getattr(self, '_scanPowerWrittenLasers', ()))
        if not armed and not snapshot and not written:
            self._scanLiveEnabledSnapshot = None
            self._scanLiveSuppressed = False
            self._scanPreparationFailed = None
            self._scanWorkflowPreparationError(clear=True)
            return

        restoreTargets = []
        for name in armed + written + list(snapshot):
            if name not in restoreTargets:
                restoreTargets.append(name)

        # First preserve the existing manager-specific scan exit semantics.
        for name in armed:
            try:
                self._master.lasersManager[name].setScanModeActive(False)
            except Exception as e:
                self._logger.error(
                    f'Failed to leave scan mode for laser "{name}": {e}',
                    exc_info=True,
                )

        # Explicitly dark only scan-owned/prepared devices. Non-participating
        # Live lasers are deliberately not called here.
        darkFailures = []
        for name in restoreTargets:
            manager = self._master.lasersManager[name]
            try:
                applied = manager.setEnabled(False)
                if applied is False:
                    raise RuntimeError('manager rejected disable request')
            except Exception as e:
                darkFailures.append(f'{name}: {e}')
                self._logger.error(
                    f'CRITICAL: failed to ensure scan-owned laser "{name}" '
                    f'is OFF after the scan: {e}',
                    exc_info=True,
                )
                continue
            self._widget.setLaserActive(name, False, emitSignal=False)
            self.setSharedAttr(name, _enabledAttr, False)

        # Restore the current Live setpoints only after scan-owned emission has
        # been forced OFF. Explicit zero is meaningful and must not be skipped.
        restored = {}
        restoreFailures = []
        for name in restoreTargets:
            manager = self._master.lasersManager[name]
            if manager.isBinary:
                continue
            try:
                setpoint = self._livePowerValue(name)
                if setpoint is not None:
                    applied = manager.setValue(setpoint)
                    if applied is False:
                        raise RuntimeError('manager rejected Live setpoint restore')
                    restored[name] = setpoint
            except Exception as e:
                restoreFailures.append(f'{name}: {e}')
                self._logger.error(
                    f'CRITICAL: failed to restore Live setpoint for laser '
                    f'"{name}": {e}',
                    exc_info=True,
                )

        # Resume is safe only if every scan-owned path is known dark AND every
        # non-binary Live setpoint was restored. Otherwise re-enabling could
        # expose the sample at a stale Scan setpoint.
        resumeSafe = not darkFailures and not restoreFailures
        self._setResumableLiveEnabledSnapshot(
            snapshot if resumeSafe else None
        )

        if darkFailures or restoreFailures:
            reasons = []
            if darkFailures:
                reasons.append('dark confirmation failed: ' + '; '.join(darkFailures))
            if restoreFailures:
                reasons.append('Live setpoint restore failed: ' + '; '.join(restoreFailures))
            self._logger.error(
                '[LaserScan] Resume state discarded because teardown was not '
                'fully safe: %s',
                ' | '.join(reasons),
            )
        elif armed or snapshot or written:
            self._logger.debug(
                f'[LaserScan] teardown complete; Live setpoints restored: {restored}; '
                'scan-owned lasers remain OFF; non-participating Live lasers '
                'were untouched'
            )

        self._scanArmedLasers = []
        self._scanEnabledLasers = []
        self._scanLasersPaused = False
        self._scanPowerWrittenLasers = []
        self._scanLiveEnabledSnapshot = None
        self._scanLiveSuppressed = False
        self._scanPreparationFailed = None
        self._scanWorkflowPreparationError(clear=True)

    def resumeLiveIllumination(self):
        """Explicitly restore the scan-owned Live ON state from the last run.

        The pending snapshot is consumed before any enable attempt so Resume is
        a one-shot action, not an undo/history stack. Re-enabling goes through
        the existing public Live path; manager rejection therefore keeps that
        laser OFF exactly as for a deliberate user ON action.
        """
        if not self._isSeparatedPowerMode():
            return False
        self._requireLaserEditsAllowed()
        snapshot = dict(getattr(self, '_resumableLiveEnabledSnapshot', None) or {})
        if not snapshot or not any(snapshot.values()):
            self._setResumableLiveEnabledSnapshot(None)
            return False

        # Consume first. ``setLaserActive`` eventually reaches ``toggleLaser``,
        # whose ordinary Live action invalidates any pending snapshot.
        self._setResumableLiveEnabledSnapshot(None)
        knownLasers = {name for name, _ in self._master.lasersManager}
        resumed = []
        failures = []

        for name, wasEnabled in snapshot.items():
            if not wasEnabled:
                continue
            if name not in knownLasers:
                self._logger.warning(
                    f'Cannot Resume Live laser "{name}": device is no longer configured.'
                )
                continue
            try:
                self.setLaserActive(name, True)
                if (name in self.__dict__.get('_laserEnableUnverified', ())
                        or not self._widget.isLaserActive(name)):
                    raise RuntimeError('manager rejected Live enable request')
                resumed.append(name)
            except Exception as e:
                failures.append(f'{name}: {e}')
                self._logger.error(
                    f'Failed to Resume Live illumination for laser "{name}": {e}',
                    exc_info=True,
                )

        # Resume restores Live illumination, so leave the user looking at the
        # state that now physically matters even if the button was clicked
        # while the Scan context was displayed.
        self.powerContextChanged(LaserPowerContext.LIVE)

        if failures:
            self._logger.error(
                '[LaserScan] Resume Live completed with failures: %s',
                '; '.join(failures),
            )
        elif resumed:
            self._logger.debug('[LaserScan] resumed Live illumination: %s', resumed)
        return bool(resumed) and not failures

    def attrChanged(self, key, value):
        if self.settingAttr or len(key) != 3 or key[0] != _attrCategory:
            return

        laserName = key[1]
        if key[2] == _enabledAttr:
            self.setLaserActive(laserName, value)
        elif key[2] == _valueAttr:
            self.setLaserValue(laserName, value)
        # ScanValue, ScanValueFollowsLive and ScanPowerControl are published
        # read-only metadata: an external write is ignored, never applied.

    def setSharedAttr(self, laserName, attr, value, *, confirmed=True):
        if attr == _enabledAttr and confirmed:
            self.__dict__.setdefault('_lastAcceptedLaserEnabled', {})[laserName] = value
            unverified = self.__dict__.get('_laserEnableUnverified', set())
            if laserName in unverified:
                unverified.discard(laserName)
                self._showLaserEnableUnverified(laserName, False)
        self.settingAttr = True
        try:
            self._commChannel.sharedAttrs[(_attrCategory, laserName, attr)] = value
        finally:
            self.settingAttr = False

    def _publishLaserValueContext(self, laserName, lManager):
        """Record what a laser's ``Value`` means next to it: its units and
        range (metadata schema 1), so a recording can be replayed onto a laser
        with a different range without guessing. They are the scale the Laser
        panel shows -- 0-100 % while a power calibration is in force, the
        manager's own unit and range otherwise -- and are published again
        after a calibration swap. The calibration identity next to them
        (``Calibration``) is published by ``_publishLaserCalibration``."""
        rangeMin, rangeMax, units, _decimals, _step = self._laserScale(lManager)
        for attr, value in ((_unitsAttr, units),
                            (_rangeMinAttr, rangeMin),
                            (_rangeMaxAttr, rangeMax)):
            if value is not None:
                self.setSharedAttr(laserName, attr, value)
        self._publishLaserCalibration(laserName)
        # The Scan power is in the same unit as Value: after a calibration
        # swap it is published again with the new scale beside it.
        self._publishScanPower(laserName)

    def _emitLaserPowerChanged(self, laserName, context, value):
        try:
            self.sigLaserPowerChanged.emit(
                laserName, normalizeLaserPowerContext(context).value, value
            )
        except (AttributeError, RuntimeError):
            # Some lightweight tests construct controllers without initializing
            # the QObject base. State updates must still work there.
            pass
        workflow = getattr(self._commChannel, 'recordingWorkflow', None)
        notify = getattr(workflow, 'recording_filename_suffix_changed', None)
        if callable(notify):
            try:
                notify(None)
            except Exception:
                pass

    def _emitLaserPresetListChanged(self, context):
        try:
            self.sigLaserPresetListChanged.emit(
                normalizeLaserPowerContext(context).value
            )
        except (AttributeError, RuntimeError):
            pass

    def _emitLaserPresetLoaded(self, context, name):
        try:
            self.sigLaserPresetLoaded.emit(
                normalizeLaserPowerContext(context).value, name
            )
        except (AttributeError, RuntimeError):
            pass

    def _publishScanPower(self, laserName):
        """Publish the power a scan uses for one laser as recording metadata.

        ``Value`` stays the Live setpoint; a scan runs at ``ScanValue`` (the
        explicit Scan power, or the Live one while Scan follows Live). These
        attributes are read-only for the outside: ``attrChanged`` ignores them.
        Binary lasers have no power setpoint and publish nothing. A gate whose
        power is held by a separate power device publishes its own setpoint
        like ``Value`` does, but no ``ScanPowerControl``: the scan's power
        control belongs to the power device, published under that device.
        """
        manager = self._master.lasersManager[laserName]
        if manager.isBinary:
            return
        scanValues = getattr(self, '_scanPowerValues', {})
        self.setSharedAttr(
            laserName, _scanValueAttr,
            self.getLaserPowerSetting(laserName, LaserPowerContext.SCAN),
        )
        self.setSharedAttr(
            laserName, _scanFollowsLiveAttr, laserName not in scanValues
        )
        if self._powerDeviceFor(laserName) is None:
            self.setSharedAttr(
                laserName, _scanControlAttr,
                self._scanPowerControlFor(laserName).value,
            )

    def _publishAllScanPowers(self):
        if not hasattr(self, '_master'):
            return
        for laserName, _ in self._master.lasersManager:
            self._publishScanPower(laserName)

    def _setLaserValue(self, laserName, value) -> bool:
        """Set the Live value; False when the laser refused it.

        A manager that refuses (returns False, or is not connected) leaves
        the widget, the shared attribute and so the recorded metadata at the
        value the laser actually has -- recording the refused value would
        make every later file claim a power that was never set."""
        self._requireLaserEditsAllowed()
        if self._refuseFailedLaser(laserName, 'set power'):
            self._noteSetupModeLaserRefusal(laserName, 'Laser is unavailable')
            return False
        refusal = _laserValueRefusal(
            laserName, self._master.lasersManager[laserName], value)
        if refusal:
            raise ValueError(f'{refusal}; not sent to the laser.')
        manager = self._master.lasersManager[laserName]
        try:
            applied = manager.setValue(value)
        except DeviceNotConnectedError as exc:
            self._noteSetupModeLaserRefusal(laserName, str(exc))
            self._refuseNotConnected(laserName, exc)
            return False
        livePanel = (getattr(self, '_currentPowerContext', LaserPowerContext.LIVE)
                     is LaserPowerContext.LIVE)

        def switchOffForZeroPower():
            # Zero power also switches emission off. Only show OFF when the
            # manager did not report the switch-off as not applied.
            if manager.setEnabled(False) is False:
                self._noteSetupModeLaserRefusal(laserName, 'Switch-off for zero power was refused')
                self._logger.warning(
                    f'Laser {laserName}: switch-off for zero power was not applied.')
                return
            self._widget.setLaserActive(laserName, False, emitSignal=False)
            self.setSharedAttr(laserName, _enabledAttr, False)

        zeroPower = value <= 0 and not manager.isBinary
        # Managers return False when the value did not reach the hardware
        # (refused, or a device error they logged). Keep showing the last
        # applied value then, so the panel and the shared attributes that
        # scripts read do not claim a power the laser is not at.
        if applied is False:
            self._noteSetupModeLaserRefusal(laserName, f'Power {value} was refused')
            self._logger.warning(
                f'Laser {laserName}: power {value} was not applied; '
                'keeping the last applied value.')
            if zeroPower:
                switchOffForZeroPower()
            previous = getattr(self, '_livePowerValues', {}).get(
                laserName, self._commChannel.sharedAttrs.get(
                    (_attrCategory, laserName, _valueAttr)))
            if livePanel and previous is not None:
                self._widget.setValue(laserName, previous, emitSignal=False)
            self._refreshLaserRow(laserName, updatePrimary=False)
            return False
        if not hasattr(self, '_livePowerValues'):
            self._livePowerValues = {}
        self._livePowerValues[laserName] = value
        if livePanel:
            self._widget.setValue(laserName, value, emitSignal=False)
        self.setSharedAttr(laserName, _valueAttr, value)
        self._afterLaserValueChanged(laserName)
        # An unset Scan power follows this Live value, so ScanValue moves too.
        self._publishScanPower(laserName)
        if zeroPower:
            switchOffForZeroPower()
        self._emitLaserPowerChanged(laserName, LaserPowerContext.LIVE, value)
        # In Scan view an unset Scan value follows Live dynamically. Refresh
        # the primary editor only while that fallback is active; once Scan has
        # an explicit override, Live changes must not replace the Scan value.
        scanUsesLiveFallback = laserName not in getattr(self, '_scanPowerValues', {})
        updatePrimary = (
            getattr(self, '_currentPowerContext', LaserPowerContext.LIVE)
            is LaserPowerContext.SCAN
            and scanUsesLiveFallback
        )
        self._refreshLaserRow(laserName, updatePrimary=updatePrimary)
        return True

    def _setScanPowerValue(self, laserName, value):
        """Store an explicit Scan power without touching hardware or the UI."""
        self._requireLaserEditsAllowed()
        manager = self._master.lasersManager[laserName]
        if manager.isBinary:
            raise ValueError(
                f'Binary laser "{laserName}" does not have a power setpoint.'
            )
        refusal = _laserValueRefusal(laserName, manager, value)
        if refusal:
            raise ValueError(f'{refusal}; Scan power not changed.')
        if not hasattr(self, '_scanPowerValues'):
            self._scanPowerValues = {}
        self._scanPowerValues[laserName] = value
        self._publishScanPower(laserName)
        if getattr(self, '_currentPowerContext', LaserPowerContext.LIVE) is LaserPowerContext.SCAN:
            self._widget.setValue(laserName, value, emitSignal=False)
        self._emitLaserPowerChanged(laserName, LaserPowerContext.SCAN, value)
        self._refreshLaserRow(laserName, updatePrimary=False)

    @APIExport()
    def getLaserValue(self, laserName: str):
        """ The value the specified laser was last set to, in its own units
        (a % setpoint when it uses a calibration LUT). """
        return self._commChannel.sharedAttrs[(_attrCategory, laserName, _valueAttr)]

    @APIExport()
    def getLaserActive(self, laserName: str) -> bool:
        """ Whether the specified laser's emission is switched on: the state the
        controller last applied (the ``Enabled`` shared attribute), which the
        laser power LUT procedure records and restores. ``isLaserActive`` reads
        the Laser widget's toggle instead. """
        return bool(self._commChannel.sharedAttrs[(_attrCategory, laserName, _enabledAttr)])

    @APIExport()
    def getLaserNames(self) -> List[str]:
        """ Returns the device names of all lasers. These device names can be
        passed to other laser-related functions. """
        return self._master.lasersManager.getAllDeviceNames()

    def resolveLiveIlluminationLasers(self, deviceNames) -> Tuple[str, ...]:
        """Resolve profile/scan laser devices to the Live controls to toggle.

        A MoNaLISA profile names the device that owns the scan gate. Some
        setups split that gate from a separate ``powerDevice`` (for example an
        AOTF channel that holds the Live/Scan setpoint). Screening is continuous
        illumination rather than a TTL waveform, so both entries must be ON.

        This deliberately resolves only configured lasers and never changes a
        power value. It is the controller-level counterpart to the scan arming
        code's gate -> powerDevice expansion.
        """
        resolved = []
        configured = set(self._setupInfo.lasers)
        for name in deviceNames or ():
            name = str(name)
            if name not in configured:
                continue
            if name not in resolved:
                resolved.append(name)
            powerDevice = self._powerDeviceFor(name)
            if powerDevice is not None and powerDevice not in resolved:
                resolved.append(powerDevice)
        return tuple(resolved)

    @APIExport(runOnUIThread=True)
    def isLaserActive(self, laserName: str) -> bool:
        """ Whether the laser is switched on. """
        return bool(self._widget.isLaserActive(laserName))

    @APIExport()
    def getLaserInfo(self, laserName: str) -> Dict[str, Any]:
        """ Describes the laser: ``wavelength`` in nm, the ``units`` of its
        value with the ``min``, ``max`` and ``step`` of that value, and
        ``binary`` (True for a laser that is only switched on and off, whose
        value means nothing). """
        laser = self._master.lasersManager[laserName]
        # The range setLaserValue checks against, as the panel shows it: a
        # calibrated laser's value is 0..100 %, not its drive's volts (it
        # said 0..5 "%", so a script's ``max`` set 5 %; audit 2026-12-18).
        low, high, units = _laserValueRange(laser)
        return {
            'wavelength': laser.wavelength, 'units': units,
            'min': low, 'max': high,
            'step': laser.valueRangeStep, 'binary': laser.isBinary,
        }

    @APIExport(runOnUIThread=True)
    def setLaserActive(self, laserName: str, active: bool) -> None:
        """ Sets whether the specified laser is powered on. """
        self._requireLaserEditsAllowed()
        capture = self.__dict__.get('_setupModeLaserCommand')
        if ((capture is not None and capture[0] == laserName)
                or laserName in self.__dict__.get('_laserEnableUnverified', ())):
            # Explicitly retry even if the checkbox already shows the target.
            self._widget.setLaserActive(laserName, active, emitSignal=False)
            self.toggleLaser(laserName, active)
        else:
            self._widget.setLaserActive(laserName, active)

    @APIExport(runOnUIThread=True)
    def setLaserValue(self, laserName: str, value: Union[int, float]) -> bool:
        """Set the live value of a laser (legacy API). Returns False when the
        laser refused the value (it then keeps its previous value). A value
        that is not a number or lies outside the laser's range
        (``getLaserInfo``) raises ValueError and is not sent."""
        return self._setLaserValue(laserName, value)

    @APIExport(runOnUIThread=True)
    def getLaserPowerSetting(
        self, laserName: str, context=LaserPowerContext.LIVE.value
    ) -> Union[int, float]:
        """Return the configured power setting for one Live/Scan context.

        This API deliberately describes configuration rather than acquisition
        behavior. An unset Scan setting follows the current Live setting
        dynamically, even while coupled laser power mode keeps that Scan
        setting dormant. Use :meth:`getLaserAcquisitionState` to ask what the
        current acquisition would actually use.
        """
        context = normalizeLaserPowerContext(context)
        manager = self._master.lasersManager[laserName]
        if manager.isBinary:
            raise ValueError(
                f'Binary laser "{laserName}" does not have a power setpoint.'
            )
        if context is LaserPowerContext.LIVE:
            return self._livePowerValue(laserName)
        scanValues = getattr(self, '_scanPowerValues', {})
        if laserName in scanValues:
            return scanValues[laserName]
        return self._livePowerValue(laserName)

    @APIExport(runOnUIThread=True)
    def setLaserPowerSetting(
        self,
        laserName: str,
        value: Union[int, float],
        context=LaserPowerContext.LIVE.value,
    ) -> bool:
        """Set one configured Live/Scan power setting.

        Live remains hardware-backed. Scan remains software-only until a
        separated acquisition applies it; in coupled mode it can therefore be
        configured as dormant future separated-mode state without affecting
        current hardware. A value that is not a number or lies outside the
        laser's range raises ValueError and changes nothing. Returns False if
        a Live hardware command was refused, True otherwise.
        """
        context = normalizeLaserPowerContext(context)
        if context is LaserPowerContext.LIVE:
            return self._setLaserValue(laserName, value)
        self._setScanPowerValue(laserName, value)
        return True

    @APIExport(runOnUIThread=True)
    def getLaserPowerSettings(self, context=LaserPowerContext.LIVE.value) -> Dict[str, Any]:
        """Return configured non-binary laser power settings for one context."""
        context = normalizeLaserPowerContext(context)
        return {
            laserName: self.getLaserPowerSetting(laserName, context)
            for laserName, manager in self._master.lasersManager
            if not manager.isBinary
        }

    @APIExport(runOnUIThread=True)
    def setLaserPowerSettings(
        self, values: Dict[str, Union[int, float]],
        context=LaserPowerContext.LIVE.value,
    ) -> None:
        """Set multiple configured laser power settings in one context."""
        context = normalizeLaserPowerContext(context)
        for laserName, value in values.items():
            self.setLaserPowerSetting(laserName, value, context)

    @APIExport(runOnUIThread=True)
    def changeScanPower(self, laserName: str, laserValue: Union[int, float]) -> None:
        """Legacy alias of :meth:`setLaserValue` with Live semantics.

        Despite the historical name, changing this method to software-only Scan
        state would silently break existing scripts, so the permanent Scan
        configuration API is :meth:`setLaserPowerSetting` with
        ``context='scan'``.
        """
        self._setLaserValue(laserName, laserValue)

    @APIExport(runOnUIThread=True)
    def sendTrigger(self, triggerId: int):
        """ Sends a trigger puls through external device """
        #TODo: Very special case, try to move in seperate manager 
        self._master.rs232sManager["ESP32"].sendTrigger(triggerId)

    @APIExport(runOnUIThread=True)
    def post_json(self, path: str, payload: dict) -> str:
        """ Sends the specified command to the RS232 device and returns a
        string encoded from the received bytes. """
        return self._master.rs232sManager["ESP32"].post_json(path, payload=payload, headers=None, timeout=1)

    @APIExport(runOnUIThread=True)
    def send_serial(self, payload: str) -> str:
        """ Sends the specified command to the RS232 device and returns a
        string encoded from the received bytes. """
        self._master.rs232sManager["ESP32"].writeSerial(payload)
        #self.__logger.debug(payload)
        returnmessage = self._master.rs232sManager["ESP32"].readSerial(is_blocking=True, timeout=1)

        return returnmessage
    
    # Setup-mode-specific Laser capture/apply contract (v2)

    laserSetupModeStateVersion = 2
    granularLaserSetupModeVersion = 1

    # Setup Mode controls are compound items, not independently owned lasers.
    # The Scan ID also represents Powers in coupled mode: this preserves the
    # existing Scan-biased cross-mode mapping without alias ownership.
    groupedLaserSetupModeVersion = 3
    setupModeEditsRequireCapturedItems = True
    setupModePresetItemsOnly = True
    _LIVE_ITEM = 'laser/live'
    _SCAN_ITEM = 'laser/scan'
    _ENABLE_ITEM = 'laser/enabled'

    def _setupModePowerMode(self):
        return normalizeLaserPowerMode(getattr(self, '_powerMode', LaserPowerMode.COUPLED))

    def _setupModeItemLabel(self, item, mode=None):
        mode = normalizeLaserPowerMode(mode) if mode is not None else self._setupModePowerMode()
        return {self._LIVE_ITEM: 'Live powers',
                self._SCAN_ITEM: 'Powers' if mode is LaserPowerMode.COUPLED else 'Scan powers',
                self._ENABLE_ITEM: 'Live ON/OFF'}[item]

    def _setupModePresetChoices(self, item, mode=None):
        mode = normalizeLaserPowerMode(mode) if mode is not None else self._setupModePowerMode()
        context = LaserPowerContext.LIVE if item == self._LIVE_ITEM else LaserPowerContext.SCAN
        names = []
        for name in getattr(self._setupInfo, 'laserPresets', {}):
            presetContext, powers = self._presetDefinition(name)
            if powers is not None and (mode is LaserPowerMode.COUPLED or presetContext is context or
                    (context is LaserPowerContext.SCAN and presetContext is None)):
                names.append(name)
        return [{'label': name, 'value': name} for name in names]

    def _setupModeCompoundEditor(self, *, enabled=False):
        fields = []
        for name, laser in self._master.lasersManager:
            if enabled:
                fields.append({'key': name, 'label': name, 'kind': 'bool'})
            elif not laser.isBinary:
                units = str(laser.valueUnits or '')
                fields.append({'key': name, 'label': name, 'kind': 'float',
                               'unit': f' {units}' if units else '', 'decimals': 9,
                               'minimum': float(laser.valueRangeMin),
                               'maximum': float(laser.valueRangeMax)})
        return {'kind': 'fields', 'presentation': 'dialog', 'fields': fields,
                'countLabel': 'lasers', **({'summary': 'on_off'} if enabled else {})}

    def getSetupModeStateItems(self):
        mode = self._setupModePowerMode()
        items = []
        if any(not laser.isBinary for _, laser in self._master.lasersManager):
            for item in ((self._SCAN_ITEM,) if mode is LaserPowerMode.COUPLED
                         else (self._LIVE_ITEM, self._SCAN_ITEM)):
                items.append(SetupModeStateItemSpec(
                    id=item, label=self._setupModeItemLabel(item),
                    description='All applicable power setpoints; fixed snapshot or Follow preset.',
                    editor={'kind': 'compound_binding', 'binding': True,
                            'choices': self._setupModePresetChoices(item),
                            'fixedEditor': {**self._setupModeCompoundEditor(),
                                            'title': f'Edit fixed {self._setupModeItemLabel(item).lower()}'}},
                ))
        if any(True for _ in self._master.lasersManager):
            items.append(SetupModeStateItemSpec(
                id=self._ENABLE_ITEM, label='Live ON/OFF',
                description='Snapshot of all Live emission enable states; no power changes.',
                editor=self._setupModeCompoundEditor(enabled=True),
            ))
        return items

    def _emptyGroupedLaserState(self, mode=None):
        return {'laserSetupModeStateVersion': self.groupedLaserSetupModeVersion,
                'capturedPowerMode': (mode or self._setupModePowerMode()).value,
                'items': {}, 'binaryCapabilities': {}}

    def _groupedLaserState(self, state):
        """Adapt historical whole-component snapshots without expanding ownership.

        Old per-laser scopes cannot be translated to a global snapshot safely.
        They are deliberately not promoted to group controls.
        """
        state = state or {}
        if state.get('laserSetupModeStateVersion') == LaserController.groupedLaserSetupModeVersion:
            return deepcopy(state)
        if not state or state.get('granularLaserSetupModeVersion'):
            return self._emptyGroupedLaserState()
        normalized, _ = self._normalizeSetupModeState(state, warnAmbiguous=False)
        mode = normalizeLaserPowerMode(normalized.get('capturedPowerMode'))
        result = self._emptyGroupedLaserState(mode)
        sections = ((self._SCAN_ITEM, 'coupled'),) if mode is LaserPowerMode.COUPLED else (
            (self._LIVE_ITEM, 'live'), (self._SCAN_ITEM, 'scan'))
        for item, key in sections:
            section = normalized.get(key) or {}
            if key != 'coupled' and not section.get('included'):
                continue
            if 'powerBinding' in section:
                result['items'][item] = self._canonicalPowerBinding(section['powerBinding'])
            if key != 'scan':
                lasers = section.get('lasers') or {}
                enabled = {name: meta['enabled'] for name, meta in lasers.items()
                           if isinstance(meta, dict) and isinstance(meta.get('enabled'), bool)}
                if enabled:
                    result['items'][self._ENABLE_ITEM] = enabled
                    result['binaryCapabilities'] = {name: meta['isBinary'] for name, meta in lasers.items()
                        if name in enabled and isinstance(meta.get('isBinary'), bool)}
        return result

    def getSetupModeStateItemValues(self, state):
        return self._groupedLaserState(state)['items']

    def getSetupModeExplicitItemScope(self, state):
        # Version-2 whole-component presets already apply through the grouped
        # adapter. Expose that same ownership in the Manager without rewriting
        # the file. Never promote obsolete per-laser or raw startup scopes.
        if (state or {}).get('laserSetupModeStateVersion') not in (
                self.laserSetupModeStateVersion, self.groupedLaserSetupModeVersion):
            return None
        return list(self.getSetupModeStateItemValues(state))

    def _groupedPowerBindingItem(self, binding, item):
        binding = self._canonicalPowerBinding(binding)
        try:
            missing = []
            powers, _ = self._resolveSetupModePowerBinding(binding, referenceWarnings=missing)
            if item == self._LIVE_ITEM and self._setupModePowerMode() is LaserPowerMode.COUPLED:
                raise ValueError('Separated Live powers are not applied in coupled mode')
            if binding['kind'] == 'fixed':
                binding = {'kind': 'fixed', 'value': powers}
            elif missing:
                binding = {**binding, 'fallback': powers}
            def resolve(_reference):
                if missing:
                    raise ReferenceUnavailable('; '.join(missing))
                return powers
            return BindingItem(binding, BindingSpec(resolve, self._normalizeSetupModePowers))
        except Exception as exc:
            reason = str(exc)
            def unavailable(_):
                raise ValueError(reason)
            return BindingItem(binding, BindingSpec(unavailable, unavailable))

    def getSetupModeBindingItems(self, state):
        return {item: self._groupedPowerBindingItem(binding, item)
                for item, binding in self.getSetupModeStateItemValues(state).items()
                if item in (self._LIVE_ITEM, self._SCAN_ITEM)}

    def requiresSetupModeRevalidation(self, state, *, selectedItems=None):
        return (self._ENABLE_ITEM in self.getSetupModeStateItemValues(state) and
                (selectedItems is None or self._ENABLE_ITEM in selectedItems))

    def getSetupModeExpectedItemValues(self, state):
        values = self.getSetupModeStateItemValues(state)
        return {self._ENABLE_ITEM: values[self._ENABLE_ITEM]} if self._ENABLE_ITEM in values else {}

    def getSetupModeUnavailableExpectedItems(self, state):
        """An enable snapshot cannot verify a changed binary capability."""
        grouped = self._groupedLaserState(state)
        captured = grouped.get('binaryCapabilities', {})
        known = dict(self._master.lasersManager)
        for name in grouped['items'].get(self._ENABLE_ITEM, {}):
            if name in captured and name in known and captured[name] != known[name].isBinary:
                return {self._ENABLE_ITEM: f'Laser {name!r} has changed binary capability'}
        return {}

    def getSetupModeObservedItemValues(self, rawState):
        """Do not certify hardware-backed groups from stale cached readback.

        Separated Scan powers are software setpoints; they remain observable
        even when a device is disconnected. Capture still uses the configured
        snapshot, so this check does not alter startup or capture semantics.
        """
        values = self._setupModeCapturedItemValues(rawState)
        for item in (self._LIVE_ITEM, self._SCAN_ITEM):
            if item in values:
                # Observations are today's numerical setpoints, not saved targets.
                values[item] = {name: self._savedPowerEntry(entry).get('value')
                                for name, entry in values[item].items()}
        unavailable = {name for name, laser in self._master.lasersManager
                       if not device_usable(laser)}
        # Main's startup failure latch can outlive a manager's availability
        # report. The widget and cached values are not reliable in this case.
        unavailable.update(self.__dict__.get('_failedLasers', {}))
        unavailable.update(self.__dict__.get('_laserStateUnknown', ()))
        powerItem = (self._SCAN_ITEM if self._setupModePowerMode() is LaserPowerMode.COUPLED
                     else self._LIVE_ITEM)
        for item in (powerItem, self._ENABLE_ITEM):
            if unavailable.intersection(values.get(item, {})):
                values.pop(item, None)
        if set(self.__dict__.get('_laserEnableUnverified', ())).intersection(
                values.get(self._ENABLE_ITEM, {})):
            values.pop(self._ENABLE_ITEM, None)
        return values

    def _setupModeCapturedItemValues(self, rawState):
        lasers = rawState.get('lasers') or {}
        live = {name: self._savedPowerEntry(row) for name, row in lasers.items()
                if not row.get('isBinary') and row.get('value') is not None}
        enabled = {name: row['enabled'] for name, row in lasers.items()
                   if isinstance(row.get('enabled'), bool)}
        result = {self._ENABLE_ITEM: enabled}
        if self._setupModePowerMode() is LaserPowerMode.COUPLED:
            result[self._SCAN_ITEM] = live
        else:
            result[self._LIVE_ITEM] = live
            result[self._SCAN_ITEM] = self._capturedEffectiveScanPowers(rawState, live)
        return result

    def selectSetupModeStateItems(self, state, *, selectedItems, previousState=None):
        grouped = self._groupedLaserState(state)
        selected = set(selectedItems)
        if selected - {self._LIVE_ITEM, self._SCAN_ITEM, self._ENABLE_ITEM}:
            raise ValueError('Obsolete per-laser Setup Mode controls; select grouped Laser controls instead.')
        grouped['items'] = {key: value for key, value in grouped['items'].items() if key in selected}
        if self._ENABLE_ITEM not in grouped['items']:
            grouped['binaryCapabilities'] = {}
        return grouped

    def prepareScopedSetupModeState(self, fullState, *, captureOptions=None,
                                    previousState=None, selectedItems=None):
        warnings = []
        if selectedItems is not None:
            available = {item.id for item in self.getSetupModeStateItems()}
            missing = set(selectedItems) - available
            previous = self.getSetupModeStateItemValues(previousState) if previousState else {}
            if missing - set(previous):
                raise ValueError('Unavailable Laser controls; update group/preset ownership first.')
            if missing:
                warnings.append('Some saved Laser controls are unavailable in the current power mode; retained unchanged.')
            selectedItems = [item for item in selectedItems if item in available]
        if selectedItems is None and captureOptions is None:
            captureOptions = self.getSetupModeCaptureOptions(previousState)
        state = self.prepareSetupModeState(fullState, captureOptions=captureOptions,
                                           previousState=previousState, selectedItems=selectedItems)
        return state, warnings

    def prepareSetupModeItemDraft(self, state, *, selectedItems):
        return self.selectSetupModeStateItems(state, selectedItems=selectedItems)

    def patchSetupModeStateItemValues(self, state, values):
        grouped = self._groupedLaserState(state)
        for item, value in values.items():
            if item not in grouped['items']:
                raise ValueError(f'Laser control {item!r} is not captured')
            prior = grouped['items'][item]
            if item == self._ENABLE_ITEM:
                if (not isinstance(value, dict) or set(value) != set(prior) or
                        any(not isinstance(active, bool) for active in value.values())):
                    raise ValueError('ON/OFF must contain a boolean for every captured laser')
                grouped['items'][item] = deepcopy(value)
                continue
            target = normalizeBinding(value)
            if target == prior:
                continue
            if target['kind'] == 'fixed':
                powers = self._normalizeSetupModePowers(target['value'])
                expected, _ = self._resolveSetupModePowerBinding(prior)
                if set(powers) != set(expected):
                    raise ValueError('Fixed powers must retain all captured laser keys')
                entries, _ = self._selectedSetupModePowerEntries(prior)
                for name, power in powers.items():
                    self._validateSetupModeDevicePower(name, power)
                grouped['items'][item] = {'kind': 'fixed', 'value': {
                    name: deepcopy(entries[name]) if power == expected[name]
                    else self._captureSavedLaserPower(name, power)
                    for name, power in powers.items()}}
            else:
                reference = target['reference']
                if prior['kind'] == 'follow' and prior['reference'] == reference:
                    continue
                # Validate against the same choices as the Manager's current
                # editor. The saved power mode can differ from today's mode.
                if reference not in {c['value'] for c in self._setupModePresetChoices(item)}:
                    raise ValueError(f'Unavailable Laser preset {reference!r}')
                try:
                    expected, _ = self._selectedSetupModePowerEntries(prior)
                except Exception:
                    expected = prior.get('fallback') or prior.get('value') or {}
                context = LaserPowerContext.LIVE if item == self._LIVE_ITEM else LaserPowerContext.SCAN
                grouped['items'][item] = self._makeSetupModePowerBinding(
                    {'bindingKind': 'preset', 'presetName': reference}, expected, context)
        return grouped

    def getSetupModeCaptureOptions(self, previousState=None):
        return self._buildSetupModeCaptureOptions(previousState, forUpdate=False)

    def getSetupModeUpdateCaptureOptions(self, previousState=None):
        return self._buildSetupModeCaptureOptions(previousState, forUpdate=True)

    def _buildSetupModeCaptureOptions(self, previousState, *, forUpdate):
        previous = self.getSetupModeStateItemValues(previousState) if previousState else {}
        sections = []
        for spec in self.getSetupModeStateItems():
            item = spec.id
            if forUpdate and item not in previous:
                continue
            row = {'id': item, 'label': spec.label, 'checkable': True,
                   'included': True, 'updateSelected': True}
            if item == self._ENABLE_ITEM:
                row['snapshotOnly'] = True
            else:
                binding = self._legacyPowerBindingView(previous.get(item))
                row.update(bindingKind=binding['kind'], presetName=binding.get('presetName'),
                           fallbackPowers=binding.get('fallbackPowers', {}),
                           presetNames=[c['value'] for c in self._setupModePresetChoices(item)])
            sections.append(row)
        # Each grouped item has its own capture/update checkbox. Power items
        # reuse the common binding selector; ON/OFF is a snapshot only.
        return {'kind': 'power_bindings', 'itemScoped': True,
                'powerMode': self._setupModePowerMode().value, 'sections': sections}

    def prepareSetupModeState(self, fullState, *, captureOptions=None, previousState=None,
                              selectedItems=None):
        mode = self._setupModePowerMode()
        previous = self.getSetupModeStateItemValues(previousState) if previousState else {}
        available = {item.id for item in self.getSetupModeStateItems()}
        selected = set(selectedItems) if selectedItems is not None else available
        if selected - available:
            raise ValueError('Unavailable Laser controls; update group/preset ownership first.')
        options = captureOptions
        if options is None:
            # Manager Add captures newly selected controls Fixed; existing ones
            # preserve their binding. Update never acquires unowned items.
            options = self._buildSetupModeCaptureOptions(previousState, forUpdate=bool(previousState))
        rows = {row['id']: row for row in options.get('sections', [])}
        # Read older API callers' section IDs without reintroducing old ownership.
        aliases = {'live': self._LIVE_ITEM, 'scan': self._SCAN_ITEM,
                   'coupled': self._SCAN_ITEM, 'enabled': self._ENABLE_ITEM}
        rows = {aliases.get(key, key): row for key, row in rows.items()}
        if 'sections' in options and (selectedItems is None or captureOptions is not None):
            selected.intersection_update(rows)
        raw = self._setupModeCapturedItemValues(fullState)
        result = self._emptyGroupedLaserState(mode)
        for item in self.getSetupModeStateItems():
            key = item.id
            if key not in selected or not rows.get(key, {}).get('included', True):
                continue
            if key not in raw or not raw[key]:
                raise ValueError(f'No runtime value for {item.label}')
            if key == self._ENABLE_ITEM:
                result['items'][key] = deepcopy(raw[key])
                result['binaryCapabilities'] = {name: bool(meta['isBinary'])
                    for name, meta in fullState['lasers'].items() if name in raw[key]}
                continue
            prior = self._legacyPowerBindingView(previous.get(key))
            row = dict(rows.get(key) or {'bindingKind': prior['kind'],
                       'presetName': prior.get('presetName')})
            if (prior['kind'] == 'preset' and row.get('bindingKind') == 'preset' and
                    row.get('presetName') == prior.get('presetName')):
                row['fallbackPowers'] = prior.get('fallbackPowers', {})
            else:
                row.pop('fallbackPowers', None)
                if row.get('bindingKind') == 'preset' and row.get('presetName') not in {
                        choice['value'] for choice in self._setupModePresetChoices(key)}:
                    raise ValueError(f'Unavailable Laser preset {row.get("presetName")!r} for {item.label}')
            context = LaserPowerContext.LIVE if key == self._LIVE_ITEM or mode is LaserPowerMode.COUPLED else LaserPowerContext.SCAN
            result['items'][key] = self._makeSetupModePowerBinding(row, raw[key], context)
        return result

    def mergeSetupModeState(self, oldState, candidateState, *, selectedParts=None):
        old = self._groupedLaserState(oldState)
        candidate = self._groupedLaserState(candidateState)
        if selectedParts is None:
            return candidate
        selected = set(selectedParts)
        # Keep the original semantics of untouched power controls. The stable
        # Scan/Powers ID maps across modes; a saved separated Live item remains
        # dormant when it cannot be captured in coupled mode.
        for item in selected:
            if item not in candidate['items']:
                continue
            old['items'][item] = deepcopy(candidate['items'][item])
            if item == self._ENABLE_ITEM:
                old['binaryCapabilities'] = deepcopy(candidate['binaryCapabilities'])
        if (not (oldState or {}) or self._LIVE_ITEM in selected and self._LIVE_ITEM in candidate['items']
                or (self._SCAN_ITEM in selected and self._SCAN_ITEM in candidate['items']
                    and self._LIVE_ITEM not in old['items'])):
            old['capturedPowerMode'] = candidate['capturedPowerMode']
        return old

    def getSetupModeUpdateBindingSection(self, itemId):
        return itemId

    def _describeGroupedLaserItem(self, item, value, mode):
        label = self._setupModeItemLabel(item, mode)
        if item == self._ENABLE_ITEM:
            return [f'{label}:', *(f'  {name}: {self._onOff(active)}' for name, active in value.items())]
        binding = self._canonicalPowerBinding(value)
        title = f'{label}: ' + ('Fixed' if binding['kind'] == 'fixed' else f'Follow {binding["reference"]}')
        try:
            powers, warnings = self._resolveSetupModePowerBinding(binding)
        except Exception as exc:
            return [title, f'  Unavailable: {exc}']
        editor = self._setupModeCompoundEditor()
        return [title, *(f'  {formatCompoundValue({name: power}, editor)}'
                         for name, power in powers.items()),
                *(f'  Warning: {warning}' for warning in warnings)]

    def describeSetupModeUpdate(self, oldState, candidateState):
        old, new = self._groupedLaserState(oldState), self._groupedLaserState(candidateState)
        sections = []
        mode = self._setupModePowerMode()
        available = {spec.id for spec in self.getSetupModeStateItems()}
        for item in dict.fromkeys([*old['items'], *new['items']]):
            # Dormant controls cannot be updated in the current power mode.
            # Compare using a single presentation context: Scan -> Powers is
            # a label change, not a change to the stored power values.
            if item not in available:
                continue
            before, after = old['items'].get(item), new['items'].get(item)
            if before == after:
                lines = []
            else:
                oldLines = self._describeGroupedLaserItem(item, before, mode) if before is not None else []
                newLines = self._describeGroupedLaserItem(item, after, mode) if after is not None else []
                lines = self._orderedSetupModeLineDiff(oldLines, newLines)
            # A refreshed fallback alone is not a runtime change. Follow
            # mismatches are added centrally from the raw runtime snapshot.
            sections.append({'id': item, 'label': self._setupModeItemLabel(item),
                             'changed': bool(lines), 'lines': lines})
        return {'changed': any(s['changed'] for s in sections), 'lines': [],
                'sections': sections, 'notice': None}

    def _groupedLaserApplyTargets(self, state):
        """Return the effective application plan, without hardware writes."""
        grouped = self._groupedLaserState(state)
        items = grouped['items']
        captured = normalizeLaserPowerMode(grouped['capturedPowerMode'])
        current = self._setupModePowerMode()
        live = items.get(self._LIVE_ITEM)
        scan = items.get(self._SCAN_ITEM)
        enabled = deepcopy(items.get(self._ENABLE_ITEM, {}))
        if not isinstance(enabled, dict) or any(not isinstance(active, bool) for active in enabled.values()):
            raise ValueError('Invalid saved Live ON/OFF snapshot')
        warnings = []
        forceOff = False
        if current is LaserPowerMode.COUPLED:
            if live is not None:
                warnings.append('Separated Live powers are not applied in coupled mode.')
            live, scan = scan, None
            forceOff = captured is LaserPowerMode.SEPARATED and live is not None
            if forceOff:
                warnings.append('Separated Scan powers applied to coupled setpoints; affected lasers kept OFF.')
        elif captured is LaserPowerMode.COUPLED and scan is not None:
            warnings.append('Coupled powers applied to Scan only.')
        return grouped, live, scan, enabled, forceOff, warnings

    def applySetupModeState(self, state, *, applyMode, selectedItems=None):
        if applyMode != ComponentStateApplyMode.SETUP_MODE_APPLY:
            return ['Grouped Laser state is supported for named setup modes only.']
        self._requireLaserEditsAllowed()
        if (state or {}).get('granularLaserSetupModeVersion') or (selectedItems is not None and
                set(selectedItems) - {self._LIVE_ITEM, self._SCAN_ITEM, self._ENABLE_ITEM}):
            return [ComponentStateRefusal('Obsolete per-laser Laser controls were not applied; recreate the controls.')]
        if selectedItems is not None:
            state = self.selectSetupModeStateItems(state, selectedItems=selectedItems)
        return self._applyGroupedLaserState(state)

    def _noteSetupModeLaserRefusal(self, name, message):
        capture = self.__dict__.get('_setupModeLaserCommand')
        if capture is not None and capture[0] == name:
            capture[1].append(message)

    def _runSetupModeLaserCommand(self, name, command, *args):
        # Qt's direct same-thread toggle signal does not propagate the return
        # from toggleLaser. Capture explicit refusals just for this command.
        previous = self.__dict__.get('_setupModeLaserCommand')
        refusals = []
        self._setupModeLaserCommand = (name, refusals)
        try:
            result = command(name, *args)
            if refusals or result is False:
                raise RuntimeError('; '.join(refusals) or 'Command was refused')
        finally:
            if previous is None:
                self.__dict__.pop('_setupModeLaserCommand', None)
            else:
                self._setupModeLaserCommand = previous

    def _restoreSetupModeLaserActive(self, name, active):
        self._runSetupModeLaserCommand(name, self.setLaserActive, active)
        if self.getLaserActive(name) != active:
            raise ValueError(f'{"ON" if active else "OFF"} state was not accepted')

    def _restoreSetupModeLaserPower(self, name, value):
        value = self._validateSetupModeDevicePower(name, value)
        self._runSetupModeLaserCommand(name, self.setLaserValue, value)
        if self.getLaserPowerSetting(name, LaserPowerContext.LIVE) != value:
            raise ValueError('Live power setpoint was not accepted')

    def _applyGroupedLaserState(self, state):
        grouped, liveBinding, scanBinding, enabled, forceOff, warnings = self._groupedLaserApplyTargets(state)
        known = dict(self._master.lasersManager)
        failed = set()
        if liveBinding is None and scanBinding is None and self._ENABLE_ITEM not in grouped['items']:
            # A separated Live-only snapshot cannot establish coupled powers.
            if grouped['items']:
                warnings = [ComponentStateRefusal(w) for w in warnings] or [
                    ComponentStateRefusal('No saved Laser controls can be applied in the current power mode.')]
        def resolve(binding, operation):
            if binding is None:
                return {}
            refused = {}
            try:
                powers, notices = self._resolveSetupModePowerBinding(binding, refusals=refused)
                warnings.extend(notices)
                for name, reason in refused.items():
                    warnings.append(ComponentStateRefusal(reason, device=name, operation=operation))
                if operation == 'live_power':
                    failed.update(refused)
                return powers
            except Exception as exc:
                warnings.append(ComponentStateRefusal(f'Cannot resolve Laser powers: {exc}',
                                                       operation=operation))
                return None
        live, scan = resolve(liveBinding, "live_power"), resolve(scanBinding, "scan_power")
        applicablePowers = {name for name, laser in known.items() if not laser.isBinary}
        for label, binding, powers in (('Live', liveBinding, live), ('Scan', scanBinding, scan)):
            if binding is not None and powers is not None:
                missing = applicablePowers - set(powers)
                if missing:
                    warnings.append(f'{label} powers have no saved value for: {", ".join(sorted(missing))}; left unchanged.')
        if self._ENABLE_ITEM in grouped['items']:
            missing = set(known) - set(enabled)
            if missing:
                warnings.append(f'Live ON/OFF has no saved state for: {", ".join(sorted(missing))}; not enabled by this mode.')
        # Disable before writing a controlled Live power when also controlling
        # emission. Power-only changes preserve enable except forced-dark
        # cross-mode conversion and invalid targets (existing safety policy).
        liveNames = set(live or {})
        if liveBinding is not None and live is None:
            failed.update(name for name, laser in known.items() if not laser.isBinary)
        for name in dict.fromkeys([*enabled, *(live or {}), *sorted(failed)]):
            if name not in known:
                warnings.append(ComponentStateRefusal(f'Laser {name!r} unavailable; skipped.',
                                                       device=name, operation='live', code='device_unavailable'))
                continue
            laser = known[name]
            startupFailure = self.__dict__.get('_failedLasers', {}).get(name)
            if (startupFailure is not None or name in self.__dict__.get('_laserStateUnknown', ())
                    or not device_usable(laser)):
                failed.add(name)
                detail = f': {startupFailure}' if startupFailure else ''
                warnings.append(ComponentStateRefusal(f'Laser {name!r} is unavailable{detail}; skipped.',
                                                       device=name, operation='live', code='device_unavailable'))
                continue
            incompatible = (name in grouped['binaryCapabilities'] and
                            grouped['binaryCapabilities'][name] != laser.isBinary)
            if incompatible:
                failed.add(name)
                warnings.append(ComponentStateRefusal(f'Laser {name!r} has changed binary capability; keeping it OFF.',
                                                       device=name, operation='live', code='capability_changed'))
            # Validate before a write; an invalid power must never re-enable.
            if name in liveNames:
                try:
                    self._validateSetupModeDevicePower(name, live[name])
                except Exception as exc:
                    failed.add(name)
                    warnings.append(ComponentStateRefusal(f'Cannot set {name!r} Live power: {exc}',
                                                       device=name, operation='live_power'))
            if ((name in enabled and (not enabled[name] or liveBinding is not None)) or
                    (forceOff and (name in liveNames or name in enabled)) or name in failed):
                try:
                    self._restoreSetupModeLaserActive(name, False)
                except Exception as exc:
                    failed.add(name)
                    warnings.append(ComponentStateRefusal(f'Cannot disable laser {name!r}: {exc}',
                                                       device=name, operation='disable'))
            if name in liveNames and name not in failed:
                try:
                    self._restoreSetupModeLaserPower(name, live[name])
                except Exception as exc:
                    failed.add(name)
                    warnings.append(ComponentStateRefusal(f'Cannot set {name!r} Live power: {exc}',
                                                       device=name, operation='live_power'))
                    try:
                        self._restoreSetupModeLaserActive(name, False)
                    except Exception as disableError:
                        warnings.append(ComponentStateRefusal(f'Cannot disable laser {name!r}: {disableError}',
                                                       device=name, operation='disable'))
        if scan is not None and scanBinding is not None:
            warnings.extend(self._applySetupModeScanPowers(scan))
            self._setSetupModePresetSelection(LaserPowerContext.SCAN, scanBinding)
        if live is not None and liveBinding is not None:
            self._setSetupModePresetSelection(LaserPowerContext.LIVE, liveBinding)
        for name, active in enabled.items():
            if not active or name not in known or forceOff or name in failed:
                continue
            try:
                if not known[name].isBinary:
                    if liveBinding is not None and name not in liveNames:
                        raise ValueError('No resolved Live power')
                    power = self._validateSetupModeDevicePower(name,
                        live[name] if name in liveNames else self.getLaserPowerSetting(name, LaserPowerContext.LIVE))
                    if power <= 0:
                        raise ValueError('Zero is not an emission target')
                self._restoreSetupModeLaserActive(name, True)
            except Exception as exc:
                warnings.append(ComponentStateRefusal(f'Laser {name!r} kept OFF: {exc}',
                                                       device=name, operation='enable'))
                try:
                    self._restoreSetupModeLaserActive(name, False)
                except Exception as disableError:
                    warnings.append(ComponentStateRefusal(f'Cannot disable laser {name!r}: {disableError}',
                                                       device=name, operation='disable'))
        self._refreshPresetControls()
        self._refreshAllLaserRows()
        return warnings

    def _groupedLaserHazards(self, state, context):
        grouped, liveBinding, _, enabled, forceOff, _ = self._groupedLaserApplyTargets(state)
        # For a sequence, later modes may enable a laser whose power was set
        # while it was OFF. Warn conservatively about such Live targets.
        sequence = bool((context or {}).get('setupModeSequence') or
                        (context or {}).get('applySource') == 'smart_microscopy')
        if forceOff and not sequence:
            return []
        powers = {}
        if liveBinding is not None:
            try:
                refused = {}
                powers, _ = self._resolveSetupModePowerBinding(liveBinding, refusals=refused)
            except Exception:
                return []  # application will not enable an unresolved analog target
            enabled = {name: active for name, active in enabled.items() if name not in refused}
        threshold = float((context or {}).get('laserPowerThresholdMw', 50.0))
        known = dict(self._master.lasersManager)
        result = []
        for name in set(powers) | set(enabled):
            laser = known.get(name)
            if laser is None or laser.isBinary or not self._isMilliwattUnit(laser.valueUnits):
                continue
            try:
                active = (enabled[name] if name in enabled else
                          (name in self.__dict__.get('_laserEnableUnverified', ())
                           or self.getLaserActive(name)))
            except Exception:
                active = True  # conservative when current emission state is unavailable
            if not active and not (sequence and name in powers):
                continue
            try:
                power = self._validateSetupModeDevicePower(name, powers[name] if name in powers
                    else self.getLaserPowerSetting(name, LaserPowerContext.LIVE))
            except Exception:
                continue
            if power > threshold:
                result.append({'severity': 'warning', 'kind': 'high_laser_power',
                    'message': f'Laser {name}: {power} mW exceeds {threshold} mW threshold',
                    'details': {'laserName': name, 'value': power, 'units': 'mW', 'threshold': threshold}})
        return result

    @staticmethod
    def _capturedEffectiveScanPowers(fullState, livePowers):
        """Resolve effective Scan powers using only the captured runtime state."""
        overrides = dict((fullState or {}).get('scanPowers') or {})
        powers = {}
        for laserName, liveValue in dict(livePowers or {}).items():
            if laserName in overrides and overrides[laserName] is not None:
                provenance = (fullState.get('scanPowerProvenance') or {}).get(laserName, {})
                powers[laserName] = ({**deepcopy(provenance), 'value': overrides[laserName]}
                                     if provenance else overrides[laserName])
            else:
                powers[laserName] = deepcopy(liveValue)
        return powers

    @staticmethod
    def _canonicalPowerBinding(binding):
        binding = binding or {'kind': 'snapshot', 'powers': {}}
        if binding.get('kind') == 'snapshot':
            binding = {'kind': 'fixed', 'value': binding.get('powers') or {}}
        elif binding.get('kind') == 'preset':
            result = {'kind': 'follow', 'reference': binding.get('presetName')}
            if 'fallbackPowers' in binding:
                result['fallback'] = binding['fallbackPowers'] or {}
            binding = result
        return normalizeBinding(binding)

    @staticmethod
    def _normalizeSetupModePower(value):
        if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
            raise ValueError('Laser power must be a finite number')
        return value if isinstance(value, (int, float)) else float(value)

    def _validateSetupModeDevicePower(self, name, value):
        """Validate against today's device, including values from saved fallbacks."""
        value = self._normalizeSetupModePower(value)
        manager = self._master.lasersManager[name]
        if manager.isBinary:
            raise ValueError(f'Laser {name!r} is binary and has no power setpoint')
        refusal = _laserValueRefusal(name, manager, value)
        if refusal:
            raise ValueError(refusal)
        return value

    def _normalizeSetupModePowers(self, powers):
        if not isinstance(powers, dict):
            raise ValueError('Expected a mapping of laser powers')
        return {name: self._normalizeSetupModePower(value) for name, value in powers.items()}

    def _setupModePresetPowers(self, name):
        _context, preset = self._presetDefinition(name)
        if preset is None:
            raise ReferenceUnavailable(f'Laser preset "{name}" is unavailable')
        entries = self._serializePresetPowers(preset)
        return {name: entry if set(entry) != {'value'} else entry['value']
                for name, entry in entries.items()}

    def _normalizeSavedPowerEntries(self, powers):
        if not isinstance(powers, dict):
            raise ValueError('Expected a mapping of laser powers')
        # Do not reinterpret a saved value during capture or fallback refresh.
        # Validate its shape/number, not the current calibration or range.
        entries = {}
        for name, value in powers.items():
            entry = self._savedPowerEntry(value)
            entry['value'] = self._normalizeSetupModePower(entry.get('value'))
            # Preserve the compact legacy shape when no provenance is known.
            entries[name] = entry if set(entry) != {'value'} else entry['value']
        return entries

    def _makeSetupModePowerBinding(self, options, currentPowers, context):
        # Keep the existing Laser capture UI schema until the shared editor is
        # introduced. Saved values now use the same envelope as other bindings.
        options = options or {}
        kind = options.get('bindingKind', 'snapshot')
        if kind == 'snapshot':
            return captureBinding(currentPowers, BindingSpec(self._setupModePresetPowers,
                                                               self._normalizeSavedPowerEntries))
        if kind != 'preset':
            raise ValueError(f'Unsupported laser binding kind {kind!r}')
        name = options.get('presetName')
        prior = None
        if 'fallbackPowers' in options:
            # prepareSetupModeState retains this field only for the same saved
            # reference. An empty legacy fallback must not turn an existing
            # unresolved binding into a new reference or invent a power.
            prior = {'kind': 'follow', 'reference': name}
            if options['fallbackPowers']:
                prior['fallback'] = options['fallbackPowers']

        def reference(key):
            values = self._setupModePresetPowers(key)
            # Existing Laser presets may be partial. Fill unsupplied laser
            # entries from a previous fallback, or initially from the snapshot.
            # Preset-provided values always win, never the live setpoint.
            complete = dict(currentPowers or {})
            if prior:
                complete.update(prior.get('fallback', {}))
            complete.update(values)
            return complete
        return captureBinding(currentPowers, BindingSpec(reference, self._normalizeSavedPowerEntries),
                              previousBinding=prior, kind='follow', reference=name)

    def _selectedSetupModePowerEntries(self, binding):
        """Select saved entries before interpreting any numerical setpoint.

        A missing preset/entry uses its own fallback; an existing invalid entry
        does not. Preserve complete entries, including unused fallback metadata.
        """
        binding = self._canonicalPowerBinding(binding)
        if binding['kind'] == 'fixed':
            entries = binding['value']
            if not isinstance(entries, dict):
                raise ValueError('Expected a mapping of laser powers')
            return deepcopy(entries), []
        fallback = binding.get('fallback', {})
        if not isinstance(fallback, dict):
            raise ValueError('Expected a mapping of fallback laser powers')
        reference = binding['reference']
        try:
            preset = self._setupModePresetPowers(reference)
            missing = None
        except ReferenceUnavailable as exc:
            if not fallback:
                raise
            preset, missing = {}, str(exc)
        warnings = []
        for name in fallback:
            if name not in preset:
                reason = missing or f'Laser preset "{reference}" has no value for {name}'
                warnings.append(f'{reason}; using saved fallback value.')
        return {**deepcopy(fallback), **deepcopy(preset)}, list(dict.fromkeys(warnings))

    def _resolveSetupModePowerBinding(self, binding, *, refusals=None, referenceWarnings=None):
        entries, missing = self._selectedSetupModePowerEntries(binding)
        if referenceWarnings is not None:
            referenceWarnings.extend(missing)
        powers, warnings = {}, list(missing)
        for name, entry in entries.items():
            value, notice, refusal = self._resolveSavedLaserPower(name, entry)
            if refusal:
                if refusals is None:
                    raise ValueError(refusal)
                refusals[name] = refusal
                continue
            if notice is not None:
                warnings.append(notice)
            powers[name] = value
        return powers, warnings

    @staticmethod
    def _legacyPowerBindingView(binding):
        """Project canonical persisted data to the existing UI/summary schema."""
        binding = LaserController._canonicalPowerBinding(binding)
        if binding['kind'] == 'fixed':
            return {'kind': 'snapshot', 'powers': binding['value']}
        return {'kind': 'preset', 'presetName': binding['reference'],
                'fallbackPowers': binding.get('fallback', {})}

    def _normalizeSetupModeState(self, state, *, warnAmbiguous=True):
        """Normalize v2 and historical Laser setup-mode payloads."""
        state = state or {}
        if state.get('laserSetupModeStateVersion') == self.laserSetupModeStateVersion:
            return deepcopy(state), []

        warnings = []
        lasers = deepcopy(state.get('lasers') or {})
        modulation = deepcopy(state.get('modulation') or {})
        livePowers = {
            name: self._savedPowerEntry(item)
            for name, item in lasers.items()
            if isinstance(item, dict) and not item.get('isBinary') and item.get('value') is not None
        }
        provenance = state.get('scanPowerProvenance') or {}
        scanPowers = {name: ({**deepcopy(provenance[name]), 'value': value}
                             if provenance.get(name) else value)
                      for name, value in (state.get('scanPowers') or {}).items() if value is not None}
        scanPreset = state.get('scanDefaultPreset') or state.get('scanPreset')
        meaningfulScan = bool(scanPowers) or bool(scanPreset)

        if meaningfulScan:
            normalized = {
                'laserSetupModeStateVersion': self.laserSetupModeStateVersion,
                'capturedPowerMode': 'separated',
                'laserOrder': list(state.get('laserOrder') or lasers.keys()),
                'live': {
                    'included': True,
                    'powerBinding': {'kind': 'snapshot', 'powers': livePowers},
                    'lasers': lasers,
                    'modulation': modulation,
                },
                'scan': {'included': True},
            }
            if scanPreset:
                fallback = dict(livePowers)
                fallback.update(scanPowers)
                normalized['scan']['powerBinding'] = {
                    'kind': 'preset',
                    'presetName': scanPreset,
                    'presetContextAtCapture': 'scan',
                    'fallbackPowers': fallback,
                }
            else:
                effective = dict(livePowers)
                effective.update(scanPowers)
                normalized['scan']['powerBinding'] = {
                    'kind': 'snapshot', 'powers': effective
                }
            return normalized, warnings

        if warnAmbiguous and any(
            key in state for key in ('livePreset', 'scanPreset', 'scanPowers')
        ):
            warnings.append(
                'Historical Laser setup-mode state did not record its power policy; '
                'it was interpreted as coupled because no explicit Scan state was saved.'
            )
        normalized = {
            'laserSetupModeStateVersion': self.laserSetupModeStateVersion,
            'capturedPowerMode': 'coupled',
            'laserOrder': list(state.get('laserOrder') or lasers.keys()),
            'coupled': {
                'powerBinding': {'kind': 'snapshot', 'powers': livePowers},
                'lasers': lasers,
                'modulation': modulation,
            },
        }
        return normalized, warnings

    def _setupModeApplyPlan(self, state):
        """Compute cross-mode semantics before any hardware is touched."""
        normalized, warnings = self._normalizeSetupModeState(state)
        captured = normalizeLaserPowerMode(normalized.get('capturedPowerMode'))
        current = normalizeLaserPowerMode(getattr(self, '_powerMode', LaserPowerMode.COUPLED))
        plan = {
            'state': normalized,
            'captured': captured,
            'current': current,
            'applyLive': False,
            'applyScan': False,
            'applyCoupled': False,
            'coupledMustRemainOff': False,
            'warnings': list(warnings),
        }

        if captured is current:
            if current is LaserPowerMode.COUPLED:
                plan['applyCoupled'] = True
            else:
                plan['applyLive'] = bool((normalized.get('live') or {}).get('included'))
                plan['applyScan'] = bool((normalized.get('scan') or {}).get('included'))
            return plan

        if captured is LaserPowerMode.COUPLED and current is LaserPowerMode.SEPARATED:
            plan['applyScan'] = True
            plan['warnings'].append(
                'Laser setup mode was saved with coupled power; its power was applied '
                'to Scan only and current Live illumination was left unchanged.'
            )
            return plan

        # Separated saved -> coupled current: Scan wins; Live is never promoted.
        scanIncluded = bool((normalized.get('scan') or {}).get('included'))
        liveIncluded = bool((normalized.get('live') or {}).get('included'))
        if scanIncluded:
            plan['applyCoupled'] = True
            plan['coupledMustRemainOff'] = True
            if liveIncluded:
                plan['warnings'].append(
                    'Laser setup mode was saved with separated power. Scan power was '
                    'applied to the coupled setpoint while lasers were kept OFF; '
                    'saved Live state was not applied.'
                )
            else:
                plan['warnings'].append(
                    'Separated Scan power was applied to the coupled setpoint while '
                    'lasers were kept OFF.'
                )
        else:
            plan['warnings'].append(
                'This setup mode contains only separated Live laser state, but the '
                'current setup uses coupled laser power. Laser state was not applied.'
            )
        return plan

    def _applySetupModeLiveSection(self, section, powers, *, forceOff=False, refused=None):
        warnings = []
        knownLasers = {name for name, _ in self._master.lasersManager}
        lasers = section.get('lasers') or {}
        modulationByLaser = section.get('modulation') or {}

        # Include power-only entries (for example Scan -> coupled conversion)
        # even when the saved section intentionally has no Live metadata.
        names = list(lasers.keys())
        for name in dict.fromkeys([*powers, *(refused or {})]):
            if name not in names:
                names.append(name)

        for laserName in names:
            if laserName not in knownLasers:
                warnings.append(ComponentStateRefusal(f'Laser "{laserName}" not present in current setup; skipped.',
                                                       device=laserName, operation='live', code='device_unavailable'))
                continue
            manager = self._master.lasersManager[laserName]
            if (laserName in self.__dict__.get('_failedLasers', {})
                    or laserName in self.__dict__.get('_laserStateUnknown', ())
                    or not device_usable(manager)):
                warnings.append(ComponentStateRefusal(f'Laser "{laserName}" is unavailable; skipped.',
                                                       device=laserName, operation='live', code='device_unavailable'))
                continue
            laserState = lasers.get(laserName) or {}
            savedBinary = bool(laserState.get('isBinary', manager.isBinary))
            binary = manager.isBinary
            incompatible = savedBinary != binary
            targetEnabled = bool(laserState.get('enabled', False)) and not forceOff
            value = powers.get(laserName)
            if targetEnabled and not binary:
                numericValue = self._asFloat(value)
                if numericValue is not None and numericValue <= 0:
                    targetEnabled = False

            restoreFailed = bool(laserName in (refused or {}) or
                                 (targetEnabled and not binary and value is None))
            if restoreFailed:
                warnings.append(ComponentStateRefusal(f'No resolved power for laser "{laserName}"; keeping it OFF.',
                                                       device=laserName, operation='live_power'))
            try:
                self._restoreSetupModeLaserActive(laserName, False)
            except Exception as e:
                warnings.append(ComponentStateRefusal(f'Failed to disable laser "{laserName}" before restore: {e}',
                                                       device=laserName, operation='disable'))
                continue

            if laserName in (refused or {}):
                continue
            if incompatible:
                warnings.append(ComponentStateRefusal(f'Laser "{laserName}" has changed binary capability; keeping it OFF.',
                                                       device=laserName, operation='live', code='capability_changed'))
                continue

            if not binary and value is not None:
                try:
                    self._restoreSetupModeLaserPower(laserName, value)
                except Exception as e:
                    restoreFailed = True
                    warnings.append(ComponentStateRefusal(f'Failed to restore value for laser "{laserName}": {e}',
                                                       device=laserName, operation='live_power'))

            modulation = modulationByLaser.get(laserName) or {}
            if modulation and not forceOff:
                module = self._widget.laserModules.get(laserName)
                if not self._laserModuleSupportsModulation(module):
                    restoreFailed = True
                    warnings.append(ComponentStateRefusal(
                        f'Laser "{laserName}" has no modulation controls; modulation state was not applied.', device=laserName, operation="modulation"))
                else:
                    freq = modulation.get('frequency')
                    if freq is not None:
                        try:
                            self.frequencyChanged(laserName, freq)
                        except Exception as e:
                            restoreFailed = True
                            warnings.append(ComponentStateRefusal(
                                f'Failed to restore modulation frequency for laser "{laserName}": {e}', device=laserName, operation="modulation"))
                    duty = modulation.get('dutyCycle')
                    if duty is not None:
                        try:
                            self.dutyCycleChanged(laserName, duty)
                        except Exception as e:
                            restoreFailed = True
                            warnings.append(ComponentStateRefusal(
                                f'Failed to restore modulation duty cycle for laser "{laserName}": {e}', device=laserName, operation="modulation"))
                    if 'enabled' in modulation:
                        try:
                            enabled = bool(modulation.get('enabled'))
                            self.toggleModulation(laserName, enabled)
                            self._widget.setModulationEnabled(
                                laserName, enabled, emitSignal=False
                            )
                        except Exception as e:
                            restoreFailed = True
                            warnings.append(ComponentStateRefusal(
                                f'Failed to restore modulation enable state for laser "{laserName}": {e}', device=laserName, operation="modulation"))

            if targetEnabled and not restoreFailed:
                try:
                    self._restoreSetupModeLaserActive(laserName, True)
                except Exception as e:
                    warnings.append(ComponentStateRefusal(f'Failed to enable laser "{laserName}" after restore: {e}',
                                                       device=laserName, operation='enable'))
        return warnings

    def _applySetupModeScanPowers(self, powers):
        warnings = []
        knownLasers = {name for name, _ in self._master.lasersManager}
        for laserName, value in dict(powers or {}).items():
            if laserName not in knownLasers:
                warnings.append(ComponentStateRefusal(
                    f'Scan power references laser "{laserName}" not present in current setup; skipped.',
                    device=laserName, operation='scan_power', code='device_unavailable'))
                continue
            if self._master.lasersManager[laserName].isBinary:
                warnings.append(ComponentStateRefusal(f'Scan power references binary laser "{laserName}"; skipped.',
                                                       device=laserName, operation='scan_power', code='capability_changed'))
                continue
            try:
                self._setScanPowerValue(laserName, self._validateSetupModeDevicePower(laserName, value))
            except Exception as e:
                warnings.append(ComponentStateRefusal(f'Failed to restore Scan power for laser "{laserName}": {e}',
                                                       device=laserName, operation='scan_power'))
        return warnings

    def _applySetupModeStateV2(self, state):
        plan = self._setupModeApplyPlan(state)
        normalized = plan['state']
        warnings = list(plan['warnings'])
        captured = plan['captured']
        if warnings and not any(plan[key] for key in ('applyLive', 'applyScan', 'applyCoupled')):
            warnings = [ComponentStateRefusal(w) for w in warnings]

        def resolve(section, operation):
            refused = {}
            try:
                powers, notices = self._resolveSetupModePowerBinding(
                    section.get('powerBinding'), refusals=refused)
                warnings.extend(notices)
            except Exception as exc:
                warnings.append(ComponentStateRefusal(f'Cannot resolve Laser powers: {exc}',
                                                       operation=operation))
                powers = {}
                if operation == 'live_power':
                    refused.update({name: str(exc) for name, manager in self._master.lasersManager
                                    if not manager.isBinary})
            warnings.extend(ComponentStateRefusal(reason, device=name, operation=operation)
                            for name, reason in refused.items())
            return powers, refused

        if plan['applyLive']:
            section = normalized.get('live') or {}
            powers, refused = resolve(section, 'live_power')
            warnings.extend(self._applySetupModeLiveSection(section, powers, refused=refused))
            self._setSetupModePresetSelection(LaserPowerContext.LIVE, section.get('powerBinding'))

        if plan['applyScan']:
            section = (
                normalized.get('scan') or {}
                if captured is LaserPowerMode.SEPARATED
                else normalized.get('coupled') or {}
            )
            powers, refused = resolve(section, 'scan_power')
            warnings.extend(self._applySetupModeScanPowers(powers))
            self._setSetupModePresetSelection(LaserPowerContext.SCAN, section.get('powerBinding'))

        if plan['applyCoupled']:
            if captured is LaserPowerMode.COUPLED:
                section = normalized.get('coupled') or {}
            else:
                section = normalized.get('scan') or {}
            powers, refused = resolve(section, 'live_power')
            if plan['coupledMustRemainOff']:
                warnings.extend(self._applySetupModeLiveSection({}, powers, forceOff=True, refused=refused))
            else:
                warnings.extend(self._applySetupModeLiveSection(section, powers, refused=refused))
            self._setSetupModePresetSelection(LaserPowerContext.LIVE, section.get('powerBinding'))

        self._refreshPresetControls()
        self._refreshAllLaserRows()
        return warnings

    def _setSetupModePresetSelection(self, context, binding):
        binding = self._legacyPowerBindingView(binding)
        presetName = binding.get('presetName') if binding.get('kind') == 'preset' else None
        if self._isSeparatedPowerMode():
            self._setSelectedPresetName(context, presetName)
        else:
            self._selectedCoupledPreset = presetName

    def _setupModeHazardState(self, state):
        """Return (laser metadata, resolved powers) only when apply can emit."""
        plan = self._setupModeApplyPlan(state)
        normalized = plan['state']
        if plan['current'] is LaserPowerMode.COUPLED:
            if not plan['applyCoupled'] or plan['coupledMustRemainOff']:
                return {}, {}, []
            section = normalized.get('coupled') or {}
        else:
            if not plan['applyLive']:
                return {}, {}, []
            section = normalized.get('live') or {}
        try:
            powers, warnings = self._resolveSetupModePowerBinding(section.get('powerBinding'), refusals={})
        except Exception:
            return {}, {}, []
        return section.get('lasers') or {}, powers, warnings

    def _setupModePresetReferences(self, presetName):
        backend = getattr(self, '_setupModeController', None)
        if backend is None:
            return []
        references = []
        for record in backend.getSetupModeComponentStates(self.componentName):
            if self._stateReferencesPreset(record.get('state'), presetName):
                references.append(record.get('modeName'))
        return references

    def _stateReferencesPreset(self, state, presetName):
        state = state or {}
        if state.get('laserSetupModeStateVersion') == LaserController.groupedLaserSetupModeVersion:
            return any(binding.get('kind') == 'follow' and binding.get('reference') == presetName
                       for item, binding in state['items'].items() if item in (self._LIVE_ITEM, self._SCAN_ITEM))
        if state.get('laserSetupModeStateVersion') == self.laserSetupModeStateVersion:
            for sectionName in ('coupled', 'live', 'scan'):
                binding = (state.get(sectionName) or {}).get('powerBinding') or {}
                if self._legacyPowerBindingView(binding).get('presetName') == presetName:
                    return True
            return False
        return any(
            state.get(key) == presetName
            for key in ('scanDefaultPreset', 'currentPreset', 'livePreset', 'scanPreset')
        )

    def _rewriteSetupModePresetReferences(self, oldName, newName):
        backend = getattr(self, '_setupModeController', None)
        if backend is None:
            return []
        updated = []
        for record in backend.getSetupModeComponentStates(self.componentName):
            modeName = record.get('modeName')
            state = deepcopy(record.get('state') or {})
            changed = False
            if state.get('laserSetupModeStateVersion') == LaserController.groupedLaserSetupModeVersion:
                for item, binding in state['items'].items():
                    if (item in (self._LIVE_ITEM, self._SCAN_ITEM) and binding.get('kind') == 'follow'
                            and binding.get('reference') == oldName):
                        binding['reference'] = newName
                        changed = True
            elif state.get('laserSetupModeStateVersion') == self.laserSetupModeStateVersion:
                for sectionName in ('coupled', 'live', 'scan'):
                    binding = (state.get(sectionName) or {}).get('powerBinding') or {}
                    if self._legacyPowerBindingView(binding).get('presetName') == oldName:
                        binding['reference' if binding.get('kind') == 'follow' else 'presetName'] = newName
                        changed = True
            else:
                for key in ('scanDefaultPreset', 'currentPreset', 'livePreset', 'scanPreset'):
                    if state.get(key) == oldName:
                        state[key] = newName
                        changed = True
            if changed:
                backend.replaceSetupModeComponentState(modeName, self.componentName, state)
                updated.append(modeName)
        return updated

    # Unified State Persistence Interface (StatefulComponentMixin)
    
    def getComponentState(self) -> dict:
        """Snapshot current laser state for both startup and setup modes.
        
        Returns a JSON-serializable dict with structure expected by the
        existing SetupModesController summarizer (lifted in describeComponentState).
        
        ``currentPreset`` remains as the legacy alias for the Live preset.
        New state also records ``livePreset``, ``scanPreset`` and only the
        explicit ``scanPowers`` overrides. Missing Scan values continue to
        follow Live dynamically.
        """
        livePreset = getattr(self, '_selectedPresetByContext', {}).get(
            LaserPowerContext.LIVE
        )
        scanPreset = getattr(self, '_selectedPresetByContext', {}).get(
            LaserPowerContext.SCAN
        )
        coupledPreset = getattr(self, '_selectedCoupledPreset', None)
        state = {
            'lasers': {},
            'laserOrder': [],
            # Historical currentPreset is retained as the coupled/single-view
            # selection. Live and Scan keep independent selections so changing
            # the configured laser power mode does not overwrite either side.
            'currentPreset': coupledPreset,
            'livePreset': livePreset,
            'scanPreset': scanPreset,
            'scanPowers': dict(getattr(self, '_scanPowerValues', {})),
            'scanPowerProvenance': {},
            'modulation': {}
        }
        
        for lName, lManager in self._master.lasersManager:
            state['laserOrder'].append(lName)
            value = (self.getLaserPowerSetting(lName, LaserPowerContext.LIVE)
                     if not lManager.isBinary else None)
            state['lasers'][lName] = {
                'enabled': self._widget.isLaserActive(lName),
                'value': value,
                'isBinary': lManager.isBinary,
                'valueUnits': lManager.valueUnits
            }
            if not lManager.isBinary:
                state['lasers'][lName].update(self._captureSavedLaserPower(lName, value))
                scanValue = state['scanPowers'].get(lName)
                if scanValue is not None:
                    entry = self._captureSavedLaserPower(lName, scanValue)
                    state['scanPowerProvenance'][lName] = {key: val for key, val in entry.items()
                                                           if key != 'value'}

            module = self._widget.laserModules.get(lName)
            if self._laserModuleSupportsModulation(module):
                state['modulation'][lName] = {
                    'enabled': self._laserModuleModulationEnabled(module),
                    'frequency': module.getFrequency(),
                    'dutyCycle': module.getDutyCycle(),
                }
        
        return state
    
    def applyComponentState(self, state: dict, *, applyMode: ComponentStateApplyMode) -> list[str]:
        """Restore laser state from a snapshot.

        Power and modulation values are restored in both persistence modes.
        Setup-mode application additionally restores ON/OFF state, with OFF
        targets made dark before any power write and ON targets enabled only
        after their power/modulation state has been restored. Startup restore
        never enables lasers.
        """
        self._requireLaserEditsAllowed()
        if applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY:
            return (self._applyGroupedLaserState(state)
                    if state.get('laserSetupModeStateVersion') == LaserController.groupedLaserSetupModeVersion
                    else ([ComponentStateRefusal('Obsolete per-laser Laser controls were not applied; recreate the controls.')]
                          if state.get('granularLaserSetupModeVersion') else self._applySetupModeStateV2(state)))

        warnings = []
        known_lasers = {name for name, _ in self._master.lasersManager}
        lasers = state.get('lasers', {})

        # Scan state is software-only. Treat a missing key from an old saved
        # state as "no explicit Scan overrides", i.e. fallback to Live.
        restoredScanPowers = {}
        for lName, value in (state.get('scanPowers') or {}).items():
            if lName not in known_lasers:
                warnings.append(
                    f'Scan power references laser "{lName}" not present in current setup; skipped.'
                )
                continue
            if self._master.lasersManager[lName].isBinary:
                warnings.append(
                    f'Scan power references binary laser "{lName}"; skipped.'
                )
                continue
            # None means no override; zero is an explicit Scan power.
            if value is None:
                continue
            provenance = (state.get('scanPowerProvenance') or {}).get(lName, {})
            value, notice, refusal = self._resolveSavedLaserPower(
                lName, {**provenance, 'value': value}, what='Saved Scan power')
            if notice is not None:
                warnings.append(notice)
            if refusal:
                if notice is None or str(notice) != refusal:
                    warnings.append(f'Saved Scan power: {refusal}; skipped.')
                continue
            restoredScanPowers[lName] = value
        self._scanPowerValues = restoredScanPowers
        self._publishAllScanPowers()

        for lName, laserState in lasers.items():
            if lName not in known_lasers:
                warnings.append(f'Laser "{lName}" not present in current setup; skipped.')
                continue

            lManager = self._master.lasersManager[lName]
            savedBinary = bool(laserState.get('isBinary', lManager.isBinary))
            targetEnabled = bool(laserState.get('enabled', False))
            value = laserState.get('value')

            # A non-binary zero-power target is effectively OFF even if an old
            # snapshot says enabled=True. Keep zero as a real value to restore.
            if targetEnabled and not savedBinary:
                numericValue = self._asFloat(value)
                if numericValue is not None and numericValue <= 0:
                    targetEnabled = False

            restoreFailed = False

            # Setup-mode application always makes the affected laser dark
            # before changing its Live setpoint or modulation state. This makes
            # OFF targets safe and gives ON targets a real "enable last"
            # ordering rather than assuming the laser happened to be off.
            if applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY:
                try:
                    self.setLaserActive(lName, False)
                except Exception as e:
                    warnings.append(f'Failed to disable laser "{lName}" before restore: {e}')
                    # Do not write a new setpoint if darkness could not be
                    # established first.
                    continue

            if (applyMode == ComponentStateApplyMode.STARTUP_RESTORE
                    and not savedBinary and value is not None
                    and not getattr(self._master.lasersManager[lName],
                                    'hasEmissionSwitch', True)):
                # The value of a laser without an emission switch (an analog
                # line alone) is its emission: restoring it would switch the
                # laser on at start-up. It stays at its dark start-up value.
                numericValue = self._asFloat(value)
                if numericValue is not None and numericValue > 0:
                    warnings.append(
                        f'Laser "{lName}" has no emission switch: its saved '
                        f'power ({numericValue:g}) was not restored at '
                        f'start-up, it stays off until you set it.')
                value = None

            if not savedBinary and value is not None:
                value, notice, refusal = self._resolveSavedLaserPower(lName, laserState)
                if notice is not None:
                    warnings.append(notice)
                if refusal:
                    restoreFailed = True
                    if notice is None or str(notice) != refusal:
                        warnings.append(f'Saved value: {refusal}; skipped.')
                else:
                    try:
                        if self.setLaserValue(lName, value) is False:
                            raise RuntimeError('Power command was refused')
                    except Exception as e:
                        restoreFailed = True
                        warnings.append(f'Failed to restore value for laser "{lName}": {e}')

            modulation = state.get('modulation', {}).get(lName, {})
            if modulation:
                module = self._widget.laserModules.get(lName)
                if not self._laserModuleSupportsModulation(module):
                    restoreFailed = True
                    warnings.append(
                        f'Laser "{lName}" has no modulation controls; modulation state was not applied.'
                    )
                else:
                    freq = modulation.get('frequency')
                    if freq is not None:
                        try:
                            self.frequencyChanged(lName, freq)
                        except Exception as e:
                            restoreFailed = True
                            warnings.append(
                                f'Failed to restore modulation frequency for laser "{lName}": {e}'
                            )

                    dc = modulation.get('dutyCycle')
                    if dc is not None:
                        try:
                            self.dutyCycleChanged(lName, dc)
                        except Exception as e:
                            restoreFailed = True
                            warnings.append(
                                f'Failed to restore modulation duty cycle for laser "{lName}": {e}'
                            )

                    if 'enabled' in modulation:
                        try:
                            modEnabled = bool(modulation.get('enabled'))
                            self.toggleModulation(lName, modEnabled)
                            self._widget.setModulationEnabled(
                                lName, modEnabled, emitSignal=False
                            )
                        except Exception as e:
                            restoreFailed = True
                            warnings.append(
                                f'Failed to restore modulation enable state for laser "{lName}": {e}'
                            )

            # ON is the final action and only happens after a complete restore.
            # If a value/modulation step failed, the laser stays fail-closed.
            if (
                applyMode == ComponentStateApplyMode.SETUP_MODE_APPLY
                and targetEnabled
                and not restoreFailed
            ):
                try:
                    self.setLaserActive(lName, True)
                except Exception as e:
                    warnings.append(f'Failed to enable laser "{lName}" after restore: {e}')

        if (
            applyMode == ComponentStateApplyMode.STARTUP_RESTORE
            and any(laserState.get('enabled', False) for laserState in lasers.values())
        ):
            # By design (a start never switches a laser on), so it is not
            # a failure to report at every start: logged, not shown.
            from imswitch.imcommon.model.state_contracts import RestoreWarning
            warnings.append(RestoreWarning(
                'Laser enable states not restored in startup mode.', critical=False))

        # Restore preset selections without applying their powers. Selection
        # identities are independent so changing the configured laser power mode
        # does not lose the dormant separated selections.
        allPresets = getattr(self._setupInfo, 'laserPresets', {})
        currentPreset = state.get('currentPreset')
        livePreset = state.get('livePreset')
        scanPreset = state.get('scanPreset')

        self._selectedCoupledPreset = (
            currentPreset if currentPreset in allPresets else None
        )
        self._selectedPresetByContext[LaserPowerContext.LIVE] = (
            livePreset
            if livePreset in allPresets
            and self._presetContext(livePreset) is LaserPowerContext.LIVE
            else None
        )
        self._selectedPresetByContext[LaserPowerContext.SCAN] = (
            scanPreset
            if scanPreset in allPresets
            and self._presetContext(scanPreset) in (None, LaserPowerContext.SCAN)
            else None
        )

        # Compatibility with state saved before contextual selections existed.
        # An unspecified historical currentPreset belongs to Scan when the
        # setup now runs separated, matching unspecified-preset visibility.
        if livePreset is None and scanPreset is None and currentPreset in allPresets:
            presetContext = self._presetContext(currentPreset)
            if presetContext is LaserPowerContext.LIVE:
                self._selectedPresetByContext[LaserPowerContext.LIVE] = currentPreset
            elif presetContext in (None, LaserPowerContext.SCAN):
                self._selectedPresetByContext[LaserPowerContext.SCAN] = currentPreset

        self._refreshPresetControls()
        self._refreshAllLaserRows()
        return warnings

    def _describeSetupModeStateV2(self, state):
        summaries = []
        mode = state.get('capturedPowerMode', 'coupled')

        def binding_text(binding):
            binding = self._legacyPowerBindingView(binding)
            if binding.get('kind') == 'preset':
                return f'Follow preset "{binding.get("presetName")}"'
            return 'Snapshot current powers'

        def append_powers(prefix, binding, laserMeta=None):
            binding = self._legacyPowerBindingView(binding)
            powers = (
                binding.get('fallbackPowers')
                if binding.get('kind') == 'preset'
                else binding.get('powers')
            ) or {}
            summaries.append(f'{prefix} source: {binding_text(binding)}')
            for laserName in state.get('laserOrder') or powers.keys():
                if laserName not in powers:
                    continue
                units = ''
                if laserMeta and isinstance(laserMeta.get(laserName), dict):
                    units = laserMeta[laserName].get('valueUnits') or ''
                unitText = f' {units}' if units else ''
                summaries.append(
                    f'  {laserName}: {self._fmt(self._savedPowerEntry(powers[laserName]).get("value"))}{unitText}'
                )

        if mode == 'coupled':
            section = state.get('coupled') or {}
            append_powers('Power', section.get('powerBinding'), section.get('lasers') or {})
            for laserName, laserState in self._savedLaserItemsInDisplayOrder(
                section.get('lasers') or {}, state
            ):
                summaries.append(
                    f'  {laserName}: {self._onOff(laserState.get("enabled"))}'
                )
            return summaries or ['no laser state']

        live = state.get('live') or {}
        scan = state.get('scan') or {}
        if live.get('included'):
            summaries.append('Live:')
            append_powers('  Power', live.get('powerBinding'), live.get('lasers') or {})
            for laserName, laserState in self._savedLaserItemsInDisplayOrder(
                live.get('lasers') or {}, state
            ):
                summaries.append(
                    f'  {laserName}: {self._onOff(laserState.get("enabled"))}'
                )
        else:
            summaries.append('Live: not saved')

        if scan.get('included'):
            summaries.append('Scan:')
            append_powers('  Power', scan.get('powerBinding'))
        else:
            summaries.append('Scan: not saved')
        return summaries or ['no laser state']

    @staticmethod
    def _orderedSetupModeLineDiff(oldLines, newLines):
        oldLines = list(oldLines or [])
        newLines = list(newLines or [])
        removed = [line for line in oldLines if line not in newLines]
        added = [line for line in newLines if line not in oldLines]
        return [*(f'- {line}' for line in removed), *(f'+ {line}' for line in added)]

    def _describeSetupModeSection(self, state, sectionId):
        state = state or {}
        section = state.get(sectionId) or {}
        if not section.get('included'):
            return ['not saved']

        binding = self._legacyPowerBindingView(section.get('powerBinding'))
        if binding.get('kind') == 'preset':
            lines = [f'Power source: Follow preset "{binding.get("presetName")}"']
            powers = binding.get('fallbackPowers') or {}
        else:
            lines = ['Power source: Snapshot current powers']
            powers = binding.get('powers') or {}

        laserMeta = section.get('lasers') or {}
        order = state.get('laserOrder') or list(powers.keys())
        for laserName in order:
            if laserName not in powers:
                continue
            units = ''
            if isinstance(laserMeta.get(laserName), dict):
                units = laserMeta[laserName].get('valueUnits') or ''
            unitText = f' {units}' if units else ''
            lines.append(
                f'{laserName}: {self._fmt(self._savedPowerEntry(powers[laserName]).get("value"))}{unitText}'
            )

        if sectionId == 'live':
            for laserName, laserState in self._savedLaserItemsInDisplayOrder(
                laserMeta, state
            ):
                lines.append(
                    f'{laserName}: {self._onOff(laserState.get("enabled"))}'
                )
        return lines

    def describeComponentState(self, state: dict) -> list[str]:
        """Generate a human-readable Live/Scan summary of saved laser state."""
        state = state or {}
        if state.get('laserSetupModeStateVersion') in (self.laserSetupModeStateVersion,
                                                      self.groupedLaserSetupModeVersion):
            grouped = self._groupedLaserState(state)
            return [line for item, value in grouped['items'].items()
                    for line in self._describeGroupedLaserItem(item, value, grouped['capturedPowerMode'])]
        if state.get('granularLaserSetupModeVersion') == self.granularLaserSetupModeVersion:
            summaries = []
            for name in sorted(state.get('livePowers') or {}):
                summaries.append(f'  {name} Live: {self._fmt(state["livePowers"][name])}')
            for name in sorted(state.get('scanPowers') or {}):
                summaries.append(f'  {name} Scan: {self._fmt(state["scanPowers"][name])}')
            for name in sorted(state.get('enabled') or {}):
                summaries.append(f'  {name} enabled: {self._onOff(state["enabled"][name])}')
            return summaries or ['  no granular Laser settings']
        summaries = []

        if state.get('currentPreset') is not None:
            summaries.append(f"  preset: {self._fmt(state.get('currentPreset'))}")
        if state.get('livePreset') is not None:
            summaries.append(f"  Live preset: {self._fmt(state.get('livePreset'))}")
        if state.get('scanPreset') is not None:
            summaries.append(f"  Scan preset: {self._fmt(state.get('scanPreset'))}")

        lasers = state.get('lasers') or {}
        if lasers:
            summaries.append('  Live:')

        orderedLasers = self._savedLaserItemsInDisplayOrder(lasers, state)
        for laserName, laserState in orderedLasers:
            enabled = self._onOff(laserState.get('enabled'))
            if laserState.get('isBinary'):
                summaries.append(f"    {laserName}: {enabled}")
            else:
                units = laserState.get('valueUnits') or ''
                unitText = f' {units}' if units else ''
                summaries.append(
                    f"    {laserName}: {enabled}, {self._fmt(laserState.get('value'))}{unitText}"
                )

        # Current-format Scan values are explicit overrides only. Show both
        # explicit values (including zero) and the absence of an override so
        # setup-mode inspection does not hide that a laser follows Live.
        if 'scanPowers' in state:
            scanPowers = state.get('scanPowers') or {}
            summaries.append('  Scan:')
            for laserName, laserState in orderedLasers:
                if laserState.get('isBinary'):
                    continue
                if laserName in scanPowers and scanPowers[laserName] is not None:
                    units = laserState.get('valueUnits') or ''
                    unitText = f' {units}' if units else ''
                    summaries.append(
                        f"    {laserName}: {self._fmt(scanPowers[laserName])}{unitText} (override)"
                    )
                else:
                    summaries.append(f'    {laserName}: follows Live')

        return summaries or ['  no laser state']

    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None
    ) -> list[dict]:
        """Identify high-power hazards for the state that can actually emit."""
        if applyMode != ComponentStateApplyMode.SETUP_MODE_APPLY:
            return []
        if (state or {}).get('laserSetupModeStateVersion') == LaserController.groupedLaserSetupModeVersion:
            return self._groupedLaserHazards(state, context)
        if (state or {}).get('granularLaserSetupModeVersion'):
            return []  # obsolete ownership is not applied

        context = context or {}
        thresholdMw = context.get('laserPowerThresholdMw', 50.0)
        lasers, powers, _warnings = self._setupModeHazardState(state)
        hazards = []

        for laserName, savedState in lasers.items():
            if not isinstance(savedState, dict):
                continue
            if not savedState.get('enabled', False):
                continue
            try:
                manager = self._master.lasersManager[laserName]
            except KeyError:
                continue
            if manager.isBinary:
                continue

            value = self._asFloat(powers.get(laserName))
            if value is None or value <= thresholdMw:
                continue
            units = manager.valueUnits
            if not self._isMilliwattUnit(units):
                continue

            hazards.append({
                'kind': 'high_laser_power',
                'severity': 'warning',
                'message': (
                    f'Laser {laserName}: {value} mW exceeds {thresholdMw} mW threshold'
                ),
                'details': {
                    'laserName': laserName,
                    'value': value,
                    'units': units or 'mW',
                    'threshold': thresholdMw,
                },
            })
        return hazards

    # Helper methods (lifted from SetupModesController)

    def _laserModuleSupportsModulation(self, module) -> bool:
        """Return whether a laser row has usable frequency-modulation controls."""
        if module is None:
            return False

        supports = getattr(module, 'supportsModulation', None)
        if isinstance(supports, bool):
            return supports

        # Compatibility/defensive fallback for older widgets and lightweight
        # test doubles: require the actual controls used by persistence.
        return all(
            hasattr(module, attr)
            for attr in (
                'modulationEnable',
                'modulationFrequencyEdit',
                'modulationDutyCycleEdit',
            )
        )

    def _laserModuleModulationEnabled(self, module) -> bool:
        getter = getattr(module, 'isModulationEnabled', None)
        if callable(getter):
            return bool(getter())
        return bool(module.modulationEnable.isChecked())
    
    def _savedLaserItemsInDisplayOrder(self, lasers, state):
        """Order saved laser entries by saved order, current order, then keys."""
        names = []
        savedOrder = state.get("laserOrder")
        if isinstance(savedOrder, list):
            names.extend(savedOrder)
        
        names.extend(self._currentLaserDisplayOrder())
        names.extend(lasers.keys())
        
        orderedItems = []
        seen = set()
        for name in names:
            if name in seen or name not in lasers:
                continue
            orderedItems.append((name, lasers[name]))
            seen.add(name)
        
        return orderedItems
    
    def _currentLaserDisplayOrder(self):
        """Get current laser display order from lasersManager or widget."""
        if hasattr(self._master, 'lasersManager'):
            try:
                return [laserName for laserName, _ in self._master.lasersManager]
            except Exception:
                pass
        
        if hasattr(self._widget, 'laserModules') and isinstance(self._widget.laserModules, dict):
            return list(self._widget.laserModules.keys())
        
        return []
    
    def _fmt(self, value):
        """Format a value for human-readable display."""
        if value is None:
            return "None"
        if isinstance(value, bool):
            return self._onOff(value)
        if isinstance(value, float):
            return f"{value:.4g}"
        if isinstance(value, (list, tuple)):
            return "[" + ", ".join(self._fmt(item) for item in value) + "]"
        return str(value)
    
    def _onOff(self, value):
        """Convert boolean to ON/OFF string."""
        return "ON" if bool(value) else "OFF"
    
    def _asFloat(self, value):
        """Safely convert value to float, returning None on failure."""
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    
    def _isMilliwattUnit(self, units):
        """Check if units represent milliwatts."""
        if units is None or str(units).strip() == "":
            return True
        normalized = str(units).strip().lower()
        return normalized in {"mw", "milliwatt", "milliwatts"}




_attrCategory = 'Laser'
_enabledAttr = 'Enabled'
_valueAttr = 'Value'
_scanValueAttr = 'ScanValue'
_scanFollowsLiveAttr = 'ScanValueFollowsLive'
_scanControlAttr = 'ScanPowerControl'
_freqEnAttr = "ModulationEnabled"
_freqAttr = "Frequency"
_dcAttr = "DutyCycle"
_unitsAttr = 'Units'
_rangeMinAttr = 'RangeMin'
_rangeMaxAttr = 'RangeMax'
_calibrationAttr = 'Calibration'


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
