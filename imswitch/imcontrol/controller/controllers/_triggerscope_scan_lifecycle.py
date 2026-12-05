"""Shared lifecycle for autonomous TriggerScope firmware scans.

TriggerScope controllers differ in their parameter widgets, but not in how a
scan owns detectors, lasers or the global scan lifecycle. Keeping those rules
here prevents a new firmware scan mode from silently falling back to the old
``sigScanBuilt``-only behavior.
"""

import threading

from qtpy import QtCore

from ..basecontrollers import ScanLifecycleMixin
from imswitch.imcontrol.model.managers.NidaqManager import ScanBusyError
from imswitch.imcontrol.model.managers._scan_execution import (
    FINISH_ABORT,
    FINISH_GRACEFUL,
    ScanExecutionCoordinator,
    getSharedScanExecutionCoordinator,
)
from imswitch.imcontrol.model.stop_coordinator import (
    AUTO as STOP_PARENT_AUTO, GRACEFUL as STOP_GRACEFUL,
    request_common_stop, start_refusal, stop_coordinator_of,
)


class TriggerScopeScanLifecycleMixin(ScanLifecycleMixin):
    """Coordinate one TriggerScope scan run across firmware and detectors.

    Inheriting controllers keep ownership of parameter construction and widget
    details. They call :meth:`_startTriggerScopeScan` with the resolved laser
    devices, firmware parameters and scan type.
    """

    #: BeadRec's frame boundary for this source. ``sigScanBuilt`` is emitted
    #: before the parameter upload, about a second before the scan command, so
    #: a free-running camera would pour that second into the reconstruction;
    #: ``sigScanStarted`` is emitted just before the command, while the
    #: firmware is still idle (see ScanManagerTriggerScope._startFirmwareScan).
    beadRecBoundary = 'started'

    #: How long the board may take to accept a scan's parameters and command
    #: before the start is given up. A raster scan needs about a second.
    _triggerScopeUploadTimeoutS = 30.0

    def _initTriggerScopeScanLifecycle(self):
        coordinator = getattr(
            self._master, 'scanExecutionCoordinator', None
        )
        if not isinstance(coordinator, ScanExecutionCoordinator):
            coordinator = getSharedScanExecutionCoordinator(
                self._master.detectorsManager,
                self._master.nidaqManager,
                logger=self._logger,
            )
        self._scanCoordinator = coordinator.configure(
            logger=self._logger,
            scheduleTimeout=lambda delayS, callback: QtCore.QTimer.singleShot(
                int(delayS * 1000), callback
            ),
        )
        self._triggerScopeRunToken = None
        self._triggerScopeStartingPublished = False
        self._triggerScopeRepeatPending = False
        self._triggerScopeCompletionPublishing = False
        self._triggerScopeTerminalLock = threading.RLock()
        # Exact request completions (plan A-05): set while an external
        # request that asked for one is being dispatched, bound after the run
        # is reserved, resolved from this run's terminal.
        self._externalTriggerScopeCompletion = None
        self._triggerScopeBoundCompletions = []
        self._triggerScopeRunOutcome = None
        self._scanStopRequested = False
        self._triggerScopeStartInFlight = None
        self._triggerScopeUploadHandle = None

        self._master.scanManager.sigScanStarted.connect(
            self._onTriggerScopeScanStarted
        )
        self._master.scanManager.sigScanDone.connect(
            self._onTriggerScopeScanDone
        )
        stopStateChanged = getattr(self._commChannel, 'sigStopStateChanged', None)
        if stopStateChanged is not None:
            stopStateChanged.connect(self._onTriggerScopeCommonStopStateChanged)

    def _startTriggerScopeScan(
        self,
        *,
        parameters,
        scanType,
        laserDevices,
        sigScanStartingEmitted,
        isNonFinalPartOfSequence=False,
    ):
        """Reserve, announce, arm and start one firmware iteration."""
        if self.__dict__.get('_triggerScopeStartInFlight') is not None:
            # The previous request is still handing its parameters to the
            # board. A second click or API call is ignored, not queued: the
            # first one owns the run, and the start button stays disabled.
            reason = (
                'Ignoring a TriggerScope scan start while the previous start '
                'is still being sent to the board.'
            )
            self._logger.warning(reason)
            self._setTriggerScopeScanButtonChecked(True)
            ScanLifecycleMixin._recordScanStartRejection(self, reason)
            return False

        localRun = self._triggerScopeRunToken
        activeRun = self._scanCoordinator.runForOwner(self)
        activeIteration = self._scanCoordinator.tokenForOwner(self)

        if (
            localRun is not None
            and activeRun is localRun
            and (
                self._scanStopRequested
                or activeRun.releaseRequested
            )
        ):
            reason = (
                'Ignoring a TriggerScope continuation while the current run '
                'is stopped or still releasing.'
            )
            self._logger.debug(reason)
            self.isRunning = activeIteration is not None
            self._setTriggerScopeScanButtonChecked(self.isRunning)
            ScanLifecycleMixin._recordScanStartRejection(self, reason)
            return False
        if localRun is not None and activeRun is localRun:
            if activeIteration is not None or not sigScanStartingEmitted:
                reason = (
                    'Ignoring duplicate TriggerScope scan start from the '
                    'active owner.'
                )
                self._logger.warning(reason)
                self.isRunning = activeIteration is not None
                self._setTriggerScopeScanButtonChecked(self.isRunning)
                ScanLifecycleMixin._recordScanStartRejection(self, reason)
                return False
        elif localRun is not None:
            # A released token retained by a stale UI callback is never reused.
            self._triggerScopeRunToken = None
            self._triggerScopeStartingPublished = False

        isNewRun = activeRun is None
        if isNewRun:
            # Nothing starts while the common Stop is stopping something.
            refusal = start_refusal(self.__dict__.get('_commChannel'), 'The scan')
            if refusal:
                self._logger.warning(refusal)
                self.isRunning = False
                self._setTriggerScopeScanButtonChecked(False)
                ScanLifecycleMixin._recordScanStartRejection(self, refusal)
                return False
        try:
            runToken = self._scanCoordinator.reserveRun(self)
        except ScanBusyError as error:
            # A broadcast start is intentionally won by exactly one scan
            # controller. The other candidates were refused before touching
            # hardware, so this is contention rather than a scan failure.
            reason = (
                'TriggerScope scan start was refused because another scan '
                f'run owns the coordinator: {error}'
            )
            self._logger.debug(reason)
            self.isRunning = False
            self._setTriggerScopeScanButtonChecked(False)
            ScanLifecycleMixin._recordScanStartRejection(self, reason)
            return False
        self._triggerScopeRunToken = runToken
        completion = self.__dict__.get('_externalTriggerScopeCompletion')
        if completion is not None:
            completion.bind(runToken)
            self.__dict__.setdefault('_triggerScopeBoundCompletions', []).append(completion)
        if isNewRun:
            self._scanStopRequested = False
            self._registerTriggerScopeStopParticipant(
                external=bool(sigScanStartingEmitted))

        # A recording armed for "whichever scan you start next" binds to this
        # controller here, while nothing has been announced and no hardware has
        # moved. It can refuse, and a refusal must stop the scan: running one
        # anyway would bleach the sample with nothing recording it.
        if not self._prepareRecordingForTriggerScopeScan():
            self._logger.error(
                'The armed recording could not be prepared for this scan; '
                'the scan was not started.'
            )
            self._abandonTriggerScopeRun(runToken)
            return False

        # The active source is announced only after this controller owns the
        # global run. A losing controller must not replace the real owner.
        self.doingNonFinalPartOfSequence = isNonFinalPartOfSequence
        self.isRunning = True
        if sigScanStartingEmitted:
            self._triggerScopeStartingPublished = True
        elif not self._triggerScopeStartingPublished:
            self._triggerScopeStartingPublished = True
            self.emitScanSignal(self._commChannel.sigScanStarting)

        if isNewRun:
            publishActuators = getattr(self, '_publishScanActuators', None)
            if callable(publishActuators):
                publishActuators()

        if (
            isNewRun
            and not sigScanStartingEmitted
            and self._triggerScopeWidgetFlag('autoStartRec')
        ):
            self._commChannel.sigStartRecording.emit()

        devices = list(dict.fromkeys(laserDevices or ()))
        self._raiseIfLaserScanPreparationFailed()
        # Membership must be published before detector acquisition and before
        # the firmware command. LaserController hands each selected gate to the
        # firmware and locks its on/off control in this slot.
        self.emitScanSignal(
            self._commChannel.sigScanDevicesResolved, devices
        )
        self._raiseIfLaserScanPreparationFailed()
        # Preserve the public notification for plugins that observe scan build
        # boundaries. It is no longer the laser-arming authority.
        self.emitScanSignal(self._commChannel.sigScanBuilt, devices)

        def startFirmware():
            scanManager = self._master.scanManager
            runAsync = getattr(scanManager, 'runScanAsync', None)
            if not callable(runAsync):
                started = scanManager.runScan(parameters, scan_type=scanType)
                if started is False:
                    raise RuntimeError(
                        f'TriggerScope refused scan type "{scanType}".'
                    )
                return
            # The parameter upload (a ~50 ms pause per PARAMETER line) and the
            # serial writes run on the uploader thread; this thread returns at
            # once and learns the outcome in _onTriggerScopeUploadFinished.
            iterationToken = self._scanCoordinator.tokenForOwner(self)
            self._triggerScopeStartInFlight = iterationToken
            try:
                handle = runAsync(
                    parameters, scanType,
                    lambda ok, message: self._deliverOnControllerThread(
                        lambda: self._onTriggerScopeUploadFinished(
                            iterationToken, ok, message
                        )
                    ),
                )
            except BaseException:
                self._triggerScopeStartInFlight = None
                raise
            if handle is False:
                self._triggerScopeStartInFlight = None
                raise RuntimeError(
                    f'TriggerScope refused scan type "{scanType}".'
                )
            self._triggerScopeUploadHandle = handle
            QtCore.QTimer.singleShot(
                int(self._triggerScopeUploadTimeoutS * 1000),
                lambda: self._onTriggerScopeUploadTimeout(
                    iterationToken, handle
                ),
            )

        try:
            self._scanCoordinator.armWithStarter(
                startFirmware,
                owner=self,
            )
        except ScanBusyError as error:
            self._logger.debug(
                'TriggerScope scan iteration was refused because the '
                'coordinator is busy: %s',
                error,
            )
            activeIteration = self._scanCoordinator.tokenForOwner(self)
            self.isRunning = activeIteration is not None
            self._setTriggerScopeScanButtonChecked(self.isRunning)
            if (
                activeIteration is None
                and self._scanCoordinator.runForOwner(self) is runToken
                and not runToken.releaseRequested
            ):
                self._triggerScopeRunOutcome = (
                    False, f'TriggerScope refused the scan iteration: {error}'
                )
                self._releaseTriggerScopeRun(runToken)
            return False
        return True

    def _onTriggerScopeUploadFinished(self, iterationToken, ok, message):
        """Outcome of the off-thread upload; runs on the controller thread."""
        if self.__dict__.get('_triggerScopeStartInFlight') is iterationToken:
            self._triggerScopeStartInFlight = None
            self._triggerScopeUploadHandle = None
        if ok or self._scanCoordinator.tokenForOwner(self) is not iterationToken:
            # Either the board has the scan, or the iteration was already
            # failed, force-stopped or finished and there is nothing to undo.
            return
        text = f'TriggerScope could not start the scan: {message}'
        self._logger.error(text)
        ScanLifecycleMixin._recordScanStartRejection(self, text)
        self._failTriggerScopeScan(text)

    def _onTriggerScopeUploadTimeout(self, iterationToken, handle):
        if (
            self.__dict__.get('_triggerScopeUploadHandle') is not handle
            or self._scanCoordinator.tokenForOwner(self) is not iterationToken
        ):
            return
        handle.cancel()
        self._onTriggerScopeUploadFinished(
            iterationToken, False,
            f'no answer from the board within '
            f'{self._triggerScopeUploadTimeoutS:g} s',
        )

    def _cancelTriggerScopeUpload(self):
        """Stop an upload that is still being written; nothing more is sent."""
        handle = self.__dict__.get('_triggerScopeUploadHandle')
        self._triggerScopeStartInFlight = None
        self._triggerScopeUploadHandle = None
        if handle is not None:
            handle.cancel()

    def _prepareRecordingForTriggerScopeScan(self) -> bool:
        """Ask an armed recording to bind to this scan. False vetoes the start.

        Deliberately synchronous and placed before ``isRunning``,
        ``sigScanStarting`` and every hardware write: a recording that learns
        about the scan from an announcement signal can no longer stop it, and
        the firmware would already be uploading parameters.
        """
        prepare = getattr(
            getattr(self._commChannel, 'scanWorkflow', None),
            'prepare_recording_for_scan',
            None,
        )
        if not callable(prepare):
            return True
        try:
            return bool(prepare(self))
        except Exception:
            self._logger.error(
                'Failed to prepare an armed recording for this TriggerScope '
                'scan; refusing the start',
                exc_info=True,
            )
            return False

    def _abandonTriggerScopeRun(self, runToken):
        """Give a reservation back before anything about it was published.

        Not a terminal: no ``sigScanStarting`` was emitted for this attempt and
        no hardware moved, so publishing an end boundary here would disarm
        lasers on behalf of a scan that never existed. A continuation that has
        already published its start is terminalized properly instead.
        """
        self._triggerScopeRepeatPending = False
        if self._triggerScopeStartingPublished:
            self._triggerScopeRunOutcome = (
                False, self._lastScanStartRejection or 'The scan was not started.'
            )
            self._releaseTriggerScopeRun(runToken)
        else:
            with self._triggerScopeTerminalLock:
                if self._triggerScopeRunToken is runToken:
                    self._triggerScopeRunToken = None
            self._endTriggerScopeStopParticipant()
            self._scanCoordinator.releaseRun(runToken)
            self._resolveTriggerScopeCompletions(
                runToken, False,
                self._lastScanStartRejection or 'The scan was not started.',
            )
        self.isRunning = False
        self._scanStopRequested = False
        self.doingNonFinalPartOfSequence = False
        self._setTriggerScopeScanButtonChecked(False)
        self._setTriggerScopeAbortPending(False)

    def _onTriggerScopeScanStarted(self):
        """Relay the board boundary only from the controller that owns it."""
        if (
            self.isRunning
            and self._scanCoordinator.tokenForOwner(self) is not None
        ):
            self.emitScanSignal(self._commChannel.sigScanStarted)

    def _onTriggerScopeScanDone(self):
        """Resolve detector work before publishing firmware completion."""
        token = self._scanCoordinator.tokenForOwner(self)
        if token is None:
            return
        runToken = self._scanCoordinator.runForOwner(self)
        # TriggerScope reports this boundary only after its autonomous
        # iteration has physically completed. Preserve the final detector read
        # even when a stop is pending; the stop suppresses continuation.
        self._scanCoordinator.resolve(
            token,
            FINISH_GRACEFUL,
            onComplete=lambda: self._deliverOnControllerThread(
                lambda: self._completeTriggerScopeIteration(runToken)
            ),
        )

    def _completeTriggerScopeIteration(self, runToken):
        if (
            runToken is None
            or self._triggerScopeRunToken is not runToken
            or self._scanCoordinator.runForOwner(self) is not runToken
        ):
            return

        stopRequested = self._scanStopRequested
        shouldRepeat = (
            not stopRequested and self._triggerScopeRepeatRequested()
        )
        isFinalPart = not self.doingNonFinalPartOfSequence

        self._triggerScopeCompletionPublishing = True
        self.isRunning = False
        self._setTriggerScopeAbortPending(False)
        try:
            if shouldRepeat:
                self._triggerScopeRepeatPending = True
                QtCore.QTimer.singleShot(
                    0, self._fireTriggerScopeRepeat
                )
                return

            self.emitScanSignal(self._commChannel.sigScanDone)
            terminalRequested = (
                isFinalPart
                or self._scanStopRequested
            )
            if terminalRequested:
                self._scanStopRequested = False
                self.doingNonFinalPartOfSequence = False
                self._setTriggerScopeScanButtonChecked(False)
                self._triggerScopeRunOutcome = (
                    not stopRequested,
                    'Scan was aborted.' if stopRequested else '',
                )
                self._releaseTriggerScopeRun(runToken)
        finally:
            self._triggerScopeCompletionPublishing = False
            if self._triggerScopeRunToken is None:
                self._scanStopRequested = False

    def _fireTriggerScopeRepeat(self):
        if not self._triggerScopeRepeatPending:
            return
        self._triggerScopeRepeatPending = False
        runToken = self._triggerScopeRunToken
        if (
            runToken is None
            or self._scanCoordinator.runForOwner(self) is not runToken
            or self._scanStopRequested
        ):
            if runToken is not None:
                self._scanStopRequested = False
                self.doingNonFinalPartOfSequence = False
                self._setTriggerScopeScanButtonChecked(False)
                self._triggerScopeRunOutcome = (False, 'Scan was aborted.')
                self._releaseTriggerScopeRun(runToken)
            return
        if not self._triggerScopeRepeatRequested():
            # The user can untick Repeat after the firmware completion signal
            # but before this deferred continuation runs.
            self._triggerScopeCompletionPublishing = True
            try:
                self.emitScanSignal(self._commChannel.sigScanDone)
                if (
                    self._scanStopRequested
                    or not self.doingNonFinalPartOfSequence
                ):
                    aborted = bool(self._scanStopRequested)
                    self._scanStopRequested = False
                    self.doingNonFinalPartOfSequence = False
                    self._setTriggerScopeScanButtonChecked(False)
                    self._triggerScopeRunOutcome = (
                        not aborted, 'Scan was aborted.' if aborted else ''
                    )
                    self._releaseTriggerScopeRun(runToken)
            finally:
                self._triggerScopeCompletionPublishing = False
                if self._triggerScopeRunToken is None:
                    self._scanStopRequested = False
            return
        self.runScanAdvanced(sigScanStartingEmitted=True)

    def _triggerScopeRepeatRequested(self):
        repeatEnabled = getattr(self._widget, 'repeatEnabled', None)
        if not callable(repeatEnabled):
            return False
        try:
            return bool(repeatEnabled())
        except Exception:
            self._logger.error(
                'Could not read the TriggerScope repeat state',
                exc_info=True,
            )
            return False

    def _requestTriggerScopeStop(self):
        """Stop continuation; firmware already in flight runs to completion."""
        self.doingNonFinalPartOfSequence = False
        self._triggerScopeRepeatPending = False
        if self._scanStopRequested:
            self._logger.debug('A TriggerScope stop is already pending')
            return
        self._scanStopRequested = True
        if self._triggerScopeCompletionPublishing:
            # The completion publisher re-checks this flag after sigScanDone,
            # so a recording teardown can terminalize a retained sequence run.
            return
        if not self.isRunning:
            runToken = self._triggerScopeRunToken
            if runToken is not None:
                self._failTriggerScopeScan()
            else:
                self._scanStopRequested = False
                self._setTriggerScopeScanButtonChecked(False)
                self._setTriggerScopeAbortPending(False)
            return
        self._setTriggerScopeAbortPending(True)
        self._logger.debug(
            'Stop requested while TriggerScope firmware is scanning: the '
            'current iteration will finish and no continuation will follow.'
        )

    def _failTriggerScopeScan(self, message=None):
        """Resolve an arm failure or explicit local force-stop exactly once."""
        hasSpecificMessage = message is not None
        message = str(message or 'Scan failed or was stopped.')
        with self._triggerScopeTerminalLock:
            runToken = self._triggerScopeRunToken
            if runToken is None:
                if hasSpecificMessage:
                    ScanLifecycleMixin._recordScanStartRejection(
                        self, message
                    )
                self.isRunning = False
                self._setTriggerScopeScanButtonChecked(False)
                self._setTriggerScopeAbortPending(False)
                return False
            self._triggerScopeRepeatPending = False
            self._cancelTriggerScopeUpload()
            self._scanStopRequested = True
            self.doingNonFinalPartOfSequence = False
            self.isRunning = False
            self._setTriggerScopeScanButtonChecked(False)
            self._setTriggerScopeAbortPending(False)

            token = self._scanCoordinator.tokenForOwner(self)
            if token is not None:
                self._scanCoordinator.resolve(token, FINISH_ABORT)
            self._scanStopRequested = False
            self._triggerScopeRunOutcome = (False, message)
            self._releaseTriggerScopeRun(runToken)
            return True

    def _releaseTriggerScopeRun(self, runToken):
        """Release one exact run, then publish its terminal boundary."""
        with self._triggerScopeTerminalLock:
            if self._triggerScopeRunToken is not runToken:
                return False
            startingPublished = self._triggerScopeStartingPublished
            self._triggerScopeRunToken = None
            self._triggerScopeStartingPublished = False

        callbackLock = threading.Lock()
        callbackDelivered = False
        # __dict__.get, not getattr: on a QObject shell without __init__ (test
        # doubles) getattr raises instead of returning the default.
        outcome = self.__dict__.get('_triggerScopeRunOutcome') or (True, '')
        self._triggerScopeRunOutcome = None

        def publishEnded():
            nonlocal callbackDelivered
            with callbackLock:
                if callbackDelivered:
                    return
                callbackDelivered = True
            try:
                if startingPublished:
                    self.emitScanSignal(self._commChannel.sigScanEnded)
            except Exception:
                self._logger.error(
                    'Failed to publish the TriggerScope scan-run end signal',
                    exc_info=True,
                )
            self._resolveTriggerScopeCompletions(runToken, *outcome)
            try:
                self._triggerScopeAutoStopRecording()
            except Exception:
                self._logger.error(
                    'Failed to publish TriggerScope auto-stop recording',
                    exc_info=True,
                )
            finally:
                self._scanCoordinator.finalizeRunRelease(runToken)
                self._endTriggerScopeStopParticipant()

        accepted = self._scanCoordinator.releaseRun(
            runToken,
            onReleased=lambda: self._deliverOnControllerThread(publishEnded),
            holdUntilFinalized=True,
        )
        if not accepted:
            # A stale callback must not publish an end boundary for a newer
            # run. If this exact token is already gone, its terminal was
            # delivered elsewhere.
            return False
        return True

    def _resolveTriggerScopeCompletions(self, runToken, successful, message=''):
        """Resolve the exact request completions bound to ``runToken``."""
        bound = self.__dict__.get('_triggerScopeBoundCompletions') or []
        matched = [c for c in bound if getattr(c, 'runToken', None) is runToken]
        for completion in matched:
            bound.remove(completion)
            try:
                completion.resolve(runToken, bool(successful), message)
            except Exception:
                self._logger.error(
                    'Failed to resolve a TriggerScope scan request completion',
                    exc_info=True,
                )

    def _runTriggerScopeScanExternal(self, recalculateSignals, isNonFinalPartOfSequence):
        """Shared ``runScanExternal`` for the TriggerScope family.

        Arms exactly as before (Repeat off, run-level start already
        published by the dispatcher). When the active request asked for an
        exact completion (the script/remote API does; scan-mode Recording
        does not, and keeps its legacy global-signal path), this reports
        acceptance or the recorded refusal to the workflow service and hands
        it a completion that this run's terminal resolves."""
        workflow = getattr(self._commChannel, 'scanWorkflow', None)
        wantsExact = getattr(workflow, 'active_request_wants_exact_completion', None)
        wantsExact = bool(wantsExact()) if callable(wantsExact) else False
        self._lastScanStartRejection = None
        completion = None
        if wantsExact:
            from ..WorkflowServices import ScanRequestCompletion
            completion = ScanRequestCompletion(self)
        self._externalTriggerScopeCompletion = completion
        try:
            self._widget.setRepeatEnabled(False)
            self.runScanAdvanced(
                recalculateSignals=recalculateSignals,
                isNonFinalPartOfSequence=isNonFinalPartOfSequence,
                sigScanStartingEmitted=True,
            )
        finally:
            self._externalTriggerScopeCompletion = None
            runToken = (
                completion.runToken
                if completion is not None else
                self._scanCoordinator.runForOwner(self)
            )
            accepted = runToken is not None
            message = '' if accepted else (
                self._lastScanStartRejection
                or 'TriggerScope scan controller refused the request or '
                   'failed to arm.'
            )
            report = getattr(workflow, 'report_scan_request_result', None)
            if callable(report):
                try:
                    report(
                        self, accepted, message,
                        runToken if accepted else None,
                        completion if accepted and completion is not None else None,
                    )
                except Exception:
                    self._logger.error(
                        'Failed to report the TriggerScope scan request result',
                        exc_info=True,
                    )
            if completion is not None:
                bound = self.__dict__.setdefault(
                    '_triggerScopeBoundCompletions', []
                )
                if not accepted and completion in bound:
                    bound.remove(completion)

    # ------------------------------------------------------------------
    # The common Stop (docs/gui.rst, "Stop")
    # ------------------------------------------------------------------

    def _registerTriggerScopeStopParticipant(self, *, external):
        """Take part in the common Stop for the run just reserved.

        Graceful is this family's stop as it always was: the firmware runs
        the scan in flight autonomously (it has no abort command), so it
        finishes and no repeat or further part follows. Now is the panel's
        force stop where it has one (Raster: ImSwitch ends the run and
        disarms its lasers although the firmware may still be scanning);
        elsewhere graceful == now."""
        coordinator = stop_coordinator_of(self.__dict__.get('_commChannel'))
        if coordinator is None:
            return
        self._endTriggerScopeStopParticipant()

        def alive():
            if self.__dict__.get('_triggerScopeRunToken') is not None or self.isRunning:
                return True
            try:
                return self._scanCoordinator.runForOwner(self) is not None
            except Exception:
                return True

        self.__dict__['_stopParticipant'] = coordinator.register(
            'TriggerScope scan', unit='scan',
            requestGraceful=self._requestTriggerScopeGracefulStop,
            requestNow=self._requestTriggerScopeStopNow,
            parent=STOP_PARENT_AUTO if external else None,
            alive=alive,
        )

    def _endTriggerScopeStopParticipant(self):
        participant = self.__dict__.pop('_stopParticipant', None)
        if participant is not None:
            participant.end()

    def _requestTriggerScopeGracefulStop(self):
        self.abortScan()
        return True

    def _requestTriggerScopeStopNow(self):
        forceStop = getattr(self, 'forceStopScan', None)
        if (callable(forceStop) and self.isRunning
                and self.__dict__.get('_scanStopRequested', False)):
            forceStop()
        else:
            self.abortScan()
        return True

    def _onTriggerScopePanelStopClicked(self):
        """A TriggerScope panel's Stop: the common Stop. Without anything
        registered with it, this panel's own stop as before."""
        def ownStop():
            if (self.__dict__.get('_scanStopRequested', False)
                    and callable(getattr(self, 'forceStopScan', None))):
                self.forceStopScan()
            else:
                self.abortScan()
        try:
            request_common_stop(self._commChannel, fallback=ownStop)
        except Exception:
            self._logger.error('Stop failed', exc_info=True)

    def _onTriggerScopeCommonStopStateChanged(self):
        participant = self.__dict__.get('_stopParticipant')
        coordinator = stop_coordinator_of(self.__dict__.get('_commChannel'))
        show = getattr(self._widget, 'setStopState', None)
        if not callable(show):
            return
        if participant is not None and coordinator is not None and participant.stopping:
            state = coordinator.state()
            if state.stage == STOP_GRACEFUL:
                self.__dict__['_commonStopShown'] = True
                show('graceful', state.buttonText())
                return
        if self.__dict__.get('_commonStopShown'):
            self.__dict__['_commonStopShown'] = False
            show('idle')

    def _deliverOnControllerThread(self, callback):
        try:
            self._invokeOnControllerThreadIfNeeded(callback)
            return
        except Exception:
            self._logger.error(
                'Failed to hand TriggerScope lifecycle work to the '
                'controller thread; using the fail-safe path',
                exc_info=True,
            )
        callback()

    def _triggerScopeWidgetFlag(self, name):
        value = getattr(self._widget, name, False)
        isChecked = getattr(value, 'isChecked', None)
        if callable(isChecked):
            try:
                return bool(isChecked())
            except Exception:
                return False
        return bool(value)

    def _triggerScopeAutoStopRecording(self):
        if self._triggerScopeWidgetFlag('autoStopRec'):
            self._commChannel.sigStopRecording.emit()

    def _setTriggerScopeScanButtonChecked(self, checked):
        setter = getattr(self._widget, 'setScanButtonChecked', None)
        if callable(setter):
            setter(checked)

    def _setTriggerScopeAbortPending(self, pending):
        setter = getattr(self._widget, 'setAbortPending', None)
        if callable(setter):
            setter(pending)
