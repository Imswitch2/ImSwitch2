import operator
import re
import threading
import time
import traceback

try:
    import nidaqmx
    import nidaqmx._lib
    import nidaqmx.constants
    import nidaqmx.system
    _NIDAQMX_AVAILABLE = True
    _TASK_COMMIT = nidaqmx.constants.TaskMode.TASK_COMMIT
    _NIDAQMX_IMPORT_ERROR = None
except Exception as error:  # ImportError, or the NI driver library failing to load (OSError)
    _NIDAQMX_AVAILABLE = False
    _TASK_COMMIT = None
    _NIDAQMX_IMPORT_ERROR = error

    class _UnavailableNidaqError(Exception):
        pass

    class _UnavailableNidaqLib:
        DaqNotFoundError = _UnavailableNidaqError
        DaqFunctionNotSupportedError = _UnavailableNidaqError

    class _UnavailableNidaqConstants:
        class AcquisitionType:
            FINITE = "finite"

        class CountDirection:
            COUNT_UP = "count_up"

        class DataTransferActiveTransferMode:
            DMA = "dma"

        class Edge:
            RISING = "rising"

        class FrequencyUnits:
            HZ = "hz"

        class TriggerType:
            DIGITAL_EDGE = "digital_edge"

        WAIT_INFINITELY = -1

    class _UnavailableNidaqmx:
        _lib = _UnavailableNidaqLib
        constants = _UnavailableNidaqConstants
        DaqError = _UnavailableNidaqError

        @staticmethod
        def Task(*_args, **_kwargs):
            raise ImportError(
                'nidaqmx is required for NI-DAQ hardware. '
                'Install it with: pip install "imswitch2[hardware]"'
            )

    nidaqmx = _UnavailableNidaqmx()

import contextlib
import copy
import logging
import math
import queue

import numpy as np
from qtpy import QtCore

from imswitch.imcontrol.model.scan_parameters import (
    GRID_RELATIVE_ERROR, lag_report, lag_samples_for,
)
from imswitch.imcontrol.model.scan_program.engine import is_pulse_generator_device
from imswitch.imcontrol.model.scan_stop import axis_limits_volts, rest_to_rest_ramp

from imswitch.imcommon.framework import Signal, SignalInterface, Thread
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.model.gui_diagnostics import timedStep
from .mockscan import ScanSimulationCoordinator


_TASK_WAITER_JOIN_TIMEOUT_MS = 2000
_TASK_DRIVER_TEARDOWN_TIMEOUT_MS = 2000
_ONE_SHOT_WAIT_TIMEOUT_S = 2.0
#: The samples a one-shot level write plays: what setDigital and setAnalog
#: have always written, one level held for that many clock periods.
_ONE_SHOT_DIGITAL_SAMPLES = 100
_ONE_SHOT_ANALOG_SAMPLES = 10
#: The run's output tasks: the lines and the analog channels a stop puts to
#: rest. They are torn down first, and the rest is written as soon as they are
#: closed (the channels are free again), before the timer and the detectors'
#: input tasks, whatever those then do.
_OUTPUT_TASK_NAMES = ('do', 'ao')
#: Torn down last: the detectors' sample clock. Stopping it first left a
#: detector's read in flight waiting for samples that no longer come.
_DETECTOR_CLOCK_TASK_NAME = 'timer'
#: A task's stop/close at the natural end of a run, or a detector's close of
#: its input task, is handed to that task's teardown worker and not waited
#: for: on the rig one native stop -- or the start of the thread that was to
#: make it -- now and then took 3.5 to 6.5 s, the GUI froze for that long,
#: and past 2 s the run was failed and its detector quarantined. A teardown
#: still pending after ``_TEARDOWN_SLOW_S`` is reported (and the run's outputs
#: are put to rest); the run completes when it ends. Only one that has not
#: ended after ``_TEARDOWN_GIVE_UP_S`` fails the run: its task is then set
#: aside as stuck (a new task of that name is refused until the driver lets
#: go of it) and the rest of the DAQ is usable again.
_TEARDOWN_SLOW_S = 2.0
_TEARDOWN_GIVE_UP_S = 60.0
#: The worker that writes a run's rest levels while one of its tasks is
#: still in a slow teardown (not a task name).
_REST_WORKER_NAME = 'rest writes'


class _TaskTeardownWorker:
    """The thread that stops and closes the NI-DAQ tasks of one name, for
    every run of the session: started once, then fed through a queue, so no
    thread is started when a task is to be stopped (on the rig, starting one
    there stalled the GUI for seconds). One per task name, so a stop that
    hangs in the driver holds up nothing but its own task."""

    def __init__(self, taskName):
        self.taskName = taskName
        self._jobs = queue.SimpleQueue()
        self._thread = threading.Thread(
            target=self._run, name=f'NidaqTaskTeardown-{taskName}', daemon=True)
        self._thread.start()

    def submit(self, job):
        self._jobs.put(job)

    def stop(self):
        self._jobs.put(None)

    def isAlive(self):
        return self._thread.is_alive()

    def _run(self):
        while True:
            job = self._jobs.get()
            if job is None:
                return
            try:
                job()
            except BaseException:  # the worker outlives any one teardown
                logging.getLogger('imswitch').error(
                    'NI-DAQ teardown of task "%s" raised', self.taskName,
                    exc_info=True)


#: The board's free-running 100 kHz timebase, and the rate every setup ran
#: at until the scan clock became configurable (scan timing plan, S1).
#: ``scan.sampleRate`` is now the waveform sample rate: the analog output is
#: clocked from the board's 100 MHz timebase divided down at every rate,
#: 100 kHz included, and the digital output from the analog output's clock
#: (the driver divides; the rate it configured is read back and a mismatch
#: refused). The detectors' timer runs at ``nidaq.detectionRateHz``, a
#: whole multiple of it. The terminal still clocks a digital-only scan at
#: 100 kHz (M-series boards have no onboard digital-output clock) and the
#: one-shot line and level writes. These numbers are the defaults a setup
#: gets when it says nothing, declared once so nothing can restate them.
SCAN_CLOCK_TERMINAL = r'100kHzTimebase'
SCAN_CLOCK_RATE_HZ = 100_000
#: Rate of the pulse train the timer counter generates when the setup does
#: not declare ``nidaq.detectionRateHz``; the point detectors sample on it.
TIMER_COUNTER_RATE_HZ = 1_000_000
#: nidaqmx's own default read timeout, kept as the floor. A read used to
#: inherit it silently, so a fast-axis line longer than ten seconds -- an
#: ordinary long dwell -- failed every read with a driver error that named
#: neither the dwell nor the line.
READ_TIMEOUT_FLOOR_S = 10.0
READ_TIMEOUT_MARGIN = 2.0



#: An NI-DAQmx digital line or PFI terminal, on any device name: a PXI
#: chassis slot (``PXI1Slot2/port0/line1``) as much as ``Dev1``.
_NI_DIGITAL_LINE = re.compile(r'[^/]+/(port\d+/line\d+|PFI\d+)')


def nidaq_drives_line(line) -> bool:
    """Whether a digital line is the NI-DAQ's: a ``Dev...`` line, as before,
    or any NI-DAQmx line or PFI terminal -- a PXI line used to be dropped
    from every scan without a word (Lenny, 2026-10-09: drive it). A
    TriggerScope or step-board line is not."""
    line = str(line)
    return 'Dev' in line or bool(_NI_DIGITAL_LINE.fullmatch(line))


def nidaq_raw_line(name) -> bool:
    """Whether a scan signal's key is itself an NI-DAQmx line -- a marker a
    program puts on a line no device owns -- rather than a device's name."""
    return bool(_NI_DIGITAL_LINE.fullmatch(str(name)))


def scan_digital_outputs(ttlDic, targetPairs, getDevice):
    """``(devices, signals, lines)`` the scan's DO task writes: every device
    in ``ttlDic`` on a line this board drives (:func:`nidaq_drives_line`),
    each signal mapped from the designers' logical on/off to the line's level
    -- an inverted input (``ttlActiveLevel: "low"``) is driven low for on --
    and every marker on a line of its own (:func:`nidaq_raw_line`), active
    high: it is no device's, so nothing inverts it."""
    devices, signals, lines = [], [], []
    for device, line in targetPairs:
        if device not in ttlDic or not nidaq_drives_line(line):
            continue
        signal = np.asarray(ttlDic[device], dtype=bool)
        if not _ttl_level(getDevice(device), True):
            signal = ~signal
        devices.append(device)
        signals.append(signal)
        lines.append(line)
    named = {device for device, _ in targetPairs}
    for key, signal in ttlDic.items():
        if key in named or key in lines or not nidaq_raw_line(key):
            continue
        devices.append(key)
        signals.append(np.asarray(signal, dtype=bool))
        lines.append(key)
    return devices, signals, lines


@contextlib.contextmanager
def _closed_on_failure(task):
    """A task being configured: closed when configuring it raises, so a
    refused channel, rate, trigger or clock check leaves no named task
    behind -- nidaqmx's ``Task.__del__`` only warns, and the leaked name
    refused the next scan's task of the same name until a restart (review
    2026-10-16)."""
    try:
        yield task
    except BaseException:
        try:
            task.close()
        except Exception:
            pass
        raise


def lag_samples(scanInfoDict, rate_hz=SCAN_CLOCK_RATE_HZ) -> int:
    """The scan's phase delay -- the galvo's response lag, in µs in the
    contract -- as whole samples of the scan clock, nearest: the shift the
    digital lines are played with so gating follows the beam, not the
    command (scan timing plan, S5)."""
    return lag_samples_for((scanInfoDict or {}).get('phase_delay', 0), rate_hz)


def idle_levels(devices, getDevice):
    """Each named line's level for logical off: an active-low device's
    line idles high; a clock, a marker or a device the setup does not know
    idles low."""
    levels = []
    for device in devices:
        try:
            info = getDevice(device)
        except Exception:
            info = None
        levels.append(bool(_ttl_level(info, False)) if info is not None else False)
    return levels


def delayed_lines(signals, shift: int, idle=None, names=None):
    """Every digital signal played ``shift`` samples later: the first
    ``shift`` samples hold the line's idle level (``idle``, one per signal:
    the level for off -- an active-low line idles high; without it, low),
    the tail that would run past the stream is dropped. The stream keeps
    its length, so the AO, the timer and the detectors' plans are
    untouched. ``shift`` 0 returns the signals as they are.

    Why: the detector's readout is shifted by the lag (the beam trails the
    command), the laser gate was not, so the last pixel of every line
    integrated past the gate and came out dark by lag / dwell -- the dark
    edge pixel of fast scans.

    The end of the stream (review 2026-10-16): the samples pushed past the
    end are dropped, so they must be idle -- a gate still open there would
    lose its falling edge and stay open after the scan. A line whose last
    ``shift`` samples are not all at its idle level, or a shift as long as
    the stream, raises NidaqManagerError naming the line; the designers end
    every stream with at least the lag of idle samples (GalvoScanDesigner's
    end padding)."""
    shift = int(shift)
    if shift <= 0:
        return list(signals)
    out = []
    levels = list(idle) if idle is not None else [False] * len(signals)
    labels = list(names) if names is not None else [f'line {i}' for i in range(len(signals))]
    for signal, level, label in zip(signals, levels, labels):
        signal = np.asarray(signal)
        if signal.size == 0:
            out.append(signal)
            continue
        if shift >= signal.size:
            raise NidaqManagerError(
                f'{label}: a {shift}-sample phase delay is as long as the whole '
                f'{signal.size}-sample stream; the lines cannot be delayed by it.')
        if not np.all(signal[-shift:] == level):
            raise NidaqManagerError(
                f'{label} is active in the last {shift} samples of the stream, which the '
                f'{shift}-sample phase delay pushes past its end: the line would lose its '
                'last edge and stay in that state after the scan. The scan needs at least '
                'the phase delay of idle samples at its end.')
        head = np.full(shift, level, dtype=signal.dtype)
        out.append(np.concatenate([head, signal[:-shift]]))
    return out


def _ttl_level(device, on):
    """The electrical level for logical ``on`` on a device's digital line:
    its ``ttlActiveLevel`` mapping, or ``on`` itself for a device that
    declares none (an active-high line)."""
    if isinstance(getattr(device, 'ttlActiveLevel', None), str):
        return device.ttlLevel(on)
    return bool(on)


#: DAQmx status: the property is not supported by the device or is not
#: applicable to the task (DAQmxErrorAttrNotSupported).
_DAQMX_PROPERTY_NOT_APPLICABLE = -200452


