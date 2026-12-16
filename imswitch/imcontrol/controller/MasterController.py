from imswitch.imcommon.model import VFileItem, initLogger
from imswitch.imcontrol.model import (
    DetectorsManager, FlipMirrorsManager, InstrumentsManager, LasersManager, MultiManager, NidaqManager, PositionersManager, RecordingManager, RS232sManager,
    ScanManagerBase, ScanManagerTriggerScope, StandManager,
    RotatorsManager, SLMsManager, ScanManagerAdvanced, ScanManagerExpert
)
from imswitch.imcontrol.model.SetupInfo import retiredScanWidgetTypeError
from imswitch.imcontrol.model.managers.TriggerScopeManager import TriggerScopeManager
from imswitch.imcontrol.model.scan_cloak import resolve_scan_info
from imswitch.imcontrol.model.managers._scan_execution import (
    getSharedScanExecutionCoordinator,
)


class MasterController:
    """
    This class will handle the communication between software and hardware,
    using the managers for each hardware set.
    """

    def __init__(self, setupInfo, commChannel, moduleCommChannel):
        try:
            self._initialize(setupInfo, commChannel, moduleCommChannel)
        except Exception:
            # MasterController owns every manager that has been successfully
            # assigned during initialization. If a later manager fails to
            # construct, release those already-owned resources before
            # propagating the original startup error.
            self._cleanupAfterInitializationFailure()
            raise

    def _attachMockLaserStates(self):
        """Simulation only: detectors that image a virtual sample read the
        lasers' set state (on/off, power) from what the laser controller
        publishes as shared attributes, and each laser's configured range;
        a mock camera also reads where the positioners are, so its field
        follows the stage. Read-only; detectors without a virtual sample
        ignore it, and no hardware path changes."""
        attributes = getattr(self.__commChannel, 'sharedAttrs', None)
        if attributes is None:
            return
        # A simulated NI-DAQ drives the point detectors' virtual samples; a
        # camera says itself whether it is a mock imaging one. On hardware
        # there is nothing to attach.
        simulated = getattr(self.nidaqManager, 'isSimulated', False) is True
        from imswitch.imcontrol.model.virtual_microscope.illumination import (
            LaserStates, PositionerStates,
        )
        states = LaserStates(attributes, self.lasersManager)
        # The positioners manager is made after this runs: looked up per frame.
        positions = PositionerStates(attributes, lambda: getattr(self, 'positionersManager', None))
        try:
            detectors = [detector for _, detector in self.detectorsManager]
        except TypeError:           # a stand-in manager (tests) lists nothing
            return
        for detector in detectors:
            if not (simulated or getattr(detector, 'imagesVirtualSample', False) is True):
                continue
            attach = getattr(detector, 'attachMockLaserStates', None)
            if callable(attach):
                attach(states)
            attach = getattr(detector, 'attachMockPositionerStates', None)
            if callable(attach):
                attach(positions)

    def _initialize(self, setupInfo, commChannel, moduleCommChannel):
        self.__logger = initLogger(self)
        self.__setupInfo = setupInfo
        self.__commChannel = commChannel
        self.__moduleCommChannel = moduleCommChannel
        # Successful finalizers are terminal for one concrete manager object.
        # Retain the objects themselves (rather than integer ids) so a manager
        # replaced between shutdown retries is never skipped due to id reuse.
        self._shutdownFinalizedManagerObjects = []
        # Single devices that failed to start (manager attribute -> status
        # stand-in); the attribute itself stays None. See _startDevice.
        self.startupFailures = {}

        # Init managers
        self.nidaqManager = NidaqManager(self.__setupInfo)
        #self.pulseStreamerManager = PulseStreamerManager(self.__setupInfo)
        self.rs232sManager = RS232sManager(self.__setupInfo.rs232devices)

        # Pulse generator (Teensy / Arduino, v4 firmware).  Only built
        # when the setup actually declares one — leaving it out keeps
        # boot lean for setups without a Teensy.  The manager itself
        # falls back to an in-process mock when the port can't be opened,
        # so headless / CI runs work even with a real port configured.
        self.pulseGeneratorManager = None
        if getattr(self.__setupInfo, 'teensyPulse', None) is not None:
            from imswitch.imcontrol.model.managers.pulsegen import (
                TeensyPulseManager,
            )
            self.pulseGeneratorManager = self._startDevice(
                'pulseGeneratorManager', TeensyPulseManager,
                self.__setupInfo.teensyPulse
            )

        # Any further generators by name, each through the registry (a
        # plugin's too); a scan engine or laser names the one it drives.
        from imswitch.imcontrol.model.managers.pulsegen.loader import build_pulse_generators
        # One that cannot be built is left out and reported (the application
        # still starts); a consumer that names it is refused by name.
        from imswitch.imcontrol.model.managers.pulsegen.loader import PulseGenerators
        self.pulseGenerators = self._startDevice(
            'pulseGenerators', build_pulse_generators,
            self.__setupInfo, lowLevelManagers={'nidaqManager': self.nidaqManager,
                                                'rs232sManager': self.rs232sManager})
        if self.pulseGenerators is None:
            self.pulseGenerators = PulseGenerators()
        for name, reason in self.pulseGenerators.failures.items():
            self._recordStartupFailure(f'pulseGenerators:{name}', reason, 'pulse generator')

        # Swabian Time Tagger: one card shared by every time-resolved
        # detector and by scripts. Built only when the setup declares it;
        # a SwabianTimeTaggerManager detector without the block builds a
        # private one from its own properties (deprecated path).
        self.timeTaggerManager = None
        if getattr(self.__setupInfo, 'timeTagger', None) is not None:
            from imswitch.imcontrol.model.managers.TimeTaggerManager import (
                TimeTaggerManager,
            )
            self.timeTaggerManager = self._startDevice(
                'timeTaggerManager', TimeTaggerManager,
                self.__setupInfo.timeTagger, self.__setupInfo, self.nidaqManager
            )

        lowLevelManagers = {
            'nidaqManager': self.nidaqManager,
            #'pulseStreamerManager' : self.pulseStreamerManager,
            'pulseGeneratorManager': self.pulseGeneratorManager,
            'pulseGenerators': self.pulseGenerators,
            'rs232sManager': self.rs232sManager,
            # A device on a step board is set by hand through its engine,
            # which is built after the devices: looked up when it is used.
            'scanEngineNamed': self._scanEngineNamed,
            'timeTaggerManager': self.timeTaggerManager,
            # A scan engine plays a laser's power level through the
            # calibration in force on the laser's manager (built after this
            # dict; looked up when a scan is compiled).
            'laserPowerCalibration': self._laserPowerCalibration,
        }

        self.triggerScopeManager = None
        if self.__setupInfo.triggerScope:
            self.triggerScopeManager = self._startDevice(
                'triggerScopeManager', TriggerScopeManager,
                self.__setupInfo, self.rs232sManager)
            if self.triggerScopeManager is not None:
                lowLevelManagers['triggerScopeManager'] = self.triggerScopeManager

        self.detectorsManager = DetectorsManager(self.__setupInfo.detectors, updatePeriod=300,
                                                 **lowLevelManagers)
        self.nidaqManager.setScanSimulationDetectorStateProvider(
            self.detectorsManager.isDetectorLeased
        )
        # A detector's NI-DAQ input task (named after it) stuck in the driver
        # keeps that detector out of scans until the driver lets go of it.
        if hasattr(self.nidaqManager, 'sigTaskTeardownStuck'):
            self.nidaqManager.sigTaskTeardownStuck.connect(
                self.detectorsManager.quarantineDetector)
            self.nidaqManager.sigTaskTeardownResolved.connect(
                self.detectorsManager.releaseQuarantine)
        self.scanExecutionCoordinator = getSharedScanExecutionCoordinator(
            self.detectorsManager,
            self.nidaqManager,
            logger=self.__logger,
        )

        self.lasersManager = LasersManager(self.__setupInfo.lasers,
                                           **lowLevelManagers)
        self._attachMockLaserStates()
        self.positionersManager = PositionersManager(self.__setupInfo.positioners,
                                                     **lowLevelManagers)
        self.rotatorsManager = RotatorsManager(self.__setupInfo.rotators,
                                               **lowLevelManagers)
        self.flipMirrorsManager = FlipMirrorsManager(
            self.__setupInfo.flipMirrors,
            **lowLevelManagers
        )
        # Measurement instruments; transient ones stay absent until connected.
        # Simulated instruments may follow simulated devices (the mock PAX
        # reads the mock waveplate rotators), hence rotatorsManager.
        self.instrumentsManager = InstrumentsManager(
            getattr(self.__setupInfo, 'instruments', None),
            rotatorsManager=self.rotatorsManager,
            **lowLevelManagers
        )

        self.recordingManager = RecordingManager(self.detectorsManager)

        self.slmsManager = SLMsManager(self.__setupInfo.slms)

        if self.__setupInfo.microscopeStand:
            self.standManager = self._startDevice(
                'standManager', StandManager, self.__setupInfo.microscopeStand,
                **lowLevelManagers)
            if self.standManager is None:
                # Consumers (stand controllers) get a stand that does nothing,
                # not None; the supervisor reports the failure.
                self.standManager = StandManager(None)

        # What runs a scan: the NI-DAQ and any scanEngines of the setup
        # (docs/design/plans/scan-engines-and-expert-scan.md). A channel two
        # engines claim fails the setup here, by name.
        # An engine that cannot be built stays as one that refuses its scans;
        # a section that cannot be read at all leaves the NI-DAQ alone. Either
        # way the application starts and the failure is reported.
        from imswitch.imcontrol.model.managers.scan_engines.loader import (
            build_scan_engines, nidaq_only_scan_engines,
        )
        self.scanEngines = self._startDevice(
            'scanEngines', build_scan_engines,
            self.__setupInfo, nidaqManager=self.nidaqManager,
            lowLevelManagers=lowLevelManagers,
        )
        if self.scanEngines is None:
            self.scanEngines = nidaq_only_scan_engines(
                self.__setupInfo, nidaqManager=self.nidaqManager,
                lowLevelManagers=lowLevelManagers,
                reason=str(self.startupFailures['scanEngines'].connectionStatusDetails
                           or 'the scanEngines section could not be built'))
        for name, reason in self.scanEngines.failures.items():
            if name != 'scanEngines':
                self._recordStartupFailure(f'scanEngines:{name}', reason, 'scan engine')
        self.scanEngine = self.scanEngines.engine

        # Generate scanManager type according to setupInfo
        if self.__setupInfo.scan:
            retired = retiredScanWidgetTypeError(self.__setupInfo.scan.scanWidgetType)
            if retired is not None:
                raise retired
            # scanWidgetType is always the real scan backend.  A cloak only
            # changes the frontend selected by the main view/controller.
            # A scan section that cannot be read stops startup, as a retired
            # type does: returning here would skip the device supervisor and
            # every manager -> commChannel connection below, leaving an
            # application that starts but shows no frames.
            try:
                scanType = resolve_scan_info(self.__setupInfo.scan).backend_type
            except ValueError as error:
                raise ValueError(f'Setup file, scan section: {error}') from error
            if scanType == "Base":
                self.scanManager = ScanManagerBase(self.__setupInfo)
            elif scanType == "Advanced":
                self.scanManager = ScanManagerAdvanced(self.__setupInfo)
            elif scanType == "Expert":
                self.scanManager = ScanManagerExpert(self.__setupInfo)
            elif scanType == "TriggerScope":
                self.scanManager = ScanManagerTriggerScope(self.__setupInfo,
                                                           self.triggerScopeManager)
            else:
                known = ["Base", "Advanced", "Expert", "TriggerScope"]
                raise ValueError(
                    f'Setup file, scan section: scanWidgetType {scanType!r} is not '
                    f'recognized; choose one of {known}.'
                )

        # Read-only device inventory/status facade. It observes the managers
        # created above and deliberately performs no probing or lifecycle work.
        from imswitch.imcontrol.model.devices import (
            DeviceLifecycleService, DeviceSupervisor,
        )
        self.deviceSupervisor = DeviceSupervisor(self, setupInfo=self.__setupInfo)
        # Runtime lifecycle is a separate, opt-in mutation boundary. Legacy
        # managers remain status-only/default-deny until they explicitly
        # contribute a physical-device lifecycle adapter.
        self.deviceLifecycleService = DeviceLifecycleService(
            self, self.deviceSupervisor
        )

        # One place that says what did not start, in the log too.
        self._logStartupIssues()

        # Connect signals
        cc = self.__commChannel

        self.detectorsManager.sigAcquisitionStarted.connect(cc.sigAcquisitionStarted)
        self.detectorsManager.sigAcquisitionStopped.connect(cc.sigAcquisitionStopped)
        self.detectorsManager.sigDetectorSwitched.connect(cc.sigDetectorSwitched)
        self.detectorsManager.sigImageUpdated.connect(cc.sigUpdateImage)
        self.detectorsManager.sigNewFrame.connect(cc.sigNewFrame)

        self.recordingManager.sigRecordingStarted.connect(cc.sigRecordingStarted)
        self.recordingManager.sigRecordingEnded.connect(cc.sigRecordingEnded)
        self.recordingManager.sigRecordingFailed.connect(cc.sigRecordingFailed)
        self.recordingManager.sigRecordingFrameNumUpdated.connect(cc.sigUpdateRecFrameNum)
        self.recordingManager.sigRecordingTimeUpdated.connect(cc.sigUpdateRecTime)
        self.recordingManager.sigMemorySnapAvailable.connect(cc.sigMemorySnapAvailable)
        self.recordingManager.sigMemoryRecordingAvailable.connect(self.memoryRecordingAvailable)
        # Release a memory recording's bytes once ImProcess removes it. A
        # module channel without the collection (a test double) has nothing
        # to release.
        removal = getattr(
            getattr(self.__moduleCommChannel, 'memoryRecordings', None),
            'sigDataWillRemove', None,
        )
        if removal is not None:
            removal.connect(self.memoryRecordingWillBeRemoved)

    def _logStartupIssues(self):
        from imswitch.imcontrol.model.devices import formatStartupReport, startupIssues
        try:
            issues = startupIssues(self.deviceSupervisor.getHardwareStatuses())
        except Exception:
            self.__logger.warning('Could not read the hardware status at startup', exc_info=True)
            return
        if issues:
            self.__logger.warning(
                f'{len(issues)} device(s) did not start as configured; reconnect from '
                f'Hardware -> Hardware status:\n{formatStartupReport(issues)}')

    def _startDevice(self, attrName, factory, *args, **kwargs):
        """Build one single-instance device manager; on failure log it and
        return ``None`` so startup continues without it. The failure is kept in
        ``startupFailures`` for the device supervisor to report as an error."""
        try:
            return factory(*args, **kwargs)
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            raise
        except BaseException as error:
            from imswitch.imcontrol.model.devices.status import FailedDeviceManager
            label = getattr(factory, '__name__', attrName)
            self.__logger.error(
                f'{attrName} ({label}) failed to start and is left out: '
                f'{type(error).__name__}: {error}', exc_info=error)
            self.startupFailures[attrName] = FailedDeviceManager(
                attrName, error, managerName=label)
            return None

    def _recordStartupFailure(self, key, reason, label):
        """Report a part that was built but is left unavailable (one pulse
        generator or scan engine of several): the supervisor lists it as an
        error and the startup report names it."""
        from imswitch.imcontrol.model.devices.status import FailedDeviceManager
        self.startupFailures[key] = FailedDeviceManager(
            key.partition(':')[2] or key, str(reason), managerName=label)

    def _cleanupAfterInitializationFailure(self):
        """Best-effort cleanup without masking the startup exception."""
        try:
            cleanupCompleted = self.closeEvent()
        except Exception:
            logger = getattr(self, '_MasterController__logger', None)
            if logger is not None:
                try:
                    logger.error(
                        'Unexpected error while cleaning up after '
                        'MasterController initialization failure.',
                        exc_info=True,
                    )
                except Exception:
                    pass
            return

        if cleanupCompleted is False:
            logger = getattr(self, '_MasterController__logger', None)
            if logger is not None:
                try:
                    logger.error(
                        'Hardware cleanup after MasterController '
                        'initialization failure was incomplete.'
                    )
                except Exception:
                    pass

    def memoryRecordingAvailable(self, name, file, filePath, savedToDisk):
        self.__moduleCommChannel.memoryRecordings[name] = VFileItem(
            data=file, filePath=filePath, savedToDisk=savedToDisk
        )

    def memoryRecordingWillBeRemoved(self, name):
        """ImProcess is dropping a recording kept in memory: stop holding its bytes too."""
        try:
            filePath = self.__moduleCommChannel.memoryRecordings.getSavePath(name)
        except KeyError:
            return
        release = getattr(self.recordingManager, 'releaseMemoryRecording', None)
        if callable(release):
            release(filePath)

    def _managerFinalizationCompleted(self, manager):
        completed = self.__dict__.setdefault(
            '_shutdownFinalizedManagerObjects', []
        )
        return any(candidate is manager for candidate in completed)

    def _markManagerFinalizationCompleted(self, manager):
        completed = self.__dict__.setdefault(
            '_shutdownFinalizedManagerObjects', []
        )
        if not any(candidate is manager for candidate in completed):
            completed.append(manager)

    def _laserPowerCalibration(self, name):
        """The power calibration in force on laser ``name`` (a
        ``LaserPowerTable``), or ``None``: it runs on raw units, or there is
        no such laser manager (it failed at startup)."""
        from imswitch.imcontrol.model.calibrations import power_table_of

        lasers = getattr(self, 'lasersManager', None)
        if lasers is None:
            return None
        try:
            manager = lasers[name]
        except Exception:
            return None
        return power_table_of(manager)

    def _scanEngineNamed(self, name):
        """The setup's scan engine ``name`` (not the composite it may lead),
        or ``None``."""
        engines = getattr(self, 'scanEngines', None)
        return None if engines is None else engines.engines.get(name)

    def closeEvent(self):
        # Finalize all manager attributes explicitly, not only MultiManager
        # instances. This ordering is also the retry scope: a manager object
        # that already finalized successfully is skipped, while False/raising
        # finalizers remain pending on the next close attempt.
        # timeTaggerManager comes after detectorsManager: the FLIM detector
        # must have stopped its worker and dropped its Flim before the card
        # is freed.
        manager_attrs = [
            'detectorsManager', 'lasersManager', 'positionersManager',
            'rotatorsManager', 'flipMirrorsManager', 'instrumentsManager',
            'recordingManager',
            'slmsManager', 'scanEngines', 'nidaqManager', 'rs232sManager',
            'pulseGeneratorManager', 'pulseGenerators', 'triggerScopeManager', 'standManager',
            'scanManager', 'timeTaggerManager',
        ]
        unsafeWhileActive = {
            'detectorsManager',
            'recordingManager',
            'scanEngines',
            'nidaqManager',
            'scanManager',
            'timeTaggerManager',
        }
        pendingUnsafeManagers = {
            attrName
            for attrName in unsafeWhileActive
            if (
                (manager := getattr(self, attrName, None)) is not None
                and not self._managerFinalizationCompleted(manager)
            )
        }

        hardwareFinalizationSafe = True
        recordingManager = getattr(self, 'recordingManager', None)
        if (
            recordingManager is not None
            and 'recordingManager' in pendingUnsafeManagers
        ):
            try:
                recordingManager.endRecording(
                    emitSignal=False, wait=True
                )
            except Exception as e:
                # Recording teardown failure must not bypass cleanup of every
                # other hardware manager. Continue through the independently
                # guarded finalization loop below.
                self.__logger.error(
                    f'Error stopping active recording during shutdown: {e}',
                    exc_info=True,
                )
                hardwareFinalizationSafe = False

            recordingShutdownComplete = getattr(
                recordingManager, 'shutdownComplete', None
            )
            if callable(recordingShutdownComplete):
                try:
                    if recordingShutdownComplete() is False:
                        hardwareFinalizationSafe = False
                        self.__logger.error(
                            'Skipping acquisition-hardware finalization because '
                            'the recording producer/writer is still active.'
                        )
                except Exception:
                    hardwareFinalizationSafe = False
                    self.__logger.error(
                        'Could not verify recording-worker shutdown.',
                        exc_info=True,
                    )

        coordinator = getattr(self, 'scanExecutionCoordinator', None)
        if pendingUnsafeManagers and coordinator is not None and (
            getattr(coordinator, 'activeToken', None) is not None
            or getattr(coordinator, 'activeRunToken', None) is not None
        ):
            hardwareFinalizationSafe = False
            self.__logger.error(
                'Skipping acquisition-hardware finalization because a scan '
                'iteration/run still owns the shared coordinator.'
            )

        activeLeases = ()
        detectorsManager = getattr(self, 'detectorsManager', None)
        activeLeasesSnapshot = (
            getattr(detectorsManager, 'activeAcquisitionLeases', None)
            if 'detectorsManager' in pendingUnsafeManagers else None
        )
        if callable(activeLeasesSnapshot):
            try:
                candidate = activeLeasesSnapshot()
                if isinstance(candidate, (tuple, list)):
                    activeLeases = tuple(candidate)
            except Exception:
                self.__logger.error(
                    'Could not verify detector leases during shutdown.',
                    exc_info=True,
                )
                hardwareFinalizationSafe = False
        if activeLeases:
            hardwareFinalizationSafe = False
            self.__logger.error(
                'Skipping acquisition-hardware finalization because detector '
                f'leases remain active: {activeLeases!r}'
            )

        faultSnapshot = getattr(
            detectorsManager, 'faultedAcquisitionDetectors', None
        ) if 'detectorsManager' in pendingUnsafeManagers else None
        if hardwareFinalizationSafe and callable(faultSnapshot):
            try:
                candidate = faultSnapshot()
                faultedDetectors = (
                    tuple(candidate)
                    if isinstance(candidate, (tuple, list))
                    else ()
                )
            except Exception:
                faultedDetectors = ()
                hardwareFinalizationSafe = False
                self.__logger.error(
                    'Could not verify faulted detectors during shutdown.',
                    exc_info=True,
                )

            retryStop = getattr(
                detectorsManager, 'retryStop', None
            )
            for detectorName in faultedDetectors:
                try:
                    if not callable(retryStop):
                        raise RuntimeError(
                            'detector manager has no retryStop recovery API'
                        )
                    retryStop(detectorName)
                except Exception:
                    hardwareFinalizationSafe = False
                    self.__logger.error(
                        'Failed the bounded shutdown stop retry for detector '
                        f'{detectorName!r}.',
                        exc_info=True,
                    )

            try:
                candidate = faultSnapshot()
                unresolvedFaults = (
                    tuple(candidate)
                    if isinstance(candidate, (tuple, list))
                    else ()
                )
            except Exception:
                unresolvedFaults = ()
                hardwareFinalizationSafe = False
                self.__logger.error(
                    'Could not re-check detector faults after shutdown '
                    'recovery.',
                    exc_info=True,
                )
            if unresolvedFaults:
                hardwareFinalizationSafe = False
                self.__logger.error(
                    'Skipping acquisition-hardware finalization because '
                    'detector stop faults remain unresolved: '
                    f'{unresolvedFaults!r}'
                )

        shutdownSucceeded = hardwareFinalizationSafe
        for attrName in manager_attrs:
            if (
                not hardwareFinalizationSafe
                and attrName in unsafeWhileActive
            ):
                continue
            if not hasattr(self, attrName):
                continue
            attr = getattr(self, attrName)
            if attr is None:
                continue
            if self._managerFinalizationCompleted(attr):
                continue

            # Try finalize() first, falling back to close() only when a
            # finalize method is not available. An explicit False result is a
            # shutdown failure, not a successful no-op.
            finalizerFound = False
            for method_name in ['finalize', 'close']:
                method = getattr(attr, method_name, None)
                if not callable(method):
                    continue
                finalizerFound = True
                try:
                    result = method()
                except Exception as e:
                    shutdownSucceeded = False
                    if attrName in unsafeWhileActive:
                        hardwareFinalizationSafe = False
                    self.__logger.error(
                        f'Error finalizing {attrName}.{method_name}(): {e}',
                        exc_info=True,
                    )
                else:
                    if result is False:
                        shutdownSucceeded = False
                        if attrName in unsafeWhileActive:
                            hardwareFinalizationSafe = False
                        self.__logger.error(
                            f'{attrName}.{method_name}() reported an '
                            'incomplete shutdown.'
                        )
                    else:
                        self._markManagerFinalizationCompleted(attr)
                        self.__logger.debug(
                            f'Finalized {attrName} via {method_name}()'
                        )
                break
            if not finalizerFound:
                # This manager has no explicit finalizer. Reaching it after all
                # safety gates is a successful no-op for this concrete object,
                # and repeating pre-finalization teardown on later retries is
                # unnecessary.
                self._markManagerFinalizationCompleted(attr)
        return hardwareFinalizationSafe and shutdownSucceeded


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
