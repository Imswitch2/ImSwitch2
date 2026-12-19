import numpy as np
import matplotlib.pyplot as plt
import threading
import time

from imswitch.imcommon.framework import Signal, Thread, Worker
from imswitch.imcommon.model import initLogger, memory_limits
from .._scan_execution import PARTICIPANTS_KEY
from ._frame_publication import (
    begin_frame_storage,
    commit_frame_storage,
    current_frame_geometry,
    display_frame,
    pending_scan_geometry,
    read_with_frame_geometry,
    remember_scan_geometry,
    repeats_placement,
)
from .DetectorManager import (
    _queueBudgetBytes,
    ChunkPayload, DetectorManager, _EMPTY_CHUNK, scanPixelSizesToZYX,
)
from ._live_display import LiveDisplayThrottle, display_from_raw
from imswitch.imcontrol.model.scan_frame import with_live_plane
from ._read_ahead import (
    ReadAhead, SimulatedPace, raster_samples_consumed, read_ahead_samples,
    simulated_finish_timeout_s,
)
from imswitch.imcontrol.model.scan_parameters import lag_samples_for
from ._mock_optics import (
    LaserStates, PointScanOptics, PointScanSignal, unlit_message,
)
from imswitch.imcontrol.model.virtual_microscope.detection import dead_time
from ._card_sample import CardSampleSignal, card_sample_preset
from ._mock_sample import MockSample
from ._visit_order import VisitOrder
from ._position_feedback import (
    FEEDBACK_TASK, FeedbackWindows, SharedFeedback, card_of, counter_feedback_plan,
    lagged_signals, shared_feedback, simulated_readings,
)
from ._trajectory_measure import (
    TrajectoryDetectorMixin, TrajectoryMeasurement, is_trajectory, run_trajectory,
)
from imswitch.imcontrol.model.scan_program.scan_info import TRAJECTORY_KEY

UpdateRateInPixels = 0.05 # update image every Xth pixel, depends on how efficient the data transfer code is.
#: The dwell ``mockPhotonCountMean`` and ``mockPhotonCountMax`` are given at:
#: they are a count rate (800 at 10 µs is 80 counts per µs), so a pixel
#: dwelt on twice as long counts twice as much. They were counts per pixel
#: whatever the dwell, so a longer dwell did not raise the signal (reported
#: 2026-12-02).
MOCK_REFERENCE_DWELL_S = 10e-6
_SCAN_THREAD_JOIN_TIMEOUT_MS = 2000


def _joinScanThreadBounded(thread, timeoutMs, detectorName):
    """Join framework.Thread without relying on an unavailable timeout API."""
    timeoutMs = max(0, int(timeoutMs))
    try:
        joined = thread.wait(timeoutMs)
    except TypeError:
        deadline = time.monotonic() + timeoutMs / 1000
        while thread.isRunning():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(
                    f'{detectorName} scan thread did not stop within '
                    f'{timeoutMs / 1000:g} s'
                )
            time.sleep(min(0.01, remaining))
        # The abstraction's wait() has no timeout. Calling it only after
        # isRunning() is false makes this a non-blocking reap.
        thread.wait()
        return

    if joined is False or thread.isRunning():
        raise RuntimeError(
            f'{detectorName} scan thread did not stop within '
            f'{timeoutMs / 1000:g} s'
        )


def _timerClockTerminalOf(nidaqManager):
    """The timer counter's output terminal, or None when none is configured.

    Tolerant of test doubles: anything that is not a terminal name is None,
    which only matters on hardware, where requireTimerClock() refuses it.
    """
    accessor = getattr(nidaqManager, 'getTimerClockTerminal', None)
    terminal = accessor() if callable(accessor) else None
    return terminal if isinstance(terminal, str) else None


def _timerRateOf(nidaqManager):
    """The timer counter's pulse rate in hertz; 1 MHz when it cannot say."""
    try:
        return float(getattr(nidaqManager, 'timerRateHz'))
    except (AttributeError, TypeError, ValueError):
        return 1e6


def _requireTimerClock(detectorName, terminal):
    if terminal is None:
        raise RuntimeError(
            f'{detectorName} takes its sample clock from the NI-DAQ timer '
            f'counter, but nidaq.timerCounterChannel is not set in the setup '
            f'file. Set it to a counter no detector uses, e.g. "Dev1/ctr2".'
        )
    return terminal