class NidaqManager(SignalInterface):
    """ For interaction with NI-DAQ hardware interfaces. """

    sigScanBuilt = Signal(object, object, object)  # (scanInfoDict, signalDict, deviceList)
    sigScanStarted = Signal()
    sigScanDone = Signal()

    # Simulation only: requests that a trigger-driven mock detector produce
    # frames (detectorName, nFrames), standing in for the hardware camera TTL.
    sigSimScanFrameTrigger = Signal(str, int)

    sigScanBuildFailed = Signal()

    # A run ended by stopScan: sent before its sigScanDone (the run-end
    # contract every engine follows for a stopped run, ScanEngine).
    sigScanStopped = Signal()

    # Worker thread -> this manager's thread: a background stop's hardware part
    # is over (stopScan(background=True)).
    _sigStopHardwareDone = Signal()

    # A task teardown that is not waited for (stopTask(wait=False)):
    # handed to its worker, and ended there -> this manager's thread.
    _sigTeardownSubmitted = Signal(str, object)
    _sigTeardownSettled = Signal(str, object)

    # A task's stop/close has not returned after _TEARDOWN_GIVE_UP_S: the
    # task is set aside as stuck (taskName, message for the user), and later
    # the driver let go of it after all (taskName). A detector's input task
    # is named after the detector.
    sigTaskTeardownStuck = Signal(str, str)
    sigTaskTeardownResolved = Signal(str)

    def __init__(self, setupInfo):
        super().__init__()
        self.__logger = initLogger(self)
        self.__setupInfo = setupInfo
        self.__simulating = bool(setupInfo.nidaq.simulation)
        self.__backendAvailable = bool(_NIDAQMX_AVAILABLE)
        self.__backendError = None
        self.__warnedRuntimeErrors = set()
        self._configuredDeviceNames = self._extractConfiguredDeviceNames(setupInfo)
        self._detectedDeviceNames = ()
        self._deviceEnumerationError = None
        scanInfo = getattr(setupInfo, 'scan', None)
        # The scan clock and the detectors' timer, from the setup (S1): the
        # waveforms are built at the one and played at the same one.
        self._scanRateHz = float(getattr(scanInfo, 'sampleRate', None) or SCAN_CLOCK_RATE_HZ)
        self._timerRateHz = float(getattr(getattr(setupInfo, 'nidaq', None), 'detectionRateHz',
                                          None) or TIMER_COUNTER_RATE_HZ)
        # The ratio rule binds the point detectors' timer; a setup without
        # one (camera rigs) is checked for a positive rate only.
        self._checkScanClockRate(
            self._scanRateHz, self._timerRateHz,
            hasTimer=setupInfo.nidaq.getTimerCounterChannel() is not None)

        if not self.__backendAvailable:
            if self.__simulating:
                self.__logger.info(
                    'nidaqmx not installed; running NI-DAQ devices in simulation mode.'
                )
            elif self._configuredDeviceNames:
                detail = (
                    'nidaqmx is not available, so configured NI-DAQ hardware '
                    'cannot be used. ImControl will continue without the NI-DAQ '
                    'backend. Install it with: pip install "imswitch2[hardware]", '
                    'or set nidaq.simulation=true for software scan simulation.'
                )
                if _NIDAQMX_IMPORT_ERROR is not None:
                    detail += f' Import error: {_NIDAQMX_IMPORT_ERROR}'
                self.__backendError = ImportError(detail)
                self.__logger.warning(str(self.__backendError))
            else:
                self.__logger.debug('nidaqmx not installed; NI-DAQ operations disabled.')

        if self.__backendAvailable and not self.__simulating:
            self._cacheDetectedDeviceNames()

        self.tasks = {}
        self.doTaskWaiter = None
        self.aoTaskWaiter = None
        self.timerTaskWaiter = None
        self._taskWaiters = {}
        self._taskGenerations = {}
        self._oneShotGeneration = 0
        # Native DAQmx stop()/close() calls can themselves wedge inside the
        # driver.  Keep one serialized teardown operation per task so callers
        # can wait with a deadline without starting concurrent close attempts
        # against the same native handle.
        self._taskTeardownOperations = {}
        # Stuck teardowns set aside past _TEARDOWN_GIVE_UP_S, and the
        # long-lived teardown worker of each task name.
        self._abandonedTeardowns = {}
        self._teardownWorkers = {}
        # One-shot outputs between their reservation and their teardown: what
        # is registered while this is non-zero belongs to a live caller.
        self._oneShotActive = 0
        # Who set busy and since when, so a refusal can say what holds the DAQ.
        self._busyHolder = None
        self._busySince = None
        self._scanGeneration = 0
        self._scanTransactionActive = False
        self._scanBuildFailure = None
        self._scanBuildFailureEmitted = False
        self._scanStateLock = threading.RLock()
        self._finalizeLock = threading.RLock()
        self._shutdownRequested = False
        self._finalized = False
        self._finalizeResult = None
        self.busy = False
        self.signalSent = False
        # The last run was ended by stopScan (until the next run arms), and
        # what that stop did (lastStop).
        self._runStopped = False
        self._lastStop = None
        self._stopInFlight = False
        self._stopThread = None
        self._sigStopHardwareDone.connect(self._onStopHardwareDone)
        self._sigTeardownSubmitted.connect(self._onTeardownSubmitted)
        self._sigTeardownSettled.connect(self._onTeardownSettled)
        self.__timerCounterChannel = setupInfo.nidaq.getTimerCounterChannel()
        self.__startTrigger = setupInfo.nidaq.startTrigger
        self.__scanSimulator = None
        if self.__simulating:
            self.__scanSimulator = ScanSimulationCoordinator(setupInfo)
            self.__scanSimulator.sigFrameTrigger.connect(self.sigSimScanFrameTrigger)
            self.__scanSimulator.sigDone.connect(self.scanDone)

    @staticmethod
    def _extractConfiguredDeviceNames(setupInfo):
        names = set()

        def add_channel(channel, *, integerMeansDev1=False):
            if channel is None:
                return
            if integerMeansDev1 and isinstance(channel, int):
                names.add('Dev1')
                return
            text = str(channel).strip()
            if not text or '/' not in text:
                return
            device_name = text.split('/', 1)[0].strip()
            if device_name and device_name.casefold() != 'triggerscope':
                names.add(device_name)

        for info in setupInfo.getAllDevices().values():
            add_channel(info.getAnalogChannel())
            add_channel(info.getDigitalLine())

            managerProperties = getattr(info, 'managerProperties', None) or {}
            # Point detectors keep their NI input channels in managerProperties
            # rather than the common analog/digital output fields.
            add_channel(managerProperties.get('ctrInputLine'))
            add_channel(managerProperties.get('analogInputLine'))
            # A scanner's read-back position (positionFeedback) is an input too.
            feedback = managerProperties.get('positionFeedback')
            if isinstance(feedback, dict):
                add_channel(feedback.get('channel'))

        add_channel(setupInfo.nidaq.getTimerCounterChannel())

        scanInfo = getattr(setupInfo, 'scan', None)
        if scanInfo is not None:
            add_channel(
                getattr(scanInfo, 'lineClockLine', None), integerMeansDev1=True
            )
            add_channel(
                getattr(scanInfo, 'frameStartClockLine', None), integerMeansDev1=True
            )
            add_channel(
                getattr(scanInfo, 'frameEndClockLine', None), integerMeansDev1=True
            )
        return tuple(sorted(names, key=str.casefold))

    def analogInputCardsOf(self, participants=None):
        """The detectors with an analog input (``analogInputLine``) among
        ``participants`` (every detector when None), each with the NI card
        its input is on. A card runs one analog-input task at a time, so a
        counter's position-feedback task cannot share a card with them."""
        cards = {}
        detectors = getattr(self.__setupInfo, 'detectors', None) or {}
        for name, info in detectors.items():
            if participants is not None and name not in participants:
                continue
            props = getattr(info, 'managerProperties', None) or {}
            line = props.get('analogInputLine')
            if isinstance(line, int) and not isinstance(line, bool):
                # an integer line is on the detector's own card, as PMTManager reads it
                line = f"{props.get('deviceName', 'Dev1')}/ai{line}"
            text = str(line or '').strip().lstrip('/')
            if '/' in text:
                cards[name] = text.split('/', 1)[0]
        return cards

    def _cacheDetectedDeviceNames(self):
        """Best-effort one-time NI-DAQmx board discovery for diagnostics.

        This runs during normal manager initialization, never from Hardware
        Status refresh. Failure is cached for the infrastructure view and does
        not change scan/task behavior.
        """
        try:
            import nidaqmx.system
            system = nidaqmx.system.System.local()
            self._detectedDeviceNames = tuple(
                sorted((str(device.name) for device in system.devices), key=str.casefold)
            )
        except Exception as exc:
            self._deviceEnumerationError = exc
            self.__logger.warning(
                'Could not enumerate NI-DAQmx devices for hardware status: %s',
                exc,
            )

    @property
    def configuredDeviceNames(self):
        return tuple(self._configuredDeviceNames)

    @property
    def detectedDeviceNames(self):
        return tuple(self._detectedDeviceNames)

    @property
    def deviceEnumerationError(self):
        return self._deviceEnumerationError

    @property
    def backendAvailable(self):
        """Whether the native NI-DAQmx backend can be used for real hardware."""
        return self.__backendAvailable

    @property
    def backendError(self):
        """Cached backend failure for passive status reporting, if any."""
        return self.__backendError

    @property
    def simulating(self):
        return self.__simulating

    def __del__(self):
        try:
            # Never perform an unbounded driver/thread wait from a destructor.
            # Production shutdown calls finalize() explicitly; this is only a
            # bounded best-effort fallback for partially constructed managers.
            self.finalize()
        except Exception:
            try:
                state = object.__getattribute__(self, '__dict__')
            except Exception:
                state = {}
            logger = state.get('_NidaqManager__logger')
            if logger is not None:
                logger.exception('Failed to finalize NI-DAQ manager')
        if hasattr(super(), '__del__'):
            super().__del__()

    def finalize(self, waiterTimeoutMs=_TASK_WAITER_JOIN_TIMEOUT_MS):
        """Stop every NI resource and join task waiters with a deadline.

        Task stop/close happens before waiter joins because a waiter may be
        blocked indefinitely inside ``wait_until_done`` until its task is
        closed.  A failed cleanup keeps the manager shut down and may be retried
        by another idempotent ``finalize``/``close`` call; a successful cleanup
        is a permanent no-op on subsequent calls.
        """
        state = object.__getattribute__(self, '__dict__')
        finalizeLock = self._getFinalizeLock()

        # A stop still writing the outputs to rest finishes first (bounded):
        # shutting down under it would refuse those writes and leave the
        # lines where they were. Joined before the lifecycle lock is taken,
        # which the stop's own one-shot writes need.
        stopThread = state.get('_stopThread')
        if (stopThread is not None and stopThread.is_alive()
                and stopThread is not threading.current_thread()):
            stopThread.join(max(0, int(waiterTimeoutMs)) / 1000)

        with finalizeLock:
            if state.get('_finalized', False):
                return bool(state.get('_finalizeResult', True))

            stateLock = state.get('_scanStateLock')
            if stateLock is None:
                stateLock = threading.RLock()
                self._scanStateLock = stateLock
            with stateLock:
                self._shutdownRequested = True
                # Refuse re-entry until all resources are known closed.  This
                # stays True after a failed finalize so a stale task can never
                # be overwritten by a new scan.
                self.busy = True
                self.signalSent = True
                self._scanTransactionActive = False

            with stateLock:
                pendingAtEntry = tuple(
                    state.get('_taskTeardownOperations', {}).items()
                )

            success = True
            for taskName in tuple(state.get('tasks', {})):
                if not self.stopTask(
                    taskName,
                    teardownTimeoutMs=waiterTimeoutMs,
                ):
                    success = False

            if pendingAtEntry and not self._waitForTaskTeardownOperations(
                pendingAtEntry,
                timeoutMs=waiterTimeoutMs,
            ):
                success = False

            simulator = state.get('_NidaqManager__scanSimulator')
            if simulator is not None:
                simulatorWorker = getattr(simulator, '_worker', None)
                try:
                    # Request stop first; join below with the same bounded
                    # contract as NI task waiters.
                    simulator.stop(wait=False)
                except Exception:
                    success = False
                    logger = state.get('_NidaqManager__logger')
                    if logger is not None:
                        logger.exception(
                            'Failed to stop simulated scan during NI-DAQ '
                            'finalization'
                        )
                if simulatorWorker is not None:
                    success = (
                        self._joinThreadBounded(
                            simulatorWorker,
                            waiterTimeoutMs,
                            'scan simulator',
                        )
                        and success
                    )

            waiters = self._taskWaiterSnapshot()
            if not self._stopAndJoinTaskWaiters(
                waiters, timeoutMs=waiterTimeoutMs
            ):
                success = False

            with stateLock:
                self._discardResolvedTaskState()
                success = (
                    success
                    and not bool(state.get('tasks', {}))
                    and not bool(
                        state.get('_taskTeardownOperations', {})
                    )
                )
                stuck = sorted(state.get('_abandonedTeardowns', {}))
                success = success and not stuck
                self._finalizeResult = success
                if success:
                    self._finalized = True
                    self.busy = False
                    for worker in state.get('_teardownWorkers', {}).values():
                        worker.stop()

            if not success:
                logger = state.get('_NidaqManager__logger')
                if logger is not None:
                    logger.error(
                        'NI-DAQ finalization left unresolved tasks or waiters; '
                        'the manager remains shut down and busy.'
                    )
            return success

    def _getFinalizeLock(self):
        """Return the resource-creation/finalization serialization lock."""
        state = object.__getattribute__(self, '__dict__')
        finalizeLock = state.get('_finalizeLock')
        if finalizeLock is None:
            finalizeLock = threading.RLock()
            self._finalizeLock = finalizeLock
        return finalizeLock

    def _assertResourceCreationAllowed(self, *, restWrite=False):
        """Refuse new NI-DAQ resources while shutting down or while a native
        teardown is unresolved. ``restWrite``: a run's rest write, made only
        on output channels whose task is closed (_outputChannelsFree), is
        allowed while another task -- a detector's, the timer -- is still in
        its teardown: a laser line must not wait for those."""
        state = object.__getattribute__(self, '__dict__')
        stateLock = state.get('_scanStateLock')
        if stateLock is None:
            stateLock = threading.RLock()
            self._scanStateLock = stateLock
        with stateLock:
            if state.get('_shutdownRequested', False):
                raise NidaqManagerError(
                    'Cannot create NI-DAQ resources: the manager is '
                    'shutting down'
                )
            if state.get('_taskTeardownOperations', {}) and not restWrite:
                raise NidaqManagerError(
                    'Cannot create NI-DAQ resources while a previous native '
                    'task teardown is unresolved: '
                    + ', '.join(sorted(state['_taskTeardownOperations']))
                )

    def close(self, waiterTimeoutMs=_TASK_WAITER_JOIN_TIMEOUT_MS):
        """Alias for :meth:`finalize`, retained for manager conventions."""
        return self.finalize(waiterTimeoutMs=waiterTimeoutMs)

    def setScanSimulationDetectorStateProvider(self, detectorIsArmed):
        """Bind simulated frame generation to actual detector lease state."""
        if self.__scanSimulator is not None:
            self.__scanSimulator.setDetectorStateProvider(detectorIsArmed)

    @property
    def isSimulated(self):
        """Whether this NI-DAQ runs in simulation (no hardware) mode."""
        return self.__simulating

    def _warnRuntimeErrorOnce(self, key, message):
        if key in self.__warnedRuntimeErrors:
            self.__logger.debug(message)
            return
        self.__warnedRuntimeErrors.add(key)
        self.__logger.warning(message)

    def _backendUnavailableMessage(self, operation):
        return (
            f'Cannot {operation}: NI-DAQmx is unavailable while '
            'nidaq.simulation=false. Install imswitch2[hardware] to use real '
            'NI-DAQ hardware, or set nidaq.simulation=true to use software '
            'scan simulation.'
        )

    def _requireHardwareBackend(self, operation):
        """Refuse a real-hardware operation when NI-DAQmx is unavailable.

        Explicit simulation remains independent: ``simulation=true`` never
        requires the native backend and keeps using ScanSimulationCoordinator.
        """
        if self.__simulating or self.__backendAvailable:
            return
        raise NidaqBackendUnavailableError(
            self._backendUnavailableMessage(operation)
        )

    def registerExternalScanDriver(self):
        """Legacy compatibility hook.

        Simulated scan timing and completion are now owned per scan by
        :class:`ScanSimulationCoordinator`; detector mocks must not suppress
        camera trigger generation globally.
        """
        pass

    def unregisterExternalScanDriver(self):
        pass

    def __makeSortedTargets(self, sortingKey):
        targetPairs = []
        for targetId, targetInfo in self.__setupInfo.getAllDevices().items():
            # A pulse generator's laser: its integer channels are the
            # generator's, which getDigitalLine/getAnalogChannel would turn
            # into Dev1/port0/line<N> and Dev1/ao<N> (review 2026-10-16).
            if is_pulse_generator_device(targetInfo):
                continue
            value = getattr(targetInfo, sortingKey)
            if callable(value):
                value = value()
            if value is not None:
                pair = [targetId, value]
                targetPairs.append(pair)
        targetPairs.sort(key=operator.itemgetter(1))
        return targetPairs

    def __createChanAOTask(self, name, channels, acquisitionType, source, rate,
                           min_val=-1, max_val=1, sampsInScan=1000, starttrig=False,
                           reference_trigger='ai/StartTrigger'):
        """ Simplified function to create an analog output task """
        if self.__simulating:
            return None
        aotask = nidaqmx.Task(name)
        with _closed_on_failure(aotask):
            channels = np.atleast_1d(channels)

            for channel in channels:
                aotask.ao_channels.add_ao_voltage_chan(channel,
                                                       min_val=min_val,
                                                       max_val=max_val)
            aotask.timing.cfg_samp_clk_timing(source=source,
                                              rate=rate,
                                              sample_mode=acquisitionType,
                                              samps_per_chan=sampsInScan)
            if starttrig:
                aotask.triggers.start_trigger.cfg_dig_edge_start_trig(reference_trigger)
            #self.__logger.debug(f'Created AO task: {name}')
        return aotask

    def __createLineDOTask(self, name, lines, acquisitionType, source, rate, sampsInScan=1000,
                           starttrig=False, reference_trigger='ai/StartTrigger'):
        """ Simplified function to create a digital output task """
        if self.__simulating:
            return None
        dotask = nidaqmx.Task(name)
        with _closed_on_failure(dotask):
            lines = np.atleast_1d(lines)
            for line in lines:
                dotask.do_channels.add_do_chan(line)
            dotask.timing.cfg_samp_clk_timing(source=source, rate=rate,
                                              sample_mode=acquisitionType,
                                              samps_per_chan=sampsInScan)
            if starttrig:
                dotask.triggers.start_trigger.cfg_dig_edge_start_trig(reference_trigger)
            #self.__logger.debug(f'Created DO task: {name}')
        return dotask

    def __createChanCITask(self, name, channel, acquisitionType, source, rate, sampsInScan=1000,
                           starttrig=False, reference_trigger='ai/StartTrigger', terminal='PFI0'):
        """ Simplified function to create a counter input task """
        if self.__simulating:
            return None
        citask = nidaqmx.Task(name)
        with _closed_on_failure(citask):
            citaskchannel = citask.ci_channels.add_ci_count_edges_chan(
                channel,
                initial_count=0,
                edge=nidaqmx.constants.Edge.RISING,
                count_direction=nidaqmx.constants.CountDirection.COUNT_UP
            )
            citaskchannel.ci_count_edges_term = terminal
            # not sure if below is needed/what is standard/if I should use DMA (seems to be preferred)
            # or INTERRUPT (as in Imspector, more load on CPU)
            citaskchannel.ci_data_xfer_mech = nidaqmx.constants.DataTransferActiveTransferMode.DMA

            if acquisitionType == 'finite':
                acqType = nidaqmx.constants.AcquisitionType.FINITE
            citask.timing.cfg_samp_clk_timing(source=source,
                                              rate=rate,
                                              sample_mode=acqType,
                                              samps_per_chan=sampsInScan)
            if starttrig:
                citask.triggers.arm_start_trigger.dig_edge_src = reference_trigger
                citask.triggers.arm_start_trigger.trig_type = nidaqmx.constants.TriggerType.DIGITAL_EDGE
            # Its sample clock is the detectors' timer, verified where it is
            # made; the counter input's own maximum, where the driver reports
            # one, is checked too.
            self._verifyTaskClock(citask, f'counter input {channel}', rate, generated=False,
                                  mandatory=False)
            #self.__logger.debug(f'Created CI task: {name}')
        return citask

    def __createChanCOTask(self, name, channel, rate, sampsInScan=1000, starttrig=False,
                           reference_trigger='ai/StartTrigger'):
        if self.__simulating:
            return None
        cotask = nidaqmx.Task(name)
        with _closed_on_failure(cotask):
            self.cotaskchannel = cotask.co_channels.add_co_pulse_chan_freq(
                channel, freq=rate, units=nidaqmx.constants.FrequencyUnits.HZ
            )
            cotask.timing.cfg_implicit_timing(sample_mode=nidaqmx.constants.AcquisitionType.FINITE,
                                              samps_per_chan=sampsInScan)
            if starttrig:
                cotask.triggers.arm_start_trigger.dig_edge_src = reference_trigger
                cotask.triggers.arm_start_trigger.trig_type = nidaqmx.constants.TriggerType.DIGITAL_EDGE
            #self.__logger.debug(f'Created CO task: {name}')
        return cotask

    def __createChanAITask(self, name, channel, acquisitionType, source, rate,
                           min_val=-5.0, max_val=5.0, sampsInScan=1000, starttrig=False,
                           reference_trigger='ai/StartTrigger'):
        """ Simplified function to create an analog input task.

        ``min_val``/``max_val`` reach the driver. They used to be accepted and
        dropped -- the channel ran at nidaqmx's own +-5 V whatever was
        declared -- so the defaults now state that range and a caller
        declaring another one gets it.

        ``channel`` may also be a list of ``(channel, min_val, max_val)``:
        one task reading them all on one clock, each in its own range (a
        detector and its scanners' position feedback). ``read`` then returns
        one row per channel, in that order.
        """
        if isinstance(channel, (list, tuple)):
            channels = [(str(c), lo, hi) for c, lo, hi in channel]
            if not channels or any(lo is None or hi is None for _, lo, hi in channels):
                raise NidaqManagerError(
                    f'Analog input task "{name}" needs a channel and a voltage range for '
                    f'each of its channels; got {channel!r}'
                )
        else:
            channels = [(channel, min_val, max_val)]
        if min_val is None or max_val is None:
            raise NidaqManagerError(
                f'Analog input task "{name}" needs a voltage range; got '
                f'min_val={min_val!r}, max_val={max_val!r}'
            )
        if self.__simulating:
            return None
        aitask = nidaqmx.Task(name)
        with _closed_on_failure(aitask):
            for physical, low, high in channels:
                aitask.ai_channels.add_ai_voltage_chan(
                    physical, min_val=float(low), max_val=float(high)
                )
            if acquisitionType == 'finite':
                acqType = nidaqmx.constants.AcquisitionType.FINITE
            aitask.timing.cfg_samp_clk_timing(source=source,
                                              rate=rate,
                                              sample_mode=acqType,
                                              samps_per_chan=sampsInScan)
            if starttrig:
                aitask.triggers.start_trigger.cfg_dig_edge_start_trig(reference_trigger)
            # a PMT samples at the detectors' timer rate; the task's own maximum
            # (channel-dependent) must allow it
            self._verifyTaskClock(aitask, 'analog input ' + ', '.join(c for c, _, _ in channels),
                                  rate, generated=False)
            #self.__logger.debug(f'Created AI task: {name}')
        return aitask

    def startInputTask(self, taskName, taskType, *args):
        with self._getFinalizeLock():
            self._assertResourceCreationAllowed()
            self._requireHardwareBackend(
                f'create NI-DAQ input task "{taskName}"'
            )
            with self._scanStateLock:
                self._refuseStuckTask(taskName)
                if (taskName in self.tasks
                        or taskName in self.__dict__.get('_taskTeardownOperations', {})):
                    raise NidaqManagerError(
                        f'NI-DAQ task "{taskName}" is already registered'
                    )
            self._prepareTeardownWorker(taskName)
            if taskType == 'ai':
                task = self.__createChanAITask(taskName, *args)
            elif taskType == 'ci':
                task = self.__createChanCITask(taskName, *args)
            else:
                raise NidaqManagerError(
                    f'Unsupported NI-DAQ input task type: {taskType}'
                )
            if task is None:
                raise NidaqManagerError(
                    f'Cannot create NI-DAQ input task "{taskName}" in '
                    'simulation mode'
                )

            generation = self._scanGeneration
            # Register before start(): if the driver raises after partially
            # arming the task, the enclosing scan transaction can close it.
            self.tasks[taskName] = task
            self._taskGenerations[taskName] = generation
            self.__dict__.setdefault('_inputTaskKinds', {})[taskName] = taskType
            task.start()
            return generation

    def readInputTask(self, taskName, samples=0, timeout=False, generation=None):
        if (generation is not None
                and self._taskGenerations.get(taskName) != generation):
            raise NidaqManagerError(
                f'Ignoring stale read for NI-DAQ task "{taskName}"'
            )
        task = self.tasks[taskName]
        if not timeout:
            timeout = self._readTimeoutFor(task, samples)
        data = self._readIntoArray(taskName, task, samples, timeout)
        if data is not None:
            return data
        return task.read(samples, timeout)

    def _readIntoArray(self, taskName, task, samples, timeout):
        """``samples`` samples of an input task read straight into a float64
        array, or None when that is not possible here (then ``task.read``).

        ``task.read`` hands the samples back as a Python list, one float
        object each, and the detectors turn it into an array again. Both
        conversions hold the interpreter for their whole length -- about a
        quarter of a second per million samples -- so three detectors reading
        during a scan kept the GUI thread from running for seconds at a time
        (native stacks from the rig, 2026-12-08: two scan workers in
        ``PyFloat_FromDouble`` under NumPy while the GUI was stalled). The
        stream readers fill an array in the driver call, which releases the
        interpreter. Driver errors are raised as from ``task.read``."""
        try:
            count = int(samples)
        except (TypeError, ValueError):
            return None
        kind = self.__dict__.get('_inputTaskKinds', {}).get(taskName)
        if count <= 0 or kind not in ('ci', 'ai'):
            return None
        try:
            from nidaqmx import stream_readers
            stream = task.in_stream
            if kind == 'ci':
                channels = 1
                reader = stream_readers.CounterReader(stream)
                read = reader.read_many_sample_double
            else:
                channels = int(task.number_of_channels)
                if channels == 1:
                    reader = stream_readers.AnalogSingleChannelReader(stream)
                else:
                    reader = stream_readers.AnalogMultiChannelReader(stream)
                read = reader.read_many_sample
        except (ImportError, AttributeError, TypeError, ValueError):
            return None
        data = np.empty(count if channels == 1 else (channels, count), dtype=np.float64)
        got = read(data, number_of_samples_per_channel=count, timeout=timeout)
        if got is not None and int(got) < count:
            data = data[..., :int(got)]
        return data

    @staticmethod
    def _readTimeoutFor(task, samples):
        """Seconds a read of ``samples`` may take before it is a failure.

        Derived from the task's own sample clock: the data cannot arrive faster
        than the clock delivers it, so the expected duration is the bound, with
        a margin, and never less than the driver's default.
        """
        try:
            rate = float(task.timing.samp_clk_rate)
        except Exception:
            rate = 0.0
        expected = float(samples) / rate if rate > 0 and samples and samples > 0 else 0.0
        return max(READ_TIMEOUT_FLOOR_S, READ_TIMEOUT_MARGIN * expected + READ_TIMEOUT_FLOOR_S)

    @staticmethod
    def _checkScanClockRate(sampleRate, timerRate=TIMER_COUNTER_RATE_HZ, *, hasTimer=True):
        """Refuse a ``scan.sampleRate`` and ``nidaq.detectionRateHz`` the
        scan cannot run on: a rate that is not positive, or -- on a setup
        with the detectors' timer (``nidaq.timerCounterChannel``) -- a timer
        that is not a whole multiple of the scan clock (the point detectors
        bin a whole number of timer samples per scan sample). The device's
        own limits are checked against the driver when a scan is armed."""
        if sampleRate is None:
            return
        rate = float(sampleRate)
        timer = float(timerRate)
        if not rate > 0 or (hasTimer and not timer > 0):
            raise NidaqManagerError(
                f'scan.sampleRate ({sampleRate}) and nidaq.detectionRateHz ({timerRate}) '
                'must be positive.')
        if not hasTimer:
            return
        ratio = timer / rate
        if abs(ratio - round(ratio)) > GRID_RELATIVE_ERROR * max(1.0, ratio) or ratio < 1:
            if ratio < 1:
                remedy = (f'Raise nidaq.detectionRateHz to a whole multiple of {rate:g} Hz, '
                          f'such as {rate:g} Hz.')
            else:
                # the two scan rates nearest the one asked for that the
                # timer divides exactly
                above, below = timer / math.floor(ratio), timer / math.ceil(ratio)
                remedy = (f'The nearest scan rates the {timer:g} Hz timer divides are '
                          f'{below:g} and {above:g} Hz.')
            raise NidaqManagerError(
                f'nidaq.detectionRateHz ({timer:g} Hz) must be a whole multiple of '
                f'scan.sampleRate ({rate:g} Hz): the point detectors bin a whole number of '
                f'timer samples per scan sample, and got {ratio:g}. {remedy}')

    @property
    def scanRateHz(self):
        """The scan clock, in hertz: ``scan.sampleRate``, the rate every
        waveform is built at and played at."""
        return float(self._scanRateHz)

    def _scanClockSource(self, *, analogOutput=True):
        """The sample clock source of a scan's analog output -- and of its
        digital output when there is no analog output to follow.

        The analog output always takes the onboard clock, which the driver
        divides down from the 100 MHz timebase: its first sample then comes a
        fixed time after the scan's start trigger, the trigger the detectors'
        timer starts on, so the detectors' bins keep one phase to the
        waveform from scan to scan. On the free-running 100 kHz timebase,
        which a 100 kHz scan used until the review of 2026-10-16, the first
        sample came anywhere within one sample (10 µs) of the trigger, and
        the bins moved with it.

        A digital-only scan at 100 kHz keeps that timebase: M-series boards
        have no onboard digital-output clock, and without analog output there
        is no phase to keep."""
        if not analogOutput and self._scanRateHz == SCAN_CLOCK_RATE_HZ:
            return SCAN_CLOCK_TERMINAL
        return ''

    def _verifyTaskClock(self, task, what, rate_hz, *, generated, mandatory=True):
        """Verify a configured task against the rate it is to run at (review
        2026-10-16): the driver's maximum for this task and its channels
        (``timing.samp_clk_max_rate``, channel-dependent: four AO channels
        update slower than one) must allow it, and a task that makes its own
        sample clock (``generated``) must run at it exactly
        (``timing.samp_clk_rate``, read back after the driver coerced it).

        A check the driver does not answer is a failure, never a pass: a
        ``mandatory`` one refuses the scan; a non-mandatory one (a counter
        input, whose clock -- the detectors' timer -- is verified where it is
        made) is logged as not verified.

        One answer is not a missing one: status -200452, "property not
        supported by the device or not applicable to the task", for a task
        that takes its sample clock from elsewhere (``generated`` False). A
        digital output that follows the analog output's clock has no sample
        clock of its own on boards without a digital timing engine (M series),
        so there is no maximum to report; the clock it follows was verified
        where it is made. Refusing on it refused every scan with a digital
        line on such a board (seen at a rig, 2026-11-30)."""
        rate = float(rate_hz)
        try:
            limit = float(task.timing.samp_clk_max_rate)
        except Exception as error:
            notApplicable = (getattr(error, 'error_code', None) == _DAQMX_PROPERTY_NOT_APPLICABLE
                             and not generated)
            if mandatory and not notApplicable:
                raise NidaqManagerError(
                    f'Cannot verify the {what} task: the driver did not report its maximum '
                    f'sample clock rate ({error}).') from error
            # Said once per task kind, in one line: an X-series board never
            # reports it for a counter input (status -200452), and the driver's
            # multi-line text, every scan, read like a failure at the rig
            # (2026-10-19).
            noted = self.__dict__.setdefault('_unreportedClockLimits', set())
            if what not in noted:
                noted.add(what)
                code = getattr(error, 'error_code', None)
                if what.startswith('counter input'):
                    explanation = ('normal for a counter input on an X-series board); its '
                                   'clock, the detectors\' timer, is verified instead.')
                else:
                    explanation = ('it has no sample clock of its own on this board); the '
                                   'clock it follows is verified where it is made.')
                self.__logger.info(
                    f'The {what} task has no maximum sample rate from the driver '
                    f'({"status " + str(code) if code is not None else type(error).__name__}, '
                    + explanation)
            limit = None
        if limit is not None and rate > limit * (1 + GRID_RELATIVE_ERROR):
            raise NidaqManagerError(
                f'The {what} task cannot run at {rate:g} Hz: the driver reports {limit:g} Hz '
                'as its maximum for these channels. Lower scan.sampleRate or '
                'nidaq.detectionRateHz.')
        if not generated:
            return
        try:
            configured = float(task.timing.samp_clk_rate)
        except Exception as error:
            raise NidaqManagerError(
                f'Cannot verify the {what} task: the driver did not report the sample clock '
                f'rate it configured ({error}).') from error
        if abs(configured - rate) > GRID_RELATIVE_ERROR * max(1.0, rate):
            raise NidaqManagerError(
                f'The {what} task runs at {configured:g} Hz, not the {rate:g} Hz '
                'scan.sampleRate asks for: the board plays rates its 100 MHz timebase divides '
                'exactly, within its maximum. Choose such a rate.')

    def _verifyTimerClock(self, task, rate_hz):
        """The detectors' timer as the driver made it (review 2026-10-16):
        its counter timebase must divide the rate exactly, the pulse
        frequency read back must be the rate, and its first pulse must come
        less than one timer period after the scan starts, so timer sample
        *j* is the *j*-th timer period after the waveform's start. Returns
        ``{'rate_hz', 'initial_delay_s', 'timebase_hz'}`` for the scan info;
        a value the driver does not report refuses the scan."""
        rate = float(rate_hz)
        try:
            if _TASK_COMMIT is not None:
                task.control(_TASK_COMMIT)
            channel = task.co_channels[0]
            timebase = float(channel.co_ctr_timebase_rate)
            realized = float(channel.co_pulse_freq)
            delay = float(channel.co_pulse_freq_initial_delay)
        except Exception as error:
            raise NidaqManagerError(
                f'Cannot verify the detectors\' timer: the driver did not report its '
                f'timebase, frequency or first-pulse delay ({error}).') from error
        ticks = timebase / rate
        if abs(ticks - round(ticks)) > GRID_RELATIVE_ERROR * max(1.0, ticks) or round(ticks) < 2:
            low, high = max(2, math.ceil(ticks)), max(2, math.floor(ticks))
            raise NidaqManagerError(
                f'nidaq.detectionRateHz {rate:g} Hz is not a whole division of the timer\'s '
                f'{timebase:g} Hz timebase; the nearest rates it makes are {timebase / low:g} '
                f'and {timebase / high:g} Hz.')
        if abs(realized - rate) > GRID_RELATIVE_ERROR * max(1.0, rate):
            raise NidaqManagerError(
                f'The detectors\' timer runs at {realized:g} Hz, not the {rate:g} Hz '
                'nidaq.detectionRateHz asks for.')
        if not 0 <= delay < 1.0 / rate:
            raise NidaqManagerError(
                f'The detectors\' timer starts {delay:g} s after the scan, a whole timer '
                'period or more: every detector bin would be at least a sample late.')
        return {'rate_hz': realized, 'initial_delay_s': delay, 'timebase_hz': timebase}

    def getTimerClockTerminal(self):
        """Terminal the timer counter's pulse train appears on, or None.

        The point detectors sample on this clock. They used to name it
        themselves as a literal ``ctr2InternalOutput`` while the setup file
        chose which counter generates it, so a rig whose timer is any other
        counter clocked its detectors from a terminal nothing drives -- and
        with ``timerCounterChannel`` unset, the shipped default, no pulse
        train existed at all while the detectors still waited for one.
        """
        channel = self.__timerCounterChannel
        if not channel:
            return None
        match = re.fullmatch(r'/?([^/]+)/ctr(\d+)', str(channel), re.IGNORECASE)
        if match is None:
            raise NidaqManagerError(
                f'nidaq.timerCounterChannel must name a counter such as '
                f'"Dev1/ctr2", not {channel!r}'
            )
        return f'/{match.group(1)}/Ctr{match.group(2)}InternalOutput'

    @property
    def timerRateHz(self):
        """Rate of the timer counter's pulse train, in hertz
        (``nidaq.detectionRateHz``; 1 MHz when not declared)."""
        return float(self._timerRateHz)

    def reportScanBuildFailure(self, source, error=None):
        """Record a detector preparation/start failure in the active scan.

        Qt does not propagate exceptions raised by signal slots back through
        ``emit`` reliably (some bindings terminate the process instead).
        Detector slots therefore catch their own exceptions and report them
        here.  ``runScan`` observes the report before advancing to the next
        transaction stage and performs the single shared rollback.
        """
        if error is None:
            error = source
            source = type(error).__name__
        with self._scanStateLock:
            if not self._scanTransactionActive:
                self.__logger.error(
                    'Scan failure reported outside an active build by %s: %s',
                    source, error,
                )
                return False
            if self._scanBuildFailure is None:
                self._scanBuildFailure = (str(source), error)
        return True

    def _raiseIfScanBuildFailed(self):
        failure = self._scanBuildFailure
        if failure is None:
            return
        source, error = failure
        failureError = NidaqManagerError(
            f'Scan preparation failed in {source}: {error}'
        )
        if isinstance(error, BaseException):
            raise failureError from error
        raise failureError

    def _refuseStuckTask(self, taskName):
        """Refuse a new task of a name whose earlier task is still stuck in
        the driver (caller holds ``_scanStateLock``)."""
        stuck = self.__dict__.get('_abandonedTeardowns', {}).get(taskName)
        if stuck is not None:
            raise NidaqManagerError(
                f'NI-DAQ task "{taskName}" of an earlier run is still stuck in '
                'the driver (its stop has not returned for '
                f'{time.monotonic() - stuck["startedAt"]:.0f} s). It is used '
                'again as soon as the driver lets go of it; if it never does, '
                'restart ImSwitch.')

    def _teardownWorkerFor(self, taskName):
        """The long-lived teardown worker of ``taskName``, started on first
        use. Started when the task is registered (on arming), so the end of
        a run starts no thread."""
        with self._scanStateLock:
            workers = self.__dict__.setdefault('_teardownWorkers', {})
            worker = workers.get(taskName)
            if worker is None or not worker.isAlive():
                worker = _TaskTeardownWorker(taskName)
                workers[taskName] = worker
            return worker

    def _prepareTeardownWorker(self, taskName):
        try:
            self._teardownWorkerFor(taskName)
        except Exception:
            # Retried by stopTask, which reports a failure to start it.
            self.__logger.warning(
                'Could not start the teardown worker of NI-DAQ task "%s" yet',
                taskName, exc_info=True)

    def _registerScanTask(self, taskName, task, waiter, generation):
        self._prepareTeardownWorker(taskName)
        with self._getFinalizeLock():
            self._assertResourceCreationAllowed()
            with self._scanStateLock:
                self._refuseStuckTask(taskName)
                if (
                    taskName in self.tasks
                    or taskName in self.__dict__.get(
                        '_taskTeardownOperations', {}
                    )
                ):
                    raise NidaqManagerError(
                        f'NI-DAQ task "{taskName}" is already registered'
                    )
                self.tasks[taskName] = task
                self._taskGenerations[taskName] = generation
                if waiter is not None:
                    self._taskWaiters[taskName] = waiter

    def _taskWaiterSnapshot(self):
        """Return every known task waiter once, preserving a useful label."""
        state = object.__getattribute__(self, '__dict__')
        waiters = []
        seen = set()
        for attrName in ('timerTaskWaiter', 'doTaskWaiter', 'aoTaskWaiter'):
            waiter = state.get(attrName)
            if waiter is None or id(waiter) in seen:
                continue
            seen.add(id(waiter))
            waiters.append((attrName, waiter))
        for taskName, waiter in tuple(
            state.get('_taskWaiters', {}).items()
        ):
            if waiter is None or id(waiter) in seen:
                continue
            seen.add(id(waiter))
            waiters.append((f'{taskName} task waiter', waiter))
        for taskName, operation in tuple(
            state.get('_taskTeardownOperations', {}).items()
        ):
            waiter = operation.get('taskWaiter')
            if waiter is None or id(waiter) in seen:
                continue
            seen.add(id(waiter))
            waiters.append((f'{taskName} teardown waiter', waiter))
        return waiters

    def _runTaskTeardown(self, taskName, operation):
        """Execute one native stop/close sequence outside the caller thread."""
        errors = []
        closeFailed = False
        task = operation['task']
        logger = self.__dict__.get('_NidaqManager__logger')
        # The task's waiter first: it waits on the task in short slices, and
        # once released it makes no further call on a task being closed.
        releaseTask = getattr(operation.get('taskWaiter'), 'releaseTask', None)
        if callable(releaseTask):
            try:
                if not releaseTask() and logger is not None:
                    logger.warning(
                        'The waiter of NI-DAQ task "%s" was still inside the '
                        'driver; stopping the task anyway', taskName)
            except Exception:
                if logger is not None:
                    logger.exception(
                        'Failed to release the waiter of NI-DAQ task "%s"',
                        taskName)
        try:
            task.stop()
        except Exception as error:
            errors.append(error)
            if logger is not None:
                logger.exception(
                    'Failed to stop NI-DAQ task "%s"', taskName
                )
        try:
            task.close()
        except Exception as error:
            errors.append(error)
            closeFailed = True
            if logger is not None:
                logger.exception(
                    'Failed to close NI-DAQ task "%s"', taskName
                )

        with self._scanStateLock:
            operation['errors'] = tuple(errors)
            operation['closeFailed'] = closeFailed
            abandoned = operation.get('abandoned', False)
            if closeFailed and taskName not in self.tasks and not abandoned:
                # Preserve the exact unresolved native handle.  A later
                # explicit retry is allowed only after this operation has
                # finished and been reaped.
                self.tasks[taskName] = task
                generation = operation.get('generation')
                if generation is not None:
                    self._taskGenerations[taskName] = generation
                taskWaiter = operation.get('taskWaiter')
                if taskWaiter is not None:
                    self._taskWaiters[taskName] = taskWaiter
            settle = (operation.get('async', False)
                      or operation.get('watched', False) or abandoned)
            if operation.get('async', False) and not abandoned:
                # Nobody waits for it: reaped here, so the registry says the
                # truth at once whether or not an event loop runs.
                operations = self.__dict__.get('_taskTeardownOperations', {})
                if operations.get(taskName) is operation:
                    operations.pop(taskName, None)
            operation['event'].set()
        if settle:
            try:
                self._sigTeardownSettled.emit(taskName, operation)
            except Exception:
                if logger is not None:
                    logger.exception(
                        'Could not report the end of NI-DAQ task "%s"', taskName)

    def _awaitTaskTeardown(
        self, taskName, operation, *, timeoutMs, strict
    ):
        """Wait for and reap one exact native teardown operation."""
        timeoutMs = max(0, int(timeoutMs))
        if operation.get('abandoned', False) and not operation['event'].is_set():
            # Set aside as stuck: waiting again would only stall the caller.
            timeoutMs = 0
        if not operation['event'].wait(timeoutMs / 1000):
            with self._scanStateLock:
                self.busy = True
                # Nobody waits for it from now on: when it ends, it is reaped
                # and the manager goes idle by itself (_onTeardownSettled).
                watch = not (operation['event'].is_set() or operation.get('async')
                             or operation.get('watched') or operation.get('abandoned'))
                if watch:
                    operation['watched'] = True
            if watch:
                self._watchTeardown(taskName, operation)
            message = (
                f'Timed out after {timeoutMs / 1000:.3f} s tearing down '
                f'NI-DAQ task "{taskName}"; the native operation remains '
                'serialized and the manager is fail-closed'
            )
            logger = self.__dict__.get('_NidaqManager__logger')
            if logger is not None:
                logger.error(message)
            if strict:
                raise NidaqManagerError(message)
            return False

        with self._scanStateLock:
            operations = self.__dict__.setdefault(
                '_taskTeardownOperations', {}
            )
            if operations.get(taskName) is operation:
                operations.pop(taskName, None)
            errors = tuple(operation.get('errors', ()))

        if errors:
            message = (
                f'Failed to tear down NI-DAQ task "{taskName}": '
                + '; '.join(
                    str(error) or type(error).__name__
                    for error in errors
                )
            )
            if strict:
                raise NidaqManagerError(message) from errors[0]
            return False
        return True

    def _waitForTaskTeardownOperations(
        self, operations, *, timeoutMs
    ):
        """Boundedly reap operations that were already active on entry."""
        success = True
        for taskName, operation in operations:
            if not self._awaitTaskTeardown(
                taskName,
                operation,
                timeoutMs=timeoutMs,
                strict=False,
            ):
                success = False
        return success

    def _joinThreadBounded(self, thread, timeoutMs, label):
        """Join one Qt-like thread without ever falling back to wait-forever."""
        timeoutMs = max(0, int(timeoutMs))
        try:
            if not thread.isRunning():
                # The thread is already stopped, so the abstraction's
                # no-argument wait is now safe and reaps its native resources.
                try:
                    joined = thread.wait()
                except TypeError:
                    # Test doubles and raw Qt threads may expose only the
                    # timeout overload; zero preserves the bounded contract.
                    joined = thread.wait(0)
                return joined is not False
        except Exception:
            # If thread state cannot be queried, still make one bounded wait.
            pass

        try:
            joined = thread.wait(timeoutMs)
        except TypeError:
            # ImSwitch's framework.Thread exposes wait() without Qt's timeout
            # overload. Poll it to the same deadline and only call wait() once
            # isRunning() proves that doing so cannot block forever.
            deadline = time.monotonic() + timeoutMs / 1000
            while True:
                try:
                    stillRunning = thread.isRunning()
                except Exception:
                    logger = object.__getattribute__(
                        self, '__dict__'
                    ).get('_NidaqManager__logger')
                    if logger is not None:
                        logger.exception(
                            'Failed to inspect NI-DAQ %s while joining', label
                        )
                    return False
                if not stillRunning:
                    try:
                        thread.wait()
                    except Exception:
                        logger = object.__getattribute__(
                            self, '__dict__'
                        ).get('_NidaqManager__logger')
                        if logger is not None:
                            logger.exception(
                                'Failed to reap stopped NI-DAQ %s', label
                            )
                        return False
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.01, remaining))
            joined = False
            stillRunning = True
        except Exception:
            logger = object.__getattribute__(
                self, '__dict__'
            ).get('_NidaqManager__logger')
            if logger is not None:
                logger.exception(
                    'Failed to join NI-DAQ %s with a timeout', label
                )
            return False
        else:
            try:
                stillRunning = thread.isRunning()
            except Exception:
                stillRunning = joined is False

        if joined is False or stillRunning:
            logger = object.__getattribute__(
                self, '__dict__'
            ).get('_NidaqManager__logger')
            if logger is not None:
                logger.error(
                    'Timed out after %.3f s waiting for NI-DAQ %s to stop',
                    timeoutMs / 1000,
                    label,
                )
            return False
        return True

    def _stopAndJoinTaskWaiters(
        self, waiters, *, timeoutMs, skipWaiter=None
    ):
        """Request waiter shutdown, then perform bounded joins."""
        state = object.__getattribute__(self, '__dict__')
        logger = state.get('_NidaqManager__logger')
        success = True
        unresolved = set()
        for label, waiter in waiters:
            try:
                waiter.running = False
            except Exception:
                pass
            try:
                waiter.quit()
            except Exception:
                success = False
                if logger is not None:
                    logger.exception('Failed to stop NI-DAQ %s', label)
            if waiter is skipWaiter:
                continue
            if not self._joinThreadBounded(waiter, timeoutMs, label):
                success = False
                unresolved.add(id(waiter))

        for attrName in ('timerTaskWaiter', 'doTaskWaiter', 'aoTaskWaiter'):
            current = state.get(attrName)
            if (
                id(current) not in unresolved
                and any(current is waiter for _, waiter in waiters)
            ):
                setattr(self, attrName, None)
        return success

    def _discardResolvedTaskState(self):
        """Drop generation/waiter state only for tasks that are really gone."""
        state = object.__getattribute__(self, '__dict__')
        remaining = set(state.get('tasks', {}))
        taskWaiters = state.get('_taskWaiters', {})
        taskGenerations = state.get('_taskGenerations', {})
        self._taskWaiters = {
            name: waiter for name, waiter in taskWaiters.items()
            if name in remaining
        }
        self._taskGenerations = {
            name: generation
            for name, generation in taskGenerations.items()
            if name in remaining
        }
        for attrName in ('timerTask', 'doTask', 'aoTask'):
            taskName = attrName[:-4].lower()
            if taskName not in remaining and attrName in state:
                setattr(self, attrName, None)

    def _outputChannelsFree(self):
        """Which of the run's outputs are free for a rest write: its output
        task is neither registered nor still in a native teardown."""
        with self._scanStateLock:
            operations = self.__dict__.get('_taskTeardownOperations', {})
            tasks = self.__dict__.get('tasks', {})

            def free(name):
                return name not in tasks and name not in operations
            return {'digital': free('do'), 'analog': free('ao')}

    def _cleanupScanResources(
        self, *, skipWaiter=None,
        waiterTimeoutMs=_TASK_WAITER_JOIN_TIMEOUT_MS, rest=None
    ):
        """Best-effort rollback for every resource a scan may have acquired.

        The output tasks are torn down first, then ``rest(free)`` -- the rest
        write -- is called with :meth:`_outputChannelsFree`, before anything
        else is torn down: what the detectors' input tasks and the timer do
        afterwards (a read in flight, a close that fails or does not return)
        can no longer keep a laser line where the run left it. The timer goes
        last, so a detector read in flight still gets its samples and returns.
        """
        # Completion callbacks can run while a stopped task/waiter unwinds.
        # Mark the transaction terminal before touching those resources so a
        # stale callback cannot emit sigScanDone during rollback.
        with self._scanStateLock:
            self.signalSent = True
            taskNames = tuple(self.tasks)
            pendingAtEntry = tuple(
                self.__dict__.get(
                    '_taskTeardownOperations', {}
                ).items()
            )
        outputs = [name for name in _OUTPUT_TASK_NAMES if name in taskNames]
        others = ([name for name in taskNames
                   if name not in _OUTPUT_TASK_NAMES
                   and name != _DETECTOR_CLOCK_TASK_NAME]
                  + [name for name in taskNames if name == _DETECTOR_CLOCK_TASK_NAME])

        success = True
        for taskName in outputs:
            if not self.stopTask(
                taskName,
                teardownTimeoutMs=waiterTimeoutMs,
            ):
                success = False
        if rest is not None:
            try:
                rest(self._outputChannelsFree())
            except Exception:
                self.__logger.error(
                    'The run\'s outputs could not be put to rest: a laser may '
                    'still be on.', exc_info=True)
        for taskName in others:
            if not self.stopTask(
                taskName,
                teardownTimeoutMs=waiterTimeoutMs,
            ):
                success = False
        if pendingAtEntry and not self._waitForTaskTeardownOperations(
            pendingAtEntry,
            timeoutMs=waiterTimeoutMs,
        ):
            success = False

        scanSimulator = self.__scanSimulator
        if scanSimulator is not None:
            simulatorWorker = getattr(scanSimulator, '_worker', None)
            try:
                scanSimulator.stop(wait=False)
            except Exception:
                success = False
                self.__logger.exception(
                    'Failed to stop simulated scan during rollback'
                )
            if simulatorWorker is not None:
                success = (
                    self._joinThreadBounded(
                        simulatorWorker,
                        waiterTimeoutMs,
                        'scan simulator',
                    )
                    and success
                )

        success = (
            self._stopAndJoinTaskWaiters(
                self._taskWaiterSnapshot(),
                timeoutMs=waiterTimeoutMs,
                skipWaiter=skipWaiter,
            )
            and success
        )
        with self._scanStateLock:
            self._discardResolvedTaskState()
            return (
                success
                and not bool(self.tasks)
                and not bool(
                    self.__dict__.get(
                        '_taskTeardownOperations', {}
                    )
                )
            )

    @staticmethod
    def resolveScanTTLDevices(signalDic):
        """Devices the scan programs a TTL sequence for.

        This — not the NI-DAQ AO/DO task device list — is the authority for
        which devices the scan gates, and it is exactly what the user selects
        in the scan widget's TTL device rows.

        The distinction matters because the two are not the same set. The
        AO/DO list only contains devices owning an NI-DAQ analog channel or
        digital line, so a laser gated some other way is invisible to it: an
        AOTF-driven laser (``digitalLine``/``analogChannel`` both None) is TTL
        programmed by the scan yet never appears there. Deciding participation
        from the AO/DO list left those lasers un-greyed and, worse, never
        handed over to external control, so they only emitted if the user
        happened to have switched them on by hand.

        Published before ``runScan`` claims the DAQ: once the manager is busy
        every one-shot output is refused, and ``sigScanBuilt`` already fires
        inside that window.
        """
        ttlDic = (signalDic or {}).get('TTLCycleSignalsDict', {}) or {}
        return list(ttlDic.keys())

    def _markBusyHolder(self, holder):
        """Remember what claimed the DAQ (caller holds ``_scanStateLock``)."""
        self._busyHolder = holder
        self._busySince = time.monotonic()

    def describeBusy(self):
        """Say what holds the DAQ, for a refusal's message and the log."""
        with self._scanStateLock:
            holder = self.__dict__.get('_busyHolder') or 'an unknown operation'
            since = self.__dict__.get('_busySince')
            age = (
                f' for {time.monotonic() - since:.1f} s'
                if since is not None else ''
            )
            tasks = sorted(self.__dict__.get('tasks', {}))
            pending = sorted(self.__dict__.get('_taskTeardownOperations', {}))
            if self.__dict__.get('_shutdownRequested', False):
                state = 'shutting down'
            elif self.__dict__.get('_scanTransactionActive', False):
                state = 'arming'
            elif self.__dict__.get('_stopInFlight', False):
                state = 'stopping'
            elif self.__dict__.get('signalSent') and (tasks or pending):
                state = 'finished but its tasks are not closed'
            else:
                state = 'running'
            text = f'{holder} ({state}{age}'
            if tasks:
                text += f'; open tasks: {", ".join(tasks)}'
            if pending:
                text += f'; native teardown unresolved: {", ".join(pending)}'
            stuck = sorted(self.__dict__.get('_abandonedTeardowns', {}))
            if stuck:
                text += f'; stuck in the driver: {", ".join(stuck)}'
            return text + ')'

    def resetDaq(self):
        """Operator recovery ("Reset NI-DAQ"): end whatever runs, close every
        registered task, put the outputs to rest, and report the truth.

        Returns ``(idle, message)``. Idle is claimed only when no native task
        is registered or still in a driver call; a close that fails or does
        not return leaves the manager busy and says which task.
        """
        with self._scanStateLock:
            if self._shutdownRequested:
                return False, 'The NI-DAQ manager is shutting down.'
            if self._oneShotActive > 0 or self._scanTransactionActive:
                return False, (
                    'The NI-DAQ is arming a scan or writing an output right '
                    f'now: {self.describeBusy()}. Try again in a moment.'
                )
            snapshot = {
                'digital': self.__dict__.get('_lastDigitalWrite') or ((), (), 0),
                'lines': list(self.__dict__.get('_lastDigitalLines') or ()),
                'analog': self.__dict__.get('_lastAnalogWrite') or ((), (), 0),
                'channels': list(self.__dict__.get('_lastAnalogChannels') or ()),
            }
            hadWork = bool(self.busy or self.tasks or self._taskTeardownOperations)
        self.__logger.warning('Reset NI-DAQ requested: %s',
                              self.describeBusy() if hadWork else 'idle')
        # A run in progress ends the way Stop ends it (its listeners hear
        # sigScanStopped/sigScanDone), tasks closed first.
        self.stopScan()
        idle = self._recoverStaleDaqState()
        with self._scanStateLock:
            idle = idle and not self.tasks and not self._taskTeardownOperations
            if not idle:
                return False, (
                    'NI-DAQ tasks are still open and could not be closed: '
                    f'{self.describeBusy()}. The driver did not release them; '
                    'restart ImSwitch if this persists.'
                )
        if hadWork:
            # Rest state of the last run's lines and lasers (positions are
            # unknown here, so scanners are left where they are).
            stop = {'found': {}, 'left': {}, 'held': {}, 'errors': []}
            self._writeStoppedOutputs(
                snapshot['digital'], snapshot['lines'], snapshot['analog'],
                snapshot['channels'], {}, stop)
            if stop['errors']:
                return True, ('NI-DAQ idle again, but ' + '; '.join(stop['errors']))
        return True, 'NI-DAQ reset: no task open, ready for the next scan.'

    def _recoverStaleDaqState(self):
        """Close what a finished or failed operation left registered.

        A task whose close failed or timed out, or a teardown that ended after
        its caller gave up waiting, keeps the manager busy fail-closed -- and
        nothing retried it, so one transient driver error refused every later
        scan and move until restart. Called where a new operation or a Stop
        meets that state. Never touches a scan in flight, a build, a stop in
        progress, a live one-shot or a shutdown, and never reports idle while
        a task is still open: busy is cleared only once the same bounded
        close that stop and rollback use has actually succeeded.
        Returns whether the manager is idle.
        """
        if '_scanStateLock' not in self.__dict__:
            return False  # a shell built without its hardware initializer
        with self._getFinalizeLock():
            with self._scanStateLock:
                if (
                    self._shutdownRequested
                    or self._scanTransactionActive
                    or self.__dict__.get('_stopInFlight', False)
                    or self._oneShotActive > 0
                ):
                    return False
                operations = self.__dict__.get('_taskTeardownOperations', {})
                if not (self.busy or self.tasks or operations):
                    return True
                simulator = self.__scanSimulator
                scanGenerations = [
                    self._taskGenerations.get(name) for name in self.tasks
                ] + [op.get('generation') for op in operations.values()]
                scanTasks = any(
                    not isinstance(generation, tuple)
                    for generation in scanGenerations
                )
                if not self.signalSent and (
                    scanTasks
                    or (simulator is not None and simulator.isActive)
                ):
                    return False
                if any(not op['event'].is_set()
                       for op in operations.values()):
                    return False
                leftover = sorted(set(self.tasks) | set(operations))
            self.__logger.warning(
                'NI-DAQ manager is busy with nothing running (left over: '
                '%s); closing it.', ', '.join(leftover) or 'no task',
            )
            cleaned = self._cleanupScanResources()
            with self._scanStateLock:
                if (
                    cleaned
                    and not self._shutdownRequested
                    and not self._scanTransactionActive
                    and self._oneShotActive == 0
                    and not self.tasks
                    and not self.__dict__.get('_taskTeardownOperations', {})
                ):
                    self.busy = False
                    self.__logger.warning('NI-DAQ manager is idle again.')
                    return True
            self.__logger.error(
                'NI-DAQ manager could not close its left-over tasks; it stays '
                'busy.'
            )
            return False

    def _reserveOneShotTask(self, taskName, createTask, *, whileBusy=False):
        """Create and register one short output task before native I/O.

        Resource creation is serialized with ``finalize`` only until the exact
        task is visible in the registry. Native write/wait calls happen after
        this method releases the lifecycle lock, so shutdown can close the task
        to unblock a wedged caller.

        ``whileBusy``: the rest write of a run that is still being torn down
        (stop, failure): the manager is busy with that very run, which the
        write is part of, so busy does not refuse it, nor does a teardown of
        that run's other tasks still in the driver.
        """
        with self._getFinalizeLock():
            self._assertResourceCreationAllowed(restWrite=whileBusy)
            with self._scanStateLock:
                if self.busy and not whileBusy:
                    holder = self.describeBusy()
                    self.__logger.warning(
                        'NI-DAQ task "%s" refused: busy with %s',
                        taskName, holder)
                    raise ScanBusyError(
                        f'Cannot start NI-DAQ task "{taskName}": the manager '
                        f'is busy with another DAQ operation: {holder}'
                    )
                if (
                    taskName in self.tasks
                    or taskName in self.__dict__.get(
                        '_taskTeardownOperations', {}
                    )
                ):
                    self.busy = True
                    raise NidaqManagerError(
                        f'NI-DAQ task "{taskName}" is already registered'
                    )
                self.busy = True
                if not whileBusy:
                    self._markBusyHolder(f'one-shot "{taskName}"')
                self._oneShotActive += 1
                self._oneShotGeneration = (
                    getattr(self, '_oneShotGeneration', 0) + 1
                )
                generation = ('one-shot', self._oneShotGeneration)

            try:
                task = createTask()
            except BaseException:
                with self._scanStateLock:
                    self._oneShotActive -= 1
                    if not self._shutdownRequested and not whileBusy:
                        self.busy = False
                raise

            if task is not None:
                with self._scanStateLock:
                    self.tasks[taskName] = task
                    self._taskGenerations[taskName] = generation
            return task, generation

    def _finishOneShotTaskState(self, taskName, generation, *, keepBusy=False):
        """Release coarse busy state only after this exact task is gone
        (``keepBusy``: never -- the caller's teardown still owns it)."""
        with self._scanStateLock:
            # This caller is done with the DAQ; whatever it leaves registered
            # below is residue that _recoverStaleDaqState may retry closing.
            self._oneShotActive = max(0, self._oneShotActive - 1)
            operation = self.__dict__.get(
                '_taskTeardownOperations', {}
            ).get(taskName)
            exactOutstanding = (
                self._taskGenerations.get(taskName) == generation
                or (
                    operation is not None
                    and operation.get('generation') == generation
                )
            )
            if exactOutstanding:
                self.busy = True
            elif (
                not keepBusy
                and not self._shutdownRequested
                and not self._scanTransactionActive
                and not self.tasks
                and not self.__dict__.get(
                    '_taskTeardownOperations', {}
                )
            ):
                self.busy = False

    def _runOneShotOutput(self, taskName, createTask, signal,
                          waitTimeoutS=_ONE_SHOT_WAIT_TIMEOUT_S, *, whileBusy=False):
        """Write one finite output and close it through bounded teardown
        (``whileBusy``: see :meth:`_reserveOneShotTask`)."""
        task, generation = self._reserveOneShotTask(
            taskName, createTask, whileBusy=whileBusy)
        if task is None:
            # Simulation creates no native task, but follows the same busy-state
            # transition as hardware.
            self._finishOneShotTaskState(taskName, generation, keepBusy=whileBusy)
            return

        operationError = None
        teardownError = None
        try:
            task.write(signal, auto_start=True)
            task.wait_until_done(timeout=waitTimeoutS)
        except BaseException as error:
            operationError = error
        finally:
            try:
                stopped = self.stopTask(
                    taskName, generation, strict=True
                )
                if not stopped:
                    with self._scanStateLock:
                        operations = self.__dict__.get(
                            '_taskTeardownOperations', {}
                        )
                        conflictingLifecycle = (
                            taskName in self.tasks
                            or taskName in operations
                        )
                    if conflictingLifecycle:
                        raise NidaqManagerError(
                            f'NI-DAQ task "{taskName}" changed lifecycle '
                            'before its exact teardown completed'
                        )
                    # A concurrent finalize may already have reaped this exact
                    # task. Absence from both registries proves there is no
                    # remaining native identity for this caller to close.
            except BaseException as error:
                teardownError = error
            finally:
                self._finishOneShotTaskState(
                    taskName, generation, keepBusy=whileBusy)

        if teardownError is not None:
            if operationError is not None:
                raise teardownError from operationError
            raise teardownError
        if operationError is not None:
            raise operationError

    def setDigital(self, target, enable, *, raise_on_error=False):
        """Set one digital line through a registered finite output task.

        Returns ``True`` on success and ``False`` when a DAQ error is handled
        locally. With ``raise_on_error=True`` the original DAQ error is raised.
        """
        with self._getFinalizeLock():
            self._recoverStaleDaqState()
            self._assertResourceCreationAllowed()
            device = self.__setupInfo.getDevice(target)
            line = device.getDigitalLine()
        if line is None:
            raise NidaqManagerError('Target has no digital output assigned to it')
        # Logical on/off to the line's level (ttlActiveLevel).
        enable = _ttl_level(device, enable)

        if not self.__simulating and not self.__backendAvailable:
            error = NidaqBackendUnavailableError(
                self._backendUnavailableMessage(
                    f'write digital output for {target}'
                )
            )
            self._warnRuntimeErrorOnce(
                ('setDigital', target, 'backend-unavailable'), str(error)
            )
            if raise_on_error:
                raise error
            return False

        acquisitionTypeFinite = nidaqmx.constants.AcquisitionType.FINITE
        tasklen = _ONE_SHOT_DIGITAL_SAMPLES
        try:
            self._runOneShotOutput(
                'setDigitalTask',
                lambda: self.__createLineDOTask(
                    'setDigitalTask',
                    line,
                    acquisitionTypeFinite,
                    SCAN_CLOCK_TERMINAL,
                    SCAN_CLOCK_RATE_HZ,
                    tasklen,
                    False,
                ),
                enable * np.ones(tasklen, dtype=bool),
            )
            return True
        except (
            nidaqmx._lib.DaqNotFoundError,
            nidaqmx._lib.DaqFunctionNotSupportedError,
            nidaqmx.DaqError,
        ) as error:
            self._warnRuntimeErrorOnce(
                ('setDigital', target, type(error).__name__, str(error)),
                f'NI-DAQ digital write failed for {target}: {error}',
            )
            if raise_on_error:
                raise
            return False

    @property
    def isSimulating(self) -> bool:
        """Whether this NI-DAQ manager is running without real hardware."""
        return self.__simulating

    def setAnalog(self, target, voltage, min_val=-1, max_val=1, *, raise_on_error=False):
        """Set one analog channel through a registered finite output task.

        Returns ``True`` on success and ``False`` when a DAQ error is handled
        locally. With ``raise_on_error=True`` the original DAQ error is raised.
        """
        with self._getFinalizeLock():
            self._recoverStaleDaqState()
            self._assertResourceCreationAllowed()
            channel = self.__setupInfo.getDevice(target).getAnalogChannel()
        if channel is None:
            raise NidaqManagerError('Target has no analog output assigned to it')

        if not self.__simulating and not self.__backendAvailable:
            error = NidaqBackendUnavailableError(
                self._backendUnavailableMessage(
                    f'write analog output for {target}'
                )
            )
            self._warnRuntimeErrorOnce(
                ('setAnalog', target, 'backend-unavailable'), str(error)
            )
            if raise_on_error:
                raise error
            return False

        acquisitionTypeFinite = nidaqmx.constants.AcquisitionType.FINITE
        tasklen = _ONE_SHOT_ANALOG_SAMPLES
        try:
            self._runOneShotOutput(
                'setAnalogTask',
                lambda: self.__createChanAOTask(
                    'setAnalogTask',
                    channel,
                    acquisitionTypeFinite,
                    SCAN_CLOCK_TERMINAL,
                    SCAN_CLOCK_RATE_HZ,
                    min_val,
                    max_val,
                    tasklen,
                    False,
                ),
                voltage * np.ones(tasklen, dtype=float),
            )
            return True
        except (
            nidaqmx._lib.DaqNotFoundError,
            nidaqmx._lib.DaqFunctionNotSupportedError,
            nidaqmx.DaqError,
        ) as error:
            self._warnRuntimeErrorOnce(
                ('setAnalog', target, type(error).__name__, str(error)),
                f'NI-DAQ analog write failed for {target}: {error}',
            )
            if raise_on_error:
                raise
            return False

    def runScan(self, signalDic, scanInfoDict):
        # Serialize the complete arm transaction with finalize().  Taking only
        # a task-registry snapshot in finalize is insufficient: a concurrent
        # scan could otherwise register hardware immediately after that
        # snapshot and leave a "finalized" manager owning a live task.
        with self._getFinalizeLock():
            # A busy flag with nothing running behind it is a failed close,
            # not a scan: retry it before refusing this start.
            self._recoverStaleDaqState()
            self._assertResourceCreationAllowed()
            return self._runScanUnlocked(signalDic, scanInfoDict)

    def _runScanUnlocked(self, signalDic, scanInfoDict):
        """ Function assuming that the user wants to run a full scan with a stage
        controlled by analog voltage outputs and a cycle of TTL pulses continuously
        running.

        Raises ScanBusyError if a scan (or another DAQ operation) is already in
        flight. This used to be a silent no-op, which left the caller believing
        it had armed a scan that never started: no sigScanBuilt, no
        sigScanBuildFailed and no sigScanDone would ever follow, so the scan
        controller stayed `isRunning` with its button latched, and — once
        acquisition leases exist — its SCAN lease and lifecycle token would
        never be resolved. Refusal must be observable.
        """
        # A few lightweight integrations construct the manager without its
        # hardware initializer. Production instances always have this lock,
        # but preserving the observable busy-refusal contract costs nothing.
        if not hasattr(self, '_scanStateLock'):
            self._scanStateLock = threading.RLock()
        #self._logger.debug('nidaq runscan function called')
        #self._logger.debug(f'busy: {self.busy}')
        with self._scanStateLock:
            if getattr(self, '_shutdownRequested', False):
                raise NidaqManagerError(
                    'Cannot start scan: the NI-DAQ manager is shutting down'
                )
            if self.busy:
                holder = self.describeBusy()
                logger = self.__dict__.get('_NidaqManager__logger')
                if logger is not None:
                    logger.warning('Scan start refused: busy with %s', holder)
                raise ScanBusyError(
                    'Cannot start scan: the NI-DAQ manager is busy with another '
                    f'scan or DAQ operation: {holder}'
                )
            # Preserve the pre-existing refusal contract before consulting the
            # hardware backend. A scan that is already busy must report BUSY,
            # even on a host without nidaqmx, and no arm state is entered here.
            self._requireHardwareBackend('start NI-DAQ scan')
            self._scanGeneration += 1
            scanGeneration = self._scanGeneration
            self.busy = True
            self._markBusyHolder(f'scan #{scanGeneration}')
            self.signalSent = False
            self._runStopped = False
            self._scanTransactionActive = True
            self._scanBuildFailure = None
            self._scanBuildFailureEmitted = False
            self._taskWaiters.clear()
            self._taskGenerations.clear()
        self.aoTaskWaiter = None
        self.doTaskWaiter = None
        self.timerTaskWaiter = None
        # Set once this run's output plan is recorded: only then can a failed
        # arm have driven an output, and only then is the plan this run's.
        outputsPlanned = False
        try:
            if self.tasks:
                raise NidaqManagerError(
                    'Cannot start scan with stale NI-DAQ tasks still registered'
                )

            stageDic = signalDic['scanSignalsDict']
            ttlDic = signalDic['TTLCycleSignalsDict']

            AOTargetChanPairs = self.__makeSortedTargets('getAnalogChannel')
            AOdevices = []
            AOsignals = []
            AOchannels = []

            for device, channel in AOTargetChanPairs:
                if device not in stageDic:
                    continue
                AOdevices.append(device)
                AOsignals.append(stageDic[device])
                AOchannels.append(channel)

            DOTargetChanPairs = self.__makeSortedTargets('getDigitalLine')
            DOdevices, DOsignals, DOlines = scan_digital_outputs(
                ttlDic, DOTargetChanPairs, self.__setupInfo.getDevice
            )
                
            # check if line and frame clock should be outputted, if so add to DO lists
            if self.__setupInfo.scan.lineClockLine:
                DOdevices.append('LineClock')
                DOsignals.append(ttlDic['line_clock'])
                DOlines.append(self.__setupInfo.scan.lineClockLine)
            if self.__setupInfo.scan.frameStartClockLine:
                DOdevices.append('FrameStartClock')
                DOsignals.append(ttlDic['frame_start_clock'])
                DOlines.append(self.__setupInfo.scan.frameStartClockLine)
            if self.__setupInfo.scan.frameEndClockLine:
                DOdevices.append('FrameEndClock')
                DOsignals.append(ttlDic['frame_end_clock'])
                DOlines.append(self.__setupInfo.scan.frameEndClockLine)

            # The digital lines follow the beam: delayed by the galvo's lag
            # (the contract's phase delay), as the detectors' readout is --
            # in whole scan-clock samples, the detectors in whole timer
            # samples; what each realizes and the residual between them are
            # recorded (review 2026-10-16).
            lagShift = lag_samples(scanInfoDict, self._scanRateHz)
            scanInfoDict['lag'] = lag_report(scanInfoDict.get('phase_delay', 0),
                                             self._scanRateHz, self._timerRateHz)
            if lagShift and DOsignals:
                DOsignals = delayed_lines(DOsignals, lagShift,
                                          idle_levels(DOdevices, self.__setupInfo.getDevice),
                                          names=DOdevices)
                self.__logger.debug(
                    f'Digital lines delayed by {lagShift} samples '
                    f'({scanInfoDict.get("phase_delay")} µs phase delay) so gating follows '
                    'the beam.')
            self._lastDigitalWrite = (list(DOdevices), [np.asarray(s) for s in DOsignals],
                                      lagShift)
            self._lastDigitalLines = list(DOlines)
            # A laser's analog power follows the beam as its gate does: the
            # per-line-step power is built on command time and masked by the
            # gate, so it is delayed by the same whole samples. Delaying only
            # the gate left it open for the lag at every line's end with the
            # power already back at its off level (review 2026-10-16). The
            # scanners' waveforms are the command and are not delayed.
            lasers = getattr(self.__setupInfo, 'lasers', None) or {}
            powered = [i for i, device in enumerate(AOdevices) if device in lasers]
            if lagShift and powered:
                AOsignals = list(AOsignals)
                delayedPower = delayed_lines(
                    [np.asarray(AOsignals[i], dtype=float) for i in powered], lagShift,
                    # the level each power waveform starts the scan at -- its off
                    [float(np.asarray(AOsignals[i]).reshape(-1)[0]) if np.size(AOsignals[i])
                     else 0.0 for i in powered],
                    names=[AOdevices[i] for i in powered])
                for i, signal in zip(powered, delayedPower):
                    AOsignals[i] = signal
            self._lastAnalogWrite = (list(AOdevices), [np.asarray(s) for s in AOsignals],
                                     lagShift)
            self._lastAnalogChannels = list(AOchannels)
            outputsPlanned = True

            hasOutputSignals = len(AOsignals) > 0 or len(DOsignals) > 0
            if not hasOutputSignals and not self.__simulating:
                raise NidaqManagerError('No signals to send')

            nLinesteps = max(
                1, int(scanInfoDict.get('n_linesteps', 1))
            )
            if nLinesteps > 1:
                aoLengths = {
                    device: int(np.asarray(signal).size)
                    for device, signal in zip(AOdevices, AOsignals)
                }
                doLengths = {
                    device: int(np.asarray(signal).size)
                    for device, signal in zip(DOdevices, DOsignals)
                }
                outputSignal = (
                    AOsignals[0] if AOsignals else
                    (DOsignals[0] if DOsignals else [])
                )
                outputSamples = int(np.asarray(outputSignal).size)
                timerSamples = int(outputSamples * (self._timerRateHz / self._scanRateHz))
                scanTimeStep = float(
                    scanInfoDict.get('scan_time_step', 0) or 0
                )
                apdSamplesPerScanSample = (
                    max(1, int(round(self._timerRateHz * scanTimeStep)))
                    if scanTimeStep > 0 else None
                )
                apdFiniteSamples = (
                    int(scanInfoDict.get('scan_samples_total', 0))
                    * apdSamplesPerScanSample
                    if apdSamplesPerScanSample is not None else None
                )
                lineClock = np.asarray(
                    ttlDic.get('line_clock', []), dtype=bool
                ).reshape(-1)
                lineClockEdges = (
                    int(bool(lineClock[0]))
                    + int(np.count_nonzero(
                        lineClock[1:] & ~lineClock[:-1]
                    ))
                    if lineClock.size else None
                )
                mismatch = (
                    apdFiniteSamples is not None
                    and timerSamples != apdFiniteSamples
                )
                self.__logger.info(
                    "[LineStepDiag][Nidaq] S=%s img_dims=%s "
                    "scan_samples_total=%s output_samples=%s "
                    "timer_samples=%s APD_finite_samples=%s "
                    "line_clock_edges=%s AO_lengths=%s DO_lengths=%s "
                    "status=%s",
                    nLinesteps,
                    scanInfoDict.get('img_dims'),
                    scanInfoDict.get('scan_samples_total'),
                    outputSamples,
                    timerSamples,
                    apdFiniteSamples,
                    lineClockEdges,
                    aoLengths,
                    doLengths,
                    (
                        "MISMATCH: timer_samples!=APD_finite_samples"
                        if mismatch else "OK"
                    ),
                )

            if not self.__simulating:
                if self.__timerCounterChannel is not None:
                    self.timerTaskWaiter = WaitThread()
                    # create timer counter output task, to control the acquisition timing (1 MHz)
                    detSampsInScan = int(
                        len(AOsignals[0] if len(AOsignals) > 0 else DOsignals[0]) * (self._timerRateHz / self._scanRateHz)
                    )
                    #self.__logger.debug(f'Total detection samples in scan: {detSampsInScan}')
                    # Armed on the analog output's start whenever there is
                    # one, whatever nidaq.startTrigger says: the detectors
                    # are armed on it, and a free-running timer put their
                    # bins at a random phase within one timer period of the
                    # waveform -- a whole pixel at a 1 µs dwell on a 1 MHz
                    # timer (review 2026-10-16).
                    self.timerTask = self.__createChanCOTask(
                        'TimerTask', channel=self.__timerCounterChannel, rate=self._timerRateHz,
                        sampsInScan=detSampsInScan,
                        starttrig=bool(AOsignals) or self.__startTrigger,
                        reference_trigger='ao/StartTrigger'
                    )
                    self.timerTaskWaiter.connect(self.timerTask)
                    self.timerTaskWaiter.sigWaitDone.connect(
                        lambda waiter=self.timerTaskWaiter,
                               generation=scanGeneration:
                            self._taskWaiterDone(
                                'timer', waiter, generation, wait=False
                            )
                    )
                    self._registerScanTask(
                        'timer', self.timerTask, self.timerTaskWaiter,
                        scanGeneration,
                    )
                    # verified once registered: a refusal's rollback closes it
                    scanInfoDict['detector_clock'] = clock = self._verifyTimerClock(
                        self.timerTask, self._timerRateHz)
                    self.__logger.info(
                        f"Detector timer: {clock['rate_hz']:g} Hz from a "
                        f"{clock['timebase_hz']:g} Hz timebase, first pulse "
                        f"{clock['initial_delay_s']:g} s after the scan starts.")
                acquisitionTypeFinite = nidaqmx.constants.AcquisitionType.FINITE
                scanclock = self._scanClockSource()
                clockDO = self._scanClockSource(analogOutput=False)
                if len(AOsignals) > 0:
                    self.aoTaskWaiter = WaitThread()
                    scanSampsInScan = len(AOsignals[0])
                    self.__logger.debug(f'Total scan samples in scan: {scanSampsInScan}')
                    self.__logger.debug(f'Total scan time: {scanSampsInScan / self._scanRateHz} s')
                    self.aoTask = self.__createChanAOTask('ScanAOTask', AOchannels,
                                                          acquisitionTypeFinite, scanclock,
                                                          self._scanRateHz, min_val=-10, max_val=10,
                                                          sampsInScan=scanSampsInScan,
                                                          starttrig=False)
                    self._registerScanTask(
                        'ao', self.aoTask, self.aoTaskWaiter, scanGeneration
                    )
                    self._verifyTaskClock(self.aoTask, 'analog output', self._scanRateHz,
                                          generated=True)

                    # Important to squeeze the array, otherwise we might get
                    # an "invalid number of channels" error
                    self.aoTask.write(np.array(AOsignals).squeeze(), auto_start=False)
                    self.aoTaskWaiter.connect(self.aoTask)
                    self.aoTaskWaiter.sigWaitDone.connect(
                        lambda waiter=self.aoTaskWaiter,
                               generation=scanGeneration:
                            self._taskWaiterDone('ao', waiter, generation,
                                                 wait=False)
                    )
                    clockDO = r'ao/SampleClock'
                if len(DOsignals) > 0:
                    self.doTaskWaiter = WaitThread()
                    scanSampsInScan = len(DOsignals[0])
                    self.doTask = self.__createLineDOTask('ScanDOTask', DOlines,
                                                          acquisitionTypeFinite, clockDO,
                                                          self._scanRateHz, sampsInScan=scanSampsInScan,
                                                          starttrig=self.__startTrigger,
                                                          reference_trigger='ao/StartTrigger')
                    self._registerScanTask(
                        'do', self.doTask, self.doTaskWaiter, scanGeneration
                    )
                    # It makes its own clock only without analog output and on
                    # the onboard clock; else it follows the analog output's
                    # clock or the board's fixed timebase, and a board without
                    # a digital timing engine has no maximum to report for it.
                    self._verifyTaskClock(self.doTask, 'digital output', self._scanRateHz,
                                          generated=(not AOsignals and clockDO == ''))

                    # Important to squeeze the array, otherwise we might get
                    # an "invalid number of channels" error
                    self.doTask.write(np.array(DOsignals).squeeze(), auto_start=False)
                    self.doTaskWaiter.connect(self.doTask)
                    self.doTaskWaiter.sigWaitDone.connect(
                        lambda waiter=self.doTaskWaiter,
                               generation=scanGeneration:
                            self._taskWaiterDone('do', waiter, generation,
                                                 wait=False)
                    )

            self.sigScanBuilt.emit(scanInfoDict, signalDic, AOdevices + DOdevices)
            self._raiseIfScanBuildFailed()
            # A synchronously invoked slot may finalize the manager reentrantly
            # (the lifecycle lock is deliberately reentrant because detector
            # build slots create input tasks). Never continue arming after it.
            self._assertResourceCreationAllowed()

            if not self.__simulating:
                self._assertResourceCreationAllowed()
                if self.__timerCounterChannel is not None:
                    self.tasks['timer'].start()
                    self.timerTaskWaiter.start()
                if len(DOsignals) > 0:
                    self.tasks['do'].start()
                    self.doTaskWaiter.start()
                if len(AOsignals) > 0:
                    self.tasks['ao'].start()
                    self.aoTaskWaiter.start()

            self.sigScanStarted.emit()
            self._raiseIfScanBuildFailed()
            self._assertResourceCreationAllowed()

            if self.__simulating and self.__scanSimulator is not None:
                self._assertResourceCreationAllowed()
                self.__scanSimulator.start(signalDic, scanInfoDict)

            self._scanTransactionActive = False
            self.__logger.debug('Nidaq scan started!')
            if not self.__simulating and not self.tasks:
                self.scanDone()
        except BaseException:
            # BaseException too: whatever ends the arming, the rollback runs
            # and busy never outlives the transaction.
            self.__logger.error(traceback.format_exc())
            with self._scanStateLock:
                self._scanTransactionActive = False
                snapshot = self._outputSnapshot()
            cleanupSucceeded = self._cleanupScanResources(
                rest=self._failedRunRest(snapshot) if outputsPlanned else None)
            with self._scanStateLock:
                # A driver that refused to stop/close remains registered and
                # keeps the manager fail-closed. A waiter or simulator that
                # missed its bounded deadline does the same even after its
                # underlying task closed successfully.
                self.busy = not cleanupSucceeded
                emitFailure = not self._scanBuildFailureEmitted
                self._scanBuildFailureEmitted = True
            if emitFailure:
                self.sigScanBuildFailed.emit()
            # runScan is a synchronous arm API.  Its caller must not report
            # success or retain a coordinator token after this transaction has
            # already rolled back.
            raise

    def stopTask(
        self,
        taskName,
        generation=None,
        *,
        strict=False,
        teardownTimeoutMs=_TASK_DRIVER_TEARDOWN_TIMEOUT_MS,
        wait=True,
    ):
        """Stop and close one exact task generation.

        The task is detached before driver calls so synchronous completion
        callbacks cannot finish it twice. Native ``stop``/``close`` run in one
        daemon operation per task: the caller waits only to
        ``teardownTimeoutMs``, while the operation identity remains registered
        and prevents any concurrent retry or new arm. If close fails, the task
        is restored to the registry for an explicit later retry. A stop
        failure still propagates in strict mode, but a subsequent successful
        close proves that the native resource itself was released and must not
        be reinserted as an uncloseable zombie.

        ``strict=True`` propagates a :class:`NidaqManagerError`.  Input
        detectors use this contract so APD/PMT teardown can avoid an unbounded
        worker-thread join when closing the NI task did not unblock the read.

        The native calls run on the task name's long-lived teardown worker
        (:class:`_TaskTeardownWorker`), never on a thread started for them.
        ``wait=False`` returns at once (True: the teardown is under way); the
        run then completes, or fails, when it ends -- see
        :meth:`_onTeardownSettled` -- and a teardown that takes long is
        reported, and given up on only after ``_TEARDOWN_GIVE_UP_S``.
        """
        with self._scanStateLock:
            operations = self.__dict__.setdefault(
                '_taskTeardownOperations', {}
            )
            operation = operations.get(taskName)
            if operation is not None:
                expectedGeneration = operation.get('generation')
                if (
                    generation is not None
                    and expectedGeneration != generation
                ):
                    return False
                startOperation = False
            else:
                task = self.tasks.get(taskName)
                if task is None:
                    return False
                expectedGeneration = self._taskGenerations.get(taskName)
                if (
                    generation is not None
                    and expectedGeneration != generation
                ):
                    return False

                # Detach first: stop()/close() may synchronously trigger
                # another completion path, which must see this task as already
                # represented by the exact teardown operation.
                self.tasks.pop(taskName, None)
                self._taskGenerations.pop(taskName, None)
                taskWaiter = self._taskWaiters.pop(taskName, None)
                operation = {
                    'task': task,
                    'generation': expectedGeneration,
                    'taskWaiter': taskWaiter,
                    'event': threading.Event(),
                    'errors': (),
                    'closeFailed': False,
                    'startedAt': time.monotonic(),
                    'async': not wait,
                }
                operations[taskName] = operation
                startOperation = True

        if startOperation:
            try:
                self._teardownWorkerFor(taskName).submit(
                    lambda: self._runTaskTeardown(taskName, operation))
            except BaseException as error:
                # Thread creation can fail under resource pressure. Restore the
                # exact detached state atomically so this attempt reports a
                # failure and a later stop/finalize can start a fresh operation.
                with self._scanStateLock:
                    operations = self.__dict__.setdefault(
                        '_taskTeardownOperations', {}
                    )
                    if operations.get(taskName) is operation:
                        operations.pop(taskName, None)
                        if taskName not in self.tasks:
                            self.tasks[taskName] = operation['task']
                            self.busy = True
                            expectedGeneration = operation.get('generation')
                            if expectedGeneration is not None:
                                self._taskGenerations[
                                    taskName
                                ] = expectedGeneration
                            taskWaiter = operation.get('taskWaiter')
                            if taskWaiter is not None:
                                self._taskWaiters[taskName] = taskWaiter
                    operation['errors'] = (error,)
                    operation['closeFailed'] = True
                    operation['async'] = False
                    operation['event'].set()

        if not wait and not operation['event'].is_set():
            self._watchTeardown(taskName, operation)
            return True
        return self._awaitTaskTeardown(
            taskName,
            operation,
            timeoutMs=teardownTimeoutMs,
            strict=strict,
        )

    def _watchTeardown(self, taskName, operation):
        """Have this manager's thread time a teardown nobody waits for."""
        try:
            self._sigTeardownSubmitted.emit(taskName, operation)
        except Exception:
            logger = self.__dict__.get('_NidaqManager__logger')
            if logger is not None:
                logger.exception(
                    'Could not watch the teardown of NI-DAQ task "%s"', taskName)

    def _onTeardownSubmitted(self, taskName, operation):
        self._checkTeardownAt(_TEARDOWN_SLOW_S, self._onTeardownSlow, taskName, operation)

    def _checkTeardownAt(self, afterS, check, taskName, operation):
        """Run ``check`` on this manager's thread ``afterS`` after the
        teardown started (a single-shot timer: no thread)."""
        startedAt = operation.get('startedAt', time.monotonic())
        remainingMs = max(0, int((startedAt + afterS - time.monotonic()) * 1000))
        QtCore.QTimer.singleShot(remainingMs, lambda: check(taskName, operation))

    def teardownsPending(self):
        """``{taskName: seconds}`` of every teardown that is slow (pending
        past ``_TEARDOWN_SLOW_S``) or stuck (set aside), for a status line."""
        now = time.monotonic()
        with self._scanStateLock:
            operations = list(self.__dict__.get('_taskTeardownOperations', {}).items())
            operations += list(self.__dict__.get('_abandonedTeardowns', {}).items())
            return {name: now - op.get('startedAt', now) for name, op in operations
                    if op.get('slow') or op.get('abandoned')}

    def _onTeardownSlow(self, taskName, operation):
        """A teardown nobody waits for is still in the driver after
        ``_TEARDOWN_SLOW_S``: say so, and put the run's outputs to rest now
        rather than when it ends -- a laser gate must not wait for a
        detector's task."""
        with self._scanStateLock:
            if operation['event'].is_set() or operation.get('slow'):
                return
            operation['slow'] = True
            self._checkTeardownAt(_TEARDOWN_GIVE_UP_S, self._onTeardownGiveUp,
                                  taskName, operation)
            restNow = not (
                self._shutdownRequested or self._scanTransactionActive
                or self._oneShotActive > 0)
            snapshot = self._outputSnapshot()
        self.__logger.warning(
            'NI-DAQ task "%s" has not stopped after %.1f s (the driver call has '
            'not returned). Waiting for it off the GUI thread, up to %.0f s; '
            'the run completes when it does.', taskName,
            time.monotonic() - operation.get('startedAt', time.monotonic()),
            _TEARDOWN_GIVE_UP_S)
        if not restNow:
            return
        free = self._outputChannelsFree()
        if not (free['digital'] or free['analog']):
            return
        rest = self._failedRunRest(snapshot)

        def restOutputs():
            try:
                rest(free)
            except Exception:
                self.__logger.error('The run\'s outputs could not be put to '
                                    'rest: a laser may still be on.', exc_info=True)
        # Written by a worker too: the write waits on the driver, and this is
        # the GUI thread.
        try:
            self._teardownWorkerFor(_REST_WORKER_NAME).submit(restOutputs)
        except Exception:
            self.__logger.error('The run\'s outputs could not be put to rest: '
                                'a laser may still be on.', exc_info=True)

    def _onTeardownGiveUp(self, taskName, operation):
        """A teardown still in the driver after ``_TEARDOWN_GIVE_UP_S``: set
        its task aside as stuck, so the rest of the DAQ is usable, fail the
        run if it is still open, and tell the user. If the driver lets go of
        it later, :meth:`_onTeardownSettled` brings it back."""
        with self._scanStateLock:
            if operation['event'].is_set() or operation.get('abandoned'):
                return
            operations = self.__dict__.get('_taskTeardownOperations', {})
            if operations.get(taskName) is not operation:
                return
            operations.pop(taskName, None)
            operation['abandoned'] = True
            self.__dict__.setdefault('_abandonedTeardowns', {})[taskName] = operation
            scanOpen = (not self.signalSent
                        and operation.get('generation') == self._scanGeneration)
        message = (
            f'NI-DAQ task "{taskName}" did not stop: its driver call has not '
            f'returned after {_TEARDOWN_GIVE_UP_S:.0f} s. It is set aside, and '
            f'no new "{taskName}" task can be made until the driver lets go of '
            'it -- ImSwitch then uses it again by itself. If that does not '
            'happen, restart ImSwitch (and check the NI-DAQ device in NI MAX).')
        self.__logger.error(message)
        try:
            self.sigTaskTeardownStuck.emit(taskName, message)
        except Exception:
            self.__logger.exception('A stuck-task listener failed')
        if scanOpen:
            self._terminalScanFailure(NidaqManagerError(message))
        else:
            self._recoverStaleDaqState()

    def _onTeardownSettled(self, taskName, operation):
        """A teardown nobody waited for has ended (on this manager's thread).
        Complete the run if it was the last of its tasks, fail it on an
        error, or -- if the run is already over -- let the manager go idle.
        A task set aside as stuck that the driver has now let go of is
        announced (sigTaskTeardownResolved), so its detector comes back."""
        with self._scanStateLock:
            if operation.get('settled'):
                return
            operation['settled'] = True
            abandoned = self.__dict__.get('_abandonedTeardowns', {}).get(taskName) is operation
            if abandoned:
                self._abandonedTeardowns.pop(taskName, None)
            elif operation.get('watched'):
                # Its waiter gave up; reaped now, unless a retry already did
                # (and so owns the outcome).
                operations = self.__dict__.get('_taskTeardownOperations', {})
                if operations.get(taskName) is not operation:
                    return
                operations.pop(taskName, None)
            errors = tuple(operation.get('errors', ()))
            closeFailed = operation.get('closeFailed', False)
            # Only the run the task belonged to is completed or failed here.
            scanOpen = (not self.signalSent
                        and operation.get('generation') == self._scanGeneration)
        ageS = time.monotonic() - operation.get('startedAt', time.monotonic())
        if abandoned:
            if closeFailed:
                self.__logger.error(
                    'NI-DAQ task "%s" came back from the driver after %.1f s but '
                    'could not be closed: %s. Restart ImSwitch to use it again.',
                    taskName, ageS, '; '.join(str(e) for e in errors))
                return
            self.__logger.warning(
                'NI-DAQ task "%s" was released by the driver after %.1f s; it '
                'can be used again.', taskName, ageS)
            try:
                self.sigTaskTeardownResolved.emit(taskName)
            except Exception:
                self.__logger.exception('A task-released listener failed')
            self._recoverStaleDaqState()
            return
        if operation.get('slow'):
            self.__logger.warning(
                'NI-DAQ task "%s" stopped after %.1f s.', taskName, ageS)
        if errors:
            error = NidaqManagerError(
                f'Failed to tear down NI-DAQ task "{taskName}": '
                + '; '.join(str(e) or type(e).__name__ for e in errors))
            if scanOpen:
                self._terminalScanFailure(error)
            else:
                self.__logger.error('%s', error)
                self._recoverStaleDaqState()
            return
        if scanOpen:
            self.completeScanIfIdle()
        elif self.busy:
            self._recoverStaleDaqState()

    def inputTaskDone(self, taskName, generation=None, completeScan=True):
        """Close a detector's input task; the last task closed completes the
        scan, unless ``completeScan`` is False.

        A detector closing its task inside its own teardown passes False and
        calls :meth:`completeScanIfIdle` once that teardown has finished.
        Completing the scan here would run every scan-done listener inside
        the teardown -- and the final one releases the detector leases,
        whose bounded stop then waits on the very teardown it interrupted
        until both time out and the detector is quarantined.

        That close is not waited for either: it is handed to the task's
        teardown worker (``stopTask(wait=False)``) and the run completes when
        it has ended -- a slow native stop on the rig (3.5-6.5 s) otherwise
        froze the GUI, failed the run and quarantined the detector. An error
        it ends with fails the run then.
        """
        with self._scanStateLock:
            if taskName in self._taskGenerations and generation is None:
                # Every in-tree input worker receives the token returned by
                # startInputTask. An untagged completion cannot be
                # distinguished from a delayed pre-generation worker.
                return False
            if generation is not None and taskName in self.tasks and (
                    self._taskGenerations.get(taskName) != generation):
                return False
        try:
            if not self.stopTask(taskName, generation, strict=True,
                                 wait=completeScan):
                return False
        except Exception as error:
            # A failed input-task close can leave APD/PMT blocked in a driver
            # read.  Fail the whole scan, keep busy asserted through bounded
            # cleanup, and propagate so detector teardown knows not to wait
            # forever for its worker.
            self._terminalScanFailure(error)
            raise
        if completeScan:
            self.completeScanIfIdle()
        return True

    def completeScanIfIdle(self):
        """Report the scan done if no task of it is left open."""
        with self._scanStateLock:
            complete = (
                not self.tasks
                and not self.__dict__.get(
                    '_taskTeardownOperations', {}
                )
                and not self._scanTransactionActive
            )
        if complete:
            self.scanDone()
        return complete

    def taskDone(self, taskName, taskWaiter, generation=None, *, wait=True):
        with self._scanStateLock:
            if self.signalSent:
                return False
            if taskName in self._taskGenerations and generation is None:
                return False
            if self._taskWaiters.get(taskName) is not taskWaiter:
                return False
            if generation is not None and (
                    self._taskGenerations.get(taskName) != generation):
                return False
        try:
            if taskWaiter.running:
                return False
        except RuntimeError:
            return False
        if not self.stopTask(taskName, generation, strict=True, wait=wait):
            return False
        if not wait:
            return True  # completed by _onTeardownSettled
        with self._scanStateLock:
            complete = (
                not self.tasks
                and not self.__dict__.get(
                    '_taskTeardownOperations', {}
                )
                and not self._scanTransactionActive
            )
        if complete:
            self.scanDone()
        return True

    def _taskWaiterDone(self, taskName, taskWaiter, generation, *, wait=True):
        """Route one output waiter completion, including driver failures.
        The run's own waiters pass ``wait=False``: the task's stop/close is
        then not waited for on this (the GUI) thread."""
        failure = getattr(taskWaiter, 'failure', None)
        validatedTaskFailure = False
        if failure is None:
            try:
                return self.taskDone(taskName, taskWaiter, generation, wait=wait)
            except Exception as error:
                failure = error
                # taskDone validated waiter identity and generation before
                # stopTask detached them. If stop failed but close succeeded,
                # that metadata intentionally stays detached; do not mistake
                # the resulting strict error for a stale callback.
                validatedTaskFailure = True

        with self._scanStateLock:
            if (
                self.signalSent
                or (
                    not validatedTaskFailure
                    and (
                        self._taskWaiters.get(taskName) is not taskWaiter
                        or self._taskGenerations.get(taskName) != generation
                    )
                )
            ):
                return False
            self.signalSent = True
            self._scanTransactionActive = False
            emitFailure = not self._scanBuildFailureEmitted
            self._scanBuildFailureEmitted = True
            snapshot = self._outputSnapshot()

        self.__logger.error(
            'NI-DAQ task "%s" failed while waiting for completion: %s',
            taskName, failure, exc_info=(
                type(failure), failure, failure.__traceback__
            ),
        )
        cleanupSucceeded = self._cleanupScanResources(
            skipWaiter=taskWaiter, rest=self._failedRunRest(snapshot)
        )
        with self._scanStateLock:
            # Keep busy asserted until all stop/close and bounded waiter joins
            # have returned. Unresolved tasks, waiters, or simulator workers
            # keep it asserted permanently.
            self.busy = not cleanupSucceeded
        if emitFailure:
            self.sigScanBuildFailed.emit()
        return True

    def _outputSnapshot(self):
        """The last run's output plan, for its rest writes (lock held)."""
        return {
            'digital': self.__dict__.get('_lastDigitalWrite') or ((), (), 0),
            'lines': list(self.__dict__.get('_lastDigitalLines') or ()),
            'analog': self.__dict__.get('_lastAnalogWrite') or ((), (), 0),
            'channels': list(self.__dict__.get('_lastAnalogChannels') or ()),
        }

    def _failedRunRest(self, snapshot):
        """The rest write of a failed run, for :meth:`_cleanupScanResources`,
        by the rule a Stop follows: as soon as its output tasks are closed,
        every digital line to its off level and each laser's analog power to
        its off; scanners stay where they are (their position is not known).
        NI-DAQ outputs hold their last value after their task is closed, so
        without this a laser gate the waveform had high stays high. Written
        whatever the timer and the detectors' tasks do afterwards; an output
        whose task did not close is not written (its channels are still
        reserved), and the log says a laser may still be on."""
        def rest(free):
            if self.__dict__.get('_shutdownRequested', False):
                return  # no new task may be created; shutdown owns the outputs
            stop = {'found': {}, 'left': {}, 'held': {}, 'errors': []}
            self._writeStoppedOutputs(
                snapshot['digital'], snapshot['lines'], snapshot['analog'],
                snapshot['channels'], {}, stop, free=free, whileBusy=True)
        return rest

    def _terminalScanFailure(self, error, *, skipWaiter=None):
        """Fail an active scan after a runtime resource error."""
        with self._scanStateLock:
            if self.signalSent:
                return False
            self.signalSent = True
            self._scanTransactionActive = False
            emitFailure = not self._scanBuildFailureEmitted
            self._scanBuildFailureEmitted = True
            snapshot = self._outputSnapshot()

        self.__logger.error(
            'NI-DAQ scan failed during resource teardown: %s',
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        cleanupSucceeded = self._cleanupScanResources(
            skipWaiter=skipWaiter, rest=self._failedRunRest(snapshot)
        )
        with self._scanStateLock:
            self.busy = not cleanupSucceeded
        if emitFailure:
            self.sigScanBuildFailed.emit()
        return True

    @property
    def runStopped(self) -> bool:
        """Whether the last run was ended by stopScan (until the next one
        arms): a detector whose read the stop interrupted ended with the
        scan, it did not fail."""
        return bool(self.__dict__.get('_runStopped', False))

    def lastStop(self):
        """What the last stopScan did: ``found`` and ``left`` (each analog
        output's volts where the stop found it and where it left it),
        ``held`` (left where it was, and why) and ``errors``; ``None``
        before any stop."""
        stop = self.__dict__.get('_lastStop')
        return None if stop is None else copy.deepcopy(stop)

    def stopScan(self, *, background=False) -> bool:
        """Stop the run in progress now (plan scan-stop-now, Lenny 2026-10-18).

        Every task of the run stops and closes -- the rollback a failed run
        takes, the detectors' input tasks with it. The output tasks go first,
        and as soon as they are closed: every digital line of the run goes to
        its off level (the lasers first), a laser's analog power to the level
        its waveform started at, and each scanner ramps from where it stopped
        back to its waveform's first sample -- where the scan started, and where a
        finished scan ends -- no faster than its positioner's ``vel_max`` and
        ``acc_max``. A scanner that declares no limits, or whose position the
        driver does not report, stays where it is, and the log says so. The
        run then ends stopped: ``sigScanStopped``, then ``sigScanDone``.
        Returns whether there was a run to stop.

        Every step above waits on the driver: a task's stop and close (each
        to ``_TASK_DRIVER_TEARDOWN_TIMEOUT_MS``), the waiter threads' joins,
        and the rest writes, which play out for as long as the ramp. A GUI
        caller passes ``background=True``: the same steps then run in the
        same order on one worker thread, and the two end signals are sent
        from this manager's own thread when it is done -- the thread the run's
        other signals come from -- so no handler sees a different thread than
        before. The stop is accepted at once (the run is marked stopped, and
        a second stop is refused until it ends); ``False`` is returned for a
        second stop while one is in flight, as for one with nothing left to
        stop. A new scan is refused as busy until the stop has ended.
        """
        with self._scanStateLock:
            simulator = self.__scanSimulator
            simulated = simulator is not None and simulator.isActive
            nothingToStop = (
                self.signalSent or self.__dict__.get('_stopInFlight', False)
                or not (self.tasks or simulated)
            )
        if nothingToStop:
            # No run to stop; Stop is still the way out of a busy state a
            # failed close left behind. Outside the state lock: it takes the
            # lifecycle lock first, as every other entry point does.
            self._recoverStaleDaqState()
            return False
        with self._scanStateLock:
            if self.signalSent or self.__dict__.get('_stopInFlight', False):
                return False
            self._runStopped = True
            self._stopInFlight = True
            # Terminal from here on: a completion arriving while the stop is
            # still taking the tasks down must not end the run a second time.
            self.signalSent = True
            snapshot = {
                'analog': self.__dict__.get('_lastAnalogWrite') or ((), (), 0),
                'channels': list(self.__dict__.get('_lastAnalogChannels') or ()),
                'digital': self.__dict__.get('_lastDigitalWrite') or ((), (), 0),
                'lines': list(self.__dict__.get('_lastDigitalLines') or ()),
                'aoTask': self.tasks.get('ao'),
                'simulator': simulator if simulated else None,
            }
        if not background:
            try:
                self._runScanStop(snapshot)
            finally:
                self._endScanStop()
            return True
        thread = threading.Thread(
            target=self._runScanStopInBackground, args=(snapshot,),
            name='NidaqScanStop', daemon=True)
        self._stopThread = thread
        try:
            thread.start()
        except BaseException:
            # No thread to do it: stop here rather than leave the run armed.
            try:
                self._runScanStop(snapshot)
            finally:
                self._endScanStop()
        return True

    def _runScanStopInBackground(self, snapshot):
        try:
            self._runScanStop(snapshot)
        except BaseException:
            self.__logger.error('The scan stop failed', exc_info=True)
        finally:
            # Queued to this manager's thread: the run's end is published from
            # where its other signals are.
            self._sigStopHardwareDone.emit()

    def _runScanStop(self, snapshot):
        """The hardware part of a stop: where the scanners are, then the
        output tasks stopped and closed and at once the outputs put to rest
        (lines off, lasers' power off, scanners ramped back), and only then
        the detectors' input tasks and the timer (_cleanupScanResources).
        A laser line is never left waiting on a detector's task."""
        analog, channels = snapshot['analog'], snapshot['channels']
        digital, lines = snapshot['digital'], snapshot['lines']
        with timedStep('scan stop', 'where the outputs were'):
            found = self._outputPositionsAtStop(
                snapshot['aoTask'], analog, snapshot['simulator'])
        stop = {'found': dict(found), 'left': {}, 'held': {}, 'errors': []}

        def rest(free):
            with timedStep('scan stop', 'lines off and scanners to rest'):
                self._writeStoppedOutputs(digital, lines, analog, channels, found, stop,
                                          free=free, whileBusy=True)
        with timedStep('scan stop', 'stop and close the run\'s tasks'):
            cleanupSucceeded = self._cleanupScanResources(rest=rest)
        with self._scanStateLock:
            self._scanTransactionActive = False
            # A run whose tasks did not all close keeps the manager busy.
            self.busy = not cleanupSucceeded
        if not cleanupSucceeded:
            stop['errors'].append('the run\'s tasks did not all close; the NI-DAQ stays busy '
                                  '(use Reset NI-DAQ in the Hardware status window)')
        self._lastStop = stop
        self._logStop(stop)

    def _onStopHardwareDone(self):
        self._endScanStop()

    def _endScanStop(self):
        """Publish the stopped run's end (on the manager's own thread)."""
        with self._scanStateLock:
            if not self.__dict__.get('_stopInFlight', False):
                return
            self._stopInFlight = False
        self.sigScanStopped.emit()
        self.sigScanDone.emit()

    def _outputPositionsAtStop(self, aoTask, analog, simulator):
        """Each analog output's volts where the run is now: the sample its
        task has generated last (none yet: the first), or ``None`` when the
        driver does not report the count. In simulation, the simulator's
        progress through the run."""
        devices, signals, _shift = analog
        if not devices:
            return {}
        generated = None
        try:
            if aoTask is not None:
                generated = int(aoTask.out_stream.total_samp_per_chan_generated)
            elif simulator is not None:
                length = int(np.asarray(signals[0]).size)
                generated = int(round(float(simulator.progress) * length))
        except Exception as error:
            self.__logger.warning(
                f'Where the stopped scan left its analog outputs is not known: the driver '
                f'did not report the samples generated ({error}).')
            generated = None
        found = {}
        for device, signal in zip(devices, signals):
            signal = np.asarray(signal, dtype=float).reshape(-1)
            if generated is None or not signal.size:
                found[device] = None
                continue
            found[device] = float(signal[min(max(generated, 1), signal.size) - 1])
        return found

    def _writeStoppedOutputs(self, digital, lines, analog, channels, found, stop, *,
                             free=None, whileBusy=False):
        """The stopped run's outputs to rest, as one-shot writes (stopScan).

        ``free`` (``{'digital': bool, 'analog': bool}``, default both): which
        outputs' task is closed, so that their channels can be written; one
        that is not is reported in ``stop['errors']`` and the log. The lines
        go first. ``whileBusy``: written as part of the run's own teardown."""
        free = {'digital': True, 'analog': True} if free is None else free
        devices, _signals, _shift = digital
        if devices and lines and not free.get('digital', False):
            stop['errors'].append('the digital output task did not close, so the lines were '
                                  'not put to their off level')
            self.__logger.error(
                'The scan\'s digital output task did not close; its lines were not put to '
                'their off level: a laser may still be on (use Reset NI-DAQ in the Hardware '
                'status window).')
        elif devices and lines:
            levels = idle_levels(devices, self.__setupInfo.getDevice)
            signal = np.array([[bool(level)] * _ONE_SHOT_DIGITAL_SAMPLES for level in levels],
                              dtype=bool).squeeze()
            try:
                self._runOneShotOutput(
                    'stopLinesTask',
                    lambda: self.__createLineDOTask(
                        'stopLinesTask', lines, nidaqmx.constants.AcquisitionType.FINITE,
                        SCAN_CLOCK_TERMINAL, SCAN_CLOCK_RATE_HZ,
                        _ONE_SHOT_DIGITAL_SAMPLES, False),
                    signal, whileBusy=whileBusy)
            except Exception as error:
                stop['errors'].append(f'the digital lines did not take their off level: {error}')
                self.__logger.error(
                    'The stopped scan\'s digital lines did not take their off level: a laser '
                    f'may still be on ({error}).', exc_info=True)

        aoDevices, aoSignals, _ = analog
        if aoDevices and not free.get('analog', False):
            stop['errors'].append('the analog output task did not close, so the lasers\' '
                                  'power and the scanners were not put to rest')
            self.__logger.error(
                'The scan\'s analog output task did not close; the lasers\' analog power '
                'was not put to its off: a laser may still be on (use Reset NI-DAQ in the '
                'Hardware status window).')
            return
        lasers = getattr(self.__setupInfo, 'lasers', None) or {}
        positioners = getattr(self.__setupInfo, 'positioners', None) or {}
        written, waveforms = [], []
        for device, channel, signal in zip(aoDevices, channels, aoSignals):
            signal = np.asarray(signal, dtype=float).reshape(-1)
            if not signal.size:
                continue
            first = float(signal[0])
            if device in lasers:
                # the level its power waveform starts the scan at: its off
                written.append((device, channel))
                waveforms.append(np.array([first]))
                continue
            here = found.get(device)
            if here is None:
                stop['held'][device] = 'its position at the stop is not known'
                continue
            info = positioners.get(device)
            limits = axis_limits_volts(getattr(info, 'managerProperties', None))
            if limits is None:
                stop['held'][device] = 'it declares no vel_max, acc_max and conversionFactor'
                stop['left'][device] = here
                continue
            ramp = rest_to_rest_ramp(here, first, limits[0], limits[1], SCAN_CLOCK_RATE_HZ)
            written.append((device, channel))
            waveforms.append(ramp if ramp.size else np.array([first]))
        if not written:
            return
        length = max(_ONE_SHOT_ANALOG_SAMPLES, max(w.size for w in waveforms))
        signal = np.array([np.concatenate((w, np.full(length - w.size, w[-1]))) for w in waveforms])
        try:
            self._runOneShotOutput(
                'stopAnalogTask',
                lambda: self.__createChanAOTask(
                    'stopAnalogTask', [channel for _, channel in written],
                    nidaqmx.constants.AcquisitionType.FINITE, SCAN_CLOCK_TERMINAL,
                    SCAN_CLOCK_RATE_HZ, -10, 10, length, False),
                signal.squeeze(),
                # as a read is bounded: by its own clock, with the margin, never
                # under nidaqmx's own default
                waitTimeoutS=READ_TIMEOUT_MARGIN * length / SCAN_CLOCK_RATE_HZ
                + READ_TIMEOUT_FLOOR_S, whileBusy=whileBusy)
        except Exception as error:
            stop['errors'].append(f'the analog outputs did not take their rest: {error}')
            self.__logger.error(
                f'The stopped scan\'s analog outputs did not return to rest ({error}).',
                exc_info=True)
            return
        for (device, _channel), waveform in zip(written, waveforms):
            stop['left'][device] = float(waveform[-1])

    def _logStop(self, stop):
        parts = []
        if stop['left']:
            parts.append('left ' + ', '.join(f'{device} at {volts:.4g} V'
                                             for device, volts in sorted(stop['left'].items())))
        if stop['held']:
            parts.append('not ramped: ' + '; '.join(f'{device} ({why})'
                                                    for device, why in sorted(stop['held'].items())))
        linesOff = not any('digital' in error for error in stop['errors'])
        self.__logger.info('Scan stopped: '
                           + ('digital lines at their off level' if linesOff
                              else 'digital lines NOT at their off level')
                           + ('; ' + '; '.join(parts) if parts else '') + '.')
        for error in stop['errors']:
            self.__logger.error(f'Scan stopped, but {error}.')

    def scanDone(self):
        # Idempotent within a scan (signalSent is reset to False in runScan):
        # the simulated driver, taskDone and finishExternalMock can all reach
        # here, but the scan must only be reported done once.
        with self._scanStateLock:
            if self.signalSent:
                return
            self.signalSent = True
            self._scanTransactionActive = False
            self.busy = False
        if self.__scanSimulator is not None:
            try:
                self.__scanSimulator.stop()
            except Exception:
                self.__logger.exception('Failed to stop simulated scan')
        self.__logger.debug('Nidaq scan finished!')
        self.sigScanDone.emit()

    def finishExternalMock(self):
        if (self.__simulating and self.__scanSimulator is not None
                and self.__scanSimulator.isActive):
            self.__logger.debug(
                'Ignoring external mock completion; simulated scan '
                'coordinator owns scan completion.'
            )
            return
        with self._scanStateLock:
            taskNames = tuple(self.tasks)
        success = True
        for taskName in taskNames:
            if not self.stopTask(taskName):
                success = False
        if success:
            self.scanDone()

    def runContinuous(self, digital_targets, digital_signals):
        pass

#: How long a task waiter stays inside NI-DAQmx at a time, and how long it
#: stays out before going back in (see WaitThread.run).
_WAITER_SLICE_S = 0.1
_WAITER_GAP_S = 0.01
#: How long a teardown waits for the waiter to leave its task before it stops
#: the task anyway (WaitThread.releaseTask); a slice lasts _WAITER_SLICE_S.
_WAITER_RELEASE_TIMEOUT_S = 0.5
#: DAQmxErrorWaitUntilDoneDoesNotIndicateTaskDone: the wait's timeout passed
#: and the task is still running.
_WAIT_TIMEOUT_ERROR_CODE = -200560


def _isWaitTimeout(error):
    return getattr(error, 'error_code', None) == _WAIT_TIMEOUT_ERROR_CODE


class WaitThread(Thread):
    sigWaitDone = Signal()

    def __init__(self, *args, **lowLevelManagers):
        super().__init__(*args, **lowLevelManagers)
        self.task = None
        self.running = False
        self.failure = None
        # Held while this waiter is inside a call on its task; a teardown
        # takes it to keep the waiter out before it stops and closes the task.
        self._taskGuard = threading.Lock()

    def connect(self, task):
        self.task = task
        self.running = True
        self.failure = None

    def releaseTask(self, timeoutS=_WAITER_RELEASE_TIMEOUT_S):
        """Keep this waiter out of its task from now on: it makes no further
        call on it (the task is about to be stopped and closed). Waits for a
        wait in progress to end, at most ``timeoutS``; returns whether it did."""
        acquired = self._taskGuard.acquire(timeout=max(0.0, float(timeoutS)))
        try:
            self.running = False
        finally:
            if acquired:
                self._taskGuard.release()
        return acquired

    def run(self):
        try:
            # In slices, not one infinite wait: NI-DAQmx lets one thread at a
            # time into a task, so a waiter parked in an infinite wait kept
            # every other call on that task -- the Stop's among them -- out
            # until the task ended by itself. Between slices the task is free.
            # Each slice is entered only while the waiter is still wanted, under
            # the guard releaseTask takes: no call is made on a task a teardown
            # has started to stop or close.
            while True:
                with self._taskGuard:
                    if not self.running:
                        break
                    try:
                        self.task.wait_until_done(_WAITER_SLICE_S)
                        break
                    except Exception as error:
                        if not _isWaitTimeout(error):
                            raise
                time.sleep(_WAITER_GAP_S)
        except Exception as error:
            # An exception escaping a Qt worker slot can terminate the
            # process. Preserve it for the transaction-level failure path.
            self.failure = error
        finally:
            self.close()

    def close(self):
        self.running = False
        self.sigWaitDone.emit()
        self.quit()


class NidaqManagerError(Exception):
    """ Exception raised when error occurs in NidaqManager """

    def __init__(self, message):
        super().__init__(message)  # so str(exc) is the message, not ''
        self.message = message


class NidaqBackendUnavailableError(NidaqManagerError):
    """Real NI-DAQ operation requested without an available NI-DAQmx backend."""


class ScanBusyError(NidaqManagerError):
    """ Raised when runScan is called while a scan or other DAQ operation is
    already in flight. Distinct from a build failure: nothing was armed, so no
    scan-lifecycle signal will follow and the caller must unwind its own arm
    state (scan lease, lifecycle token, GUI run state) itself. """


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
