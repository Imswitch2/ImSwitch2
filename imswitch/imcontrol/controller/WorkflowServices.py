import math
import threading
from dataclasses import dataclass

from imswitch.imcommon.framework import Signal, SignalInterface
from imswitch.imcommon.model import initLogger

_SCAN_DISPATCH_QUEUE_TIMEOUT_S = 30.0
_MISSING_SCAN_IDENTITY = object()


class _ScanDispatch:
    """One call marshalled onto the service object's UI-thread affinity."""

    def __init__(self, action) -> None:
        self.action = action
        self.result = None
        self.error = None
        self.finished = threading.Event()
        self._lock = threading.Lock()
        self._started = False
        self._cancelled = False

    def begin(self) -> bool:
        with self._lock:
            if self._cancelled:
                return False
            self._started = True
            return True

    def cancelIfQueued(self) -> bool:
        with self._lock:
            if self._started:
                return False
            self._cancelled = True
            return True


class ScanRequestCompletion:
    """Identity-scoped terminal for one accepted external scan request.

    Global scan signals are retained for compatibility, but they cannot safely
    wake a blocking workflow: a queued signal may belong to an older run.  The
    accepting controller binds this object to its exact run token and resolves
    it only from that controller's own success/failure path.
    """

    def __init__(self, owner) -> None:
        self.owner = owner
        self._runToken = None
        self._successful = None
        self._message = ''
        self._stopped = False
        self._callbacks = []
        self._event = threading.Event()
        self._lock = threading.Lock()

    def bind(self, runToken) -> None:
        if runToken is None:
            raise ValueError('A scan request completion requires a run token')
        with self._lock:
            if self._runToken is None:
                self._runToken = runToken
            elif self._runToken is not runToken:
                raise RuntimeError(
                    'A scan request completion cannot change run identity'
                )

    def resolve(self, runToken, successful: bool, message: str = '',
                stopped: bool = False) -> bool:
        """``stopped``: the run was stopped on request (Stop, a recording's
        stop, an API abort) -- not successful, but not failed either: what it
        completed is good (plan scan-stop-now)."""
        callbacks = ()
        with self._lock:
            if (
                self._runToken is None
                or self._runToken is not runToken
                or self._event.is_set()
            ):
                return False
            self._successful = bool(successful)
            self._message = str(message or '')
            self._stopped = bool(stopped)
            self._event.set()
            callbacks = tuple(self._callbacks)
            self._callbacks.clear()
        for callback in callbacks:
            try:
                callback(self)
            except Exception:
                # Completion publication is a hardware lifecycle terminal.
                # A subscriber failure must not make the exact request appear
                # unresolved or prevent other subscribers from being notified.
                pass
        return True

    def add_done_callback(self, callback) -> None:
        """Invoke ``callback(self)`` once this exact request is terminal."""
        if not callable(callback):
            raise TypeError('Scan request completion callback must be callable')
        callNow = False
        with self._lock:
            if self._event.is_set():
                callNow = True
            else:
                self._callbacks.append(callback)
        if callNow:
            try:
                callback(self)
            except Exception:
                pass

    def wait(self, timeout=None) -> bool:
        return self._event.wait(timeout)

    @property
    def runToken(self):
        with self._lock:
            return self._runToken

    @property
    def successful(self):
        with self._lock:
            return self._successful

    @property
    def stopped(self) -> bool:
        """The run was stopped on request; ``successful`` is False."""
        with self._lock:
            return self._stopped

    @property
    def message(self) -> str:
        with self._lock:
            return self._message


class ScanRequestResult:
    """Synchronous acceptance summary for one ``sigRunScan`` broadcast.

    The legacy Qt signal remains the transport, but scan controllers can report
    whether they actually accepted the request while that signal is being
    delivered.  Callers that need a real start handshake (notably scan-mode
    Recording) can then distinguish "armed" from "broadcast but refused".
    Older/standalone controllers simply leave ``handled`` false, preserving a
    detectable compatibility path instead of pretending acceptance.
    """

    def __init__(self) -> None:
        self._reports = []
        self._acceptedTokens = []
        self._acceptedCompletions = []
        # Set by run_scan_prepared before the global pre-arm signal is emitted.
        # It lets the caller distinguish a refusal that published no lifecycle
        # from a post-start failure that must still pair that start.
        self.startingPublished = False
        self.endingPublished = False
        # Set by run_scan_prepared(exact_completion=True): receivers that do
        # not otherwise report on requests bind and report an exact terminal.
        self.exactCompletionRequested = False

    def report(self, owner, accepted: bool, message: str = '',
               runToken=None, completion=None) -> None:
        self._reports.append((owner, bool(accepted), str(message or '')))
        if accepted:
            self._acceptedTokens.append((owner, runToken))
            self._acceptedCompletions.append(
                (owner, runToken, completion)
            )

    @property
    def handled(self) -> bool:
        return bool(self._reports)

    @property
    def accepted(self) -> bool:
        return any(accepted for _, accepted, _ in self._reports)

    @property
    def reports(self):
        return tuple(self._reports)

    @property
    def acceptedTokens(self):
        """Exact ``(owner, runToken)`` identities reported as accepted."""
        return tuple(self._acceptedTokens)

    @property
    def acceptedCompletions(self):
        """Exact request terminals reported by accepting controllers."""
        return tuple(self._acceptedCompletions)

    @property
    def rejectionMessage(self) -> str:
        messages = [
            message for _, accepted, message in self._reports
            if not accepted and message
        ]
        return '; '.join(messages) or 'No scan controller accepted the request.'