class APDManager(TrajectoryDetectorMixin, DetectorManager):
    """ DetectorManager that deals with an avalanche photodiode connected to a
    counter input on a Nidaq card.

    Manager properties:
    - ``terminal`` -- the physical input terminal on the Nidaq to which the APD
      is connected
    - ``ctrInputLine`` -- the counter that the physical input terminal is
      connected to
    """

    def __init__(self, detectorInfo, name, nidaqManager, **_lowLevelManagers):

        self.__logger = initLogger(self, instanceName=name)

        model = name
        self._name = name
        self.setPixelSize([1, 1])
        fullShape = (100, 100)
        # APD photon counts are non-negative integers — uint16 is sufficient
        # for typical fluorescence; the TTL-multiplying path will reallocate
        # as float32 (to preserve NaN as a "no-data" marker) in initiateImage.
        self._image = np.zeros(fullShape, dtype=np.uint16)
        # What live view shows until the first scan builds the real one: a
        # camera's live view also asks every other acquisition detector for
        # its latest frame, which used to fail here before any scan.
        self._image_display = np.zeros(fullShape, dtype=np.uint16)
        # The sample clock is the NI-DAQ timer counter's pulse train: its rate
        # and terminal come from the manager that generates it, not from a
        # literal here (which named counter 2 whatever the setup file chose).
        self._detection_samplerate = _timerRateOf(nidaqManager)
        self._nidaq_clock_source = _timerClockTerminalOf(nidaqManager)
        manager_props = detectorInfo.managerProperties
        self._channel = manager_props["ctrInputLine"]
        device_name = manager_props.get("deviceName", "Dev1")
        if isinstance(self._channel, int):
            self._channel = f'{device_name}/ctr{self._channel}'  # for backwards compatibility
        self._terminal = manager_props["terminal"]
        self._mock_photon_count_mean = float(
            manager_props.get(
                "mockPhotonCountMean",
                manager_props.get("mock_photon_count_mean", 800.0),
            )
        )
        self._mock_photon_count_max = max(
            1,
            int(
                manager_props.get(
                    "mockPhotonCountMax",
                    manager_props.get("mock_photon_count_max", 5000),
                )
            ),
        )
        self._mock_random_seed = manager_props.get(
            "mockRandomSeed",
            manager_props.get("mock_random_seed", None),
        )
        self._warned_mock_count_clip = False
        # A synthetic sample imaged from the scan waveforms (simulation only).
        self._mock_block = manager_props.get("mockSample")
        self._mock_sample = (None if card_sample_preset(self._mock_block)
                             else MockSample.from_property(self._mock_block))
        self._mock_optics = PointScanOptics.from_property(manager_props.get("mockSample"))
        # The lasers' set power and on/off state (read-only); unknown, so
        # lit, until the master controller attaches the lasers' published
        # state (attachMockLaserStates).
        self._mock_laser_states = LaserStates()
        # Bleaching lasts as long as the detector: a region scanned again
        # comes back dimmer.
        self._mock_bleaching = self._mock_optics.make_bleaching(self._mock_sample)

        self._frameCount = 0
        self._scanWorker = None
        self._scanThread = None
        self._scanParticipating = False
        self._scanLifecycleLock = threading.Lock()
        self._scanGeneration = 0
        self._preparedScanGeneration = None
        self._activeScanGeneration = None
        self._tearingDownScanGenerations = set()
        self._completedScanGenerations = set()
        # Raw-chunk latch. `_onFrameBoundary` fires once per Z plane, so
        # `_image` is a volume still being filled; a recording that took the
        # first one would keep a stack with plane 0 written and the rest zero.
        # The volume is only published once its scan reaches a terminal state,
        # which happens during teardown -- after the last boundary -- so this
        # cannot be driven off a frame event and needs its own state.
        self._rawGeneration = None
        self._rawReady = False
        self._rawDelivered = True
        self._rawAborted = False
        # Generations whose scan did not finish normally. Raw readiness keys
        # on the *outcome* of a generation, not on teardown having run:
        # teardown runs on every path, including the ones that leave the
        # volume half-written.
        self._rawFailedGenerations = set()
        self._finishAcks = {}
        self._scanTeardownOperation = None
        self.__newFrameReady = False
        self._ttlmultiplying = False
        self.acquisition = True
        # Deterministic rate limiter for the in-progress live preview. Caps
        # full-image napari redraws at a fixed rate (default 20 Hz) instead of
        # the old shape-dependent random gate that flooded the GUI on fast
        # scans. Tunable per rig via the ``liveUpdateIntervalMs`` config prop.
        self._liveThrottle = LiveDisplayThrottle(
            min_interval_s=max(
                0.0,
                float(manager_props.get("liveUpdateIntervalMs", 50.0)) / 1000.0,
            )
        )
        self._debug_mode = False  # run mode for plotting detected samples
        # Generate detected samples instead of reading the NI-DAQ counter input.
        # Forced on whenever the NI-DAQ itself is simulating: with no hardware
        # the counter-input task is None, so reading it would crash
        # (startInputTask -> None.start()). An explicit config flag can also turn
        # it on against a real NI-DAQ for bench testing.
        self._simulation_mode = bool(
            manager_props.get("simulation_mode", False)
            or getattr(nidaqManager, 'isSimulated', False)
        )
        if self._mock_sample is not None and self._simulation_mode:
            # Built once per process (about a second); not on the first scan.
            threading.Thread(target=self._mock_sample.view,
                             args=(self._mock_optics.psf_sigma_um,), daemon=True,
                             name='mock-sample').start()

        # Prepare detector manager parameters and signal connections
        parameters = {}
        self._nidaqManager = nidaqManager
        self._nidaqManager.sigScanBuilt.connect(
            self._onScanBuilt
        )
        self._nidaqManager.sigScanStarted.connect(self.startScan)
        self.__shape = fullShape
        super().__init__(detectorInfo, name, fullShape=fullShape, supportedBinnings=[1],
                         model=model, parameters=parameters, croppable=False)
        if self._simulation_mode:
            self._setMockActive("Simulated NI-DAQ detector backend")

    def __del__(self):
        try:
            self._teardownScan(raiseErrors=False)
        except Exception as error:
            try:
                state = object.__getattribute__(self, '__dict__')
            except Exception:
                state = {}
            logger = state.get('_APDManager__logger')
            if logger is not None:
                logger.warning(
                    'Failed to clean up APD scan worker: %s', error
                )
        if hasattr(super(), '__del__'):
            super().__del__()

    def initiateScan(self, scanInfoDict, signalDict):
        remember_scan_geometry(self, scanInfoDict)
        participants = scanInfoDict.get(PARTICIPANTS_KEY)
        self._scanParticipating = (
            participants is None or self.name in participants
        )
        self._preparedScanGeneration = None
        # A new scan clears the abort veto and any volume the last one left:
        # otherwise one cancelled scan would silence the raw chunk for the
        # rest of the session, and a stale buffer could be published as this
        # scan's result.
        self._rawAborted = False
        self._abandonRaw()
        if not self._scanParticipating:
            return
        # A trajectory is measured window by window into a gridded rate image
        # (plan §6); its image is float, NaN where no window landed.
        self._trajectoryMode = is_trajectory(scanInfoDict)
        self._trajectoryState = None
        if self._trajectoryMode and self._ttlmultiplying:
            raise ValueError(f'{self.name}: TTL multiplying cannot be combined with a '
                             'trajectory, which is measured window by window.')

        # The scan-scoped participant snapshot is authoritative.  Do not gate
        # on ``acquisition``: it is a coarse hardware-state flag and older
        # versions left it true after the last lease was released.
        # Fresh scan: let the first line refresh the preview immediately.
        with self._scanLifecycleLock:
            operation = self._scanTeardownOperation
            needsTeardown = (
                self._scanWorker is not None
                or self._scanThread is not None
                or (
                    operation is not None
                    and not operation['event'].is_set()
                )
            )
        if needsTeardown:
            self._teardownScan(raiseErrors=True)
        with self._scanLifecycleLock:
            self._scanGeneration += 1
            generation = self._scanGeneration
            self._completedScanGenerations = {
                item for item in self._completedScanGenerations
                if item >= generation - 8
            }
        self._liveThrottle.reset()
        # Where each visit belongs, for interleaved or serpentine axes.
        self._visitOrder = VisitOrder.from_scan_info(scanInfoDict)
        workerClass = TrajectoryScanWorker if self._trajectoryMode else ScanWorker
        self._scanWorker = workerClass(self, scanInfoDict, signalDict)
        self._scanWorker.scanGeneration = generation
        if self._trajectoryMode:
            self._scanWorker.trajectoryImage.connect(self._onTrajectoryImage)
            self._trackTrajectory(generation, self._scanWorker._trajectory)
        self._scanTeardownOperation = None
        self._scanThread = Thread()
        self._scanWorker.moveToThread(self._scanThread)
        self._scanThread.started.connect(self._scanWorker.run)
        self._scanWorker.scanning = True
        self._scanWorker.d2Step.connect(
            self._onScanPixels
        )
        self._scanWorker.acqDoneSignal.connect(self.stopAcquisitionLocal)
        self._scanWorker.d3Step.connect(self._onFrameBoundary)
        if self._debug_mode:
            plt.figure(1)
        self._linestep = getattr(self._scanWorker, "_linestep", 1)
        self._preparedScanGeneration = generation
        # The new scan's frame, empty, before its first pixel: the viewer
        # shapes the layer for it now (a dimension change rebuilds the layer
        # here, not at the first plane's end) and follows plane 0.
        if not self._trajectoryMode:
            self._publishLivePreview(
                (0,) * max(0, np.ndim(self._image) - 2), force=True
            )

    def _onScanBuilt(self, scanInfoDict, signalDict, _devices):
        try:
            if self._simulation_mode:
                self.mockStartScan(scanInfoDict, signalDict)
            else:
                self.initiateScan(scanInfoDict, signalDict)
        except Exception as error:
            self.__logger.exception('APD scan preparation failed')
            try:
                self._teardownScan(raiseErrors=False)
            except Exception:
                self.__logger.exception(
                    'APD partial preparation cleanup failed'
                )
            self._reportScanBuildFailure('prepare', error)

    def _reportScanBuildFailure(self, stage, error):
        try:
            self._nidaqManager.reportScanBuildFailure(
                f'{self.name}.{stage}', error
            )
        except Exception:
            # A reporting failure must not let the original exception escape a
            # Qt slot, where several bindings treat it as process-fatal.
            self.__logger.exception(
                'Failed to report APD scan %s failure', stage
            )

    def attachMockLaserStates(self, states):
        """Simulation only: where the virtual sample reads the lasers' set
        state (a read-only ``_mock_optics.LaserStates``; see MasterController)."""
        self._mock_laser_states = states

    def mockStartScan(self, scanInfoDict, signalDict):
        self.initiateScan(scanInfoDict, signalDict)

    def mockStopScan(self):
        self._teardownScan(raiseErrors=False)

    def mockScanDone(self):
        return self._scanWorker is None or not getattr(
            self._scanWorker, "scanning", False
        )

    def startScan(self):
        try:
            thread = self._scanThread
            generation = self._preparedScanGeneration
            if (self._scanParticipating and generation is not None
                    and thread is not None and not thread.isRunning()):
                self._activeScanGeneration = generation
                thread.start()
        except Exception as error:
            self.__logger.exception('APD scan start failed')
            try:
                self._teardownScan(raiseErrors=False)
            except Exception:
                self.__logger.exception('APD partial start cleanup failed')
            self._reportScanBuildFailure('start', error)

    def startAcquisition(self):
        self.acquisition = True
        self.__newFrameReady = False

    def stopAcquisition(self):
        # Whatever is in the raw buffer now was not finished by its scan.
        # Marking this before teardown is what makes the veto in
        # _markRawReady effective, since teardown is what would publish it.
        self._rawAborted = True
        self._abandonRaw()
        # Last-lease release is fail-closed even if teardown itself fails.
        # DetectorsManager will additionally quarantine a teardown failure.
        self.acquisition = False
        self._scanParticipating = False
        try:
            self._teardownScan(raiseErrors=True)
        except Exception as e:
            # Detector stop contract: teardown failure must reach the
            # DetectorsManager, which quarantines this detector as FAULTED.
            self.__logger.warning(f'Failed to stop acquisition cleanly: {e}')
            raise

    def stopAcquisitionLocal(self, generation=None):
        self._ensureScanLifecycleState()
        if generation is not None:
            with self._scanLifecycleLock:
                currentGeneration = getattr(
                    self._scanWorker, 'scanGeneration',
                    self._activeScanGeneration
                    or self._preparedScanGeneration,
                )
            if currentGeneration != generation:
                # A delayed queued completion from an old worker must never
                # detach a newer generation's worker/thread.
                self._completeScanGeneration(generation)
                return
        try:
            self._teardownScan(raiseErrors=False)
        except Exception as e:
            self.__logger.warning(f'Failed to stop acquisition locally: {e}')

    def _teardownScan(self, *, raiseErrors):
        """Detach first, then close; acknowledge only after all cleanup."""
        self._ensureScanLifecycleState()
        concurrentOperation = None
        with self._scanLifecycleLock:
            worker = self._scanWorker
            thread = self._scanThread
            generation = getattr(
                worker, 'scanGeneration',
                self._activeScanGeneration or self._preparedScanGeneration,
            )
            if worker is None and thread is None:
                operation = self._scanTeardownOperation
                if (operation is not None
                        and not operation['event'].is_set()):
                    concurrentOperation = operation
            else:
                operation = {
                    'event': threading.Event(),
                    'generation': generation,
                    'success': None,
                    'errors': (),
                    'errorsReported': False,
                }
                self._scanTeardownOperation = operation
                self._scanWorker = None
                self._scanThread = None
                if generation is not None:
                    self._tearingDownScanGenerations.add(generation)

        if worker is None and thread is None:
            if concurrentOperation is not None:
                return self._awaitTeardownOperation(
                    concurrentOperation, raiseErrors=raiseErrors
                )
            operation = self._scanTeardownOperation
            if operation is not None and operation['event'].is_set():
                return self._awaitTeardownOperation(
                    operation, raiseErrors=raiseErrors
                )
            if generation is not None:
                self._completeScanGeneration(generation)
            return True

        errors = []
        blockingCleanupFailed = False
        try:
            if worker is not None:
                try:
                    worker.scanning = False
                except Exception as error:
                    errors.append(error)
            if worker is not None:
                try:
                    # close() tears down the NI input task.  It must happen
                    # before joining the worker thread because a worker can be
                    # blocked inside the driver's read call; waiting first
                    # creates a teardown deadlock on abort and application
                    # shutdown.
                    worker.close()
                except Exception as error:
                    errors.append(error)
                    blockingCleanupFailed = True
            if thread is not None:
                try:
                    thread.quit()
                except Exception as error:
                    errors.append(error)
                    blockingCleanupFailed = True
                try:
                    _joinScanThreadBounded(
                        thread, _SCAN_THREAD_JOIN_TIMEOUT_MS, 'APD'
                    )
                except Exception as error:
                    errors.append(error)
                    blockingCleanupFailed = True

            if worker is not None:
                if self._ttlmultiplying:
                    try:
                        self._renewImage()
                    except Exception as error:
                        errors.append(error)
                try:
                    currSlice = self.__currSlice
                    if currSlice:
                        self.__currSlice = (
                            currSlice[:-1] + (currSlice[-1] + 1,)
                        )
                except (AttributeError, IndexError, TypeError):
                    # A build may fail before image bookkeeping exists.
                    pass
            # NOTE: do not set __newFrameReady here; d3Step already published
            # the final real frame and re-flagging creates a duplicate.
            if self._debug_mode:
                try:
                    plt.show()
                except Exception as error:
                    errors.append(error)
        finally:
            callbacks = ()
            with self._scanLifecycleLock:
                if blockingCleanupFailed:
                    # Keep strong references so Qt never destroys a
                    # still-running QThread and a later lease-release/finalize
                    # retry can attempt task closure again.
                    if self._scanWorker is None and self._scanThread is None:
                        self._scanWorker = worker
                        self._scanThread = thread
                elif generation is not None:
                    self._tearingDownScanGenerations.discard(generation)
                    self._completedScanGenerations.add(generation)
                    self._markRawReady(generation)
                    if self._activeScanGeneration == generation:
                        self._activeScanGeneration = None
                    if self._preparedScanGeneration == generation:
                        self._preparedScanGeneration = None
                    callbacks = self._finishAcks.pop(generation, ())
                operation['success'] = not blockingCleanupFailed
                operation['errors'] = tuple(errors)
                operation['event'].set()
            for acknowledge in callbacks:
                try:
                    acknowledge()
                except Exception:
                    self.__logger.exception(
                        'APD scan-finish acknowledgement failed'
                    )

        # Only now, with this teardown finished and signalled, may the scan
        # complete: its listeners release the detector leases, and a release
        # stops this detector by waiting on this very teardown
        # (NidaqManager.inputTaskDone).
        # The worker's close() marks a real NI input task closed, never a
        # simulated one.
        if getattr(worker, '_inputTaskClosed', False):
            try:
                worker._manager._nidaqManager.completeScanIfIdle()
            except Exception as error:
                errors.append(error)
        if errors:
            for error in errors:
                self.__logger.warning(
                    'APD scan teardown step failed: %s', error
                )
            if raiseErrors:
                operation['errorsReported'] = True
                raise errors[0]
        return not blockingCleanupFailed

    def _awaitTeardownOperation(self, operation, *, raiseErrors):
        if not operation['event'].wait(
                _SCAN_THREAD_JOIN_TIMEOUT_MS / 1000):
            error = RuntimeError(
                'APD scan teardown did not finish within '
                f'{_SCAN_THREAD_JOIN_TIMEOUT_MS / 1000:g} s'
            )
            if raiseErrors:
                raise error
            return False
        success = bool(operation['success'])
        errors = operation['errors']
        if errors and raiseErrors and not operation['errorsReported']:
            operation['errorsReported'] = True
            raise errors[0]
        if not success and raiseErrors:
            if errors:
                raise errors[0]
            raise RuntimeError('APD scan teardown failed')
        return success

    def _completeScanGeneration(self, generation):
        if generation is None:
            return
        self._ensureScanLifecycleState()
        with self._scanLifecycleLock:
            self._tearingDownScanGenerations.discard(generation)
            self._completedScanGenerations.add(generation)
            self._markRawReady(generation)
            if self._activeScanGeneration == generation:
                self._activeScanGeneration = None
            if self._preparedScanGeneration == generation:
                self._preparedScanGeneration = None
            callbacks = self._finishAcks.pop(generation, ())
        for acknowledge in callbacks:
            try:
                acknowledge()
            except Exception:
                self.__logger.exception(
                    'APD scan-finish acknowledgement failed'
                )

    def finishScan(self, mode, acknowledge):
        self._ensureScanLifecycleState()
        if mode != 'graceful':
            # If a graceful barrier for this exact callback was installed
            # before the iteration escalated to abort, teardown must not invoke
            # it once and the abort path invoke it a second time.
            self.cancelFinishScan(acknowledge)
            with self._scanLifecycleLock:
                operation = self._scanTeardownOperation
                abortedGeneration = (
                    self._activeScanGeneration
                    or self._preparedScanGeneration
                )
            # Whatever is in the raw buffer belongs to a scan that is being
            # stopped, not one that finished.
            self._markRawFailed(abortedGeneration)
            with self._scanLifecycleLock:
                generation = (
                    self._activeScanGeneration
                    or self._preparedScanGeneration
                    or (
                        operation['generation']
                        if operation is not None else None
                    )
                )
                hasLocalWork = (
                    self._scanWorker is not None
                    or self._scanThread is not None
                    or (
                        operation is not None
                        and not operation['event'].is_set()
                    )
                )
                if generation is not None and hasLocalWork:
                    self._finishAcks.setdefault(
                        generation, []
                    ).append(acknowledge)
                    queued = True
                else:
                    queued = False
            succeeded = self._teardownScan(raiseErrors=False)
            if not queued:
                acknowledge()
            elif not succeeded and self.cancelFinishScan(acknowledge):
                # The bounded attempt failed. Let the coordinator release the
                # lease so strict stopAcquisition can quarantine the detector
                # instead of wedging forever when no timeout scheduler exists.
                acknowledge()
            return

        with self._scanLifecycleLock:
            operation = self._scanTeardownOperation
            generation = (
                self._activeScanGeneration
                or self._preparedScanGeneration
                or (
                    operation['generation']
                    if operation is not None else None
                )
            )
            hasLocalWork = (
                self._scanWorker is not None
                or self._scanThread is not None
                or generation in self._tearingDownScanGenerations
                or (
                    operation is not None
                    and not operation['event'].is_set()
                )
            )
            if (generation is None
                    or generation in self._completedScanGenerations
                    or not hasLocalWork):
                acknowledgeImmediately = True
            else:
                self._finishAcks.setdefault(generation, []).append(acknowledge)
                acknowledgeImmediately = False
        if acknowledgeImmediately:
            acknowledge()

    def finishTimeoutS(self):
        """The end-of-scan deadline. A simulated APD computes its samples (a
        virtual sample, ``mockSample``), at about the scan's pace or slower
        for a large one: its last frame lands as long after scan-done as the
        rest takes, and the deadline waits for it. None (the default) for
        the hardware."""
        if not self._simulation_mode:
            return None
        from .._scan_execution import DEFAULT_FINISH_TIMEOUT_S
        return simulated_finish_timeout_s(self._scanWorker, DEFAULT_FINISH_TIMEOUT_S)

    def cancelFinishScan(self, acknowledge):
        self._ensureScanLifecycleState()
        removed = False
        with self._scanLifecycleLock:
            for generation in tuple(self._finishAcks):
                callbacks = self._finishAcks[generation]
                remaining = []
                for callback in callbacks:
                    if callback is acknowledge:
                        removed = True
                    else:
                        remaining.append(callback)
                if remaining:
                    self._finishAcks[generation] = remaining
                else:
                    self._finishAcks.pop(generation, None)
        return removed

    def _ensureScanLifecycleState(self):
        """Initialize lifecycle fields for legacy/deserialized test objects."""
        state = object.__getattribute__(self, '__dict__')
        state.setdefault('_scanLifecycleLock', threading.Lock())
        state.setdefault('_scanGeneration', 0)
        state.setdefault('_preparedScanGeneration', None)
        state.setdefault('_activeScanGeneration', None)
        state.setdefault('_tearingDownScanGenerations', set())
        state.setdefault('_completedScanGenerations', set())
        state.setdefault('_finishAcks', {})
        state.setdefault('_scanTeardownOperation', None)

    def getLatestFrame(self, is_save=True):
        S = int(getattr(self, "_linestep", 1))
        if is_save:
            return self._image  # raw stack (1,S,Ny,Nx)
        # For display, a scan carrying a geometry publishes it with the frame
        # (scan_frame.ScanFrame); any other scan gets exactly the array below.
        frame, geometry = read_with_frame_geometry(
            self,
            lambda: self._image if S > 1 else self._image_display,
        )
        return display_frame(self, frame, geometry)

    def _renewImage(self):
        # Axes are removed here, so no scan geometry describes the result.
        begin_frame_storage(self)
        im_squeezed, ax_rem = self.remove_nans(self._image)
        self.setShape(np.shape(im_squeezed))
        self._image = im_squeezed
        px_sizes = self.__pixel_sizes.copy()[::-1]
        for axis in ax_rem:
            px_sizes.pop(axis)
        self.setPixelSize(px_sizes[::-1])

    def _convertPixelsForImage(self, pixels):
        pixels = np.asarray(pixels)
        if np.issubdtype(self._image.dtype, np.integer):
            info = np.iinfo(self._image.dtype)
            rounded = np.rint(
                np.nan_to_num(
                    pixels,
                    nan=0.0,
                    posinf=float(info.max),
                    neginf=float(info.min),
                )
            )
            clipped = np.clip(rounded, info.min, info.max)
            if (not self._warned_mock_count_clip
                    and np.any(clipped != rounded)):
                self.__logger.warning(
                    f'Clipped APD pixels to {info.min}..{info.max} '
                    f'before writing {self._image.dtype} image buffer.'
                )
                self._warned_mock_count_clip = True
            return clipped.astype(self._image.dtype, copy=False)
        return pixels.astype(self._image.dtype, copy=False)

    def updateImage(self, pixels, pos: tuple):
        """
        pos is emitted as tuple(np.flip(self._pos[1:])) from ScanWorker.
        For XY:           pos == (y,)
        For Z stacks:     pos == (z, y)
        For higher dims:  pos == (..., z, y)  (last element is always y_expanded)
        """
        if not hasattr(self, "_linestep"):
            self._linestep = 1
        S = int(self._linestep)

        # last entry is the (expanded) line index along Y
        y_expanded = int(pos[-1])

        # clip pixel write length to Nx
        Nx = self._image.shape[-1] if self._image.size else len(pixels)
        n = min(len(pixels), Nx)

        if S > 1:
            # raw buffer for 2D+linestep is typically: (1, S, Ny, Nx), but can be (1, S, Nz, Ny, Nx)
            y = y_expanded // S
            s = y_expanded % S
        else:
            y = y_expanded
            s = None
        outer = tuple(int(v) for v in pos[:-1])
        # A scan that visits an axis out of order says where each visit
        # belongs; the line was read in visit order.
        visitOrder = getattr(self, '_visitOrder', None)
        if visitOrder is not None:
            pixels, y, outer = visitOrder.place(pixels, y, outer, line=y_expanded)

        # ---- S == 1: could be 2D (1, Ny, Nx) OR 3D (1, Nz, Ny, Nx) (or higher) ----
        # <= 2, not == 2: a single-line scan's (1, N) buffer squeezes to rank
        # 1, and with the old == 2 dispatch NEITHER branch ran -- every pixel
        # of a 1-axis scan was silently dropped. The [..., y, :n] write below
        # handles the (1, N) buffer as-is (y == 0).
        if np.squeeze(self._image).ndim <= 2:
            # (1, Ny, Nx)
            Ny = self._image.shape[-2]
            if y >= Ny:
                return
            converted = self._convertPixelsForImage(pixels[:n])
            # Index the last two axes (..., y, x): the buffer is (Ny, Nx) for a
            # true 2D scan but (1, Ny, Nx) for a single-plane 3D scan (e.g. Nz=1),
            # which squeezes to ndim 2 above. Plain [y, :n] would index the
            # leading singleton axis and raise IndexError for y >= 1.
            self._image[..., y, :n] = converted
            self.__currSlice = (y_expanded,)
            # Time-throttled live preview: bound the redraw rate deterministically
            # instead of gating on image size with a random draw per line.
            if self._liveThrottle.due():
                self.sigImageUpdated.emit(
                    display_frame(
                        self, self._image, current_frame_geometry(self)
                    ),
                    True,
                    self.scale,
                )
            return

        if np.squeeze(self._image).ndim >= 3:
            # (Nz, Ny, Nx) for Z stacks (and potentially more dims in front of Ny,Nx)
            # pos[:-1] contains all outer indices (e.g. z), last is y
            # outer: all outer indices (e.g. (z,) or (t, z, ...)), placed above
            # Build index into raw buffer:
            # raw layout is (1, ...outer..., y, x)
            # where y is always the second-to-last axis
            if s is not None:
                idx = (s,) + outer + (y, slice(0, n))
            else:
                idx = outer + (y, slice(0, n))
            converted = self._convertPixelsForImage(pixels[:n])
            self._image[idx] = converted
            self.__currSlice = outer + (y,)
            self._publishLivePreview(((s,) if s is not None else ()) + outer)
            return

    def initiateImage(self, img_dims):
        """
        img_dims comes from ScanWorker._output_image_dims:
          - 2D, S==1: (Nx, Ny)
          - 2D, S>1 : (Nx, Ny, S)
          - 3D Z    : (Nx, Ny, Nz)   (S==1)
          - 3D Z + S: (Nx, Ny, Nz, S)
        Raw buffer is allocated as reversed + leading 1.
        """
        img_dims = tuple(int(x) for x in img_dims)
        # Defensive: logical dims are always at least (Nx, Ny) -- a bare (N,)
        # (1-axis scan reaching here unnormalized) becomes one line (N, 1).
        if len(img_dims) < 2:
            img_dims = img_dims + (1,) * (2 - len(img_dims))

        img_dims_extra = tuple(reversed(img_dims))

        # Use uint16 for the common photon-counting case; the TTL-multiplying
        # path inserts NaN as a "no-data" marker, so fall back to float32 there
        # (still ImageJ-compatible, half the memory of float64).
        # A trajectory's gridded rate is float too, NaN where unvisited.
        image_dtype = np.float32 if (self._ttlmultiplying or self._trajectoryMode) else np.uint16

        # A scan carrying a geometry gets fresh storage when its pixels land
        # elsewhere: frames already published for the previous scan share the
        # old buffer (napari's layer shows it directly), and rewriting it would
        # change pixels on screen that still claim the old geometry. The same
        # placement again (a live overview's next frame) overwrites in place,
        # as scans without a geometry always have, so the image never blanks.
        geometry = pending_scan_geometry(self)
        inPlace = repeats_placement(self, geometry)
        begin_frame_storage(self)
        shapeChanged = (np.shape(self._image) != img_dims_extra
                        or self._image.dtype != image_dtype)
        if geometry is not None and not shapeChanged and not inPlace:
            self._image = np.zeros(img_dims_extra, dtype=image_dtype)
        if shapeChanged:
            self._image = np.zeros(img_dims_extra, dtype=image_dtype)
            self.setShape(img_dims_extra)
            # The recording's raw frame is this whole volume, delivered once
            # per scan, and its size is known here and nowhere earlier -- the
            # recording armed against whatever shape the manager last had. Say
            # what one costs against the queue budget that will hold it.
            # A double built without a logger (tests) has nothing to say it to.
            log = getattr(self, '_APDManager__logger', None)
            if log is not None:
                log.info(
                    f'Raw scan volume {img_dims_extra} {np.dtype(image_dtype).name}: '
                    f'{memory_limits.describeBytes(self._image.nbytes)} per scan, '
                    f'{memory_limits.frameBudgetNote(self._image.nbytes, _queueBudgetBytes())} '
                    f'({memory_limits.settingRef("perDetectorQueueBytes")}).'
                )

        self._image_display = np.zeros(
            tuple([int(img_dims[i]) for i in range(max(len(img_dims), 2))]),
            dtype=image_dtype,
        )
        commit_frame_storage(self, geometry)

    def setParameter(self, name, value):
        pass

    def getParameter(self, name):
        pass

    def setBinning(self, binning):
        super().setBinning(binning)

    def getChunk(self):
        if not self.__newFrameReady:
            return np.empty((0, 0, 0), dtype=self.dtype)
        self.__newFrameReady = False
        return np.expand_dims(self._image_display, axis=0).copy()

    def requireTimerClock(self):
        """The sample-clock terminal, or a clear refusal when none exists."""
        return _requireTimerClock(self._name, self._nidaq_clock_source)

    @property
    def rawFrameIsDeferred(self) -> bool:
        """The raw volume is only whole once its scan reaches a terminal."""
        return True

    def _markRawFailed(self, generation) -> None:
        """This generation's scan did not finish normally.

        Called from every route that ends a scan without completing it: an
        abort, and a worker whose run raised. The worker's ``finally`` emits
        the same completion signal either way, so without this a failed run is
        indistinguishable downstream from a successful one.
        """
        if generation is None:
            self._rawAborted = True
        else:
            self.__dict__.setdefault('_rawFailedGenerations', set()).add(
                generation
            )
        self._abandonRaw()

    def _markRawReady(self, generation) -> None:
        """The scan that filled the raw buffer has finished; publish it once.

        Refused for a generation that aborted or failed. Every teardown route
        reaches here, including the ones a cancelled or broken scan takes, so
        without this the half-written volume they leave behind would be
        published -- and nothing downstream could tell it from a complete one.
        """
        if self.__dict__.get('_rawAborted', False):
            return
        if generation in self.__dict__.get('_rawFailedGenerations', ()):
            return
        # A trajectory's raw frame is finished from its measurement first.
        self._finishTrajectory(generation)
        self._rawGeneration = generation
        self._rawReady = True
        self._rawDelivered = False

    def _abandonRaw(self) -> None:
        """Drop the raw buffer without publishing it.

        For a scan that was cancelled or aborted: the volume is partial, and a
        partial volume in a recording is worse than a missing one because
        nothing downstream can tell.
        """
        self._rawReady = False
        self._rawDelivered = True

    def drainChunk(self):
        """Display frames every boundary; the raw volume once, when whole.

        `_onFrameBoundary` fires at the end of every higher-dimensional step —
        once per Z plane — so the display half updates plane by plane and the
        live view fills in as the scan runs. `_image` is that same volume while
        it is still being written, which is why the raw half stays empty until
        the scan reaches a terminal state and then yields exactly one complete
        `(1, ..., Y, X)` frame.

        Exactly once: a recording that received the same volume twice would be
        as wrong as one that received it half-written.
        """
        display, displayGeometry = read_with_frame_geometry(
            self, self.getChunk
        )

        raw = _EMPTY_CHUNK
        if (self.__dict__.get('_rawReady', False)
                and not self.__dict__.get('_rawDelivered', True)):
            self._rawDelivered = True
            self._rawReady = False
            # A copy, not a view: `_image` is the live accumulation buffer and
            # the next scan will write straight into it. The leading axis is
            # the frame axis the broker fans out on, which `_image` does not
            # carry -- without it a (C, Z, Y, X) volume would be delivered as C
            # separate frames.
            raw = np.expand_dims(np.array(self._image, copy=True), axis=0)
            auxiliary = self._rawFrameAuxiliary(self.__dict__.get('_rawGeneration'))
        else:
            auxiliary = None

        return ChunkPayload(
            display=display, raw=raw, display_geometry=displayGeometry,
            raw_auxiliary=auxiliary,
        )

    def flushBuffers(self):
        self.__newFrameReady = False

    def _publishLivePreview(self, writeIndex=None, *, force=False):
        """Publish the scan's display frame while its planes fill.

        A scan whose buffer has dimensions beyond the image (a z stack, a time
        series, line steps) used to be published only at the end of each
        plane -- a 2-D scan with line steps only once, at its end. The frame is
        now published as lines arrive, at the rate the plain 2-D path uses
        (``liveUpdateIntervalMs``, 50 ms by default). The frame carries the
        index of the plane being written (``scan_frame.with_live_plane``).
        ``force`` publishes regardless of the rate (the empty frame at
        build). Runs on this manager's thread and
        only emits: the viewer is touched by its own slot.
        """
        if not force and not self._liveThrottle.due():
            return
        if np.size(self._image) == 0:
            return
        im, plane = display_from_raw(
            self._image,
            int(getattr(self, "_linestep", 1)),
            getattr(self, "_linestep_view_mode", None),
            getattr(self, "_linestep_view_index", 0),
            self._image_display.ndim,
            writeIndex,
        )
        self.sigImageUpdated.emit(
            with_live_plane(display_frame(self, im, current_frame_geometry(self)), plane),
            True,
            self.scale,
        )

    def _acceptScanWorkerGeneration(self, generation):
        """Whether a queued worker callback still belongs to local state."""
        if generation is None:
            return True
        with self._scanLifecycleLock:
            operation = self._scanTeardownOperation
            operationActive = (
                operation is not None
                and operation.get('generation') == generation
                and not operation['event'].is_set()
            )
            return (
                self._activeScanGeneration == generation
                or self._preparedScanGeneration == generation
                or operationActive
            ) and generation not in self._completedScanGenerations

    def _onScanPixels(self, pixels, pos, generation):
        if self._acceptScanWorkerGeneration(generation):
            self.updateImage(pixels, pos)

    def _onFrameBoundary(self, generation=None):
        """
        Called by ScanWorker.d3Step at the end of a full frame.
        Updates display buffer and triggers GUI redraw once per frame.
        """
        if not self._acceptScanWorkerGeneration(generation):
            if int(getattr(self, "_linestep", 1)) > 1:
                self.__logger.warning(
                    "[LineStepDiag][APD:%s] frame_boundary_rejected "
                    "generation=%s active=%s prepared=%s completed=%s",
                    self._name,
                    generation,
                    self._activeScanGeneration,
                    self._preparedScanGeneration,
                    sorted(self._completedScanGenerations),
                )
            return
        if self._image_display.size == 0:
            return

        S = int(getattr(self, "_linestep", 1))
        if S > 1:
            self.__logger.info(
                "[LineStepDiag][APD:%s] frame_boundary_received "
                "generation=%s raw_shape=%s",
                self._name,
                generation,
                np.shape(self._image),
            )
        im, _plane = display_from_raw(
            self._image,
            S,
            getattr(self, "_linestep_view_mode", None),
            getattr(self, "_linestep_view_index", 0),
            self._image_display.ndim,
        )

        self._image_display = im
        # Publish the boundary before asking the shared latest-frame broker to
        # drain it.  If a previous frame was still flagged, doing this in the
        # opposite order drains the new pixels under the old flag and then
        # re-flags those same pixels, duplicating one frame for every consumer.
        self.__newFrameReady = True
        self.updateLatestFrame(True)
        self.sigNewFrame.emit()
        if S > 1:
            self.__logger.info(
                "[LineStepDiag][APD:%s] frame_published generation=%s "
                "published_shape=%s",
                self._name,
                generation,
                np.shape(self._image_display),
            )

    @property
    def shape(self):
        return self.__shape

    def setShape(self, img_dims):
        self.__shape = tuple(img_dims)

    @property
    def isScanDriven(self):
        return True

    @property
    def scale(self):
        return self.__pixel_sizes[::-1]

    @property
    def pixelSizeUm(self):
        return scanPixelSizesToZYX(self.__pixel_sizes)

    def setPixelSize(self, pixel_sizes: list):
        # pixel_sizes: list of low dim to high dim
        self.__pixel_sizes = pixel_sizes

    def _publishTrajectoryImage(self):
        if self._liveThrottle.due():
            self.sigImageUpdated.emit(
                display_frame(self, self._image, current_frame_geometry(self)),
                True,
                self.scale,
            )

    @property
    def dtype(self):
        """ Override: APD's recorded dtype mirrors initiateImage buffer choice. """
        if self._ttlmultiplying or self._trajectoryMode:
            return np.dtype(np.float32)
        return np.dtype(np.uint16)

    def crop(self, hpos, vpos, hsize, vsize):
        pass

    def remove_nans(self, im):
        """ Remove slices which only contain np.nan values, called at end of acquisition.
        Source: https://stackoverflow.com/a/43724800 """
        acc = np.maximum.accumulate
        m = ~np.isnan(im)
        dims = im.ndim

        if dims == 1:
            return im[acc(m) & acc(m[::-1])[::-1]]
        else:
            r = np.tile(np.arange(dims), dims)
            per_axis_combs = np.delete(r, range(0, len(r), dims + 1)).reshape(-1, dims - 1)
            per_axis_combs_tuple = map(tuple, per_axis_combs)

            mask = []
            for i in per_axis_combs_tuple:
                m0 = m.any(i)
                mask.append(acc(m0) & acc(m0[::-1])[::-1])
            im_ret = im[np.ix_(*mask)]
            ax_rem = [i for i, val in enumerate(np.shape(im_ret)[1:]) if val == 1]
            return np.expand_dims(np.squeeze(im_ret), axis=0).astype(int), ax_rem