class LiveScreeningWorkflowService:
    """Narrow controller-to-controller seam for simple live screening.

    The service deliberately owns no power values and no acquisition lease. It
    only coordinates existing Laser and Settings controller capabilities: Live
    laser ON/OFF state and exact-target detector trigger changes.
    """

    def __init__(self, comm_channel) -> None:
        self._comm_channel = comm_channel

    def _controller(self, key, display_name):
        controller = self._comm_channel.controllerRegistry().get(key)
        if controller is None:
            raise RuntimeError(f'Required {display_name} widget not available')
        return controller

    def resolve_live_lasers(self, device_names):
        return self._controller('Laser', 'laser').resolveLiveIlluminationLasers(
            device_names
        )

    def get_laser_active(self, laser_name: str) -> bool:
        return bool(self._controller('Laser', 'laser').getLaserActive(laser_name))

    def set_laser_active(self, laser_name: str, active: bool) -> None:
        self._controller('Laser', 'laser').setLaserActive(laser_name, bool(active))

    def get_trigger_setting(self, detector_name: str):
        return self._controller(
            'Settings', 'detector settings'
        ).getDetectorTriggerSetting(detector_name)

    def set_trigger_mode(self, detector_name: str, mode: str) -> None:
        self._controller(
            'Settings', 'detector settings'
        ).setDetectorTriggerMode(detector_name, mode)

    def restore_trigger_setting(self, detector_name: str, setting) -> None:
        parameter_name, value = setting
        self._controller(
            'Settings', 'detector settings'
        ).setDetectorParameterExact(detector_name, parameter_name, value)


@dataclass(frozen=True)
class ScanSeriesSettings:
    """Runtime series settings shared by scan and Recording UIs.

    This is deliberately workflow state, not scan state: loading a saved scan,
    switching a Simple cloak profile, or editing hardware setup must never
    rewrite cadence or timepoint file grouping.
    """

    timepoints: int = 1
    interval_s: float = 0.0
    single_file: bool = True


class RecordingWorkflowService(SignalInterface):
    """Narrow scan-panel seam into Recording's scan-series transaction.

    Scan panels may ask for an acquisition to be recorded, but Recording keeps
    ownership of writer configuration, arming, file naming and finalization.
    The service owns the shared runtime series settings so Recording and Simple
    scan UIs can edit canonical cadence/file-grouping values without depending
    on each other.
    """

    sigScanSeriesSettingsChanged = Signal(object)
    sigScanSeriesActivityChanged = Signal(object, bool)
    sigRecordingAcquisitionOwnerChanged = Signal(object)

    def __init__(self, comm_channel) -> None:
        super().__init__()
        self._comm_channel = comm_channel
        self._scanSeriesSettings = ScanSeriesSettings()
        self._activeScanSeriesSource = None
        self._recordingAcquisitionOwner = None

    @staticmethod
    def _validated_scan_series_settings(timepoints, interval_s, single_file):
        try:
            timepoints_number = float(timepoints)
        except (TypeError, ValueError):
            raise ValueError(
                f'Scan-series timepoints must be a whole number, not {timepoints!r}.'
            ) from None
        if (
            not math.isfinite(timepoints_number)
            or timepoints_number < 1
            or not timepoints_number.is_integer()
        ):
            raise ValueError(
                f'Scan-series timepoints must be a whole number >= 1, not {timepoints!r}.'
            )

        try:
            interval_number = float(interval_s)
        except (TypeError, ValueError):
            raise ValueError(
                f'Scan-series interval must be a finite number >= 0, not {interval_s!r}.'
            ) from None
        if not math.isfinite(interval_number) or interval_number < 0:
            raise ValueError(
                f'Scan-series interval must be a finite number >= 0, not {interval_s!r}.'
            )

        return ScanSeriesSettings(
            timepoints=int(timepoints_number),
            interval_s=interval_number,
            single_file=bool(single_file),
        )

    def get_scan_series_settings(self) -> ScanSeriesSettings:
        return self._scanSeriesSettings

    def set_scan_series_settings(
        self, *, timepoints=None, interval_s=None, single_file=None
    ):
        current = self._scanSeriesSettings
        updated = self._validated_scan_series_settings(
            current.timepoints if timepoints is None else timepoints,
            current.interval_s if interval_s is None else interval_s,
            current.single_file if single_file is None else single_file,
        )
        if updated == current:
            return current
        self._scanSeriesSettings = updated
        self.sigScanSeriesSettingsChanged.emit(updated)
        return updated

    def record_scan_series(self, source, detector_names, *, use_series=True):
        """Start one recorded scan request using the shared output settings.

        ``use_series=False`` preserves the configured cadence for later but
        records this request as a one-shot acquisition.
        """
        controller = self._comm_channel.controllerRegistry().get('Recording')
        if controller is None:
            raise RuntimeError('Required Recording widget not available')
        settings = self.get_scan_series_settings()
        return controller.recordScanSeries(
            source,
            detector_names,
            settings.timepoints if use_series else 1,
            settings.interval_s if use_series else 0.0,
            settings.single_file,
        )

    def stop_scan_series(self, source) -> bool:
        """Stop only a recorded series owned by ``source``."""
        controller = self._comm_channel.controllerRegistry().get('Recording')
        if controller is None:
            return False
        stop = getattr(controller, 'stopScanSeries', None)
        return bool(stop(source)) if callable(stop) else False

    def publish_scan_series_activity(self, source, active: bool) -> None:
        active = bool(active)
        if active:
            if self._activeScanSeriesSource is source:
                return
            self._activeScanSeriesSource = source
            self.sigScanSeriesActivityChanged.emit(source, True)
            return
        if self._activeScanSeriesSource is not source:
            return
        self._activeScanSeriesSource = None
        self.sigScanSeriesActivityChanged.emit(source, False)

    def scan_series_active_for(self, source) -> bool:
        return self._activeScanSeriesSource is source

    def recording_acquisition_owner(self):
        """Return the scan UI currently owning Recording acquisition controls."""
        return self._recordingAcquisitionOwner

    def set_recording_acquisition_owner(self, source, active: bool = True) -> bool:
        """Claim/release Recording acquisition ownership for one scan source.

        Claims are source-scoped: an existing owner cannot be replaced by a
        different source, and a source cannot release somebody else's claim.
        """
        if source is None:
            return False
        active = bool(active)
        owner = self._recordingAcquisitionOwner
        if active:
            if owner is source:
                return True
            if owner is not None:
                return False
            self._recordingAcquisitionOwner = source
            self.sigRecordingAcquisitionOwnerChanged.emit(source)
            return True

        if owner is not source:
            return False
        self._recordingAcquisitionOwner = None
        self.sigRecordingAcquisitionOwnerChanged.emit(None)
        return True

    def recording_acquisition_owned_by(self, source) -> bool:
        return self._recordingAcquisitionOwner is source

    def recording_filename_suffix_changed(self, source) -> None:
        """Refresh Recording's read-only scan suffix preview, if present."""
        try:
            controllers = self._comm_channel.controllerRegistry()
        except Exception:
            return
        controller = controllers.get('Recording')
        refresh = getattr(controller, 'scanFilenameSuffixChanged', None)
        if callable(refresh):
            refresh(source)