class ScanWorker(Worker):
    d2Step = Signal(np.ndarray, tuple, int)
    d3Step = Signal(int)
    acqDoneSignal = Signal(int)

    def __init__(self, manager, scanInfoDict, signalDict):
        super().__init__()
        self.__logger = initLogger(self, tryInheritParent=True)

        self._samples_read = 0
        self._last_value = 0
        self._manager = manager
        self._name = self._manager._name
        self._channel = self._manager._channel
        self.scanGeneration = int(
            getattr(manager, '_preparedScanGeneration', 0) or 0
        )
        self._inputTaskGeneration = None
        self._inputTaskClosed = False

        # time step of scanning, in s
        self._scan_dwell_time = scanInfoDict['dwell_time']

        # ratio between detection sampling time and pixel dwell time (has nothing to do with
        # sampling of scanning line)
        self._frac_det_dwell = max(
            1,
            int(round(self._scan_dwell_time * self._manager._detection_samplerate)),
        )

        # ratio between detection sample rate and scanning sample rate
        self._frac_scan_det_rate = max(
            1,
            int(round(self._manager._detection_samplerate * scanInfoDict['scan_time_step'])),
        )
        self._rng = np.random.default_rng(self._manager._mock_random_seed)
        # The mock sample's brightness under the beam at every detector
        # sample, read from this scan's waveforms, when the simulated
        # detector images one; None for plain noise.
        self._mock_signal = None
        sample = self._manager._mock_sample
        block = self._manager._mock_block
        if self._manager._simulation_mode and card_sample_preset(block):
            # The simulated Time Tagger card's own sample: the same structure
            # as its FLIM image of this scan.
            cardSignal = CardSampleSignal(block, signalDict, scanInfoDict,
                                          self._frac_scan_det_rate,
                                          self._manager._mock_laser_states)
            if cardSignal.usable:
                self._mock_signal = cardSignal
            sample = None
        if self._manager._simulation_mode and sample is not None:
            mockSignal = PointScanSignal(
                sample, self._manager._mock_optics, signalDict,
                self._frac_scan_det_rate, self._manager._detection_samplerate,
                self._manager._mock_bleaching, self._manager._mock_laser_states,
            )
            if mockSignal.usable:
                self._mock_signal = mockSignal
                # The first view of a sample is built lazily and takes about a
                # second (cells drawn, then blurred); built here, while the scan
                # is being armed, it is not paid inside the run, where a Stop
                # has to wait for it. Cached for the process, so once.
                try:
                    mockSignal.prebuild()
                except Exception:
                    self.__logger.debug('Could not prebuild the mock sample', exc_info=True)
            if mockSignal.unlit:
                self.__logger.warning(unlit_message(self._manager._mock_optics.excitation))
            elif mockSignal.usable:
                # A STED mock says what power and resolution its settings mean.
                description = mockSignal.describe()
                if description:
                    self.__logger.info(description)

        # extract APD signals from signalDict
        self._seq_signal = None  # set only if ttlmultiplying AND this device found in signalDict
        if self._manager._ttlmultiplying:
            for target in signalDict['TTLCycleSignalsDict'].keys():
                if self._name == target:
                    self._seq_signal = np.repeat(signalDict['TTLCycleSignalsDict'][target].copy(),
                                                 self._frac_scan_det_rate)
                    self._seq_signal = self._seq_signal.astype('float')
                    self._seq_signal[self._seq_signal == 0] = np.nan
                    break

        # img_dims contains physical scan axes only (no linestep); n_linesteps is separate.
        scan_dims = list(scanInfoDict["img_dims"])
        scan_axes = list(scanInfoDict.get("img_axes_phys", ["x", "y", "z"][:len(scan_dims)]))
        # Singleton-line normalization: a 1-axis scan is ONE line of N
        # pixels. Pad the logical dims to (N, 1) with a size-1 'y' so the
        # line-based assembly keeps its 2-D contract: loop dims [N, 1], raw
        # buffer (1, N), display (1, N), chunks (frames, 1, N).
        if len(scan_dims) == 1:
            scan_dims.append(1)
            scan_axes.append("y")
        self._linestep = max(1, int(scanInfoDict.get("n_linesteps", 1)))

        # The line steps repeat each line: they expand the dimension right
        # outside the fast one, img_dims[1], whatever it is called -- the
        # recursion reads by position. The designers name their axes by
        # position (x, y, z), an Expert program physically: a fast-Y raster
        # is ('y', 'x'), and expanding the axis named y there read half its
        # lines (review 2026-10-17).
        self._line_axis = 1

        # Loop dims: expand the line axis by linestep (N -> N*S), keep the others
        self._img_dims = scan_dims  # recursion uses physical scan axes only (x,y,z,...)
        self._loop_dims = scan_dims.copy()
        if len(self._loop_dims) > self._line_axis:
            self._loop_dims[self._line_axis] = int(self._loop_dims[self._line_axis] * self._linestep)

        # Output dims for manager allocation: keep linestep as its own axis (for later stack/sum/max)
        # We append linestep as the LAST axis in output_image_dims (manager can reorder if desired)
        self._output_image_dims = tuple(scan_dims + ([self._linestep] if self._linestep > 1 else []))
        # The frame's dimensions as the manager's buffer holds them (reversed,
        # line steps outermost), for the view's Sum checkboxes.
        self._manager.displayAxisNames = tuple(reversed(
            list(scan_axes) + (['line steps'] if self._linestep > 1 else [])))

        # det samples per scan steps in different dims
        self._samples_d_scanstep = [round(samples) * self._frac_scan_det_rate for samples in
                                    scanInfoDict['scan_samples']]
        # det samples per fast axis period
        self._samples_d2_period = round(scanInfoDict['scan_samples_d2_period'] * self._frac_scan_det_rate)
        # det samples in total signal
        self._samples_total = round(scanInfoDict['scan_samples_total'] * self._frac_scan_det_rate)
        # samples to throw due to:
        self._throw_startzero = round(
            scanInfoDict.get('scan_throw_startzero', 0) * self._frac_scan_det_rate)  # starting zero-padding
        self._scan_pads_initpos = [round(initpos) * self._frac_scan_det_rate for initpos in
                                   scanInfoDict.get('scan_pads_initpos', [])]  # smooth inital positioning times
        self._throw_settling = round(scanInfoDict.get('scan_throw_settling', 0) * self._frac_scan_det_rate)  # settling time
        self._throw_startacc = round(
            scanInfoDict.get('scan_throw_startacc', 0) * self._frac_scan_det_rate)  # starting acceleration

        # Galvo response lag, declared in microseconds; converted to detection
        # samples at the timer rate (identical at 1 MHz, which is why it used
        # to pass as a sample count).
        self._phase_delay = lag_samples_for(scanInfoDict.get('phase_delay', 0),
                                            self._manager._detection_samplerate)
        self._smooth_axes = scanInfoDict.get('smooth_axes', [False, False, False])

        # samples to throw due to smooth between d>2 step transitioning
        pad_initpos = self._scan_pads_initpos[0] if len(self._scan_pads_initpos) > 0 else 0
        self._throw_init_smooth = (pad_initpos + self._throw_settling + self._throw_startacc)
        # initiate parameter for thrown samples for smooth higher dimensions step init
        self._throw_init_higher_d = False
        self._pending_read = None

        self._logLinestepReadPlan(scanInfoDict)

        if not self._manager._simulation_mode:
            self._inputTaskGeneration = (
                self._manager._nidaqManager.startInputTask(
                    self._name, 'ci', self._channel, 'finite',
                    self._manager.requireTimerClock(),
                    self._manager._detection_samplerate,
                    self._samples_total, True, 'ao/StartTrigger',
                    self._manager._terminal,
                )
            )
        self._manager.initiateImage(self._output_image_dims)
        # 'pixel_sizes' order: low dim to high dim. A 1-axis scan reports one
        # entry; pad the unscanned singleton 'y' with the fast step so the
        # display scale stays two-dimensional (aspect 1:1 per pixel).
        pixel_sizes = list(scanInfoDict['pixel_sizes'])
        if len(pixel_sizes) == 1:
            pixel_sizes.append(pixel_sizes[0])
        self._manager.setPixelSize(pixel_sizes)

    def _logLinestepReadPlan(self, scanInfoDict):
        if self._linestep <= 1:
            return

        expandedLines = int(self._loop_dims[self._line_axis])
        exact2dPlan = None
        exact2dMargin = None
        if len(self._loop_dims) == 2:
            higherInit = 0
            if len(self._scan_pads_initpos) > 1 and any(
                np.greater(
                    self._scan_pads_initpos[1:],
                    self._scan_pads_initpos[0],
                )
            ):
                higherInit = int(
                    np.max(self._scan_pads_initpos[1:])
                    - self._scan_pads_initpos[0]
                )
            exact2dPlan = int(
                self._phase_delay
                + self._throw_startzero
                + higherInit
                + self._throw_init_smooth
                + max(0, expandedLines - 1) * self._samples_d2_period
                + self._samples_d_scanstep[1]
            )
            exact2dMargin = int(self._samples_total - exact2dPlan)

        mismatch = (
            exact2dMargin is not None and exact2dMargin < 0
        )
        self.__logger.info(
            "[LineStepDiag][APD:%s] scan_S=%s img_dims=%s "
            "loop_dims=%s output_dims=%s expanded_Y_lines=%s "
            "scan_samples_total=%s CI_finite_samples=%s "
            "line_samples=%s line_period_samples=%s "
            "initial_throw_samples=%s exact_2D_read_plan=%s "
            "remaining_samples=%s status=%s",
            self._name,
            self._linestep,
            scanInfoDict.get("img_dims"),
            self._loop_dims,
            self._output_image_dims,
            expandedLines,
            scanInfoDict.get("scan_samples_total"),
            self._samples_total,
            (
                self._samples_d_scanstep[1]
                if len(self._samples_d_scanstep) > 1 else None
            ),
            self._samples_d2_period,
            int(
                self._phase_delay
                + self._throw_startzero
                + self._throw_init_smooth
            ),
            exact2dPlan,
            exact2dMargin,
            (
                "MISMATCH: APD read plan exceeds finite task"
                if mismatch else "OK"
            ),
        )

    def _readLimit(self):
        """The last sample a read may reach: what this raster plan consumes
        (``raster_samples_consumed``), never past the task's own count. A
        worker of another plan (a trajectory) reads to the task's count."""
        total = getattr(self, '_samples_total', None)
        planned = self._plannedSamples()
        if planned is None:
            return total
        return planned if total is None else min(int(total), int(planned))

    def _plannedSamples(self):
        try:
            return raster_samples_consumed(
                phase_delay=self._phase_delay, throw_startzero=self._throw_startzero,
                scan_pads_initpos=self._scan_pads_initpos,
                throw_init_smooth=self._throw_init_smooth, loop_dims=self._loop_dims,
                samples_d_scanstep=self._samples_d_scanstep,
                samples_d2_period=self._samples_d2_period)
        except (AttributeError, IndexError, TypeError, ValueError):
            return None

    def _reader(self):
        """The task's samples, fetched in chunks of one live-update interval
        (``_read_ahead``); made on first use, once the sample plan is known."""
        reader = self.__dict__.get('_readAhead')
        if reader is None:
            throttle = getattr(self._manager, '_liveThrottle', None)
            chunk = read_ahead_samples(getattr(throttle, 'interval_s', 0.0),
                                       self._manager._detection_samplerate)
            reader = ReadAhead(self._fetchSamples, self._readLimit(), chunk)
            self.__dict__['_readAhead'] = reader
            self.__dict__['_fetchedLast'] = self._last_value
        return reader

    def _fetchSamples(self, count, kind):
        """One driver read (or simulated one) of the next ``count`` samples."""
        reader = self.__dict__['_readAhead']
        self._pending_read = {"kind": kind, "start": int(reader.fetched), "count": int(count)}
        if self._manager._simulation_mode:
            # the simulated counter continues where the last fetch ended,
            # not where the worker has consumed to
            pace = self.__dict__.setdefault('_simulatedPace', SimulatedPace())
            data = pace.make(lambda: self._simulatedInput(
                count, reader.fetched, self.__dict__.get('_fetchedLast', 0)), count)
            # Handed out as the scan clock makes them, not as fast as made.
            pace.hold(reader.fetched + int(count), self._manager._detection_samplerate,
                      lambda: not getattr(self, 'scanning', True))
        else:
            data = self._manager._nidaqManager.readInputTask(
                self._name, count,
                generation=self._inputTaskGeneration,
            )
        data = np.asarray(data)
        if data.size:
            self.__dict__['_fetchedLast'] = data[-1]
        self._pending_read = None
        return data

    #: Samples the simulated counter makes between looks at the stop flag.
    _SIMULATED_SLICE = 20_000

    def _simulatedInput(self, count, start, base):
        """``randomInput`` for ``count`` samples, made in slices so a stop is
        noticed between them. One read-ahead chunk is a whole live-update
        interval of samples, about a second's work for the virtual sample, and
        the stop waited for all of it (a real driver read is ended by closing
        the task; a simulated one has none to close). After a stop the rest is
        held flat: the unfinished frame is dropped anyway."""
        parts, done, last = [], 0, base
        while done < count:
            if not getattr(self, 'scanning', True):
                parts.append(np.full(count - done, last, dtype=np.int64))
                break
            n = min(self._SIMULATED_SLICE, count - done)
            part = self.randomInput(n, start=start + done, base=last)
            parts.append(part)
            last = part[-1]
            done += n
        return parts[0] if len(parts) == 1 else np.concatenate(parts)

    def throwdata(self, datalen):
        """ Throw away data with length datalen, save the last value,
        and add length of data to total samples_read length.
        """
        if datalen > 0:
            throwdata = self._reader().take(datalen, 'throw')
            if self._manager._debug_mode:
                self.__plot_curves(plot=True, xvals=range(int((self._samples_read) / 10),
                                                          int((self._samples_read + datalen) / 10)),
                                   signal=self._ploty * np.ones(int((datalen) / 10)),
                                   style='r-')
            self._last_value = throwdata[-1]
            self._samples_read += datalen
            self._pending_read = None

    def readdata(self, datalen):
        """ Read data with length datalen and add length of data to total samples_read length.
        """
        data = self._reader().take(datalen, 'line')
        if self._manager._debug_mode:
            self.__plot_curves(plot=True, xvals=range(int((self._samples_read) / 10),
                                                      int((self._samples_read + datalen) / 10)),
                               signal=self._ploty * np.ones(int((datalen) / 10)),
                               style='k-')
        self._samples_read += datalen
        return data

    def samples_to_pixels(self, line_samples):
        """ Reshape read datastream over the line to a line with pixel counts.
        Do this by summing elements, with the rate ratio calculated previously.
        """
        frac = int(self._frac_det_dwell)
        n = (len(line_samples) // frac) * frac
        if n == 0:
            return np.zeros((0,), dtype=self._manager.dtype)
        if n != len(line_samples):
            # A line that is not a whole number of pixels: the grids disagree
            # (plan scan-timing, F1). Said once per line, never silent.
            self.__logger.error(
                f'{self._name}: a line of {len(line_samples)} samples is not a whole number '
                f'of {frac}-sample pixels; {len(line_samples) - n} samples dropped.')
            line_samples = line_samples[:n]
        pixels = np.asarray(line_samples).reshape(-1, frac).sum(axis=1)
        if self._manager._simulation_mode and not self._manager._ttlmultiplying:
            # The synthetic generator's own ceiling. It used to be applied to
            # real counts as well, so a bright feature at a long dwell -- 10 ms
            # at 1 Mcps is 10000 counts -- came back flat-topped at exactly
            # mockPhotonCountMax, indistinguishable from detector saturation
            # and adjustable only through a key named for the mock. A real
            # APD's only ceiling is the frame's dtype, applied where the frame
            # is assembled.
            # A rate as well: the reference dwell's ceiling, for this dwell.
            dwell_ratio = frac / max(1e-12, MOCK_REFERENCE_DWELL_S
                                     * self._manager._detection_samplerate)
            pixels = np.clip(pixels, 0, self._manager._mock_photon_count_max * max(1.0, dwell_ratio))
        return pixels

    def __plot_curves(self, plot, xvals, signal, style='k-'):
        """ Plot read and thrown samples, for debugging. """
        if plot:
            plt.figure(1)
            plt.plot(xvals, signal, style)
            self._ploty += 0.01
            if self._ploty > 1.1:
                self._ploty = 1

    def run(self):
        failed = False
        try:
            if self._linestep > 1:
                self.__logger.info(
                    "[LineStepDiag][APD:%s] worker_start generation=%s "
                    "samples_read=%s/%s loop_dims=%s",
                    self._name,
                    self.scanGeneration,
                    self._samples_read,
                    self._samples_total,
                    self._loop_dims,
                )
            self._runAcquisition()
            if self._linestep > 1:
                self.__logger.info(
                    "[LineStepDiag][APD:%s] worker_complete generation=%s "
                    "samples_read=%s/%s final_pos=%s",
                    self._name,
                    self.scanGeneration,
                    self._samples_read,
                    self._samples_total,
                    getattr(self, "_pos", None),
                )
        except Exception:
            failed = True
            # An exception escaping a Qt worker slot can terminate the process.
            # Convert it into the same generation-tagged local completion path
            # used by a normal scan instead.
            stopped = getattr(self._manager._nidaqManager, 'runStopped', False) is True
            # A stopped scan (stopScan closed the input task under the read):
            # the frame is dropped below, nothing failed -- no traceback.
            (self.__logger.info if stopped else self.__logger.exception)(
                "[LineStepDiag][APD:%s] worker_%s generation=%s "
                "samples_read=%s/%s pos=%s pending_read=%s",
                self._name,
                'stopped' if stopped else 'failed',
                self.scanGeneration,
                self._samples_read,
                self._samples_total,
                getattr(self, "_pos", None),
                self._pending_read,
            )
        finally:
            self.scanning = False
            if failed:
                # acqDoneSignal is emitted whether this run succeeded or
                # raised, so without recording the outcome a broken scan is
                # indistinguishable downstream from a good one -- and the
                # half-written volume it left would be published as whole.
                try:
                    self._manager._markRawFailed(int(self.scanGeneration))
                except Exception:
                    pass
            self.acqDoneSignal.emit(int(self.scanGeneration))

    def _runAcquisition(self):
        """ Main run for acquisition.
        """
        if self._manager._debug_mode:
            self._ploty = 1
        # create empty current position counter
        self._pos = np.zeros(len(self._loop_dims), dtype='uint16')
        # throw away phase delay samples and start zero samples
        self.throwdata(self._phase_delay)
        self.throwdata(self._throw_startzero)
        # throw away higher dim initpos, if any
        if len(self._scan_pads_initpos) > 1:
            if any(np.greater(self._scan_pads_initpos[1:], self._scan_pads_initpos[0])):
                self._throw_init_higher_d = np.max(self._scan_pads_initpos[1:]) - self._scan_pads_initpos[0]
                self.throwdata(self._throw_init_higher_d)
        if len(self._loop_dims) == 2:
            # begin d3 step: throw data from initial d3 step positioning
            self.throwdata(self._throw_init_smooth)
        # loop through all dimensions to record data, starting with the outermost dimension
        self.run_loop_dx(dim=len(self._loop_dims))

    def run_loop_dx(self, dim):
        """ Recursive looping through all scanning dimensions, actually read samples at dim = 2,
        and step through all steps in each dimension.
        Works for arbitrary amount of dimensions, tested for <=5.
        """
        while self._pos[dim - 1] < self._loop_dims[dim - 1]:
            if dim > 2:
                if dim == 3:
                    if any(self._smooth_axes[:dim - 1]) or self._pos[dim - 1] == 0:
                        # begin d step: throw data from initial smooth step positioning,
                        # if this is the first smooth axis, or if it is the first step on the axis
                        self.throwdata(self._throw_init_smooth)
                self.run_loop_dx(dim - 1)
                if dim >= 3:
                    # end higher dim step: realign actual N read samples with supposed N read samples,
                    # compensating for all axis initpos and finalpos
                    pos = np.copy(self._pos)
                    pos[dim - 1] += 1
                    # supposed samples = start_zero_samples + d_steps * d samples_per_step
                    supposed_samples_read = self._throw_startzero + np.sum(
                        np.multiply(pos, self._samples_d_scanstep[:-1]))
                    if self._throw_init_higher_d:
                        # if some smooth higher dim init, add those samples to the supposedly read samples
                        supposed_samples_read += self._throw_init_higher_d
                    throwdatalen = supposed_samples_read - (self._samples_read - self._phase_delay)
                    if throwdatalen > 0:
                        self.throwdata(throwdatalen)
                    if dim == 3:
                        self.d3Step.emit(self.scanGeneration)
            else:
                self.run_loop_d2()
            self._pos[dim - 1] += 1
        self._pos[dim - 1] = 0

    def run_loop_d2(self):
        """ Reading data on dim = 2, changing data to pixels, and emitting the d2 step of pixels.
        """
        if self.scanning:
            if self._pos[1] == self._loop_dims[1] - 1:
                # read a line
                if self._manager._ttlmultiplying:
                    seq_signal_xstart = self._samples_read - self._phase_delay
                data = self.readdata(self._samples_d_scanstep[1])
                if self._manager._ttlmultiplying:
                    seq_signal_xend = self._samples_read - self._phase_delay
                    ttl_seq = self._seq_signal[seq_signal_xstart:seq_signal_xend]
            else:
                # read a whole period, starting with the line and then the data during the flyback
                if self._manager._ttlmultiplying:
                    seq_signal_xstart = self._samples_read - self._phase_delay
                data = self.readdata(self._samples_d2_period)
                if self._manager._ttlmultiplying:
                    seq_signal_xend = self._samples_read - self._phase_delay
                    ttl_seq = self._seq_signal[seq_signal_xstart:seq_signal_xend]
            # get photon counts from data array (which is cumsummed)
            data_cnts = np.concatenate(([data[0] - self._last_value], np.diff(data)))
            self._last_value = data[-1]
            # only take the first samples that corresponds to the samples during the line
            line_samples = data_cnts[:self._samples_d_scanstep[1]]
            if self._manager._ttlmultiplying and self._seq_signal is not None:
                ttl_seq = ttl_seq[:self._samples_d_scanstep[1]]
                # mask with TTL sequence from ScanWidget, to say if detector should be on or not
                line_samples = np.multiply(line_samples, 1 * ttl_seq)
            # resample sample array to pixel counts array
            pixels = self.samples_to_pixels(line_samples)
            # signal new line of pixels, and the insertion position in all dimensions
            self.d2Step.emit(
                pixels,
                tuple(np.flip(self._pos[1:])),
                self.scanGeneration,
            )
            if len(self._loop_dims) == 2 and self._pos[1] == self._loop_dims[1] - 1:
                self.d3Step.emit(self.scanGeneration)
        else:
            self.__logger.debug('Close data reading: not scanning any longer')
            self.close()

    def close(self):
        if not self._manager._simulation_mode and not self._inputTaskClosed:
            # The teardown completes the scan once it has finished.
            self._manager._nidaqManager.inputTaskDone(
                self._name, self._inputTaskGeneration, completeScan=False
            )
            self._inputTaskClosed = True

    def randomInput(self, datalen, start=None, base=None):
        """``datalen`` simulated cumulative counts, from sample ``start``
        (default: what the worker has consumed) on top of count ``base``
        (default: the last consumed value)."""
        datalen = int(datalen)
        if datalen <= 0:
            return np.empty((0,), dtype=np.int64)

        # A count rate: per detector sample, what the reference dwell's
        # count spreads over its samples, whatever this scan's dwell.
        reference = max(1e-12, MOCK_REFERENCE_DWELL_S * self._manager._detection_samplerate)
        mean_per_sample = max(0.0, self._manager._mock_photon_count_mean / reference)
        max_per_sample = max(1, int(np.ceil(self._manager._mock_photon_count_max / reference)))
        if self._mock_signal is not None:
            # Dark counts do not depend on the light. ``start``: the sample
            # this read begins at (the read-ahead fetches ahead of what the
            # worker has consumed), so the beam position matches the samples.
            optics = self._manager._mock_optics
            rate = self._manager._detection_samplerate
            mean_per_sample = (
                mean_per_sample * self._mock_signal(
                    int(self._samples_read if start is None else start), datalen)
                + optics.dark_count_rate / rate
            )
            if optics.dead_time_s:
                # A single-photon detector misses what arrives while it is dead.
                mean_per_sample = dead_time(mean_per_sample * rate, optics.dead_time_s) / rate
        increments = self._rng.poisson(mean_per_sample, size=datalen).astype(np.int64)
        increments = np.clip(increments, 0, max_per_sample)
        base = self._last_value if base is None else base
        return np.cumsum(increments, dtype=np.int64) + int(base)

class TrajectoryScanWorker(ScanWorker):
    """Reads a trajectory window by window (plan §6, M4): the counts in each
    window over its integration time, binned onto the grid as a count rate."""

    trajectoryImage = Signal(object, object, str, object, int, object)

    def __init__(self, manager, scanInfoDict, signalDict):
        info = scanInfoDict[TRAJECTORY_KEY]
        feedback = list(info.get('feedback') or [])
        commanded = signalDict
        if feedback and manager._simulation_mode:
            # the simulated scanner lags its command as its feedback says
            signalDict = lagged_signals(signalDict, feedback, float(info['rate_hz']))
        super().__init__(manager, scanInfoDict, signalDict)
        self.__logger = initLogger(self, tryInheritParent=True)
        # A scanner read back (positionFeedback): the counter has no analog
        # input of its own, so the scan's counters share one feedback task
        # (_position_feedback), unless an analog detector has the card.
        reads, reason = False, None
        if feedback:
            cards = getattr(manager._nidaqManager, 'analogInputCardsOf', None)
            analog = cards(scanInfoDict.get(PARTICIPANTS_KEY)) if cards is not None else {}
            reads, reason = counter_feedback_plan(feedback, analog)
        self._trajectory = TrajectoryMeasurement(scanInfoDict, self._frac_scan_det_rate, 'counts',
                                                 reads_feedback=reads)
        self._feedbackShare = None
        self._windowsRead = 0
        if feedback and not reads:
            self.__logger.warning(f'{self._name} bins this trajectory at the command, not at '
                                  f'the read-back position: {reason}.')
            self._trajectory.provenance['positions'] = {
                'measured': [],
                'how': f'each window binned at its command (lagged as set), not read back: '
                       f'{reason}'}
        if reads:
            self._trajectory.provenance['positions']['task'] = (
                'a task of its own on the analog output\'s sample clock, one reading per '
                'waveform sample, shared by the scan\'s counters')
            self._feedbackShare = shared_feedback(
                manager._nidaqManager, info, self,
                lambda: self._makeFeedback(scanInfoDict, commanded, feedback))

    def _makeFeedback(self, scanInfoDict, signalDict, feedback):
        """The scan's feedback windows: simulated, or read by a task on the
        scanners' card, clocked by its analog output."""
        info = scanInfoDict[TRAJECTORY_KEY]
        rate = float(info['rate_hz'])
        total = int(scanInfoDict['scan_samples_total'])
        if self._manager._simulation_mode:
            fetch = simulated_readings(signalDict, feedback, rate)
            windows = FeedbackWindows(feedback, info['window_start'], info['window_ticks'], fetch,
                                      total)
            return SharedFeedback(windows, lambda: None)
        nidaq = self._manager._nidaqManager
        card = card_of(feedback[0]['channel'])
        channels = [(e['channel'], e['min_volt'], e['max_volt']) for e in feedback]
        generation = nidaq.startInputTask(
            FEEDBACK_TASK, 'ai', channels, 'finite', f'/{card}/ao/SampleClock', rate,
            -10.0, 10.0, total, False, 'ao/StartTrigger')

        def fetch(_start, count):
            data = np.asarray(nidaq.readInputTask(FEEDBACK_TASK, int(count),
                                                  generation=generation), dtype=float)
            # the driver reads one row per channel: make it (readings, channels)
            return data[:, None] if data.ndim == 1 else data.T

        windows = FeedbackWindows(feedback, info['window_start'], info['window_ticks'], fetch,
                                  total)
        return SharedFeedback(windows, lambda: nidaq.inputTaskDone(
            FEEDBACK_TASK, generation, completeScan=False))

    def _runAcquisition(self):
        run_trajectory(self, self._windowCounts, self._publishTrajectory)

    def _plannedSamples(self):
        return None                    # windows, not the raster plan: the task's count

    def _windowCounts(self, data, offsets, lengths):
        # The counter is cumulative: counts per sample, then per window.
        counts = np.concatenate(([data[0] - self._last_value], np.diff(data))).astype(float)
        self._last_value = data[-1]
        values = np.add.reduceat(counts, offsets)
        first = self._windowsRead
        self._windowsRead += len(lengths)
        if self._feedbackShare is None:
            return values
        # run_trajectory reads the windows in order: these are the next ones
        return values, self._feedbackShare.windows.means(slice(first, self._windowsRead))

    def close(self):
        # Let go of the feedback first: the last counter to let go (or the
        # first once every window is worked out) closes its task, which ends
        # a read blocked on it. One counter stopped alone leaves the others
        # reading.
        share = self._feedbackShare
        try:
            if share is not None:
                share.release(self)
        finally:
            super().close()

    def _publishTrajectory(self, measurement):
        accumulator = measurement.accumulator
        self.trajectoryImage.emit(accumulator.image(), accumulator.coverage(), accumulator.unit,
                                  measurement.provenance, self.scanGeneration, measurement)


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