class ScanWorkflowService(SignalInterface):
    """Small service wrapper for scan/recording workflow signals.

    This keeps legacy CommunicationChannel signals intact while giving new code
    a narrower coordination surface than the full global signal bus.
    """

    sigDispatchScanRequest = Signal(object)
    sigLaserScanStateChanged = Signal(object)

    def __init__(self, comm_channel) -> None:
        super().__init__()
        self._comm_channel = comm_channel
        self._activeScanRequest = None
        self._laserScanState = {}
        self._laserScanPreparationError = None
        self.sigDispatchScanRequest.connect(self._execute_scan_dispatch)

    def request_scan_parameters(self):
        """Return the loaded scan parameters as ``(analog, digital, positioners)``.

        Answered synchronously by one resolved scan controller (the active scan
        source, else the canonical ``Scan`` controller, else a lone controller
        exposing ``getScanParametersSnapshot``). Returns None when no
        controller can answer, so callers decide what "nothing loaded" means.
        """
        controller = self._scan_parameter_source()
        if controller is None:
            return None
        return controller.getScanParametersSnapshot()

    def scan_parameters_from_file(self, path):
        """The ``(analog, digital, positioners)`` a saved scan file gives,
        as the scan panel would hold them, without leaving the panel on it:
        the panel loads the file, the parameters are read, and the panel's
        own scan is put back. Raises ``ValueError`` (or the panel's error)
        when the file cannot be loaded, and a ``RuntimeError`` saying so when
        the panel could not be put back; ``None`` without a scan panel.

        On the way the panel's scan, its shared ``ScanStage``/``ScanTTL``
        attributes and its built signals change twice (to the file's scan and
        back); nothing runs in between."""
        import copy

        controller = self._scan_parameter_source()
        if controller is None:
            return None
        if not all(callable(getattr(controller, name, None))
                   for name in ('getScanParameters', 'setScanParameters', 'loadScanParamsFromFile')):
            raise ValueError('the scan panel cannot load a scan file')
        kept = controller.getScanParameters()
        result = error = None
        try:
            controller.loadScanParamsFromFile(str(path))
            analog, digital, positioners = controller.getScanParametersSnapshot()
            result = copy.deepcopy(analog), copy.deepcopy(digital), list(positioners)
        except Exception as failure:  # noqa: BLE001 - re-raised after the panel is put back
            error = failure
        try:
            controller.setScanParameters(kept)
        except Exception as failure:  # noqa: BLE001 - said, with what the panel holds now
            raise RuntimeError(
                f'the Scan panel could not be put back on its own scan ({failure}); '
                f'it may now hold {path}') from failure
        if error is not None:
            raise error
        return result

    def _scan_parameter_source(self):
        def answers(controller):
            return callable(getattr(controller, 'getScanParametersSnapshot', None))

        active = self._comm_channel.getActiveScanSource()
        if active is not None and answers(active):
            return active
        controllers = self._comm_channel.controllerRegistry()
        canonical = controllers.get('Scan')
        if canonical is not None and answers(canonical):
            return canonical
        capable = [c for c in controllers.values() if c is not None and answers(c)]
        return capable[0] if len(capable) == 1 else None

    def run_plsr_multicolor_scan(self) -> None:
        """Start the pLS-RESOLFT multicolor scan on the TriggerScope controllers.

        Targeted replacement for the former ``sigRunScanTriggerScopePLSRMulticolor``
        broadcast: calls the same entry point on every registered controller
        that exposes ``runScanPLSRMulticolorExternal``. Raises when there is
        none, instead of silently starting nothing.
        """
        targets = [
            controller
            for controller in self._comm_channel.controllerRegistry().values()
            if controller is not None
            and callable(getattr(controller, 'runScanPLSRMulticolorExternal', None))
        ]
        if not targets:
            raise RuntimeError(
                'No pLS-RESOLFT multicolor scan controller is registered.'
            )
        for controller in targets:
            controller.runScanPLSRMulticolorExternal()

    def publish_laser_scan_state(self, state_by_laser) -> None:
        """Publish semantic participation/power-ownership state per laser.

        The service owns a copy so consumers that are created after the scan
        controller can immediately query the current configuration. Repeated
        publication of identical state is ignored.
        """
        normalized = {
            str(name): state
            for name, state in dict(state_by_laser or {}).items()
        }
        if normalized == self._laserScanState:
            return
        self._laserScanState = normalized
        self.sigLaserScanStateChanged.emit(dict(self._laserScanState))

    def laser_scan_state(self):
        """Return the latest semantic scan-laser state as a defensive copy."""
        return dict(self._laserScanState)

    def laser_acquisition_states(self):
        """Resolved effective scan powers for current runtime laser paths.

        Scan-source features such as recording-name metadata can consume this
        without depending directly on ``LaserController``.
        """
        try:
            controllers = self._comm_channel.controllerRegistry()
        except Exception:
            return {}
        laser = controllers.get('Laser')
        getter = getattr(laser, 'getLaserAcquisitionStates', None)
        if not callable(getter):
            return {}
        return dict(getter() or {})

    def set_laser_scan_preparation_error(self, message) -> None:
        """Record a safety-critical laser pre-arm failure for this scan run.

        Scan lifecycle owners query this synchronously immediately before and
        after publishing ``sigScanDevicesResolved``.  This makes laser
        preparation fail closed even on Qt bindings where an exception raised
        inside a signal slot is reported rather than propagated to ``emit``.
        """
        self._laserScanPreparationError = str(message) if message else None

    def clear_laser_scan_preparation_error(self) -> None:
        self._laserScanPreparationError = None

    def laser_scan_preparation_error(self):
        """Return the current laser preparation failure, if any."""
        return self._laserScanPreparationError

    def prepare_recording_for_scan(self, source) -> bool:
        """Let an armed recording bind to ``source`` before it starts.

        A recording armed in scan-once mode on a standalone setup waits for the
        operator to start a scan from one of several scan widgets; this is
        where it learns which one and arms its manager with that scanner's
        frame count. Synchronous and vetoing on purpose: the scan must not run
        without the recording it was armed for, and by the time an announcement
        signal came back the firmware would already be moving.

        Returns True when there is nothing to prepare, when preparation
        succeeded, or when no Recording widget exists. False means the scan
        must not start.
        """
        try:
            controllers = self._comm_channel.controllerRegistry()
        except Exception:
            return True
        recording = controllers.get('Recording')
        prepare = getattr(recording, 'prepareForScanSource', None)
        if not callable(prepare):
            return True
        try:
            return bool(prepare(source))
        except Exception:
            # A recording that could not even be asked has not been armed for
            # this scan. Refusing is the fail-closed answer: a scan that runs
            # anyway destroys the sample state the operator meant to record.
            initLogger(self).error(
                'The recording controller failed while binding to the scan '
                'that was starting; the scan was not started',
                exc_info=True,
            )
            return False

    def run_scan_prepared(
        self,
        recalculate_signals: bool,
        is_non_final_part_of_sequence: bool,
        notify_starting: bool = True,
        preferred_source=None,
        exact_completion: bool = False,
    ) -> ScanRequestResult:
        """Preflight, pre-arm, and dispatch one scan as one UI transaction.

        Keeping these operations inside one UI event prevents two worker
        facades from both passing preflight and publishing starts before either
        reserves the shared scan coordinator. The result records whether the
        start was actually published so rejection/error cleanup can pair only a
        real lifecycle.
        """
        def preflightNotifyAndRun():
            source = self._resolved_scan_source(preferred_source)
            if exact_completion:
                # Ask every receiver (including ones that do not otherwise
                # report on requests) for an exact completion terminal.
                self._activeScanRequest.exactCompletionRequested = True
            getActiveSource = getattr(
                self._comm_channel, 'getActiveScanSource', None
            )
            activeSource = (
                getActiveSource()
                if callable(getActiveSource) else None
            )
            if activeSource is not None:
                self.report_scan_request_result(
                    source if source is not None else activeSource,
                    False,
                    'Another scan source is already active.',
                )
                return
            if source is not None:
                coordinator = getattr(source, '_scanCoordinator', None)
                runForOwner = getattr(coordinator, 'runForOwner', None)
                if callable(runForOwner):
                    retainedRun = runForOwner(source)
                    if notify_starting and retainedRun is not None:
                        self.report_scan_request_result(
                            source,
                            False,
                            'This scan source already owns a retained run; '
                            'continue it without publishing a new start.',
                        )
                        return
                    if not notify_starting and retainedRun is None:
                        self.report_scan_request_result(
                            source,
                            False,
                            'A scan continuation requires an existing retained '
                            'run.',
                        )
                        return
                runScan = getattr(source, 'runScanExternal', None)
                if not callable(runScan):
                    raise TypeError(
                        'The selected scan source does not expose '
                        'runScanExternal'
                    )
                refusalCheck = getattr(
                    source, '_externalScanStartRefusal', None
                )
                if callable(refusalCheck):
                    refusalMessage = refusalCheck()
                    if refusalMessage:
                        self.report_scan_request_result(
                            source, False, refusalMessage
                        )
                        return

            request = self._activeScanRequest
            if request is None:
                raise RuntimeError(
                    'Prepared scan dispatch has no active request envelope'
                )
            if notify_starting:
                # Mark first so a failing pre-arm listener is still paired.
                request.startingPublished = True

            scanEndedSignal = getattr(
                self._comm_channel, 'sigScanEnded', None
            )
            connectEnded = getattr(scanEndedSignal, 'connect', None)
            disconnectEnded = getattr(scanEndedSignal, 'disconnect', None)
            observingEnd = False

            def observeEnd(*_args, **_kwargs):
                request.endingPublished = True

            if callable(connectEnded):
                try:
                    connectEnded(observeEnd)
                    observingEnd = True
                except Exception:
                    # End observation is only duplicate-suppression metadata. A
                    # broken observer connection must not prevent the actual
                    # controller request from being dispatched.
                    pass
            dispatchError = None
            try:
                if notify_starting:
                    self._comm_channel.sigScanStarting.emit()
                if source is not None:
                    runScan(
                        recalculate_signals,
                        is_non_final_part_of_sequence,
                    )
                else:
                    self._comm_channel.sigRunScan.emit(
                        recalculate_signals,
                        is_non_final_part_of_sequence,
                    )
            except Exception as error:
                dispatchError = error
                raise
            finally:
                try:
                    # A synchronous rejection owns no future controller
                    # terminal. The same is true when pre-arm publication or
                    # dispatch raises before a receiver can report ownership.
                    # Pair the already-published lifecycle here on the UI
                    # thread, unless an accepted controller owns the future end
                    # or the controller already emitted it.
                    if (
                        request.startingPublished
                        and (request.handled or dispatchError is not None)
                        and not request.accepted
                        and not request.endingPublished
                        and scanEndedSignal is not None
                    ):
                        # Mark before emitting so a failing end listener cannot
                        # make the worker facade attempt a duplicate publication.
                        request.endingPublished = True
                        scanEndedSignal.emit()
                finally:
                    if observingEnd and callable(disconnectEnded):
                        try:
                            disconnectEnded(observeEnd)
                        except Exception:
                            pass

        return self._dispatch_scan_request(preflightNotifyAndRun)

    def run_scan(self, recalculate_signals: bool,
                 is_non_final_part_of_sequence: bool,
                 notify_starting: bool = True) -> ScanRequestResult:
        """Target one resolved source, or use the legacy broadcast transport.

        Dispatch is marshalled onto this service's UI-thread affinity, where
        normal scan-controller connections deliver synchronously even when a
        script called from a worker. When the application exposes source
        resolution, ambiguity or an incapable setup fails closed instead of
        falling back to a broadcast that could start several controllers.
        Adapters without source resolution retain the legacy broadcast path.
        ``handled=False`` identifies a targeted/broadcast legacy receiver that
        does not implement the acknowledgement contract.
        """
        source = self._resolved_scan_source()
        if source is not None:
            return self.run_scan_from(
                source,
                recalculate_signals,
                is_non_final_part_of_sequence,
                notify_starting=notify_starting,
            )
        # The broadcast lands on ``runScanExternal`` exactly as the targeted
        # path does, so it makes the same assertion and owes the same start.
        return self._dispatch_with_lifecycle(
            lambda: self._comm_channel.sigRunScan.emit(
                recalculate_signals, is_non_final_part_of_sequence
            ),
            notify_starting,
        )

    def exact_wait_supported(self) -> bool:
        """Whether blocking workflow completion can be identity-scoped."""
        source = self._resolved_scan_source()
        return bool(
            getattr(source, 'supportsExactScanRequestCompletion', False)
        )

    def is_ui_thread(self) -> bool:
        """Whether the caller is on this service QObject's UI affinity."""
        try:
            from qtpy import QtCore

            return QtCore.QThread.currentThread() is self.thread()
        except Exception:
            return threading.current_thread() is threading.main_thread()

    def active_request_wants_exact_completion(self) -> bool:
        """Whether the request being delivered asked receivers that do not
        normally report to bind and report an exact completion."""
        request = self._activeScanRequest
        return bool(getattr(request, 'exactCompletionRequested', False))

    def _resolved_scan_source(self, preferred_source=None):
        """Resolve the one production scan target without unsafe fallback.

        ``preferred_source`` is a widget key picking one controller on rigs
        with several scanners; without it the channel's own resolution order
        applies (explicit operator choice, the canonical Scan controller, a
        lone capable controller, otherwise ambiguity fails closed)."""
        resolveSource = getattr(
            self._comm_channel, 'getRecordingScanSource', None
        )
        if not callable(resolveSource):
            return None
        if preferred_source:
            source = resolveSource(preferredKey=preferred_source)
        else:
            source = resolveSource()
        if source is None:
            raise RuntimeError(
                'Scan-source resolution returned no controller; refusing to '
                'broadcast an automated scan request.'
            )
        return source

    def run_scan_from(self, source, recalculate_signals: bool,
                      is_non_final_part_of_sequence: bool,
                      notify_starting: bool = True) -> ScanRequestResult:
        """Invoke exactly one pre-resolved scan source.

        This is the safe path for ScanLapse: standalone scan setups can have
        several receivers on the legacy broadcast, each of which would command
        hardware before ambiguity could be detected.

        Publishing ``sigScanStarting`` is part of the job, not a courtesy.
        ``runScanExternal`` arms with ``sigScanStartingEmitted=True`` -- it
        *asserts* the run-level start is already on the channel, and its
        terminal publishes ``sigScanEnded`` on the strength of that assertion.
        A dispatch that skips the start therefore produces a scan that ends
        without ever having begun, and consumers that yield hardware for the
        duration of a scan -- the focus lock above all -- go on driving an
        actuator the waveform is sweeping. Callers that own the lifecycle
        themselves pass ``notify_starting=False``.
        """
        runScan = getattr(source, 'runScanExternal', None)
        if not callable(runScan):
            raise TypeError(
                'The selected scan source does not expose runScanExternal'
            )

        return self._dispatch_with_lifecycle(
            lambda: runScan(
                recalculate_signals, is_non_final_part_of_sequence
            ),
            notify_starting,
        )

    def _dispatch_with_lifecycle(self, action, notify_starting: bool):
        """Dispatch ``action``, publishing and pairing the run-level start.

        The emission happens inside the dispatched action so it lands on this
        service's UI thread ahead of the arm. Emitted from the calling worker it
        would merely *queue* the consumer slots, and the scan would already be
        running by the time anything had yielded to it.
        """
        def startThenRun():
            request = self._activeScanRequest
            endedSignal = getattr(self._comm_channel, 'sigScanEnded', None)
            observing = False
            if notify_starting and request is not None:
                # Watching for the end lets a controller that publishes its own
                # terminal inside this same call be recognised as the owner,
                # rather than collecting a second end on top of it.
                def observeEnd(*_args, **_kwargs):
                    request.endingPublished = True

                connect = getattr(endedSignal, 'connect', None)
                if callable(connect):
                    try:
                        connect(observeEnd)
                        observing = True
                    except Exception:
                        # Duplicate-suppression metadata only. Losing it must
                        # not stop the scan from being dispatched.
                        pass
            dispatchError = None
            try:
                if notify_starting:
                    # Mark first, so a failing start listener is still paired.
                    if request is not None:
                        request.startingPublished = True
                    self._comm_channel.sigScanStarting.emit()
                return action()
            except Exception as error:
                dispatchError = error
                raise
            finally:
                try:
                    self._pair_unowned_scan_start(request, dispatchError)
                finally:
                    if observing:
                        disconnect = getattr(endedSignal, 'disconnect', None)
                        if callable(disconnect):
                            try:
                                disconnect(observeEnd)
                            except Exception:
                                pass

        return self._dispatch_scan_request(startThenRun)

    def _pair_unowned_scan_start(self, request, dispatchError=None) -> None:
        """Publish the end of a start no controller took responsibility for.

        Deliberately narrow, and identical to the rule ``run_scan_prepared``
        already applies. A start is paired here only when a controller actually
        *reported* on the request and refused it: an accepted one already owes a
        terminal, and an unhandled one belongs to a legacy receiver that may
        well have started and will publish its own end, which an early one here
        would race. A dispatch that raised is paired on the same footing as a
        report, since the caller is left with an exception rather than a
        request it could reason about.
        """
        if request is None or not request.startingPublished:
            return
        if request.accepted or request.endingPublished:
            return
        if not (request.handled or dispatchError is not None):
            return
        endedSignal = getattr(self._comm_channel, 'sigScanEnded', None)
        if endedSignal is None:
            return
        # Mark before emitting so a failing end listener cannot make a later
        # path attempt a second publication.
        request.endingPublished = True
        try:
            endedSignal.emit()
        except Exception:
            initLogger(self).error(
                'Failed to pair a refused scan request with its lifecycle '
                'end; consumers may stay yielded to a scan that never ran.',
                exc_info=True,
            )

    def _dispatch_scan_request(self, action) -> ScanRequestResult:
        """Run controller-facing dispatch on this service's UI thread.

        Workflow scripts commonly run on a worker thread. A direct Qt signal
        from there queues controller slots and returns before they can report
        acceptance, which would silently downgrade a coordinated request to
        the unsafe legacy/global-terminal path. This identity-carrying
        envelope blocks only the caller while the UI thread performs the
        synchronous start handshake.
        """
        dispatch = _ScanDispatch(action)
        self.sigDispatchScanRequest.emit(dispatch)
        if not dispatch.finished.wait(_SCAN_DISPATCH_QUEUE_TIMEOUT_S):
            if dispatch.cancelIfQueued():
                raise TimeoutError(
                    'Timed out waiting for the UI thread to accept the scan '
                    'request; no scan was started.'
                )
            # The UI handler already began. Do not abandon a request that may
            # have touched hardware and let it start later without an owner.
            dispatch.finished.wait()
        if dispatch.error is not None:
            raise dispatch.error
        return dispatch.result

    def _execute_scan_dispatch(self, dispatch) -> None:
        if not dispatch.begin():
            dispatch.finished.set()
            return
        try:
            dispatch.result = self._run_scan_request(dispatch.action)
        except Exception as error:
            dispatch.error = error
        finally:
            dispatch.finished.set()

    def _run_scan_request(self, dispatch) -> ScanRequestResult:
        if self._activeScanRequest is not None:
            raise RuntimeError('A nested scan request cannot be acknowledged')
        request = ScanRequestResult()
        self._activeScanRequest = request
        try:
            try:
                dispatch()
            except Exception as error:
                # Direct targeted dispatch can propagate controller failures.
                # Preserve the acceptance/ownership reports collected in that
                # same call so a higher-level lifecycle owner can decide
                # whether it must pair the published start or the controller
                # already owns a deferred end.
                try:
                    error.scanRequestResult = request
                except Exception:
                    pass
                raise
        finally:
            self._activeScanRequest = None
        return request

    def report_scan_request_result(self, owner, accepted: bool,
                                   message: str = '',
                                   runToken=None,
                                   completion=None) -> bool:
        """Record one controller's result during the active signal delivery."""
        request = self._activeScanRequest
        if request is None:
            return False
        request.report(
            owner, accepted, message, runToken, completion
        )
        return True

    def request_scan_frequency(self):
        """Return the Recording widget's timelapse frequency, or None.

        None means there is no Recording controller to ask.
        """
        recording = self._comm_channel.controllerRegistry().get('Recording')
        getter = getattr(recording, 'getTimelapseFreq', None)
        return getter() if callable(getter) else None

    def set_axis_centers(self, devices, centers) -> None:
        self._comm_channel.sigSetAxisCenters.emit(devices, centers)

    def start_external_recording(self) -> None:
        self._comm_channel.sigStartRecordingExternal.emit()

    def notify_scan_starting(self) -> None:
        self._comm_channel.sigScanStarting.emit()

    def notify_scan_ended(self) -> None:
        self._comm_channel.sigScanEnded.emit()

    def abort_scan(self) -> None:
        self._comm_channel.sigAbortScan.emit()

    def abort_scan_from(self, source, runToken=None) -> None:
        """Abort a source only if it still owns the caller's exact run token."""
        abortScan = getattr(source, 'abortScan', None)
        if not callable(abortScan):
            raise TypeError(
                'The selected scan source does not expose abortScan'
            )

        def abortIfCurrent():
            if runToken is not None:
                try:
                    coordinator = getattr(source, '_scanCoordinator', None)
                    runForOwner = getattr(coordinator, 'runForOwner', None)
                except Exception:
                    # An unreadable owner identity is not authority to abort
                    # whichever generation the adapter may now be running.
                    return
                if callable(runForOwner):
                    try:
                        currentToken = runForOwner(source)
                    except Exception:
                        return
                    if currentToken is not runToken:
                        return
                else:
                    ownsToken = getattr(
                        source, 'ownsScanRunToken', None
                    )
                    if callable(ownsToken):
                        try:
                            if not ownsToken(runToken):
                                return
                        except Exception:
                            return
                    else:
                        try:
                            localToken = getattr(
                                source,
                                '_scanRunToken',
                                _MISSING_SCAN_IDENTITY,
                            )
                        except Exception:
                            return
                        if localToken is not runToken:
                            return
                    if (
                        not callable(ownsToken)
                        and localToken is _MISSING_SCAN_IDENTITY
                    ):
                        return
            abortScan()

        # Facade waits and timeout handling run on worker threads. Marshal the
        # targeted abort through the same UI-affine envelope as scan starts so
        # abortScan/scanFailed never touch QWidget state from that worker.
        self._dispatch_scan_request(abortIfCurrent)

    def finish_scan_run_after_current_from(self, source, runToken=None) -> None:
        """Gracefully end a source's exact run after its current iteration."""
        finish = getattr(source, 'finishScanRunAfterCurrent', None)
        if not callable(finish):
            raise TypeError(
                'The selected scan source does not expose '
                'finishScanRunAfterCurrent'
            )

        def finishIfCurrent():
            if runToken is not None:
                try:
                    coordinator = getattr(source, '_scanCoordinator', None)
                    runForOwner = getattr(coordinator, 'runForOwner', None)
                except Exception:
                    return
                if callable(runForOwner):
                    try:
                        currentToken = runForOwner(source)
                    except Exception:
                        return
                    if currentToken is not runToken:
                        return
                else:
                    ownsToken = getattr(source, 'ownsScanRunToken', None)
                    if callable(ownsToken):
                        try:
                            if not ownsToken(runToken):
                                return
                        except Exception:
                            return
                    else:
                        try:
                            localToken = getattr(
                                source, '_scanRunToken', _MISSING_SCAN_IDENTITY
                            )
                        except Exception:
                            return
                        if localToken is not runToken:
                            return
                    if (
                        not callable(ownsToken)
                        and localToken is _MISSING_SCAN_IDENTITY
                    ):
                        return
            finish()

        # Keep all controller/widget touches on the scan service's UI thread,
        # just like targeted start and abort operations.
        self._dispatch_scan_request(finishIfCurrent)
