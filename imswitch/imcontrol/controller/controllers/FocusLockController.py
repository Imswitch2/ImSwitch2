import dataclasses
import functools
import threading
import time
import sip

import numpy as np
from collections import deque
from time import perf_counter
from typing import Optional
import scipy.ndimage as ndi
from skimage.feature import peak_local_max
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model.errortext import describeError
from imswitch.imcommon.framework import Signal, Thread, Timer
from imswitch.imcommon.model import APIExport, initLogger
from imswitch.imcontrol.model import configfiletools
from imswitch.imcontrol.model import focus_lock_quality as flq
from imswitch.imcontrol.model import focus_lock_preferences as flp
from imswitch.imcontrol.model.managers import LeasePurpose
from imswitch.imcontrol.model.resources import get_resource_registry, positioner_key
from imswitch.imcontrol.view import guitools
from ..basecontrollers import ImConWidgetController, _missingDevices

_CLOSE_WAIT_TIMEOUT_MS = 2000

#: Most maxima the two-foci search will consider. It only ever picks between
#: the two brightest, and an unbounded search is what let a plateaued frame
#: stall the estimator worker.
_MAX_FOCI_CANDIDATES = 8

#: Fraction of the background-subtracted peak below which pixels are dropped
#: before the centroid, so the window's outskirts contribute noise but no signal.
_SPOT_THRESHOLD_FRACTION = 0.10

#: Smallest correction worth a hardware command, in micrometres. Sub-threshold
#: corrections are carried forward rather than discarded -- see _applyCorrection.
_MIN_MOVE_UM = 0.002

# Focus-lock lifecycle states, as reported by ``focusLockState()``.
STATE_UNLOCKED = 'unlocked'
STATE_LOCKED = 'locked'
STATE_SUSPENDED = 'suspended'        # a scan owns the actuator
STATE_REACQUIRING = 'reacquiring'    # scan over, waiting for the signal back
STATE_REACQUIRE_FAILED = 'reacquire-failed'
STATE_HOLDING = 'holding'            # untrusted frames: Z frozen, setpoint kept
STATE_LOST = 'lost'                  # held too long / relock failed: setpoint kept
STATE_PAUSED = 'paused'              # an orchestrator (tiling) paused correction
STATE_RELOCKING = 'relocking'        # bounded steps back to the stored setpoint

# Keys under which the lock is saved with every recording (shared attributes).
_attrCategory = 'FocusLock'
_stateAttr = 'State'
_lockedAttr = 'Locked'
_setPointAttr = 'SetPoint'
_setPointUnitAttr = 'SetPointUnit'
# The set point is a position of the focus signal on the focus camera.
_SET_POINT_UNIT = 'px'

#: Largest single PI correction ever applied, in micrometres. Larger steps
#: hold the lock (Z frozen) instead of being sent.
_SAFETY_STEP_UM = 3.0
#: Minimum interval between repeated hold-reason log lines, seconds.
_REASON_LOG_INTERVAL_S = 2.0
#: Serialises the lazy creation of the cross-thread resume synchroniser.
_SYNC_CREATE_LOCK = threading.Lock()

# Longest wait for a Z command already on its way where a caller needs the
# axis quiet (pause, unlock, a scan starting, the end of a relock). Longer
# than a serial timeout (about 3 s), so a command that times out is waited out.
_MOVE_FLUSH_TIMEOUT_S = 5.0
# Corrections the actuator may fail in a row (each one holds and retries)
# before the lock is given up as lost.
_MAX_MOVE_FAILURES = 3


class _FocusMoveWorker:
    """Runs the focus lock's Z commands in order on one thread of its own.

    A serial piezo can take seconds to answer (or to time out); sent from
    the controller's timer that froze the whole window. The thread lives as
    long as the controller. It touches no Qt object: the controller polls
    the results from its timer.
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._queue = deque()
        self._results = []
        self._outstanding = 0          # queued or executing
        self._closed = False
        self._thread = threading.Thread(target=self._run, name='FocusLockMoves',
                                        daemon=True)
        self._thread.start()

    def submit(self, call, tag) -> bool:
        """Queue ``call``; returns at once. False after :meth:`close`."""
        with self._cond:
            if self._closed:
                return False
            self._queue.append((call, tag))
            self._outstanding += 1
            self._cond.notify_all()
        return True

    def poll(self):
        """``(results, busy)`` in one step: the ``(tag, error, finishedAt)``
        of every command finished since the last poll, and whether one is
        still queued or executing."""
        with self._cond:
            results, self._results = self._results, []
            return results, self._outstanding > 0

    def busy(self) -> bool:
        with self._cond:
            return self._outstanding > 0

    def waitIdle(self, timeoutS) -> bool:
        with self._cond:
            return self._cond.wait_for(lambda: self._outstanding == 0, timeoutS)

    def close(self, timeoutS) -> bool:
        """No command starts after this. Returns whether the thread ended
        within ``timeoutS`` (a command already executing cannot be cut)."""
        with self._cond:
            self._closed = True
            self._outstanding -= len(self._queue)
            self._queue.clear()
            self._cond.notify_all()
        self._thread.join(timeoutS)
        return not self._thread.is_alive()

    def isRunning(self) -> bool:
        return self._thread.is_alive()

    def _run(self):
        while True:
            with self._cond:
                while not self._queue and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                call, tag = self._queue.popleft()
            error = None
            try:
                call()
            except Exception as e:      # reported to the controller, never fatal here
                error = e
            with self._cond:
                self._results.append((tag, error, perf_counter()))
                self._outstanding -= 1
                self._cond.notify_all()


class FocusLockController(ImConWidgetController):
    """Linked to FocusLockWidget.

    Scan arbitration
    ----------------
    The focus lock and a hardware Z scan can drive the same physical actuator
    -- the STED setup reaches one piezo through an analog scanner *and* a
    serial positioner -- in which case an actively correcting lock fights the
    intentional Z waveform.

    Actuation is therefore suspended for the duration of any scan that can
    reach the lock's axis, on this boundary:

    ``sigScanStarting``  -> suspend, before the scan writes to any hardware
    ``sigScanActuatorsResolved`` -> resume early iff the scan provably cannot
                                    reach our axis
    ``sigScanEnded``     -> the scan is over on *every* terminal path
                            (completion, failure, abort), so start reacquiring

    ``sigScanStarted``/``sigScanDone`` are deliberately not used. The first
    arrives after the NI-DAQ tasks are already running, and the second is never
    published at all when a scan fails or is aborted -- which used to leave the
    lock silently suspended for the rest of the session while the button still
    read "Unlock".
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._logger = initLogger(self)

        self._focusAcqHandle = None
        self.__processDataThread = None
        self.__focusCalibThread = None
        self.timer = None
        self._actuatorPositionTimer = None
        self._actuatorScanDepth = 0
        self._shutdownComplete = False
        self._focusLeaseLock = threading.Lock()
        self._focusCalibrationActive = False
        self._focusCameraStopPending = False
        self._focusCameraSettingsTree = None
        self._focusCameraSettingsUpdating = False
        self._focusCameraPostStopAction = None
        self._focusRoiEditing = False
        self._focusRoiSession = None
        self._focusRoiSelection = None
        self._focusRoiDisplayShape = None

        # Scan arbitration. Depth-counted rather than a boolean: workflows may
        # publish sigScanStarting/sigScanEnded themselves, so a duplicate start
        # must not be undone by a single end, and a stray end must not resume
        # actuation while a scan is still running.
        self._scanSuspendDepth = 0
        self._scanOwnsFocusActuator = True
        self._suspendedLock = False
        self._preScanSetPoint = None
        self._reacquireDeadline = None
        self._reacquireSamples = None
        self._reacquireFailed = False
        self._reacquireDone = threading.Event()
        self._reacquireDone.set()
        self._pendingMove = 0.0
        self._moveWorker = None
        self._moveDoneAt = None
        self._moveFailures = 0
        self._flEngine = flq.FocusLockEngine()
        self._resumeSyncState()
        try:
            self._setupNameForLock = (
                getattr(configfiletools.loadOptions()[0], 'setupFileName', '') or '')
        except Exception as error:
            self._logger.warning('Focus lock: cannot read the setup name for '
                                 'persistence: %s', error)
            self._setupNameForLock = ''

        if self._setupInfo.focusLock is None:
            return

        missing = _missingDevices(
            self._master, detector=self._setupInfo.focusLock.camera,
            positioner=self._setupInfo.focusLock.positioner)
        if missing:
            # A device the focus lock needs did not start: the panel stays
            # inert (as for a setup without a focus lock) instead of ending startup.
            self._logger.warning('Focus lock disabled: ' + '; '.join(missing))
            self._widget.setEnabled(False)
            self._widget.setToolTip('Focus lock disabled: ' + '; '.join(missing))
            return

        self.camera = self._setupInfo.focusLock.camera
        self.positioner = self._setupInfo.focusLock.positioner
        self.positionerAxis = self._resolvePositionerAxis()
        self.updateFreq = self._setupInfo.focusLock.updateFreq
        self.cropFrame = (self._setupInfo.focusLock.frameCropx,
                          self._setupInfo.focusLock.frameCropy,
                          self._setupInfo.focusLock.frameCropw,
                          self._setupInfo.focusLock.frameCroph)
        try:
            self._master.detectorsManager[self.camera].crop(*self.cropFrame)
        except Exception as e:
            # A camera that refuses the configured focus-lock ROI must not stop
            # the controller from being built -- this runs during __init__, so
            # letting it propagate would prevent ImSwitch from starting at all.
            self._logger.error(
                f'Focus lock could not crop {self.camera} to {self.cropFrame}: {e}'
            )
        self._setupFocusCameraSettings()
        self._widget.setKp(self._setupInfo.focusLock.piKp)
        self._widget.setKi(self._setupInfo.focusLock.piKi)

        # Connect FocusLockWidget buttons
        self._widget.kpEdit.textChanged.connect(self.gainsChanged)
        self._widget.kiEdit.textChanged.connect(self.gainsChanged)

        self._widget.lockButton.clicked.connect(self.toggleFocus)
        self._widget.cameraAcqButton.toggled.connect(
            self.toggleFocusCameraAcquisition
        )
        self._widget.focusCalibButton.clicked.connect(self.focusCalibrationStart)
        self._widget.calibCurveButton.clicked.connect(self.showCalibrationCurve)
        self._widget.actuatorResetButton.clicked.connect(self._resetActuatorPosition)
        self._widget.changeFocusActuatorAction.triggered.connect(
            self._chooseFocusActuator
        )
        self._updateActuatorButtonTooltip()

        self.twoFociVar = False
        self._widget.twoFociBox.stateChanged.connect(self.twoFociVarChange)
        self._connectPreferenceControls()
        self._connectRobustnessControls()

        self._commChannel.sigScanStarting.connect(self.scanUnlockFocus)
        self._commChannel.sigScanActuatorsResolved.connect(
            self.scanActuatorsResolved
        )
        self._commChannel.sigScanEnded.connect(self.scanLockFocus)
        self._commChannel.sigScanStarting.connect(self._actuatorScanStarting)
        self._commChannel.sigScanEnded.connect(self._actuatorScanEnded)
        # Announce ourselves so acquisition orchestrators (tiling above all)
        # can gate the next tile on the lock actually holding again.
        self._commChannel.registerFocusLock(self)

        self.setPointSignal = 0
        # Immutable pair published by the GUI update loop for tiling diagnostics.
        self._lastTiltFocusMeasurement = None
        self._lastPIUpdate = None
        self.locked = False
        self.aboutToLock = False
        # updateFreq is a rate in hertz; the timer cannot fire faster than
        # once a millisecond.
        self.focusTime = max(1.0, 1000.0 / float(self.updateFreq))  # focus signal update interval (ms)
        self.aboutToLockDiffMax = 0.4
        self.reacquireTimeoutS = float(
            self._setupInfo.focusLock.reacquireTimeoutS
        )
        self.reacquireTolerancePx = float(
            self._setupInfo.focusLock.reacquireTolerancePx
        )
        self.reacquireSampleCount = max(
            2, int(self._setupInfo.focusLock.reacquireSamples)
        )
        self.lockPosition = 0
        self.buffer = 40
        self.currPoint = 0
        self.setPointData = np.zeros(self.buffer)
        self.timeData = np.zeros(self.buffer)

        self.__focusCalibThread = FocusCalibThread(self)
        self.__focusCalibThread.sigCalibrationFinished.connect(
            self._onFocusCalibrationFinished
        )
        self.__focusCalibThread.finished.connect(
            self._onFocusCalibrationThreadFinished
        )

        self._loadFocusPreferences()
        self._loadStoredLockSettings()
        self._moveWorker = _FocusMoveWorker()
        self.timer = Timer()
        self.timer.timeout.connect(self.update)
        self.startTime = perf_counter()

        # Monitoring is independent of the focus camera and correction loop.
        self._actuatorPositionTimer = Timer()
        self._actuatorPositionTimer.timeout.connect(self._refreshActuatorPosition)
        self._actuatorPositionTimer.start(300)
        self._refreshActuatorPosition()

        # Preserve the historical startup behaviour: the focus camera starts
        # acquiring immediately. It is now an explicit runtime resource that
        # can be released from the Focus Lock widget when not needed.
        self._startFocusCameraAcquisition()
        # A recording made before the first lock says "unlocked", not nothing.
        self._publishRecordingState()

    def __del__(self):
        try:
            self._shutdown()
        except Exception:
            pass
        try:
            parentDel = getattr(super(), '__del__', None)
            if parentDel is not None:
                parentDel()
        except Exception:
            pass

    def closeEvent(self) -> bool:
        lifecycleService = getattr(self.__dict__.get('_master'), 'deviceLifecycleService', None)
        listener = self.__dict__.get('_deviceLifecycleListener')
        if lifecycleService is not None and listener is not None:
            lifecycleService.removeListener(listener)
            self._deviceLifecycleListener = None
        self._shutdown()
        super().closeEvent()
        return self.shutdownComplete()

    def _deviceLifecycleChanged(self, result):
        """Lifecycle listener (reconnecting thread): the focus camera may come
        back with another sensor size -- refresh the Camera tab's limits."""
        if any(getattr(d, 'kind', None) == 'detector' and d.name == self.camera
               for d in getattr(result, 'affected_device_ids', ())):
            self._invokeOnControllerThreadIfNeeded(self._refreshFocusCameraSettings)

    def _shutdown(self):
        """Stop all focus work before releasing the camera lease."""
        if self.__dict__.get('_shutdownComplete', False):
            return
        self._shutdownComplete = True

        comm = self.__dict__.get('_commChannel')
        if comm is not None:
            try:
                comm.unregisterFocusLock(self)
            except Exception:
                pass
            for signalName, slot in (
                ('sigScanStarting', self.scanUnlockFocus),
                ('sigScanActuatorsResolved', self.scanActuatorsResolved),
                ('sigScanEnded', self.scanLockFocus),
                ('sigScanStarting', self._actuatorScanStarting),
                ('sigScanEnded', self._actuatorScanEnded),
            ):
                signal = getattr(comm, signalName, None)
                if signal is not None:
                    try:
                        signal.disconnect(slot)
                    except Exception:
                        pass

        for timerName in ('timer', '_actuatorPositionTimer'):
            timer = self.__dict__.get(timerName)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass

        # After this no Z command starts; one already executing is given a
        # bounded time to return.
        moveWorker = self.__dict__.get('_moveWorker')
        if moveWorker is not None and not moveWorker.close(
                _CLOSE_WAIT_TIMEOUT_MS / 1000.0):
            self._logger.warning(
                'A focus-lock Z command is still in flight after focus-lock '
                'close; shutdown will complete when it returns.'
            )

        processThread = self.__dict__.get(
            '_FocusLockController__processDataThread'
        )
        processThreadStopped = True
        for thread in (
            processThread,
            self.__dict__.get('_FocusLockController__focusCalibThread'),
        ):
            if thread is None:
                continue
            try:
                stop = getattr(thread, 'stop', None)
                if stop is not None:
                    stop()
                thread.quit()
                stopped = self._waitForThread(thread)
                if thread is processThread:
                    processThreadStopped = stopped
                if not stopped:
                    self._logger.warning(
                        f'{type(thread).__name__} is still stopping after '
                        f'focus-lock close; shutdown will complete after its '
                        f'active hardware call returns.'
                    )
            except Exception:
                if thread is processThread:
                    processThreadStopped = False

        # FocusCalibThread only moves the stage and reads the last focus
        # signal. ProcessDataThread is the camera owner, so defer the lease only
        # if that thread outlives the bounded close wait.
        if processThreadStopped:
            self._releaseFocusLease()
        elif processThread is not None:
            try:
                processThread.finished.connect(
                    self._releaseFocusLease,
                    QtCore.Qt.DirectConnection,
                )
                if not processThread.isRunning():
                    self._releaseFocusLease()
            except Exception:
                self._logger.warning(
                    'Focus-lock camera worker is still active; retaining its '
                    'detector lease to avoid disarming an in-flight read.'
                )

    @staticmethod
    def _threadIsRunning(thread) -> bool:
        if thread is None:
            return False
        if isinstance(thread, QtCore.QThread) and sip.isdeleted(thread):
            return False
        isRunning = getattr(thread, 'isRunning', None)
        if isRunning is None:
            isAlive = getattr(thread, 'is_alive', None)
            return bool(isAlive()) if isAlive is not None else False
        try:
            return bool(isRunning())
        except RuntimeError:
            return (
                not sip.isdeleted(thread)
                if isinstance(thread, QtCore.QThread)
                else True
            )

    def shutdownComplete(self) -> bool:
        """Return whether camera/calibration workers and their lease are gone."""
        return (
            not self._threadIsRunning(
                self.__dict__.get(
                    '_FocusLockController__processDataThread'
                )
            )
            and not self._threadIsRunning(
                self.__dict__.get(
                    '_FocusLockController__focusCalibThread'
                )
            )
            and self.__dict__.get('_focusAcqHandle') is None
            and not self._threadIsRunning(self.__dict__.get('_moveWorker'))
        )

    @staticmethod
    def _waitForThread(thread) -> bool:
        if isinstance(thread, QtCore.QThread):
            if sip.isdeleted(thread):
                return True
            try:
                return bool(
                    QtCore.QThread.wait(thread, _CLOSE_WAIT_TIMEOUT_MS)
                )
            except RuntimeError:
                if sip.isdeleted(thread):
                    return True
                raise
        result = thread.wait()
        return True if result is None else bool(result)

    def _releaseFocusLease(self):
        lock = self.__dict__.get('_focusLeaseLock')
        if lock is None:
            lock = threading.Lock()
            self._focusLeaseLock = lock
        with lock:
            handle = self.__dict__.get('_focusAcqHandle')
            if handle is None:
                return
            try:
                self._master.detectorsManager.release(handle)
            except Exception as e:
                logger = self.__dict__.get('_logger')
                if logger is not None:
                    logger.error(
                        f'Failed to release focus-lock detector lease: {e}',
                        exc_info=True,
                    )
            finally:
                self._focusAcqHandle = None

    # ------------------------------------------------------------------
    # Focus-camera settings
    # ------------------------------------------------------------------

    def _setupFocusCameraSettings(self):
        """Build and bind a detector-settings tree for ``focusLock.camera``.

        This deliberately does not go through SettingsController and does not
        switch DetectorsManager.currentDetector: a dedicated focus camera may
        be ``forFocusLock`` only, and opening this tab must never alter the
        detector used by the normal live-view/recording workflow.
        """
        widget = self.__dict__.get('_widget')
        createTree = getattr(widget, 'setFocusCameraSettings', None)
        if not callable(createTree):
            return

        try:
            detector = self._master.detectorsManager[self.camera]
            # Some managers expose raw ROI registers as ordinary detector
            # parameters (ThorCamTSI: ROI X0/Y0/X1/Y1). The dedicated Image
            # frame workflow below is the only safe ROI path because it stops
            # the focus worker first; do not expose a second path that bypasses
            # that synchronization.
            focusParameters = {
                name: parameter
                for name, parameter in detector.parameters.items()
                if parameter.group != 'ROI'
            }
            tree = createTree(
                self.camera,
                detector.model,
                focusParameters,
                detector.actions,
                detector.supportedBinnings,
                self._focusCameraPresets(detector),
                detector.croppable,
            )
        except Exception:
            self._logger.error(
                f'Failed to build focus-camera settings for {self.camera}',
                exc_info=True,
            )
            return

        self._focusCameraSettingsTree = tree

        # Detector-specific Parameters/Actions first, then the Image frame
        # group. Only the custom ROI fields and the ROI actions are wired:
        # binning and saved modes stay read-only here, and an applied ROI is
        # written back to focusLock.frameCrop* (see _persistFocusCameraRoi).
        for parameterName, parameter in focusParameters.items():
            try:
                paramInWidget = tree.p.param(parameter.group).param(parameterName)
            except Exception:
                self._logger.warning(
                    f'Focus-camera parameter {parameterName!r} is not present '
                    'in the settings tree; it will not be editable here.'
                )
                continue
            paramInWidget.sigValueChanged.connect(
                lambda _, value, parameterName=parameterName:
                self._setFocusCameraParameter(parameterName, value)
            )

        for actionName, action in detector.actions.items():
            try:
                actionInWidget = tree.p.param(action.group).param(actionName)
            except Exception:
                self._logger.warning(
                    f'Focus-camera action {actionName!r} is not present in the '
                    'settings tree; it will not be available here.'
                )
                continue
            # sigActivated passes the ActionParameter itself; absorb it so it
            # cannot overwrite the bound action name.
            actionInWidget.sigActivated.connect(
                lambda *_args, actionName=actionName:
                self._runFocusCameraAction(actionName)
            )

        frame = tree.p.param('Image frame')
        frame.param('Apply').sigActivated.connect(self.applyFocusCameraROI)
        frame.param('New ROI').sigActivated.connect(self.beginFocusCameraROI)
        frame.param('Abort ROI').sigActivated.connect(self.abortFocusCameraROI)
        frame.param('Full chip').sigActivated.connect(self.applyFocusCameraFullChip)
        for name in ('X0', 'Y0', 'Width', 'Height'):
            frame.param(name).sigValueChanged.connect(
                lambda *_args, name=name: self._focusCameraFrameFieldChanged(name)
            )

        self._refreshFocusCameraSettings()
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        if lifecycleService is not None and self.__dict__.get('_deviceLifecycleListener') is None:
            self._deviceLifecycleListener = self._deviceLifecycleChanged
            lifecycleService.addListener(self._deviceLifecycleListener)

    def _refreshFocusCameraSettings(self):
        """Read the current focus-camera state back into its dedicated tree."""
        tree = self.__dict__.get('_focusCameraSettingsTree')
        if tree is None:
            self._checkCalibrationGeometry()
            return

        try:
            detector = self._master.detectorsManager[self.camera]
        except Exception:
            return

        self._focusCameraSettingsUpdating = True
        try:
            for parameterName, parameter in detector.parameters.items():
                try:
                    paramInWidget = tree.p.param(parameter.group).param(parameterName)
                except Exception:
                    continue
                paramInWidget.setValue(parameter.value)

            updateFrame = getattr(
                self._widget, 'updateFocusCameraFrameReadback', None
            )
            if callable(updateFrame):
                selection = self.__dict__.get('_focusRoiSelection')
                if self.__dict__.get('_focusRoiEditing', False) and selection is not None:
                    frameStart = selection[:2]
                    shape = selection[2:]
                else:
                    frameStart = detector.frameStart
                    shape = detector.shape
                updateFrame(
                    detectorModel=detector.model,
                    binning=detector.binning,
                    frameStart=frameStart,
                    shape=shape,
                    fullShape=detector.fullShape,
                )
        finally:
            self._focusCameraSettingsUpdating = False
        self._checkCalibrationGeometry()

    def _setFocusCameraParameter(self, parameterName, value):
        """Write one Camera-tab parameter to the dedicated focus detector."""
        if self.__dict__.get('_focusCameraSettingsUpdating', False):
            return

        try:
            detector = self._master.detectorsManager[self.camera]
            parameter = detector.parameters[parameterName]
            if not getattr(parameter, 'editable', True):
                self._refreshFocusCameraSettings()
                return
            detector.setParameter(parameterName, value)
        except Exception:
            self._logger.error(
                f'Failed to set focus-camera parameter {parameterName!r}',
                exc_info=True,
            )
        finally:
            # setParameter may update several related/read-only parameters.
            # Always show the hardware/manager readback rather than assuming
            # the value requested by the GUI is the value that stuck.
            self._refreshFocusCameraSettings()

    def _runFocusCameraAction(self, actionName):
        """Run an action exposed by the current focus-camera manager."""
        try:
            detector = self._master.detectorsManager[self.camera]
            detector.actions[actionName].func()
        except Exception:
            self._logger.error(
                f'Failed to run focus-camera action {actionName!r}',
                exc_info=True,
            )
        finally:
            self._refreshFocusCameraSettings()

    # ------------------------------------------------------------------
    # Focus-camera ROI
    # ------------------------------------------------------------------

    def _focusCameraRoiOperationAllowed(self) -> bool:
        """Return whether changing the focus-camera geometry is safe now."""
        if self.__dict__.get('_focusCalibrationActive', False):
            self._warnFocusCameraRoi(
                'ROI unavailable',
                'The focus-camera ROI cannot be changed while focus calibration is running.'
            )
            return False
        if (
            self.__dict__.get('locked', False)
            or self.__dict__.get('aboutToLock', False)
            or self.__dict__.get('_suspendedLock', False)
        ):
            self._warnFocusCameraRoi(
                'ROI unavailable',
                'Unlock the focus lock before changing the focus-camera ROI.'
            )
            return False
        if self.__dict__.get('_focusCameraStopPending', False):
            self._warnFocusCameraRoi(
                'Camera still stopping',
                'The focus camera is still stopping. Apply the ROI after that operation completes.'
            )
            return False
        try:
            detectors = self._master.detectorsManager
            if not detectors[self.camera].croppable:
                self._warnFocusCameraRoi(
                    'ROI unavailable',
                    'The configured focus camera does not support cropping.'
                )
                return False
            activeLeases = getattr(detectors, 'activeAcquisitionLeases', lambda: ())()
            ownHandle = self.__dict__.get('_focusAcqHandle')
            otherUsers = [
                handle for handle in activeLeases
                if handle is not ownHandle and self.camera in handle.detectorNames
            ]
            if otherUsers:
                self._warnFocusCameraRoi(
                    'ROI unavailable',
                    'The focus camera is currently used by another acquisition. '
                    'Stop that acquisition before changing its ROI.'
                )
                return False
        except Exception:
            return False
        return True

    def _warnFocusCameraRoi(self, title, message):
        self._logger.warning(message)
        try:
            guitools.showWarning(self._widget, title, message)
        except Exception:
            # Warning dialogs are best-effort (notably in headless tests).
            pass

    def _focusCameraFrameValues(self):
        tree = self.__dict__.get('_focusCameraSettingsTree')
        if tree is None:
            return None
        frame = tree.p.param('Image frame')
        return tuple(
            int(round(frame.param(name).value()))
            for name in ('X0', 'Y0', 'Width', 'Height')
        )

    def _focusCameraFrameFieldChanged(self, _name=None):
        """Keep a graphical ROI and the numeric fields in sync while editing."""
        if self.__dict__.get('_focusCameraSettingsUpdating', False):
            return
        if not self.__dict__.get('_focusRoiEditing', False):
            return
        values = self._focusCameraFrameValues()
        if values is None:
            return
        self._focusRoiSelection = self._clampFocusCameraRoi(values)
        self._syncFocusCameraRoiOverlayFromSelection()

    def _clampFocusCameraRoi(self, roi):
        detector = self._master.detectorsManager[self.camera]
        fullW, fullH = (int(detector.fullShape[0]), int(detector.fullShape[1]))
        x, y, w, h = (int(round(v)) for v in roi)
        x = max(0, min(x, max(0, fullW - 1)))
        y = max(0, min(y, max(0, fullH - 1)))
        w = max(1, min(w, fullW - x))
        h = max(1, min(h, fullH - y))
        return (x, y, w, h)

    def _queueFocusCameraPostStopAction(self, action) -> bool:
        """Run ``action`` only after the focus worker can no longer touch camera.

        This is also the continuation point for a camera SDK read that outlives
        the bounded stop wait. The existing FOCUS lease is retained until the
        worker finishes, so ROI changes can never race an in-flight frame read.
        """
        if self.__dict__.get('_shutdownComplete', False):
            return False
        if self.__dict__.get('_focusCameraStopPending', False):
            return False
        if self.__dict__.get('_focusCameraPostStopAction') is not None:
            return False

        self._focusCameraPostStopAction = action
        processThread = self.__dict__.get(
            '_FocusLockController__processDataThread'
        )
        if self.focusCameraAcquisitionActive() or self._threadIsRunning(processThread):
            self._stopFocusCameraAcquisition()
        else:
            self._runFocusCameraPostStopAction()
        return True

    def _runFocusCameraPostStopAction(self):
        action = self.__dict__.get('_focusCameraPostStopAction')
        if action is None:
            return
        self._focusCameraPostStopAction = None
        if self.__dict__.get('_shutdownComplete', False):
            return
        try:
            action()
        except Exception:
            self._logger.error(
                'Focus-camera operation failed after acquisition stopped',
                exc_info=True,
            )

    def applyFocusCameraROI(self):
        """Apply numeric/graphical focus-camera ROI through a safe stop boundary."""
        if not self._focusCameraRoiOperationAllowed():
            return
        requested = self._focusCameraFrameValues()
        if requested is None:
            return
        if requested[2] <= 0 or requested[3] <= 0:
            self._warnFocusCameraRoi(
                'ROI not applied', 'Focus-camera ROI width and height must be positive.'
            )
            return
        self._queueFocusCameraRoiApply(self._clampFocusCameraRoi(requested))

    def applyFocusCameraFullChip(self):
        """Remove the focus-camera crop using the normal safe ROI lifecycle."""
        if not self._focusCameraRoiOperationAllowed():
            return
        detector = self._master.detectorsManager[self.camera]
        requested = (
            0, 0, int(detector.fullShape[0]), int(detector.fullShape[1])
        )
        self._queueFocusCameraRoiApply(requested)

    def _queueFocusCameraRoiApply(self, requested):
        session = self.__dict__.get('_focusRoiSession')
        if session is not None:
            restartAfter = bool(session['restoreAcquisition'])
            restoreOnFailure = tuple(session['original'])
        else:
            restartAfter = self.focusCameraAcquisitionActive()
            detector = self._master.detectorsManager[self.camera]
            restoreOnFailure = tuple(detector.frameStart) + tuple(detector.shape)

        queued = self._queueFocusCameraPostStopAction(
            lambda: self._applyFocusCameraRoiStopped(
                requested, restartAfter, restoreOnFailure
            )
        )
        if not queued:
            self._warnFocusCameraRoi(
                'ROI not applied', 'Another focus-camera operation is still pending.'
            )

    def _applyFocusCameraRoiStopped(self, requested, restartAfter, restoreOnFailure):
        detector = self._master.detectorsManager[self.camera]
        try:
            detector.crop(*requested)
            actual = tuple(detector.frameStart) + tuple(detector.shape)
        except Exception as e:
            self._logger.error(
                f'Could not apply focus-camera ROI {requested}: {e}',
                exc_info=True,
            )
            # A multi-register camera may have changed geometry before rejecting
            # the request. Restore the last known-good focus ROI if possible.
            try:
                detector.crop(*restoreOnFailure)
            except Exception:
                self._logger.error(
                    f'Could not restore focus-camera ROI {restoreOnFailure}',
                    exc_info=True,
                )
            self._endFocusCameraRoiSession()
            self._refreshFocusCameraSettings()
            if restartAfter:
                self._startFocusCameraAcquisition()
            self._warnFocusCameraRoi(
                'ROI not applied',
                f'The focus camera did not accept the requested ROI: {e}'
            )
            return

        self._persistFocusCameraRoi(actual)
        self._endFocusCameraRoiSession()
        self._refreshFocusCameraSettings()
        if restartAfter:
            self._startFocusCameraAcquisition()

    def beginFocusCameraROI(self):
        """Enter graphical ROI editing on a temporary full-chip live preview."""
        if self.__dict__.get('_focusRoiEditing', False):
            return
        if not self._focusCameraRoiOperationAllowed():
            return

        detector = self._master.detectorsManager[self.camera]
        original = tuple(detector.frameStart) + tuple(detector.shape)
        self._focusRoiSession = {
            'original': original,
            'restoreAcquisition': self.focusCameraAcquisitionActive(),
        }
        self._focusRoiSelection = original
        self._focusRoiEditing = True
        try:
            self._widget.setFocusCameraRoiEditing(True)
        except AttributeError:
            pass
        self._syncFocusCameraUi(self.focusCameraAcquisitionActive(), toggleEnabled=False)

        queued = self._queueFocusCameraPostStopAction(
            self._startFocusCameraRoiPreview
        )
        if not queued:
            self._endFocusCameraRoiSession()
            self._warnFocusCameraRoi(
                'ROI editor unavailable',
                'Another focus-camera operation is still pending.'
            )

    def _startFocusCameraRoiPreview(self):
        detector = self._master.detectorsManager[self.camera]
        session = self.__dict__.get('_focusRoiSession')
        if session is None:
            return
        full = (0, 0, int(detector.fullShape[0]), int(detector.fullShape[1]))
        try:
            detector.crop(*full)
        except Exception as e:
            self._logger.error(
                f'Could not open full-chip focus-camera ROI preview: {e}',
                exc_info=True,
            )
            self._endFocusCameraRoiSession()
            if session['restoreAcquisition']:
                self._startFocusCameraAcquisition()
            self._warnFocusCameraRoi(
                'ROI editor unavailable',
                f'The focus camera could not switch to full-frame preview: {e}'
            )
            return

        # The numeric fields remain the ROI being edited, not the temporary
        # full-frame hardware geometry used only as a preview canvas.
        self._refreshFocusCameraSettings()
        if not self._startFocusCameraAcquisition():
            try:
                detector.crop(*session['original'])
            except Exception:
                self._logger.error(
                    'Could not restore focus-camera ROI after preview start failed',
                    exc_info=True,
                )
            self._endFocusCameraRoiSession()
            self._refreshFocusCameraSettings()
            self._warnFocusCameraRoi(
                'ROI editor unavailable',
                'The focus camera could not start the full-frame live preview.'
            )
            return
        self._syncFocusCameraUi(True, toggleEnabled=False)

    def abortFocusCameraROI(self):
        """Cancel graphical editing, or discard unapplied numeric ROI edits."""
        session = self.__dict__.get('_focusRoiSession')
        if session is None:
            self._refreshFocusCameraSettings()
            return
        if self.__dict__.get('_focusCameraStopPending', False):
            return

        restartAfter = bool(session['restoreAcquisition'])
        original = tuple(session['original'])
        queued = self._queueFocusCameraPostStopAction(
            lambda: self._restoreFocusCameraRoiStopped(original, restartAfter)
        )
        if not queued:
            self._warnFocusCameraRoi(
                'ROI not restored', 'Another focus-camera operation is still pending.'
            )

    def _restoreFocusCameraRoiStopped(self, original, restartAfter):
        detector = self._master.detectorsManager[self.camera]
        try:
            detector.crop(*original)
        except Exception as e:
            self._logger.error(
                f'Could not restore focus-camera ROI {original}: {e}',
                exc_info=True,
            )
            self._warnFocusCameraRoi(
                'ROI not restored',
                f'The focus camera did not accept its previous ROI: {e}'
            )
        self._endFocusCameraRoiSession()
        self._refreshFocusCameraSettings()
        if restartAfter:
            self._startFocusCameraAcquisition()

    def _endFocusCameraRoiSession(self):
        self._focusRoiEditing = False
        self._focusRoiSession = None
        self._focusRoiSelection = None
        self._focusRoiDisplayShape = None
        try:
            self._widget.hideFocusCameraROI()
            self._widget.setFocusCameraRoiEditing(False)
        except AttributeError:
            pass
        # _finishFocusCameraStop() may have synchronized the controls while
        # ROI editing was still active, leaving Start Cam disabled. Re-sync
        # after clearing the editing flag so a camera that should remain
        # stopped is operable again.
        self._syncFocusCameraUi(self.focusCameraAcquisitionActive())

    def _focusCameraPresets(self, detector):
        """The saved frame modes offered for the focus camera (read-only
        here): the register's and the setup's, for it and fitting its chip."""
        from imswitch.imcontrol.model.roi_presets import RoiPresetStore
        store = RoiPresetStore.load(self._setupInfo)
        names = store.namesFor(self.camera, getattr(detector, 'fullShape', None))
        return {name: store.get(name) for name in names}

    def _persistFocusCameraRoi(self, roi):
        """Persist only hardware-read-back geometry, never the requested ROI."""
        x, y, w, h = (int(v) for v in roi)
        self.cropFrame = (x, y, w, h)
        focusLock = getattr(self._setupInfo, 'focusLock', None)
        if focusLock is None:
            return
        self._setupInfo.focusLock = dataclasses.replace(
            focusLock,
            frameCropx=x,
            frameCropy=y,
            frameCropw=w,
            frameCroph=h,
        )
        try:
            configfiletools.saveSetupInfo(
                configfiletools.loadOptions()[0], self._setupInfo,
                sections=[('focusLock', key) for key in
                          ('frameCropx', 'frameCropy', 'frameCropw', 'frameCroph')],
            )
        except Exception:
            self._logger.error(
                'Focus-camera ROI was applied but could not be saved to setup',
                exc_info=True,
            )

    def _focusCameraSensorRoiToDisplay(self, roi, displayShape, fullShape):
        x, y, w, h = (float(v) for v in roi)
        displayW, displayH = (float(displayShape[0]), float(displayShape[1]))
        fullW, fullH = (float(fullShape[0]), float(fullShape[1]))
        if displayW <= 0 or displayH <= 0 or fullW <= 0 or fullH <= 0:
            return (0.0, 0.0), (1.0, 1.0)
        # FocusLock displays numpy axis 0 along the ViewBox X axis (the
        # vertical focus line is positioned from an axis-0 centroid). Camera
        # frames arrive as (sensor Y, sensor X). swapImageAxes transposes them
        # to (sensor X, sensor Y), so the transposed case maps directly while
        # the ordinary case exchanges X/Y here.
        if self._setupInfo.focusLock.swapImageAxes:
            return (
                (x * displayW / fullW, y * displayH / fullH),
                (w * displayW / fullW, h * displayH / fullH),
            )
        return (
            (y * displayW / fullH, x * displayH / fullW),
            (h * displayW / fullH, w * displayH / fullW),
        )

    def _focusCameraDisplayRoiToSensor(self, position, size):
        detector = self._master.detectorsManager[self.camera]
        displayShape = self.__dict__.get('_focusRoiDisplayShape')
        if displayShape is None:
            return None
        displayW, displayH = (float(displayShape[0]), float(displayShape[1]))
        fullW, fullH = (float(detector.fullShape[0]), float(detector.fullShape[1]))
        if displayW <= 0 or displayH <= 0:
            return None
        dx, dy = position
        dw, dh = size
        if self._setupInfo.focusLock.swapImageAxes:
            roi = (
                dx * fullW / displayW,
                dy * fullH / displayH,
                dw * fullW / displayW,
                dh * fullH / displayH,
            )
        else:
            roi = (
                dy * fullW / displayH,
                dx * fullH / displayW,
                dh * fullW / displayH,
                dw * fullH / displayW,
            )
        return self._clampFocusCameraRoi(roi)

    def _focusCameraRoiGraphicsChanged(self, *_args):
        if not self.__dict__.get('_focusRoiEditing', False):
            return
        try:
            selection = self._widget.getFocusCameraROISelection()
        except AttributeError:
            return
        if selection is None:
            return
        roi = self._focusCameraDisplayRoiToSensor(*selection)
        if roi is None:
            return
        self._focusRoiSelection = roi
        self._focusCameraSettingsUpdating = True
        try:
            detector = self._master.detectorsManager[self.camera]
            self._widget.updateFocusCameraFrameReadback(
                detectorModel=detector.model,
                binning=detector.binning,
                frameStart=roi[:2],
                shape=roi[2:],
                fullShape=detector.fullShape,
            )
        finally:
            self._focusCameraSettingsUpdating = False

    def _syncFocusCameraRoiOverlayFromSelection(self):
        if not self.__dict__.get('_focusRoiEditing', False):
            return
        displayShape = self.__dict__.get('_focusRoiDisplayShape')
        roi = self.__dict__.get('_focusRoiSelection')
        if displayShape is None or roi is None:
            return
        detector = self._master.detectorsManager[self.camera]
        position, size = self._focusCameraSensorRoiToDisplay(
            roi, displayShape, detector.fullShape
        )
        try:
            self._widget.setFocusCameraROISelection(position, size)
        except AttributeError:
            pass

    def _updateFocusCameraRoiOverlayForImage(self, img):
        if not self.__dict__.get('_focusRoiEditing', False):
            return
        if np.ndim(img) < 2:
            return
        displayShape = (int(img.shape[0]), int(img.shape[1]))
        previousShape = self.__dict__.get('_focusRoiDisplayShape')
        self._focusRoiDisplayShape = displayShape
        roi = self.__dict__.get('_focusRoiSelection')
        if roi is None:
            return
        detector = self._master.detectorsManager[self.camera]
        position, size = self._focusCameraSensorRoiToDisplay(
            roi, displayShape, detector.fullShape
        )
        graphics = getattr(self._widget, 'focusCameraROI', None)
        if graphics is None:
            try:
                graphics = self._widget.showFocusCameraROI(
                    position, size, displayShape
                )
                graphics.sigRegionChanged.connect(
                    self._focusCameraRoiGraphicsChanged
                )
            except AttributeError:
                return
        elif previousShape != displayShape:
            # A binning/backend change can alter the full-preview image size.
            # Re-express the same sensor ROI in the new display coordinates.
            try:
                self._widget.showFocusCameraROI(
                    position, size, displayShape
                )
            except AttributeError:
                pass

    # ------------------------------------------------------------------
    # Focus-camera acquisition ownership
    # ------------------------------------------------------------------

    def focusCameraAcquisitionActive(self) -> bool:
        """Return whether the focus camera is available to Focus Lock."""
        return (
            self.__dict__.get('_focusAcqHandle') is not None
            and not self.__dict__.get('_focusCameraStopPending', False)
        )

    def _syncFocusCameraUi(self, active: bool, *, toggleEnabled=None):
        """Keep camera-acquisition and dependent controls consistent."""
        widget = self.__dict__.get('_widget')
        if widget is None:
            return
        try:
            widget.setFocusCameraActive(active)
        except AttributeError:
            button = getattr(widget, 'cameraAcqButton', None)
            if button is not None:
                try:
                    button.setChecked(bool(active))
                except Exception:
                    pass
        except Exception:
            self._logger.error(
                'Failed to update focus-camera acquisition button',
                exc_info=True,
            )

        roiEditing = self.__dict__.get('_focusRoiEditing', False)
        if toggleEnabled is None:
            toggleEnabled = (
                not self.__dict__.get('_focusCalibrationActive', False)
                and not self.__dict__.get('_focusCameraStopPending', False)
                and not roiEditing
            )
        cameraButton = getattr(widget, 'cameraAcqButton', None)
        if cameraButton is not None:
            try:
                cameraButton.setEnabled(bool(toggleEnabled))
            except Exception:
                pass

        calibrationActive = self.__dict__.get(
            '_focusCalibrationActive', False
        )
        lockButton = getattr(widget, 'lockButton', None)
        if lockButton is not None:
            try:
                lockButton.setEnabled(bool(active) and not roiEditing and not calibrationActive)
            except Exception:
                pass
        calibButton = getattr(widget, 'focusCalibButton', None)
        if calibButton is not None:
            try:
                calibButton.setEnabled(
                    bool(active) and not calibrationActive and not roiEditing
                )
            except Exception:
                pass

    def _startFocusCameraAcquisition(self) -> bool:
        """Acquire the FOCUS lease and start a fresh camera worker.

        ``ProcessDataThread`` is intentionally recreated after every stop. A
        fresh worker has no stale result or stop event from the previous camera
        session and mirrors the replaceable-backend semantics used by camera
        reconnect.
        """
        if self.__dict__.get('_shutdownComplete', False):
            return False
        if self.__dict__.get('_focusCalibrationActive', False):
            self._logger.warning(
                'Focus-camera acquisition cannot be changed while focus '
                'calibration is running.'
            )
            self._syncFocusCameraUi(True, toggleEnabled=False)
            return False
        if self.__dict__.get('_focusCameraStopPending', False):
            self._logger.warning(
                'Focus-camera acquisition is still stopping; wait for the '
                'camera worker to finish.'
            )
            self._syncFocusCameraUi(False, toggleEnabled=False)
            return False
        if self._focusAcqHandle is not None:
            self._syncFocusCameraUi(True)
            return True

        try:
            self._focusAcqHandle = self._master.detectorsManager.acquire(
                [self.camera], LeasePurpose.FOCUS
            )
            processThread = ProcessDataThread(self)
            self.__processDataThread = processThread
            processThread.start()
            self.timer.start(int(self.focusTime))
        except Exception:
            self._logger.error(
                f'Failed to start focus-camera acquisition for {self.camera}',
                exc_info=True,
            )
            thread = self.__dict__.get(
                '_FocusLockController__processDataThread'
            )
            if thread is not None:
                try:
                    thread.stop()
                    thread.quit()
                except Exception:
                    pass
            self.__processDataThread = None
            self._releaseFocusLease()
            self._syncFocusCameraUi(False)
            return False

        self._refreshFocusCameraSettings()
        self._syncFocusCameraUi(True)
        return True

    def _finishFocusCameraStop(self):
        """Release ownership once the frame worker can no longer touch it."""
        processThread = self.__dict__.get(
            '_FocusLockController__processDataThread'
        )
        if self._threadIsRunning(processThread):
            return
        self.__processDataThread = None
        self._releaseFocusLease()
        self._focusCameraStopPending = False
        if self.__dict__.get('_shutdownComplete', False):
            self._focusCameraPostStopAction = None
            return
        self._syncFocusCameraUi(False)
        self._runFocusCameraPostStopAction()

    def _stopFocusCameraAcquisition(self) -> bool:
        """Stop the camera worker before releasing its FOCUS lease.

        If an SDK read outlives the bounded wait, the lease is deliberately
        retained and the acquisition button stays disabled until the worker's
        ``finished`` signal arrives. That keeps detector reconnect blocked
        while an old backend may still be in use.
        """
        if self.__dict__.get('_focusCalibrationActive', False):
            self._logger.warning(
                'Focus-camera acquisition cannot be stopped while focus '
                'calibration is running.'
            )
            self._syncFocusCameraUi(True, toggleEnabled=False)
            return False

        # Turning the camera off is explicit abandonment of any current or
        # scan-suspended lock intent. A later scan end must not silently relock
        # against a camera the user deliberately stopped.
        self.unlockFocus()
        self._publishFocusLockState()

        timer = self.__dict__.get('timer')
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass

        processThread = self.__dict__.get(
            '_FocusLockController__processDataThread'
        )
        if processThread is None:
            self._finishFocusCameraStop()
            return True

        self._focusCameraStopPending = True
        self._syncFocusCameraUi(False, toggleEnabled=False)
        try:
            processThread.stop()
            processThread.quit()
            if self._waitForThread(processThread):
                self._finishFocusCameraStop()
                return True

            processThread.finished.connect(self._finishFocusCameraStop)
            if not self._threadIsRunning(processThread):
                self._finishFocusCameraStop()
            else:
                self._logger.warning(
                    'Focus-camera worker is still stopping; retaining its '
                    'detector lease until the active camera call returns.'
                )
            return False
        except Exception:
            self._logger.error(
                'Failed while stopping focus-camera acquisition',
                exc_info=True,
            )
            if not self._threadIsRunning(processThread):
                self._finishFocusCameraStop()
            return False

    def toggleFocusCameraAcquisition(self, active):
        """Handle the Focus Lock camera acquisition toggle button."""
        if active:
            self._startFocusCameraAcquisition()
        else:
            self._stopFocusCameraAcquisition()

    # ------------------------------------------------------------------
    # Scan arbitration
    # ------------------------------------------------------------------

    def scanUnlockFocus(self):
        """``sigScanStarting``: yield the actuator before the scan takes it.

        Suspension is unconditional here because participation is not knowable
        yet -- ``sigScanStarting`` is published from ``_beginScanRun``, before
        the scan controller has even read its parameters. Yielding costs
        microseconds when the scan turns out to be harmless
        (``scanActuatorsResolved`` hands it straight back), and is the only
        safe order when it is not.
        """
        if self.__dict__.get('_shutdownComplete', False):
            return
        if not self.scanBlockEnabled():
            return

        self._scanSuspendDepth += 1
        # Deliberately no early-out on a nested start. An earlier concurrent
        # scan may have proved itself harmless and handed the lock back; this
        # new one is unknown until its own actuator list arrives, so it has to
        # yield again. Re-capturing the setpoint is safe: either the lock is
        # already suspended (nothing to capture) or it was re-engaged on the
        # same setpoint we stored.
        self._scanOwnsFocusActuator = True
        self._reacquireFailed = False
        # Sticky: once a lock has been yielded it stays wanted until the run
        # terminal or an explicit unlock. A nested start sees `locked` already
        # False and must not read that as "there was nothing to give up".
        self._suspendedLock = (
            self._suspendedLock or bool(self.locked) or bool(self.aboutToLock)
        )
        if self.locked and getattr(self, 'pi', None) is not None:
            self._preScanSetPoint = self.pi.setPoint
        elif self._preScanSetPoint is None:
            self._preScanSetPoint = self.setPointSignal

        self.locked = False
        engine = self.__dict__.get('_flEngine')
        if engine is not None and engine.mode != flq.LOCKED:
            # Holding / paused / relocking ends: the scan owns the axis now and
            # reacquisition afterwards re-engages on the captured setpoint.
            if engine.mode == flq.RELOCKING:
                self._completeResume('failed', 'a scan took the focus axis')
            engine.reengage(self._preScanSetPoint if self._preScanSetPoint is not None
                            else self.setPointSignal)
        self._clearPendingCorrection()
        # Finding 5: without this, a pending "about to lock" kept running
        # through the scan and could re-engage mid-waveform, capturing its
        # setpoint from a scan-displaced position.
        self.aboutToLock = False
        self._lastPIUpdate = None
        self._endReacquire(notify=False)
        # A correction already on its way to the actuator must land before
        # the scan takes the axis, as it did when it was sent from here.
        # Bounded for the same reason as the calibration wait below.
        if not self.waitForFocusMoves():
            self._logger.error(
                'A focus-lock Z command did not finish before the scan '
                'started; the two may briefly drive the axis together.'
            )
        self._cancelCalibrationForScan()
        self._publishFocusLockState()

    def _cancelCalibrationForScan(self):
        """Abandon a calibration sweep that a scan is about to interrupt.

        Calibration drives the focus axis with absolute moves from a worker
        thread and had no scan interlock at all, so it would keep stepping
        straight through the waveform.
        """
        calibThread = self.__dict__.get(
            '_FocusLockController__focusCalibThread'
        )
        if calibThread is None:
            return
        try:
            if not calibThread.isRunning():
                return
            calibThread.stopAndYieldActuator()
            # Wait for it to actually leave the axis. Setting the flag and
            # returning would let the scan start while a setAbsolutePosition
            # was still in flight, so the two would drive the piezo together.
            # Bounded: blocking a scan indefinitely on a wedged serial call is
            # worse than the overlap it prevents.
            if not self._waitForThread(calibThread):
                self._logger.error(
                    'Focus calibration did not release the axis before the '
                    'scan started; the two may briefly drive it together.'
                )
        except Exception:
            self._logger.error(
                'Failed to cancel focus calibration for an imminent scan',
                exc_info=True,
            )

    def scanActuatorsResolved(self, actuators):
        """``sigScanActuatorsResolved``: hand the actuator back if it is safe.

        Only ever *releases* a suspension. A scan that cannot reach our axis
        never needed one, and this normally lands in the same synchronous call
        stack as the suspend, so the lock is not meaningfully interrupted.
        """
        if self.__dict__.get('_shutdownComplete', False):
            return
        if self._scanSuspendDepth != 1 or not self._scanOwnsFocusActuator:
            # Exactly one scan active, or we cannot reason about it. A single
            # flag cannot say "every concurrent scan is harmless", and getting
            # that wrong means correcting into a live waveform -- so with more
            # than one in flight the lock simply stays yielded.
            return
        if self.scanTouchesFocusActuator(actuators):
            return

        self._scanOwnsFocusActuator = False
        if self._suspendedLock:
            # Nothing moved our axis, so there is nothing to reacquire.
            self._reengageLock(setPoint=self._preScanSetPoint)
        self._publishFocusLockState()

    def scanLockFocus(self):
        """``sigScanEnded``: the scan is over on every terminal path."""
        if self.__dict__.get('_shutdownComplete', False):
            return
        if self._scanSuspendDepth <= 0:
            # A run we never yielded to (suspension disabled, or an unpaired
            # end from an external workflow). Resuming here would re-engage the
            # loop while some other scan is still driving the actuator.
            return

        self._scanSuspendDepth -= 1
        if self._scanSuspendDepth > 0:
            return

        suspendedLock = self._suspendedLock
        conflicted = self._scanOwnsFocusActuator
        self._suspendedLock = False
        self._scanOwnsFocusActuator = True

        if not suspendedLock:
            self._preScanSetPoint = None
            self._publishFocusLockState()
            return
        if not conflicted:
            # Released early by scanActuatorsResolved; already re-engaged.
            self._preScanSetPoint = None
            self._publishFocusLockState()
            return
        self._beginReacquire()

    def scanBlockEnabled(self) -> bool:
        """Whether scans may suspend the lock.

        Defaults to enabled. The widget's checkbox is now an opt-*out*: it used
        to be an unchecked, unpersisted opt-in, so a fresh session silently
        allowed an active lock to fight a Z scan.
        """
        widget = self.__dict__.get('_widget')
        scanBlock = getattr(widget, 'ScanBlock', None)
        if scanBlock is None:
            return True
        try:
            return bool(scanBlock.isChecked())
        except Exception:
            return True

    def scanTouchesFocusActuator(self, actuators) -> bool:
        """Whether ``actuators`` can reach the actuator the lock drives.

        Conservative by construction: anything unknown counts as a conflict.

        1. The lock's own positioner is in the list.
        2. Both sides declare ``physicalActuator`` and the ids match. Declaring
           *different* ids is the explicit way to say two Z positioners really
           are separate devices, and skips rule 3 for that positioner.
        3. Otherwise, a scanned positioner carries the lock's axis. This is
           what catches the case the whole mechanism exists for -- an analog
           scanner and a serial positioner addressing one physical piezo under
           two names -- with no configuration at all.
        """
        names = [str(name) for name in (actuators or [])
                 if name and str(name) != 'None']
        if not names:
            return True
        if self.positioner in names:
            return True

        focusActuator = self._physicalActuatorOf(self.positioner)
        for name in names:
            otherActuator = self._physicalActuatorOf(name)
            if focusActuator is not None and otherActuator is not None:
                if focusActuator == otherActuator:
                    return True
                continue
            if self._carriesFocusAxis(name):
                return True
        return False

    def _physicalActuatorOf(self, positionerName):
        info = self._setupInfo.positioners.get(positionerName)
        actuator = getattr(info, 'physicalActuator', None) if info else None
        return str(actuator) if actuator else None

    def _focusAxisName(self):
        """The lock's axis as a name, resolving an index against its own axes."""
        axis = self.positionerAxis
        if not isinstance(axis, int):
            return str(axis) if axis is not None else None
        ownInfo = self._setupInfo.positioners.get(self.positioner)
        ownAxes = list(getattr(ownInfo, 'axes', None) or [])
        return str(ownAxes[axis]) if 0 <= axis < len(ownAxes) else None

    def _carriesFocusAxis(self, positionerName) -> bool:
        info = self._setupInfo.positioners.get(positionerName)
        if info is None:
            return True
        axisName = self._focusAxisName()
        if axisName is None:
            return True
        return axisName in [str(a) for a in (getattr(info, 'axes', None) or [])]

    # ------------------------------------------------------------------
    # Reacquisition barrier
    # ------------------------------------------------------------------

    def _reacquireDeadlineS(self):
        """Seconds the barrier gets: the settle allowance plus its sample window.

        A window of ``reacquireSampleCount`` estimates takes
        ``reacquireSampleCount / updateFreq`` seconds however fast the piezo
        settles; a deadline that did not include it was structurally
        impossible on any focus camera slower than 5 Hz.
        """
        try:
            rate = float(self.updateFreq)
        except Exception:
            rate = 0.0  # a controller built without a setup (test doubles)
        window = self.reacquireSampleCount / rate if rate > 0 else 0.0
        return float(self.reacquireTimeoutS) + window

    def _beginReacquire(self):
        """Wait for the signal to come back before correcting against it."""
        self._reacquireSamples = np.full(self.reacquireSampleCount, np.nan)
        self._reacquireDeadline = perf_counter() + self._reacquireDeadlineS()
        self._reacquireFailed = False
        self._reacquireDone.clear()
        self.aboutToLock = True
        self._publishFocusLockState()

    def _endReacquire(self, *, notify=True):
        """Leave the reacquiring state, however it ended.

        Deliberately does not touch ``_preScanSetPoint``: callers own that,
        and one of them (``scanUnlockFocus``) captures it immediately before
        calling here.
        """
        self.aboutToLock = False
        self._reacquireDeadline = None
        self._reacquireSamples = None
        self._reacquireDone.set()
        if notify:
            self._publishFocusLockState()

    def _reengageLock(self, setPoint=None):
        """Re-arm with a *fresh* controller, never a retained one.

        Flipping ``locked`` back on kept the pre-scan integrator: its retained
        output was applied again as a relative move, and its stale
        ``lastError`` turned the entire scan-induced excursion into one
        derivative kick on the first tick -- reliably large enough to trip the
        safety threshold, and before Phase 1 to be issued as a real move.
        """
        target = self.setPointSignal if setPoint is None else setPoint
        try:
            kp, ki = self._panelGains(self._widget)
        except (ValueError, AttributeError):
            self._logger.warning(
                'Focus lock could not read its PI gains while re-engaging; '
                'leaving the lock off.'
            )
            self._preScanSetPoint = None
            self._endReacquire(notify=False)
            self._reacquireFailed = True
            self._setLockButton(checked=False)
            self._publishFocusLockState()
            return

        # Deliberately no positioner read here. ``lockPosition`` is write-only
        # state -- its only reader was the distance calculation that was
        # commented out along with the position polling -- so querying it would
        # cost an RS232 round trip on the GUI thread for every tile in a run,
        # to store a number nothing consults.
        self.pi = PI(target, 0.001, kp, ki, nominalDt=self.focusTime / 1000.0)
        self._lastPIUpdate = None
        self._clearPendingCorrection()
        self._lockEngine().reengage(target)
        self.locked = True
        self._reacquireFailed = False
        self._endReacquire(notify=False)
        self._setLockButton(checked=True)
        self._publishFocusLockState()

    def focusLockState(self) -> str:
        """Current lifecycle state -- see the ``STATE_*`` constants."""
        engine = self.__dict__.get('_flEngine')
        if self.locked:
            mode = engine.mode if engine is not None else flq.LOCKED
            return {flq.HOLDING: STATE_HOLDING, flq.PAUSED: STATE_PAUSED,
                    flq.RELOCKING: STATE_RELOCKING}.get(mode, STATE_LOCKED)
        if self.aboutToLock:
            return STATE_REACQUIRING
        if (
            self.__dict__.get('_scanSuspendDepth', 0) > 0
            and self.__dict__.get('_suspendedLock', False)
        ):
            # Only when a lock is actually being held for us. A scan running
            # while the user never asked for a lock is not "suspended".
            return STATE_SUSPENDED
        if engine is not None and engine.lost:
            # Held too long, or a relock failed: not correcting, but the
            # setpoint and reference are kept for Re-lock.
            return STATE_LOST
        if self.__dict__.get('_reacquireFailed', False):
            # Distinct from UNLOCKED on purpose: the operator asked for a lock
            # and does not have one, which is not the same as never asking.
            return STATE_REACQUIRE_FAILED
        return STATE_UNLOCKED

    @APIExport(runOnUIThread=True)
    def getFocusLockState(self) -> str:
        """ The focus lock's state: ``'unlocked'``, ``'locked'``,
        ``'suspended'`` (a scan owns the focus axis and the lock is held for
        it), ``'reacquiring'`` (the scan is over and the lock waits for the
        signal to come back), ``'reacquire-failed'``, ``'holding'`` (frames
        not trustworthy: Z frozen, setpoint kept), ``'lost'`` (held too long
        or a relock failed; setpoint kept), ``'paused'`` (pauseFocusLock) or
        ``'relocking'`` (stepping back to the setpoint). """
        return self.focusLockState()

    @APIExport(runOnUIThread=True)
    def isFocusLocked(self) -> bool:
        """ Whether the focus is locked and correcting right now (not
        holding, paused or relocking). """
        return self.focusLockState() == STATE_LOCKED

    @APIExport(runOnUIThread=True)
    def setFocusCameraActive(self, active: bool) -> None:
        """ Starts or stops the focus camera (the camera button of the Focus
        Lock widget). A lock needs it running. """
        self.toggleFocusCameraAcquisition(bool(active))

    @APIExport(runOnUIThread=True)
    def setFocusLocked(self, locked: bool) -> None:
        """ Locks the focus where it is (True) or releases it (False), as the
        widget's **Lock**/**Unlock** button does. A lock asked for while a
        scan owns the focus axis is engaged when the scan ends
        (waitForFocusLock waits for that). Raises RuntimeError when the focus
        camera is off. """
        if locked and not self.focusCameraAcquisitionActive():
            raise RuntimeError(
                'The focus camera is off; start it with setFocusCameraActive(True) first'
            )
        self._setLockButton(checked=bool(locked))
        self.toggleFocus()

    @APIExport()
    def waitForFocusLock(self, timeout: float = 10.0) -> bool:
        """ Blocks until a lock that was asked for is engaged, at most
        ``timeout`` seconds: after a scan that owned the focus axis, say.
        Returns whether the focus is locked; True at once when no lock was
        asked for. Call it from a script, not from the GUI thread. """
        return self.waitForFocusReacquired(float(timeout))

    def waitForFocusReacquired(self, timeoutS: float = 10.0) -> bool:
        """Block for a requested re-lock; succeed immediately if none exists.

        For orchestrators -- a tiling run that must not start the next tile
        while a previously active lock is still reacquiring. An intentionally
        unlocked (or camera-off) Focus Lock has nothing to reacquire and must
        not hold the workflow barrier. Never call this from the GUI thread:
        the barrier is advanced by ``update``, which runs there.
        """
        engine = self.__dict__.get('_flEngine')
        lockWanted = bool(
            self.locked
            or self.aboutToLock
            or self.__dict__.get('_suspendedLock', False)
            or self.__dict__.get('_reacquireFailed', False)
            or (engine is not None and engine.lost)
        )
        if not lockWanted:
            return True
        deadline = perf_counter() + float(timeoutS)
        done = self.__dict__.get('_reacquireDone')
        if done is not None:
            done.wait(timeoutS)
        # A lock that is holding or relocking may still come back by itself
        # within the time left; paused and lost never do without a caller.
        while self.focusLockState() in (STATE_HOLDING, STATE_RELOCKING):
            remaining = deadline - perf_counter()
            if remaining <= 0:
                break
            threading.Event().wait(min(0.02, remaining))
        return self.focusLockState() == STATE_LOCKED

    # ------------------------------------------------------------------
    # Pause / resume / relock for orchestrators and scripts
    # ------------------------------------------------------------------

    def _resumeSyncState(self):
        """Cross-thread hand-off for pause/resume (created once, thread-safe)."""
        sync = self.__dict__.get('_resumeSync')
        if sync is None:
            with _SYNC_CREATE_LOCK:
                sync = self.__dict__.get('_resumeSync')
                if sync is None:
                    sync = {'done': threading.Event(), 'cancel': threading.Event(),
                            'token': None, 'result': None, 'reason': '',
                            'lock': threading.Lock()}
                    sync['done'].set()
                    self._resumeSync = sync
        return sync

    def _onControllerThread(self) -> bool:
        try:
            return QtCore.QThread.currentThread() is self.thread()
        except Exception:
            return False       # test doubles built without __init__

    def _runOnControllerThread(self, callback, timeoutS=2.0):
        """Run ``callback`` on the controller thread and wait (bounded) for it.

        Returns ``(ran, value)``. From the controller thread it runs inline.
        """
        if self._onControllerThread():
            return True, callback()
        box, done = {}, threading.Event()

        def call():
            try:
                box['value'] = callback()
            except Exception as error:      # reported to the waiting thread
                box['error'] = error
            finally:
                done.set()

        self._invokeOnControllerThreadIfNeeded(call)
        if not done.wait(timeoutS):
            return False, None
        if 'error' in box:
            raise box['error']
        return True, box.get('value')

    def _completeResume(self, result, reason=''):
        sync = self._resumeSyncState()
        with sync['lock']:
            if sync['token'] is None:
                return
            sync['result'] = result
            sync['reason'] = reason
            sync['token'] = None
            sync['done'].set()

    def _pauseNow(self):
        state = self.focusLockState()
        if state in (STATE_LOCKED, STATE_HOLDING, STATE_RELOCKING):
            engine = self._lockEngine()
            if engine.mode == flq.RELOCKING:
                self._completeResume('failed', 'paused again')
            pi = self.__dict__.get('pi')
            if pi is not None:
                engine.setPoint = float(pi.setPoint)
            engine.pause()
            self._lastPIUpdate = None
            self._clearPendingCorrection()
            self._publishFocusLockState()
        return self.focusLockState()

    @APIExport()
    def pauseFocusLock(self) -> str:
        """ Pauses focus correction (Z held where it is, measurement ignored),
        e.g. for an XY move. Returns the state afterwards: ``'paused'``, or
        ``'unlocked'`` / ``'lost'`` / a scan state when there was no active
        lock to pause. Safe from any thread; waits at most 2 s for the
        focus lock's thread, then at most 5 s for a Z correction already on
        its way to the actuator, so none arrives after this returns. Follow
        with resumeFocusLock. """
        ran, state = self._runOnControllerThread(self._pauseNow)
        if not ran:
            self._logger.warning('Focus lock did not acknowledge pause within 2 s')
            return 'no-answer'
        if not self.waitForFocusMoves():
            self._logger.warning(
                f'Focus lock paused, but a Z command already sent has not '
                f'finished after {_MOVE_FLUSH_TIMEOUT_S:g} s; it may still arrive.')
        return state

    def waitForFocusMoves(self, timeoutS: float = _MOVE_FLUSH_TIMEOUT_S) -> bool:
        """Wait until no focus-lock Z command is queued or executing.

        Corrections and relock steps are sent from a worker thread, so they
        can still be on their way when the loop has already stopped issuing
        them. Callers that need the axis quiet (pause, unlock, a scan
        starting, the end of a relock) wait here, at most ``timeoutS``.
        Returns whether the axis is quiet. Safe from any thread.
        """
        worker = self.__dict__.get('_moveWorker')
        if worker is None:
            return True           # moves ran inline: nothing can be pending
        idle = worker.waitIdle(max(0.0, float(timeoutS)))
        if idle and self._onControllerThread():
            self._settleMoves()
        return idle

    def _moveBusy(self) -> bool:
        worker = self.__dict__.get('_moveWorker')
        return worker is not None and worker.busy()

    def _beginResume(self, settleS, timeoutS, token):
        """Controller thread: start a relock toward the kept setpoint."""
        sync = self._resumeSyncState()
        if token is not None and sync['token'] is not token:
            return                       # superseded or cancelled meanwhile
        if (self.__dict__.get('_focusCalibrationActive', False)
                or self.__dict__.get('_focusRoiEditing', False)
                or self.__dict__.get('_focusCameraStopPending', False)):
            reason = 'finish focus calibration or camera ROI operation before relocking'
            self._completeResume('failed', reason)
            self._logger.warning(reason)
            return
        state = self.focusLockState()
        engine = self._lockEngine()
        if engine.relock is None:
            engine.clearRelockDiagnostics()
        if state == STATE_LOCKED:
            self._completeResume('locked')
            return
        if state not in (STATE_PAUSED, STATE_HOLDING, STATE_LOST, STATE_RELOCKING):
            self._completeResume('unlocked' if state == STATE_UNLOCKED else 'failed',
                                 f'nothing to resume (state {state})')
            return
        if not self.focusCameraAcquisitionActive():
            self._completeResume('failed', 'the focus camera is off')
            return
        setPoint = engine.setPoint
        if setPoint is None and self.__dict__.get('pi') is not None:
            setPoint = float(self.pi.setPoint)
        if setPoint is None:
            self._completeResume('failed', 'no setpoint stored')
            return
        engine.setPoint = float(setPoint)
        if self.__dict__.get('pi') is None or not self.locked:
            focusTime = self.__dict__.get('focusTime', 100.0)
            self.pi = PI(engine.setPoint, 0.001, 0.0, 0.0, nominalDt=focusTime / 1000.0)
        engine.beginRelock(perf_counter(), settleS, timeoutS)
        self.locked = True
        self._lastPIUpdate = None
        self._clearPendingCorrection()
        self._setLockButton(checked=True)
        self._publishFocusLockState()

    @APIExport()
    def resumeFocusLock(self, settleS: float = 0.2, timeoutS: float = 10.0) -> str:
        """ Resumes a paused (or holding / lost) focus lock: waits ``settleS``
        seconds, then steps Z back toward the kept setpoint in bounded steps
        (see the relock limits) and re-engages the loop. Blocks until done,
        at most about ``settleS + timeoutS`` seconds. Returns ``'locked'``,
        ``'failed'`` (state ``'lost'``; ordinary failure restores the last good Z,
        directed recovery failure restores its starting Z when possible),
        ``'unlocked'`` (no lock was wanted) or ``'cancelled'``
        (cancelFocusLockResume). Call it from a script or worker thread, not
        from the GUI thread. """
        if self._onControllerThread():
            raise RuntimeError('resumeFocusLock blocks; call it from a script or worker '
                               'thread, or use the Re-lock button')
        settleS = max(0.0, float(settleS))
        timeoutS = max(0.0, float(timeoutS))
        sync = self._resumeSyncState()
        token = object()
        with sync['lock']:
            sync['token'] = token
            sync['result'] = None
            sync['reason'] = ''
            sync['done'].clear()
            sync['cancel'].clear()
        self._invokeOnControllerThreadIfNeeded(
            lambda: self._beginResume(settleS, timeoutS, token))
        deadline = perf_counter() + settleS + timeoutS + 2.0
        while True:
            if sync['done'].wait(0.02):
                break
            if sync['cancel'].is_set() or perf_counter() > deadline:
                why = 'cancelled' if sync['cancel'].is_set() else 'no answer in time'
                with sync['lock']:
                    if sync['token'] is token:
                        sync['token'] = None
                        sync['result'] = 'cancelled' if why == 'cancelled' else 'failed'
                        sync['reason'] = why
                        sync['done'].set()
                self._invokeOnControllerThreadIfNeeded(lambda: self._abortRelock(why))
                break
        result = sync['result'] or 'failed'
        # The last relock step, or the move back to the last good Z after a
        # failed relock, may still be on its way: the caller acquires next.
        if not self.waitForFocusMoves():
            self._logger.warning(
                f'Focus lock relock ended ({result}), but its last Z command '
                f'has not finished after {_MOVE_FLUSH_TIMEOUT_S:g} s.')
        return result

    @APIExport()
    def cancelFocusLockResume(self) -> None:
        """ Cancels a resumeFocusLock wait (a Stop). Z stays where it is; the
        lock is left 'lost' with its setpoint kept. Safe from any thread. """
        self._resumeSyncState()['cancel'].set()

    def _abortRelock(self, reason):
        engine = self._lockEngine()
        if engine.mode == flq.RELOCKING:
            engine.abortRelock(reason)
            self._enterLost(f'relock {reason}')

    def relockTimeoutS(self) -> float:
        """The relock timeout setting (for orchestrators sizing their wait)."""
        return float(self._lockEngine().limits.timeoutS)

    def getFocusLockResumeReason(self) -> str:
        return self._resumeSyncState().get('reason', '')

    def startRelock(self):
        """Re-lock button: relock toward the kept setpoint, non-blocking."""
        sync = self._resumeSyncState()
        with sync['lock']:
            sync['token'] = None
        self._beginResume(0.0, self._lockEngine().limits.timeoutS, None)

    @APIExport(runOnUIThread=True)
    def getFocusLockStatus(self) -> dict:
        """ Focus-lock state with the live frame confidence (0..1), the names
        of the blocking trust tests the last frame failed (``reasons``), the
        image-change warnings it raised (``warnings``), why it is
        holding (``heldFor``) or lost (``lostReason``), the fixed thresholds in
        use, and the last relock result. """
        snap = self._lockEngine().publish(self.focusLockState())
        snap['relockLimits'] = dataclasses.asdict(self._lockEngine().limits)
        snap['hold'] = dataclasses.asdict(self._lockEngine().supervisorSettings)
        snap['relockDiagnostics'] = self._lockEngine().relockDiagnostics()
        snap['resumeReason'] = self.getFocusLockResumeReason()
        snap['swapImageAxes'] = bool(getattr(getattr(self.__dict__.get('_setupInfo'), 'focusLock', None), 'swapImageAxes', False))
        return snap

    def getFocusLockStatusSnapshot(self) -> dict:
        """Thread-safe copy of the last published status (no Qt calls)."""
        engine = self.__dict__.get('_flEngine')
        snap = engine.statusSnapshot() if engine is not None else {}
        snap.setdefault('state', self.focusLockState())
        return snap

    @APIExport(runOnUIThread=True)
    def setFocusLockHoldSettings(self, goodFramesToResume: int = 5,
                                 holdTimeoutS: float = 60.0, badFramesToHold: int = 2,
                                 maxJumpUm: float = 1.0, holdOnImageChange: bool = False,
                                 maxJumpPx: float = 5.0) -> None:
        """ Consecutive trustworthy frames needed to leave 'holding', how
        long to hold before giving up to 'lost', how many untrusted frames in
        a row start a hold, the largest spot movement between frames (as µm
        of Z, beyond what the last correction explains) that is still
        followed (``maxJumpPx``: the same in camera rows, used while there is
        no calibration), and whether image-change warnings (intensity,
        correlation, width, second peak, agreement) also hold. """
        self._lockEngine().setHoldSettings(
            goodFramesToResume, holdTimeoutS, badFramesToHold=badFramesToHold,
            maxJumpUm=maxJumpUm, holdOnImageChange=holdOnImageChange,
            maxJumpPx=maxJumpPx)
        self._saveLockState()
        self._syncRobustnessControls()

    @APIExport(runOnUIThread=True)
    def setFocusLockRelockLimits(self, maxStepUm: float = 0.5, maxExcursionUm: float = 3.0,
                                 tolerancePx: float = 1.0, timeoutS: float = 10.0,
                                 searchEnabled: bool = False,
                                 searchRangeUm: float = 2.0,
                                 minCorrelation: Optional[float] = None,
                                 recoveryEnabled: Optional[bool] = None,
                                 recoveryStepUm: Optional[float] = None,
                                 recoveryMaxSteps: Optional[int] = None,
                                 recoveryMaxAttempts: Optional[int] = None,
                                 recoveryTolerancePercent: Optional[float] = None,
                                 recoveryAutoAfterHold: Optional[bool] = None) -> None:
        """ Relock safety limits: largest Z step (µm), largest total distance
        from the last good Z (µm), error at which the loop takes over (px),
        relock timeout (s), and the optional bounded Z search when the spot
        is not on the camera (off by default). Minimum relock correlation
        is 0..1; 0 uses the normal focus signal without correlation checks
        during relock. Directed recovery optionally moves a visible clipped or
        poorly correlated spot toward the saved setpoint in fixed planned
        corrections, repeating on endpoint improvement up to recoveryMaxAttempts.
        recoveryTolerancePercent is the allowed residual error as a percentage
        of the initial series error (floored by tolerancePx). recoveryAutoAfterHold
        optionally starts recovery after hold timeout, with a visible spot and
        valid calibration. Recovery settings apply to the next relock; None keeps the existing
        optional values. Refuses invalid values. """
        engine = self._lockEngine()
        limits = dataclasses.replace(
            engine.limits, maxStepUm=float(maxStepUm), maxExcursionUm=float(maxExcursionUm),
            tolerancePx=float(tolerancePx), timeoutS=float(timeoutS),
            searchEnabled=bool(searchEnabled), searchRangeUm=float(searchRangeUm),
            minCorrelation=(engine.limits.minCorrelation if minCorrelation is None
                            else float(minCorrelation)),
            recoveryEnabled=(engine.limits.recoveryEnabled if recoveryEnabled is None
                             else bool(recoveryEnabled)),
            recoveryStepUm=(engine.limits.recoveryStepUm if recoveryStepUm is None
                            else float(recoveryStepUm)),
            recoveryMaxSteps=(engine.limits.recoveryMaxSteps if recoveryMaxSteps is None
                              else recoveryMaxSteps),
            recoveryMaxAttempts=(engine.limits.recoveryMaxAttempts if recoveryMaxAttempts is None
                                 else recoveryMaxAttempts),
            recoveryTolerancePercent=(engine.limits.recoveryTolerancePercent if recoveryTolerancePercent is None
                                      else float(recoveryTolerancePercent)),
            recoveryAutoAfterHold=(engine.limits.recoveryAutoAfterHold if recoveryAutoAfterHold is None
                                   else bool(recoveryAutoAfterHold)))
        engine.limits = limits.validate()
        self._saveLockState()
        self._syncRobustnessControls()

    @APIExport(runOnUIThread=True)
    def reengagePreviousFocusLock(self) -> str:
        """ Re-engages the lock saved for this setup and focus actuator (its
        setpoint, reference and calibration) by a bounded relock from the
        current Z. Never happens by itself. Returns the state afterwards
        (``'relocking'`` when started). Raises RuntimeError when nothing
        usable is stored or the focus camera is off. """
        if not self.focusCameraAcquisitionActive():
            raise RuntimeError('Start the focus camera before re-engaging the lock')
        if self.focusLockState() not in (STATE_UNLOCKED, STATE_LOST):
            raise RuntimeError('Unlock first: a lock is already active')
        self._requirePreferenceChange()
        try:
            stored = flq.load_lock_state(self.__dict__.get('_setupNameForLock', ''),
                                         self.positioner)
        except (OSError, ValueError) as error:
            raise RuntimeError(f'Stored focus lock unreadable: {error}') from error
        if stored is None:
            raise RuntimeError(f'No stored focus lock for {self.positioner}')
        engine = self._lockEngine()
        try:
            error = self._storedCalibrationError(stored)
            if error:
                raise ValueError(error)
            engine.applyStoredLock(stored)
        except (ValueError, KeyError, TypeError) as error:
            raise RuntimeError(f'Stored focus lock not usable: {error}') from error
        self._setActiveCalibration(stored['calibration'])
        engine.lost = True
        engine.lostReason = 're-engaging the stored lock'
        self._syncRobustnessControls()
        self._beginResume(0.0, engine.limits.timeoutS, None)
        return self.focusLockState()

    def _preferenceIdentity(self):
        return (self.__dict__.get('_setupNameForLock', ''), self.positioner, self._focusAxisName())

    def _calibrationMetadata(self):
        """Actual manager readback, not the requested crop in the setup file."""
        try:
            detector = self._master.detectorsManager[self.camera]
            roi = [int(v) for v in (*detector.frameStart, *detector.shape)]
            axis = self._focusAxisName()
            binning = int(detector.binning)
            if len(roi) != 4 or min(roi[:2]) < 0 or min(roi[2:]) <= 0 or not axis or binning < 1:
                return None
            return dict(camera=self.camera, model=str(detector.model),
                        roi=roi, binning=binning,
                        swapImageAxes=bool(self._setupInfo.focusLock.swapImageAxes),
                        twoFoci=bool(self.twoFociVar), axis=axis)
        except (AttributeError, KeyError, TypeError, ValueError):
            return None

    def _preferences(self):
        return self.__dict__.get('_focusPreferences', {})

    def _calibrationError(self, record):
        try:
            return flp.calibration_error(record, self._calibrationMetadata(), flp.max_age(self._preferences()))
        except ValueError as error:
            return str(error)

    def _storedCalibrationError(self, stored):
        if stored.get('setPoint') is None:
            return 'no stored setpoint'
        record = stored.get('calibration')
        error = self._calibrationError(record)
        if error is None and stored.get('pxPerUm') != record['pxPerUm']:
            return 'stored calibration slope mismatch'
        return error

    def _refreshStoredLockAvailability(self):
        try:
            stored = flq.load_lock_state(self.__dict__.get('_setupNameForLock', ''), self.positioner)
            self._storedLockError = self._storedCalibrationError(stored) if stored else 'no saved lock'
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            self._storedLockError = str(error)
        self._storedLockAvailable = self._storedLockError is None

    def _saveLockState(self, *, snapshot=False, forget=False):
        engine = self.__dict__.get('_flEngine')
        positioner = self.__dict__.get('positioner')
        if engine is None or positioner is None:
            return
        setup = self.__dict__.get('_setupNameForLock', '')
        try:
            if snapshot or forget:
                state = engine.toState({'positionerAxis': self.__dict__.get('positionerAxis'),
                                        'twoFoci': bool(self.__dict__.get('twoFociVar', False)),
                                        'calibration': self.__dict__.get('_activeCalibration') if not forget else None})
            else:
                # Editing settings must not replace a saved setpoint with an
                # empty startup engine, or attach a new slope to an old reference.
                state = flq.load_lock_state(setup, positioner) or engine.toState()
                state.update(limits=dataclasses.asdict(engine.limits),
                             hold=dataclasses.asdict(engine.supervisorSettings))
            flq.save_lock_state(setup, positioner, state)
            self._refreshStoredLockAvailability()
        except Exception as error:
            logger = self.__dict__.get('_logger')
            if logger is not None:
                logger.warning(f'Focus lock: could not save its state: {error}')

    def _connectPreferenceControls(self):
        widget = self._widget
        widget.saveCalibrationAction.triggered.connect(lambda: self._preferenceAction(self._saveDefaultCalibration))
        widget.loadCalibrationAction.triggered.connect(lambda: self._preferenceAction(self._loadDefaultCalibration))
        widget.deactivateCalibrationAction.triggered.connect(lambda: self._preferenceAction(self._deactivateCalibration))
        widget.autoLoadCalibrationAction.triggered.connect(
            lambda checked: self._preferenceAction(lambda: self._writeFocusPreferences(autoLoad=bool(checked))))
        widget.calibrationAgeAction.triggered.connect(self._editCalibrationAge)
        widget.calibrationMenuButton.menu().aboutToShow.connect(self._syncPreferenceControls)
        widget.saveGainsButton.clicked.connect(lambda: self._preferenceAction(self._saveGainDefaults))

    def _preferenceAction(self, action):
        try:
            action()
        except (OSError, ValueError, RuntimeError, TypeError, OverflowError) as error:
            QtWidgets.QMessageBox.warning(self._widget, 'Focus lock preferences', describeError(error, 'Focus lock preferences'))
        finally:
            self._syncPreferenceControls()

    def _writeFocusPreferences(self, **changes):
        preferences = dict(self._preferences(), **changes)
        flp.save_preferences(*self._preferenceIdentity(), preferences)
        self._focusPreferences = preferences
        self._refreshStoredLockAvailability()
        self._syncRobustnessControls()

    def _editCalibrationAge(self):
        days, ok = QtWidgets.QInputDialog.getInt(self._widget, 'Calibration maximum age',
            'Maximum age (days; 0 disables expiry):', flp.max_age(self._preferences()), 0, 36500)
        if ok:
            self._preferenceAction(lambda: self._writeFocusPreferences(maxAgeDays=days))

    def _preferenceChangesAllowed(self):
        return (not self.__dict__.get('_shutdownComplete', False)
                and self.focusLockState() in (STATE_UNLOCKED, STATE_LOST)
                and not self.__dict__.get('_focusCalibrationActive', False)
                and not self.__dict__.get('_focusRoiEditing', False)
                and not self.__dict__.get('_focusCameraStopPending', False)
                and not self.__dict__.get('_scanSuspendDepth', 0)
                and not self._actuatorScanActive()
                and not getattr(self.__dict__.get('_commChannel'), '_tilingActive', False))

    def _requirePreferenceChange(self):
        if not self._preferenceChangesAllowed():
            raise RuntimeError('Unlock focus and finish calibration, ROI editing, scanning and tiling first')

    def _applyGainDefaults(self, *, raw=False):
        prefs = self._preferences()
        slope = self._lockEngine().pxPerUm
        rawMode = raw or not flq.has_calibration(slope)
        try:
            if rawMode:
                setup = self._setupInfo.focusLock
                gains = flp.gain_pair(prefs.get('rawGains', (setup.piKp, setup.piKi)))
            elif 'normalizedGains' in prefs:
                gains = flp.gain_pair([flq.gain_from_display(v, slope)
                                       for v in flp.gain_pair(prefs['normalizedGains'])])
            else:
                return  # preserve feedback strength when no normalized defaults exist
        except (ValueError, TypeError, OverflowError) as error:
            self._logger.warning(f'Focus gain defaults ignored: {error}')
            if not rawMode:
                return
            try:
                gains = flp.gain_pair((setup.piKp, setup.piKi))
            except (ValueError, TypeError, OverflowError):
                self._logger.warning('Invalid setup PI gains; using zero gains until edited')
                gains = (0., 0.)
        self._widget.setKp(gains[0])
        self._widget.setKi(gains[1])

    def _setActiveCalibration(self, record, *, measured=False):
        self._activeCalibration = record
        self._lastCalibrationGeometry = self._calibrationMetadata()
        engine = self._lockEngine()
        engine.pxPerUm = None if record is None else float(record['pxPerUm'])
        self._syncRobustnessControls()
        self._applyGainDefaults()
        self._widget.calibrationDisplay.setText('No calibration' if record is None else
                                               f"1 px → {1000 / engine.pxPerUm:.4g} nm")
        self._widget.calibCurveButton.setEnabled(measured)
        self._syncPreferenceControls()

    def _loadFocusPreferences(self):
        self._activeCalibration = None
        self._lastCalibrationGeometry = self._calibrationMetadata()
        self._focusPreferences = {}
        try:
            self._focusPreferences = flp.load_preferences(*self._preferenceIdentity())
            flp.max_age(self._focusPreferences)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            self._logger.warning(f'Focus preferences ignored: {error}')
            self._focusPreferences = {}
        self._lockEngine().pxPerUm = None
        self._applyGainDefaults(raw=True)
        record = self._preferences().get('calibration')
        if self._preferences().get('autoLoad', True) and record is not None:
            error = self._calibrationError(record)
            if error is None:
                self._setActiveCalibration(record)
                return
            self._logger.warning(f'Default focus calibration not loaded: {error}')
        self._setActiveCalibration(None)

    def _saveDefaultCalibration(self):
        self._requirePreferenceChange()
        record = self.__dict__.get('_activeCalibration')
        error = flp.calibration_error(record, self._calibrationMetadata(), 0)
        if error:
            raise ValueError(error)
        self._writeFocusPreferences(calibration=record)

    def _loadDefaultCalibration(self):
        self._requirePreferenceChange()
        record = self._preferences().get('calibration')
        error = self._calibrationError(record)
        if error:
            self._setActiveCalibration(None)
            raise ValueError(error)
        self._setActiveCalibration(record)

    def _deactivateCalibration(self):
        self._requirePreferenceChange()
        self._setActiveCalibration(None)

    def _saveGainDefaults(self):
        slope = self._lockEngine().pxPerUm
        gains = flp.gain_pair(self._panelGains(self._widget))
        normalized = flq.has_calibration(slope)
        values = flp.gain_pair([flq.gain_to_display(v, slope) for v in gains])
        self._writeFocusPreferences(**{'normalizedGains' if normalized else 'rawGains': values})

    def _syncPreferenceControls(self):
        setter = getattr(self._widget, 'setCalibrationPreferences', None)
        if not callable(setter) or '_focusPreferences' not in self.__dict__:
            return
        prefs = self._preferences()
        active = self.__dict__.get('_activeCalibration')
        saved = prefs.get('calibration')
        setter(active, saved, self._calibrationError(saved), prefs.get('autoLoad', True),
               flp.max_age(prefs), self._preferenceChangesAllowed())

    def _checkCalibrationGeometry(self):
        if '_focusPreferences' not in self.__dict__ or self.__dict__.get('_focusRoiEditing', False):
            return
        record = self.__dict__.get('_activeCalibration')
        geometry = self._calibrationMetadata()
        changed = geometry != self.__dict__.get('_lastCalibrationGeometry')
        self._lastCalibrationGeometry = geometry
        if changed or (record is not None and record['metadata'] != geometry):
            # A changed geometry invalidates the live reference as well as the
            # slope. Keep the saved snapshot for its original geometry.
            self.unlockFocus()
            self._lockEngine().disengage(forget=True)
            self.__dict__.pop('pi', None)
            self.lockPosition = None
            self._setActiveCalibration(None)
            self._publishRobustness()
        self._refreshStoredLockAvailability()
        self._syncRobustnessControls()

    def _loadStoredLockSettings(self):
        """Startup / actuator switch: restore limits and hold settings only.
        Nothing is engaged and nothing moves."""
        engine = self._lockEngine()
        try:
            stored = flq.load_lock_state(self.__dict__.get('_setupNameForLock', ''),
                                         self.positioner)
        except Exception as error:
            self._logger.warning(f'Focus lock: stored state ignored: {error}')
            stored = None
        self._storedLockError = self._storedCalibrationError(stored) if stored else 'no saved lock'
        self._storedLockAvailable = self._storedLockError is None
        if stored:
            try:
                engine.applyStoredSettings(stored)
            except Exception as error:
                self._logger.warning(f'Focus lock: stored limits ignored: {error}')
        self._syncRobustnessControls()

    def _connectRobustnessControls(self):
        widget = self.__dict__.get('_widget')
        if getattr(widget, 'relockButton', None) is None:
            return
        widget.relockButton.clicked.connect(self._onRelockClicked)
        widget.clearLockButton.clicked.connect(self._onClearLockClicked)
        widget.reengageButton.clicked.connect(self._onReengageClicked)
        widget.sigRobustnessSettingsChanged.connect(self._onRobustnessSettingsEdited)

    def _syncRobustnessControls(self):
        widget = self.__dict__.get('_widget')
        setter = getattr(widget, 'setRobustnessSettings', None)
        if not callable(setter):
            return
        engine = self._lockEngine()
        slopeSetter = getattr(widget, 'setCalibrationSlope', None)
        if callable(slopeSetter):
            slopeSetter(engine.pxPerUm)      # the gain boxes and the status switch units
        setter(dataclasses.asdict(engine.supervisorSettings), dataclasses.asdict(engine.limits),
               storedAvailable=bool(self.__dict__.get('_storedLockAvailable', False)),
               calibrated=flq.has_calibration(engine.pxPerUm))
        reasonSetter = getattr(widget, 'setStoredLockError', None)
        if callable(reasonSetter):
            reasonSetter(self.__dict__.get('_storedLockError'))
        self._syncPreferenceControls()

    def _onRobustnessSettingsEdited(self, values):
        try:
            self.setFocusLockHoldSettings(
                values['goodFramesToResume'], values['holdTimeoutS'], values['badFramesToHold'],
                values['maxJumpUm'], values['holdOnImageChange'], values['maxJumpPx'])
            self.setFocusLockRelockLimits(
                values['maxStepUm'], values['maxExcursionUm'], values['tolerancePx'],
                values['timeoutS'], values['searchEnabled'], values['searchRangeUm'],
                minCorrelation=values.get('minCorrelation'),
                recoveryEnabled=values.get('recoveryEnabled'),
                recoveryStepUm=values.get('recoveryStepUm'),
                recoveryMaxSteps=values.get('recoveryMaxSteps'),
                recoveryMaxAttempts=values.get('recoveryMaxAttempts'),
                recoveryTolerancePercent=values.get('recoveryTolerancePercent'),
                recoveryAutoAfterHold=values.get('recoveryAutoAfterHold'))
        except (ValueError, KeyError) as error:
            self._logger.warning(f'Focus lock settings refused: {error}')
            self._syncRobustnessControls()

    def _onRelockClicked(self):
        if self.focusLockState() in (STATE_LOST, STATE_HOLDING, STATE_PAUSED):
            self.startRelock()

    def _onClearLockClicked(self):
        if self.focusLockState() in (STATE_HOLDING, STATE_LOST):
            self.unlockFocus(forget=True)

    def _onReengageClicked(self):
        try:
            self.reengagePreviousFocusLock()
        except RuntimeError as error:
            QtWidgets.QMessageBox.warning(self._widget, 'Re-engage previous lock', str(error))

    def _publishRecordingState(self):
        """Record the lock with every recording: ``FocusLock:State`` (a
        ``STATE_*`` name), ``Locked`` (True only while the loop corrects),
        ``SetPoint`` (the loop's set point, None while no loop holds one) and
        ``SetPointUnit``. Nothing listens for the keys. Written only when a
        value changed, and only from the controller's thread: the shared
        table emits a Qt signal."""
        try:
            sharedAttrs = getattr(self.__dict__.get('_commChannel'), 'sharedAttrs', None)
            if sharedAttrs is None:
                return
            if not self._onControllerThread():
                self._invokeOnControllerThreadIfNeeded(self._publishRecordingState)
                return
            state = self.focusLockState()
            pi = self.__dict__.get('pi')
            setPoint = (float(pi.setPoint)
                        if self.__dict__.get('locked') and pi is not None else None)
            if setPoint is not None and not np.isfinite(setPoint):
                setPoint = None
            record = (state, setPoint)
            if self.__dict__.get('_lastRecordedLock') == record:
                return
            sharedAttrs[(_attrCategory, _stateAttr)] = state
            sharedAttrs[(_attrCategory, _lockedAttr)] = state == STATE_LOCKED
            sharedAttrs[(_attrCategory, _setPointAttr)] = setPoint
            sharedAttrs[(_attrCategory, _setPointUnitAttr)] = _SET_POINT_UNIT
            self._lastRecordedLock = record
        except Exception:  # noqa: BLE001 - metadata must not break the lock
            try:
                self._logger.debug('Could not publish the focus-lock state', exc_info=True)
            except Exception:  # noqa: BLE001
                pass

    def _publishFocusLockState(self):
        self._publishRecordingState()
        state = self.focusLockState()
        if self.__dict__.get('_lastPublishedState') == state:
            return
        self._lastPublishedState = state
        try:
            self._widget.setLockState(state)
            self._syncPreferenceControls()
        except AttributeError:
            pass
        except Exception:
            self._logger.error(
                'Failed to display the focus-lock state', exc_info=True
            )

    @staticmethod
    def _panelGains(widget):
        """The PI gains in the units the loop is built with (``PI(..., 0.001, kp, ki)``:
        nm/px and nm/px per update), whatever the panel shows. With a calibration the
        panel shows normalised gains; its ``internalGains`` converts them back.
        Raises ValueError for text that is not a number, as reading the boxes did."""
        reader = getattr(widget, 'internalGains', None)
        if callable(reader):
            return reader()
        return float(widget.kpEdit.text()), float(widget.kiEdit.text())

    def gainsChanged(self):
        """Editing kp/ki drops an *active* lock so the new gains take effect.

        It must not also cancel a suspension: the gains are re-read from the
        widget every time the loop is re-armed, so a lock a scan is holding
        for us picks them up by itself. Routing this straight to
        ``unlockFocus`` meant typing in the kp box mid-scan silently abandoned
        the pending restore -- the lock never came back, and the button went
        on claiming it was engaged.
        """
        if self.locked:
            self.unlockFocus()

    def _removeLockLine(self):
        """Take the setpoint line off the plot, if there is one."""
        widget = self.__dict__.get('_widget')
        graph = getattr(widget, 'focusLockGraph', None)
        line = getattr(graph, 'lineLock', None)
        if line is None:
            return
        try:
            widget.focusPlot.removeItem(line)
        except Exception:
            pass
        graph.lineLock = None

    def _ensureLockLine(self, setPoint):
        """Show the setpoint line when a lock comes back without one (a
        lock re-engaged from the stored state after a restart)."""
        widget = self.__dict__.get('_widget')
        graph = getattr(widget, 'focusLockGraph', None)
        if graph is None or setPoint is None or getattr(graph, 'lineLock', None) is not None:
            return
        try:
            graph.lineLock = widget.focusPlot.addLine(y=float(setPoint), pen='r')
        except Exception:
            pass

    def unlockFocus(self, *, forget=False):
        if self.locked or forget:
            self.locked = False
            self._lastPIUpdate = None
            self._clearPendingCorrection()
            self._setLockButton(checked=False)
        # The setpoint line goes whenever the lock is given up by hand, also
        # from lost / holding (where ``locked`` is already False).
        self._removeLockLine()
        # An explicit unlock also abandons a reacquisition in flight, and stops
        # the scan handler from re-engaging a lock the user has since dropped.
        # It also ends holding / lost / paused / relocking. Ordinary unlock
        # keeps the setpoint and reference; Clear lock explicitly forgets them.
        engine = self.__dict__.get('_flEngine')
        if engine is not None:
            wasRelocking = engine.mode == flq.RELOCKING
            engine.disengage(forget=forget)
            if wasRelocking and not forget:
                self._completeResume('failed', 'unlocked by the user')
        self._suspendedLock = False
        self._preScanSetPoint = None
        self._reacquireFailed = False
        if forget:
            self.__dict__.pop('pi', None)
            self.lockPosition = None
            self._completeResume('unlocked')
            sync = self._resumeSyncState()
            with sync['lock']:
                sync['reason'] = ''
            # Replace only this actuator's saved lock with settings-only state.
            self._storedLockAvailable = False
            self._saveLockState(forget=True)
            self._syncRobustnessControls()
        self._endReacquire()
        if forget:
            self._publishRobustness()
        # Unlocked means the axis is free for others (calibration, an actuator
        # reset, tilt compensation): a correction already sent lands first.
        if not self.waitForFocusMoves():
            self._logger.warning(
                f'Focus lock released, but a Z command already sent has not '
                f'finished after {_MOVE_FLUSH_TIMEOUT_S:g} s; it may still arrive.')

    def toggleFocus(self):
        if (not self.focusCameraAcquisitionActive()
                or self.__dict__.get('_focusCalibrationActive', False)
                or self.__dict__.get('_focusRoiEditing', False)):
            self._setLockButton(checked=False)
            self._publishFocusLockState()
            return
        # Abandon any barrier in flight, and release anything waiting on it,
        # before acting on the new intent.
        self._endReacquire(notify=False)
        if self._widget.lockButton.isChecked():
            if (
                self.__dict__.get('_scanSuspendDepth', 0) > 0
                and self._scanOwnsFocusActuator
            ):
                # A scan owns the axis. Record that a lock is wanted and
                # engage once it is released, rather than locking against the
                # running waveform -- which is the very thing the suspension
                # exists to prevent, arrived at through the button instead.
                # No pre-scan setpoint: there was no lock to return to, so
                # reacquisition waits for the signal to settle and locks there.
                self._suspendedLock = True
                self._preScanSetPoint = None
                self._widget.lockButton.setText('Unlock')
                self._publishFocusLockState()
                return
            zpos = self.getPositionerAbs()
            self.lockFocus(zpos)
            self._widget.lockButton.setText('Unlock')
        else:
            self.unlockFocus()
            self._widget.lockButton.setText('Lock')
        self._publishFocusLockState()

    def focusCalibrationStart(self):
        if self.__dict__.get('_shutdownComplete', False):
            return
        if not self.focusCameraAcquisitionActive():
            self._logger.warning(
                'Focus calibration requires focus-camera acquisition.'
            )
            return
        if self.__dict__.get('_scanSuspendDepth', 0) > 0:
            # Calibration sweeps the focus axis with ~20 absolute moves. Doing
            # that while a scan owns the actuator is the same conflict the
            # lock itself yields for, minus the yielding.
            self._logger.warning(
                'Focus calibration cannot start while a scan owns the focus '
                'axis. Wait for the scan to finish.'
            )
            return
        try:
            fromVal = float(self._widget.calibFromEdit.text())
            toVal = float(self._widget.calibToEdit.text())
        except ValueError:
            self._logger.warning(
                'Focus calibration range must contain numeric values.'
            )
            return
        if not np.isfinite(fromVal) or not np.isfinite(toVal):
            self._logger.warning(
                'Focus calibration range must contain finite values.'
            )
            return
        if fromVal == toVal:
            self._logger.warning(
                'Focus calibration range must span two different positions.'
            )
            return
        if not self._preferenceChangesAllowed():
            self._logger.warning('Unlock focus and finish other operations before calibration.')
            return
        if self._moveBusy():
            # Calibration reads its start position and sweeps from there.
            self._logger.warning('Focus calibration cannot start while a focus-lock '
                                 'Z command is still finishing; try again.')
            return
        if self.__focusCalibThread.isRunning():
            self._logger.warning(
                'Focus calibration is already running; duplicate start ignored.'
            )
            return
        self._calibrationSweepMetadata = self._calibrationMetadata()
        self.__focusCalibThread.configure(fromVal, toVal)
        self._focusCalibrationActive = True
        # Calibration depends on the live focus signal. Keep acquisition ON and
        # make the acquisition toggle unavailable until the sweep has finished.
        self._syncFocusCameraUi(True, toggleEnabled=False)
        self._syncPreferenceControls()
        try:
            self.__focusCalibThread.start()
        except Exception:
            self._focusCalibrationActive = False
            self._syncFocusCameraUi(self.focusCameraAcquisitionActive())
            raise

    def _onFocusCalibrationFinished(self, cal_nm):
        """Apply worker results on the controller/widget thread."""
        if self.__dict__.get('_shutdownComplete', False):
            return
        try:
            data = self.__focusCalibThread.getData()
            slope = float(data['poly'][0])
            calibratedAt = float(data['calibratedAt'])
        except (KeyError, ValueError, TypeError, IndexError, AttributeError):
            self._logger.warning('Focus calibration ignored: invalid calibration result')
            return
        metadata = self._calibrationMetadata()
        if (not flq.has_calibration(slope) or metadata is None
                or not np.isfinite(calibratedAt) or not 0 < calibratedAt <= time.time()
                or self.focusLockState() not in (STATE_UNLOCKED, STATE_LOST)
                or metadata != self.__dict__.get('_calibrationSweepMetadata')):
            self._logger.warning('Focus calibration ignored: invalid slope or changed geometry')
            return
        self._setActiveCalibration(dict(pxPerUm=slope, calibratedAt=calibratedAt, metadata=metadata), measured=True)

    def _onFocusCalibrationThreadFinished(self):
        self._focusCalibrationActive = False
        if self.__dict__.get('_shutdownComplete', False):
            return
        self._syncFocusCameraUi(self.focusCameraAcquisitionActive())
        self._syncPreferenceControls()

    def showCalibrationCurve(self):
        self._widget.showCalibrationCurve(self.__focusCalibThread.getData())

    def twoFociVarChange(self):
        requested = self._widget.twoFociBox.isChecked()
        if not self._preferenceChangesAllowed():
            blocked = self._widget.twoFociBox.blockSignals(True)
            try:
                self._widget.twoFociBox.setChecked(self.twoFociVar)
            finally:
                self._widget.twoFociBox.blockSignals(blocked)
            return
        if requested != self.twoFociVar:
            self.twoFociVar = requested
            self._checkCalibrationGeometry()

    def update(self):
        """Timer tick: grab, estimate, and correct focus.

        Frame acquisition and the focus estimate run on a worker thread, so a
        busy GUI thread (a tiling scan repainting its mosaic, say) can no
        longer stall the lock. This method only consumes the newest completed
        estimate and touches the widgets.
        """
        if self.__dict__.get('_shutdownComplete', False):
            return

        # Z commands run on their own thread. Take in what has finished, and
        # issue nothing new while one is still on its way.
        moveBusy = self._settleMoves()

        processThread = self.__dict__.get(
            '_FocusLockController__processDataThread'
        )
        if processThread is None:
            return
        result = processThread.takeResult()
        if result is None:
            engine = self.__dict__.get('_flEngine')
            if engine is not None and engine.mode == flq.RELOCKING:
                trace = engine._relockTraceMeta
                trace['ticksWithoutEstimate'] = trace.get('ticksWithoutEstimate', 0) + 1
                # Non-blocking (widget and automatic) relocks must also time
                # out when the camera stops delivering estimates. Never pace
                # a recovery move with a synthetic frame before the deadline.
                if (self.locked and not self._focusCalibrationActive and not moveBusy
                        and engine.relockOverdue(perf_counter())):
                    self._relockTick(None, float('nan'))
                    self._publishRobustness()
            # No estimate has completed since the last tick — either the camera
            # has not produced a frame yet, or the worker is still busy. Skip
            # rather than block the GUI thread waiting for it.
            #
            # The barrier's deadline still has to advance. A stalled or faulted
            # focus camera produces no estimates at all, which is precisely
            # when reacquisition can never succeed -- and would otherwise sit
            # in "Reacquiring" for ever with anything waiting on it blocked.
            if self.aboutToLock:
                self._failReacquireIfOverdue()
            return

        img, setPointSignal, timestamp = result[:3]
        features = result[3] if len(result) > 3 else None
        # While a Z command is in flight, and for an estimate finished before
        # the last one returned, the loop neither corrects nor steps a relock:
        # that frame shows the spot before the move, and acting on it would
        # correct the same error twice. The frame is still shown and plotted.
        moveDoneAt = self.__dict__.get('_moveDoneAt')
        awaitingMove = moveBusy or (
            moveDoneAt is not None and timestamp is not None and timestamp < moveDoneAt)
        if setPointSignal is None or not np.isfinite(setPointSignal):
            # Invalid estimates still advance hold/relock, but never replace
            # the last finite signal or feed the PI, plot or tilt snapshot.
            self._lastTiltFocusMeasurement = None
            engine = self._lockEngine()
            engine.observe(features, float('nan'))
            if not self._focusCalibrationActive and self.locked and not awaitingMove:
                if engine.mode == flq.RELOCKING:
                    self._relockTick(features, float('nan'))
                elif engine.mode != flq.PAUSED:
                    self._lockedTick(features, float('nan'), timestamp)
            elif self.aboutToLock:
                self._failReacquireIfOverdue()
            self._publishRobustness()
            return
        self.setPointSignal = setPointSignal
        self._lastTiltFocusMeasurement = (float(setPointSignal), perf_counter())
        self._widget.center.setValue(self.setPointSignal)
        engine = self._lockEngine()
        engine.observe(features, setPointSignal)
        # move
        if self._focusCalibrationActive:
            pass
        elif self.locked:
            mode = engine.mode
            if mode == flq.PAUSED:
                pass            # an orchestrator is moving XY: measurement ignored
            elif awaitingMove:
                pass
            elif mode == flq.RELOCKING:
                self._relockTick(features, setPointSignal)
            else:
                self._lockedTick(features, setPointSignal, timestamp)
        elif self.aboutToLock:
           self.aboutToLockUpdate()
        self._publishRobustness()
        # udpate graphics
        self.updateSetPointData()
        self._widget.camImg.setImage(img)
        self._updateFocusCameraRoiOverlayForImage(img)
        if self.currPoint < self.buffer:
            self._widget.focusPlotCurve.setData(self.timeData[1:self.currPoint],
                                                self.setPointData[1:self.currPoint])
        else:
            self._widget.focusPlotCurve.setData(self.timeData, self.setPointData)

    # ------------------------------------------------------------------
    # Hold / lost / pause / relock (logic in focus_lock_quality)
    # ------------------------------------------------------------------

    def _lockEngine(self):
        """The lock's Qt-free engine; created on first use so controllers
        built without ``__init__`` (test doubles) get one too."""
        engine = self.__dict__.get('_flEngine')
        if engine is None:
            engine = flq.FocusLockEngine()
            self._flEngine = engine
        return engine

    def _lockedTick(self, features, signal, timestamp):
        """One frame while locked or holding: trust it, then correct or hold."""
        engine = self._lockEngine()
        before = engine.supervisor.state
        action = engine.lockedFrame(features, signal, perf_counter())
        if action == 'apply':
            value_move = self.updatePI(timestamp)
            # updatePI holds (or a caller may drop the lock) mid-tick on a
            # safety trip. Re-read the state rather than trusting the branch
            # this tick was entered on, so a correction is never applied to a
            # lock that is no longer correcting.
            if self.locked and engine.supervisor.state == flq.LOCKED \
                    and engine.mode == flq.LOCKED:
                self._applyCorrection(value_move)
        elif action == 'resume':
            self._logger.info('Focus lock: frames trustworthy again; correcting.')
            self._restartLoop(engine.setPoint if engine.setPoint is not None
                              else getattr(self.__dict__.get('pi'), 'setPoint', signal))
        elif action == 'recovery':
            # The engine has opened one bounded relock after a hold timeout.
            # No fresh setpoint, PI update or scripting resume is initiated.
            self._lastPIUpdate = None
            self._clearPendingCorrection()
            self._logger.info('Focus lock: hold timed out; starting planned recovery.')
        elif action == 'lost':
            self._enterLost(engine.lostReason)
        else:
            if before == flq.LOCKED and engine.supervisor.state == flq.HOLDING:
                self._onEnterHolding(engine.supervisor.lastReasons)
            elif engine.supervisor.state == flq.HOLDING:
                self._logHoldReason(engine.supervisor.lastReasons)
        self._publishFocusLockState()

    def _onEnterHolding(self, reasons):
        """Freeze Z: no correction, no integration, nothing carried forward."""
        self._lastPIUpdate = None
        self._clearPendingCorrection()
        self._lastReasonLog = (tuple(reasons), perf_counter())
        logger = self.__dict__.get('_logger')
        if logger is not None:
            logger.warning('Focus lock holding Z (setpoint kept): ' +
                           (', '.join(reasons) or 'untrusted frame'))

    def _logHoldReason(self, reasons):
        last = self.__dict__.get('_lastReasonLog')
        now = perf_counter()
        reasons = tuple(reasons)
        if last is not None and (last[0] == reasons or now - last[1] < _REASON_LOG_INTERVAL_S):
            return
        self._lastReasonLog = (reasons, now)
        logger = self.__dict__.get('_logger')
        if logger is not None and reasons:
            logger.warning('Focus lock still holding: ' + ', '.join(reasons))

    def _restartLoop(self, setPoint):
        """Fresh PI on the kept setpoint: no windup, no derivative kick."""
        widget = self.__dict__.get('_widget')
        try:
            kp, ki = self._panelGains(widget)
        except (ValueError, AttributeError):
            pi = self.__dict__.get('pi')
            kp = getattr(pi, 'kp', 0.0) / 0.001 if pi is not None else 0.0
            ki = getattr(pi, 'ki', 0.0) / 0.001 if pi is not None else 0.0
        focusTime = self.__dict__.get('focusTime', 100.0)
        self.pi = PI(setPoint, 0.001, kp, ki, nominalDt=focusTime / 1000.0)
        self._lastPIUpdate = None
        self._clearPendingCorrection()
        self._lockEngine().reengage(setPoint)

    def _enterLost(self, reason):
        """Give up correcting; keep setpoint and reference for a relock."""
        engine = self._lockEngine()
        if not engine.lost:
            engine.markLost(reason)
        pi = self.__dict__.get('pi')
        if engine.setPoint is None and pi is not None:
            engine.setPoint = float(pi.setPoint)
        self.locked = False
        self._lastPIUpdate = None
        self._clearPendingCorrection()
        self._setLockButton(checked=False)
        logger = self.__dict__.get('_logger')
        if logger is not None:
            logger.warning(f'Focus lock lost ({reason}); Z left where it is, setpoint '
                           f'kept. Use Re-lock to return to it.')
        self._saveLockState(snapshot=engine.setPoint is not None)
        self._publishFocusLockState()

    def _relockTick(self, features, signal):
        engine = self._lockEngine()
        try:
            decision = engine.relockFrame(features, signal, perf_counter())
        except Exception as error:
            engine.abortRelock(f'error: {error}')
            self._finishRelock(False, f'error: {error}', exc=True)
            return
        if decision.action == 'move':
            # The engine is told (noteRelockMove) when the step has been
            # executed; no further step is planned before that.
            self._submitMove(decision.stepUm, 'relock')
        elif decision.action == 'success':
            self._restartLoop(engine.setPoint)
            self._finishRelock(True, decision.reason)
        elif decision.action == 'fail':
            if decision.stepUm:
                # Restore requested by the engine. resumeFocusLock waits for
                # it before it returns the failure to its caller.
                self._submitMove(decision.stepUm, 'restore')
            self._finishRelock(False, decision.reason)
        self._publishFocusLockState()

    def _finishRelock(self, success, reason, *, exc=False):
        engine = self._lockEngine()
        engine._relockTraceMeta.update(result='locked' if success else 'failed',
                                       finalReason=reason)
        if success:
            self.locked = True
            self._setLockButton(checked=True)
            self._ensureLockLine(engine.setPoint)
            self._logger.info(f'Focus lock re-engaged at its setpoint ({reason}).')
        else:
            self._enterLost(f'relock failed: {reason}')
        self._completeResume('locked' if success else 'failed',
                             reason if not success else '')
        self._publishFocusLockState()
        return engine

    def _publishRobustness(self):
        engine = self.__dict__.get('_flEngine')
        if engine is None:
            return
        snap = engine.publish(self.focusLockState())
        widget = self.__dict__.get('_widget')
        show = getattr(widget, 'setLockQuality', None)
        if callable(show):
            try:
                show(snap)
            except Exception:
                pass

    def _applyCorrection(self, step):
        """Issue a correction once it is worth a hardware command.

        What the loop produces each tick is now the PI *increment*, and the
        integral contribution alone is routinely smaller than the smallest move
        worth sending down a serial link. Dropping those, as the bare threshold
        did, would discard the integral action entirely and leave a standing
        error the loop could never work off. Sub-threshold corrections are
        therefore carried forward and issued once they add up.
        """
        if not np.isfinite(step):
            self._logger.warning('Ignoring nonfinite focus-lock correction.')
            return
        if not np.isfinite(self._pendingMove):
            self._logger.warning('Clearing nonfinite pending focus-lock movement.')
            self._clearPendingCorrection()
            return
        pending = self._pendingMove + step
        if not np.isfinite(pending):
            self._logger.warning('Clearing overflowing focus-lock movement.')
            self._clearPendingCorrection()
            return
        self._pendingMove = pending
        if abs(self._pendingMove) <= _MIN_MOVE_UM:
            return
        move = self._pendingMove
        self._pendingMove = 0.0
        self._submitMove(move, 'correction')

    # ------------------------------------------------------------------
    # Z commands (off the GUI thread)
    # ------------------------------------------------------------------

    def _submitMove(self, stepUm, kind):
        """Send one relative Z move without waiting for the actuator.

        ``kind`` is ``'correction'``, ``'relock'`` or ``'restore'``. The moves
        are relative increments, so each one is executed, in order, and none
        is merged or dropped. No backlog can build up all the same: ``update``
        issues nothing while a move is in flight, so at most one is pending.
        The outcome arrives in :meth:`_moveFinished` on the controller thread.
        """
        if self.__dict__.get('_shutdownComplete', False):
            return
        tag = (kind, float(stepUm))
        worker = self.__dict__.get('_moveWorker')
        if worker is not None:
            worker.submit(functools.partial(self.movePositioner, stepUm), tag)
            return
        # A controller built without __init__ (test doubles) has no worker:
        # the move runs here, with the same outcome handling.
        error = None
        try:
            self.movePositioner(stepUm)
        except Exception as e:
            error = e
        self._moveFinished(tag, error)

    def _settleMoves(self) -> bool:
        """Controller thread: act on the Z commands finished since the last
        call. Returns whether one is still queued or executing."""
        worker = self.__dict__.get('_moveWorker')
        if worker is None:
            return False
        results, busy = worker.poll()
        for tag, error, finishedAt in results:
            self._moveDoneAt = finishedAt
            self._moveFinished(tag, error)
        return busy

    def _correcting(self) -> bool:
        engine = self.__dict__.get('_flEngine')
        return bool(self.locked and engine is not None and engine.mode == flq.LOCKED
                    and engine.supervisor.state == flq.LOCKED)

    def _moveFinished(self, tag, error):
        """One Z command has been executed (``error`` None) or has failed."""
        kind, stepUm = tag
        engine = self._lockEngine()
        if error is None:
            self._moveFailures = 0
            if kind == 'relock':
                engine.noteRelockMove(stepUm)
            elif kind == 'restore':
                engine.noteRestored(stepUm)
            elif self._correcting():
                engine.noteApplied(stepUm)
            return
        if kind == 'restore':
            engine._relockTraceMeta['restoreError'] = str(error)
            self._logger.error(f'Focus lock: could not restore '
                               f'Z after a failed relock: {error}')
            return
        if kind == 'relock' and engine.mode == flq.RELOCKING:
            # Leave Z wherever the failed command left it; report.
            engine.abortRelock(f'move failed: {error}')
            self._finishRelock(False, f'move failed: {error}', exc=True)
            return
        failures = self.__dict__.get('_moveFailures', 0) + 1
        self._moveFailures = failures
        if not self._correcting():
            # The lock was paused, released or lost while the command was on
            # its way: nothing to hold, but the failure is not silent.
            self._logger.warning(f'Focus lock: a Z move of {stepUm:+.3f} µm failed: {error}')
            return
        if failures >= _MAX_MOVE_FAILURES:
            self._enterLost(f'the focus actuator failed {failures} corrections '
                            f'in a row: {error}')
            return
        # Whether the actuator moved is unknown. Hold like any other doubt:
        # Z frozen, setpoint kept, a fresh loop once frames are trusted again.
        now = perf_counter()
        engine.holdFor(now, 'actuator')
        self._lastPIUpdate = None
        self._clearPendingCorrection()
        self._lastReasonLog = (('actuator',), now)
        self._logger.warning(f'Focus lock: a Z correction of {stepUm:+.3f} µm failed '
                             f'({error}); holding Z, setpoint kept.')
        self._publishFocusLockState()

    def _clearPendingCorrection(self):
        """Drop any carried-forward correction.

        Called wherever the loop restarts or hands over the axis: a fragment of
        correction computed against an old setpoint, or before a scan moved the
        sample, must not be applied afterwards.
        """
        self._pendingMove = 0.0

    def aboutToLockUpdate(self):
        """Advance the reacquisition barrier by one focus estimate.

        The old test was variance-only, so it re-engaged as soon as the signal
        stopped *moving* -- including when it had settled at whatever position
        the scan left it in. It now also requires the signal to be back within
        tolerance of the setpoint the lock was holding before it yielded, and
        gives up after a bounded wait instead of waiting forever.

        Giving up leaves the lock off. Re-engaging against a signal that never
        came back is how a whole tiling run gets acquired out of focus.
        """
        if self._reacquireSamples is None:
            self._reacquireSamples = np.full(
                self.reacquireSampleCount, np.nan
            )
        self._reacquireSamples = np.roll(self._reacquireSamples, 1)
        self._reacquireSamples[0] = self.setPointSignal

        # Deadline first. Accepting a window that only completed after the
        # timeout had already passed would make the timeout advisory, and would
        # re-engage on evidence the operator was told had been rejected.
        if self._failReacquireIfOverdue():
            return

        if not np.isnan(self._reacquireSamples).any():
            settled = np.std(self._reacquireSamples) < self.aboutToLockDiffMax
            target = self._preScanSetPoint
            offset = (
                0.0 if target is None
                else abs(float(np.mean(self._reacquireSamples)) - target)
            )
            if settled and offset <= self.reacquireTolerancePx:
                self._reengageLock(setPoint=target)

    def _failReacquireIfOverdue(self) -> bool:
        """Give up on reacquisition once its deadline has passed.

        Returns whether it gave up, so callers can stop advancing the barrier.
        """
        deadline = self._reacquireDeadline
        if deadline is None or perf_counter() <= deadline:
            return False
        self._logger.warning(
            f'Focus lock did not reacquire within '
            f'{self._reacquireDeadlineS():.2f} s of the scan ending '
            f'({self.reacquireTimeoutS:.2f} s settle allowance plus a '
            f'{self.reacquireSampleCount}-sample window); '
            f'leaving the lock off. Raise reacquireTimeoutS if the piezo needs '
            f'longer to settle, or reacquireTolerancePx if it settles '
            f'off-setpoint by design.'
        )
        self._preScanSetPoint = None
        self._endReacquire(notify=False)
        self._reacquireFailed = True
        self._setLockButton(checked=False)
        self._publishFocusLockState()
        return True

    def updateSetPointData(self):
        if self.currPoint < self.buffer:
            self.setPointData[self.currPoint] = self.setPointSignal
            self.timeData[self.currPoint] = perf_counter() - self.startTime
        else:
            self.setPointData = np.roll(self.setPointData, -1)
            self.setPointData[-1] = self.setPointSignal
            self.timeData = np.roll(self.timeData, -1)
            self.timeData[-1] = perf_counter() - self.startTime
        self.currPoint += 1

    def updatePI(self, timestamp=None):
        # Feed the true interval since the last correction. The integral term
        # is a rate, so with a fixed implicit dt the loop silently detuned
        # whenever ticks were delayed or dropped — exactly when the GUI thread
        # was busy and the lock most needed to keep up.
        if self.setPointSignal is None or not np.isfinite(self.setPointSignal):
            return 0.0
        dt = None
        if timestamp is not None:
            if not np.isfinite(timestamp):
                return 0.0
            if self._lastPIUpdate is not None:
                dt = timestamp - self._lastPIUpdate
            self._lastPIUpdate = timestamp

        move = self.pi.update(self.setPointSignal, dt)

        if not np.isfinite(move) or abs(move) > _SAFETY_STEP_UM:
            # Hold instead of unlocking for good: Z stays where it is, the
            # setpoint is kept, and the loop resumes by itself once frames are
            # trustworthy again (or gives up to "lost" after the hold timeout).
            engine = self._lockEngine()
            reason = engine.holdForSafety(perf_counter(), move)
            self._logger.warning(f'Focus lock safety hold: {reason}; not applied.')
            self._lastPIUpdate = None
            self._clearPendingCorrection()
            self._publishFocusLockState()
            # Report no motion, not the step that tripped the guard. The caller
            # applies whatever this returns.
            return 0.0
        return move

    def lockFocus(self, zpos):
        if not self.locked:
            kp, ki = self._panelGains(self._widget)
            self.pi = PI(self.setPointSignal, 0.001, kp, ki,
                         nominalDt=self.focusTime / 1000.0)
            self._lastPIUpdate = None
            self._clearPendingCorrection()
            self.lockPosition = zpos
            self.locked = True
            self._lockEngine().engage(self.setPointSignal, perf_counter())
            # One line at most: a lock that was lost keeps its line (the
            # setpoint is kept), and locking again used to add a second one
            # that nothing ever removed.
            self._removeLockLine()
            self._widget.focusLockGraph.lineLock = self._widget.focusPlot.addLine(
                y=self.setPointSignal, pen='r'
            )
            self._setLockButton(checked=True)
            self._saveLockState(snapshot=True)
            self._syncRobustnessControls()
            # The next tick shows the state; a recording must not wait for it.
            self._publishRecordingState()

    def _setLockButton(self, *, checked):
        """Keep the button's checked state and its caption in step.

        They were set from different places, so a safety unlock or a
        gain-change unlock left a button that was unchecked but still read
        "Unlock" -- the one control an operator glances at, disagreeing with
        itself.
        """
        try:
            self._widget.lockButton.setChecked(checked)
            self._widget.lockButton.setText('Unlock' if checked else 'Lock')
        except Exception:
            pass

    def _focusZCandidates(self):
        """Visible and hidden positioners with a usable Z positioning axis."""
        names = []
        for name, info in self._setupInfo.positioners.items():
            if not getattr(info, 'forPositioning', False) or 'Z' not in (getattr(info, 'axes', ()) or ()):
                continue
            try:
                manager = self._master.positionersManager[name]
            except (KeyError, AttributeError):
                continue
            if 'Z' not in (getattr(manager, 'axes', ()) or ()):
                continue
            if not callable(getattr(manager, 'move', None)) or not callable(
                getattr(manager, 'get_abs', None)
            ):
                continue
            names.append(name)
        return names

    def _updateActuatorButtonTooltip(self):
        button = getattr(self._widget, 'focusActuatorButton', None)
        if button is not None:
            button.setToolTip(
                f'Current focus Z actuator: {self.positioner} (session only). '
                f'Startup default: {self._setupInfo.focusLock.positioner}'
            )

    def _chooseFocusActuator(self):
        candidates = self._focusZCandidates()
        if not candidates:
            QtWidgets.QMessageBox.warning(self._widget, 'Focus Z actuator',
                                          'No Z-capable positioning devices available.')
            return
        selected, ok = QtWidgets.QInputDialog.getItem(
            self._widget, 'Change focus Z actuator',
            'Focus Z actuator (session only; unlock first):',
            candidates, candidates.index(self.positioner) if self.positioner in candidates else 0,
            False,
        )
        if ok and selected and selected != self.positioner:
            try:
                self.setFocusZActuator(selected)
            except (ValueError, RuntimeError, KeyError) as error:
                QtWidgets.QMessageBox.warning(self._widget, 'Cannot switch focus Z actuator',
                                              str(error))

    def setFocusZActuator(self, name: str):
        """Change only the runtime actuator, without moving either device.

        The camera worker remains running. No lock or calibration sweep may own
        the old axis, and a tile worker must not change its underlying actuator.
        """
        if name not in self._focusZCandidates():
            raise ValueError(f'No suitable focus Z actuator named {name!r}')
        if name == self.positioner:
            return
        if (self.focusLockState() not in (STATE_UNLOCKED, STATE_LOST)
                or self.__dict__.get('_scanSuspendDepth', 0)
                or self._actuatorScanActive()
                or self._moveBusy()
                or self.__dict__.get('_focusCalibrationActive', False)
                or bool(getattr(self.__focusCalibThread, 'isRunning', lambda: False)())
                or getattr(self._commChannel, '_tilingActive', False)):
            raise RuntimeError('Unlock focus and finish calibration, scanning and tiling before switching')
        manager = self._master.positionersManager[name]
        if getattr(manager, 'isAvailable', True) is False:
            raise RuntimeError(f'Focus Z actuator {name!r} is unavailable')
        if getattr(manager, 'requiresReference', False) and not getattr(manager, 'isReferenced', False):
            raise RuntimeError(f'Focus Z actuator {name!r} needs referencing first')
        # Resolve before changing state. Keep the setup file's configured axis
        # untouched: that setting belongs to the original startup positioner.
        self.positioner = name
        self.positionerAxis = 'Z'
        self._clearPendingCorrection()
        self._lastPIUpdate = None
        self._preScanSetPoint = None
        self._reacquireFailed = False
        self._endReacquire(notify=False)
        self._lastTiltFocusMeasurement = None
        # Setpoint, reference and calibration belong to the old actuator. The
        # new one's stored lock (if any) is offered by "re-engage previous".
        self._flEngine = flq.FocusLockEngine()
        self._loadFocusPreferences()
        self._loadStoredLockSettings()
        self._updateActuatorButtonTooltip()
        self._publishFocusLockState()
        self._refreshActuatorPosition()
        self._logger.info('Focus lock Z actuator changed to %s for this session', name)

    def _actuatorScanStarting(self):
        # Independent of the optional Pause during scans focus-lock policy.
        self._actuatorScanDepth += 1
        self._refreshActuatorPosition()

    def _actuatorScanEnded(self):
        self._actuatorScanDepth = max(0, self._actuatorScanDepth - 1)
        self._refreshActuatorPosition()

    def _actuatorScanActive(self):
        return bool(self.__dict__.get('_actuatorScanDepth', 0))

    def _actuatorResetTarget(self, manager, axis):
        # Only a configured single-axis analog reference is a known safe
        # reset convention here. Other reference implementations can HOME
        # multiple axes (e.g. GRBL), which is not a focus actuator reset.
        if axis not in manager.axes or len(manager.axes) != 1:
            return None
        try:
            voltage = float(manager.defaultReferenceVoltage)
            target = float(manager.defaultReferencePosition)
        except (AttributeError, TypeError, ValueError):
            return None
        return target if np.isfinite(voltage) and np.isfinite(target) else None

    def _actuatorResetBlockReason(self, manager, axis):
        if self._shutdownComplete:
            return 'Focus lock is closing.'
        if self._actuatorScanActive() or getattr(self._commChannel, '_tilingActive', False):
            return 'Finish scanning or tiling first.'
        if self.focusLockState() != STATE_UNLOCKED:
            return 'Unlock focus first.'
        if (self._focusCalibrationActive
                or bool(getattr(self.__focusCalibThread, 'isRunning', lambda: False)())):
            return 'Finish focus calibration first.'
        if not manager.isAvailable or not manager.isUsable:
            return 'Focus actuator unavailable.'
        if self._actuatorResetTarget(manager, axis) is None:
            return 'No supported default analog reference is configured.'
        return None

    def _refreshActuatorPosition(self):
        """Display-only refresh from the same cache as PositionerController."""
        if self._shutdownComplete:
            return
        manager = self._master.positionersManager[self.positioner]
        axis = self._focusAxisName()
        reason = self._actuatorResetBlockReason(manager, axis)
        target = self._actuatorResetTarget(manager, axis)
        # Keep the last displayed position during a hardware scan; its
        # waveform is not represented by individual tracked commands.
        if not self._actuatorScanActive():
            position = None
            if manager.isAvailable and manager.isUsable:
                try:
                    value = float(manager.getTrackedPosition()[axis])
                    if np.isfinite(value):
                        position = value
                except (KeyError, TypeError, ValueError):
                    pass
            self._widget.setActuatorPosition(self.positioner, axis, position)
        self._widget.setActuatorResetState(target, reason)

    def _resetActuatorPosition(self):
        """Explicitly return an unlocked analog actuator to its reference."""
        manager = self._master.positionersManager[self.positioner]
        axis = self._focusAxisName()
        reason = self._actuatorResetBlockReason(manager, axis)
        if reason is not None:
            self._refreshActuatorPosition()
            return
        try:
            # reference() itself is not covered by the manager's move/setPosition
            # resource guard, and NI-DAQ reference calls _setPosition directly.
            with get_resource_registry().command(positioner_key(self.positioner),
                                                 label='Focus actuator reset'):
                manager.reference(axis=axis)
        except Exception as error:
            self._logger.error('Focus actuator reset failed', exc_info=True)
            self._widget.showActuatorResetError(str(error))
        finally:
            self._refreshActuatorPosition()

    def _resolvePositionerAxis(self):
        """Resolve which axis to use for focus-lock movements."""
        positionerAxis = getattr(self._setupInfo.focusLock, 'positionerAxis', None)
        if positionerAxis is not None:
            return positionerAxis

        positionerManager = self._master.positionersManager[self.positioner]
        if 'Z' in positionerManager.axes:
            return 'Z'

        return 0

    def getPositionerAbs(self):
        """Get absolute position from the configured positioner axis."""
        return self._master.positionersManager[self.positioner].get_abs(self.positionerAxis)

    def getTiltCalibrationSnapshot(self):
        """Read-only, non-polling snapshot for experimental XY/Z tilt logging.

        Called by the tiling *worker*, so read only scalar/immutable state and
        the positioner's cached get_abs() value. No widgets or serial requests.
        Samples may be slightly asynchronous to the DAC command; this is a
        deliberately lightweight calibration experiment, not a synchronizer.
        """
        state = self.focusLockState()
        reading = self.__dict__.get('_lastTiltFocusMeasurement')
        signal, age = (None, None) if reading is None else (
            reading[0], max(0.0, perf_counter() - reading[1])
        )
        pi = getattr(self, 'pi', None)
        setpoint = float(pi.setPoint) if state == STATE_LOCKED and pi is not None else None
        positioner = self._master.positionersManager[self.positioner]
        z = float(positioner.get_abs(self.positionerAxis))
        dac_voltage = None
        dac_clamped = False
        # SerialDacZManager exposes its voltage calibration but no readback;
        # detect when its cached position could disagree with the applied DAC.
        if all(hasattr(positioner, name) for name in (
            '_offset_voltage', '_volts_per_um', '_min_voltage', '_max_voltage',
        )):
            dac_voltage = (float(positioner._offset_voltage)
                           + z * float(positioner._volts_per_um))
            dac_clamped = not (positioner._min_voltage <= dac_voltage
                               <= positioner._max_voltage)
        return {
            'focus_z_um': z,
            'focus_signal_px': signal,
            'focus_setpoint_px': setpoint,
            'focus_error_px': (signal - setpoint if signal is not None
                               and setpoint is not None else None),
            'measurement_age_s': age,
            'max_measurement_age_s': max(1.0, 5.0 / float(self.updateFreq)),
            'lock_state': state,
            'positioner_available': bool(getattr(positioner, 'isAvailable', True)),
            'dac_voltage_v': dac_voltage,
            'dac_voltage_clamped': dac_clamped,
        }

    def movePositioner(self, value):
        """Move the configured positioner axis."""
        if not np.isfinite(value):
            raise ValueError('Nonfinite focus-lock relative move')
        self._master.positionersManager[self.positioner].move(value, self.positionerAxis)

    def setPositionerAbs(self, value):
        """Move the configured positioner axis to an absolute coordinate."""
        if not np.isfinite(value):
            raise ValueError('Nonfinite focus-lock absolute move')
        self._master.positionersManager[self.positioner].setPosition(
            value, self.positionerAxis
        )


class ProcessDataThread(Thread):
    """Grabs focus-camera frames and computes the focus signal off the GUI thread.

    This class used to be constructed but never started, so its gaussian
    filter, peak search and centre-of-mass all executed inside the Qt event
    loop via the controller's timer. Any other GUI-thread work — a tiling scan
    repainting its mosaic being the worst offender — directly delayed the
    focus correction. It now runs as a real worker: it publishes the newest
    completed estimate, and the controller's timer consumes whatever is ready.
    """

    def __init__(self, controller, *args, **kwargs):
        self._controller = controller
        self._stopRequested = threading.Event()
        self._resultLock = threading.Lock()
        self._result = None
        self.latestimg = None
        super().__init__(*args, **kwargs)

    def stop(self):
        self._stopRequested.set()

    def takeResult(self):
        """Pop the newest ``(image, setPointSignal, timestamp)``, or None."""
        with self._resultLock:
            result = self._result
            self._result = None
            return result

    def run(self):
        while not self._stopRequested.is_set():
            iterationStart = perf_counter()
            try:
                img = self.grabCameraFrame()
                if img is None:
                    if self._stopRequested.wait(0.01):
                        break
                    continue
                setPointSignal = self.update(self._controller.twoFociVar)
                features = self.measureFeatures()
                # Preserve finite blank-frame display estimates when quality
                # features are available. Without them, do not trust a blank.
                if (features is None and setPointSignal is not None
                        and np.max(img) == np.min(img)):
                    setPointSignal = None
            except Exception as e:
                self._controller._logger.error(
                    f'Focus signal update failed: {e}', exc_info=True
                )
                if self._stopRequested.wait(0.1):
                    break
                continue

            with self._resultLock:
                self._result = (img, setPointSignal, perf_counter(), features)

            # Pace the worker to the configured update rate instead of
            # spinning: the camera cannot deliver useful new information
            # faster than it delivers frames.
            processingTime = perf_counter() - iterationStart
            waitTime = max(
                0.001,
                self._controller.focusTime / 1000.0 - processingTime,
            )
            if self._stopRequested.wait(waitTime):
                break

    def measureFeatures(self):
        """Trust features of the frame ``update`` just estimated, or None.

        Runs on this worker (about 0.6 ms on a 400x400 frame, against ~7 ms
        for the Gaussian filter ``update`` already does). A failure here
        costs only the trust check of this frame -- logged once -- never the
        focus estimate itself.
        """
        filtered = self.__dict__.get('_lastFiltered')
        peak = self.__dict__.get('_lastPeak')
        if filtered is None or peak is None:
            return None
        controller = self._controller
        engine = controller.__dict__.get('_flEngine')
        reference = engine.reference if engine is not None else None
        try:
            return flq.measure_frame(
                filtered, self.latestimg, int(peak[0]), int(peak[1]), reference,
                twoFoci=bool(controller.__dict__.get('twoFociVar', False)))
        except Exception as error:
            if not self.__dict__.get('_featureErrorLogged', False):
                self._featureErrorLogged = True
                controller._logger.warning(f'Focus lock trust features unavailable: {error}')
            return None

    @staticmethod
    def _spotCentre(window, frame):
        """Row centroid of the spot in ``window``, in window coordinates.

        A plain centre of mass is taken over the raw intensities, so the
        background pedestal contributes to every pixel and drags the result
        toward the window's geometric centre. That pull scales with how bright
        the spot is *relative* to the background, so any fluctuation in spot
        intensity moves the reported position even with a perfectly still
        sample -- an optical-power wobble read as defocus.

        Subtracting an estimated background and discarding what remains below
        a fraction of the peak makes the estimate almost independent of spot
        brightness. Simulated against a 400x400 frame, RMS error stays ~9 nm
        from 0% to 50% frame-to-frame intensity jitter, where the unsubtracted
        centroid degrades from 4 nm to 32 nm. It gives up a little in the
        perfectly stable case and buys immunity in the realistic one.

        The background is the frame median: the spot occupies a small part of
        the frame, so the median sits in the background whatever the spot does.
        """
        weights = np.asarray(window, dtype=np.float32) - float(np.median(frame))
        peak = float(weights.max()) if weights.size else 0.0
        if peak > 0.0:
            weights = weights - _SPOT_THRESHOLD_FRACTION * peak
            np.clip(weights, 0.0, None, out=weights)
            profile = weights.sum(axis=1)
            total = float(profile.sum())
            if total > 0.0:
                rows = np.arange(profile.size, dtype=np.float32)
                return float((profile * rows).sum() / total)
        # Nothing rises above the background: fall back rather than divide by
        # zero, so a blocked or unlit camera degrades instead of raising.
        window = np.asarray(window)
        if window.size and float(np.abs(window).sum()) > 0.0:
            position = float(ndi.center_of_mass(window)[0])
            if np.isfinite(position):
                return position
        # An all-zero frame (a camera delivering nothing, a mock): there is no
        # centre of mass at all. The middle of the window, not NaN -- NaN went
        # into the trace and the plot raised on every repaint.
        return (window.shape[0] - 1) / 2.0 if window.ndim and window.shape[0] else 0.0

    def grabCameraFrame(self):
        detectorManager = self._controller._master.detectorsManager[self._controller.camera]
        sharedImage = detectorManager.getLatestFrameShared()
        if sharedImage is None:
            return None
        # The detector may recycle its shared buffer while this worker applies
        # filters. Work on an owned snapshot so one estimate never combines
        # pixels from two camera frames.
        self.latestimg = np.array(sharedImage, copy=True)
        # 1.5 swap axes of frame (depending on setup, make this a variable in the json)
        if self._controller._setupInfo.focusLock.swapImageAxes:
            self.latestimg = np.swapaxes(self.latestimg,0,1)
        return self.latestimg

    def update(self, twoFociVar):
        # Filter in floating point. gaussian_filter preserves its input dtype,
        # so a uint16 camera frame stayed uint16 and integer truncation
        # collapsed it into broad flat plateaus -- on a representative 400x400
        # two-spot frame, 117k distinct values down to 683.
        #
        # That was ruinous for the two-foci peak search: plateaus produce many
        # near-coincident candidates, and enforcing the minimum spacing between
        # them cost 574 ms per frame against 2.4 ms for the same scene in
        # float32. scipy.ndimage holds the GIL, and the worker is asked for a
        # new estimate every focusTime (100 ms by default), so the GUI was
        # starved for as long as the option stayed ticked.
        #
        # It also quantized the centre of mass that *both* paths depend on.
        # Do not reuse the previous frame's features on an invalid image.
        self._lastFiltered = self._lastPeak = None
        image = np.asarray(self.latestimg, dtype=np.float32)
        if image.ndim != 2 or image.size == 0 or not np.isfinite(image).all():
            return None
        imagearraygf = ndi.gaussian_filter(image, 7)
        if not np.isfinite(imagearraygf).all():
            return None

        # Update the focus signal
        if twoFociVar:
            # num_peaks bounds the spacing work whatever the frame looks like,
            # so a saturated or low-contrast image can no longer stall the
            # worker. Two foci need only a handful of candidates to choose
            # between.
            allmaxcoords = peak_local_max(
                imagearraygf, min_distance=60, num_peaks=_MAX_FOCI_CANDIDATES
            )
            if len(allmaxcoords) == 0:
                # No distinct maximum: fall back to the plain global peak
                # rather than raising every frame.
                centercoords = np.where(imagearraygf == imagearraygf.max())
                centercoords2 = np.array(
                    [centercoords[0][0], centercoords[1][0]]
                )
            else:
                # Of the two brightest maxima, take the upper one. The previous
                # hand-rolled selection raised IndexError whenever fewer than
                # two peaks were found, which the worker then logged with a
                # full traceback on every tick.
                intensities = imagearraygf[
                    allmaxcoords[:, 0], allmaxcoords[:, 1]
                ]
                brightest = allmaxcoords[np.argsort(intensities)[-2:]]
                centercoords2 = brightest[np.argmin(brightest[:, 0])]
        else:
            centercoords = np.where(imagearraygf == np.array(imagearraygf.max()))
            centercoords2 = np.array([centercoords[0][0], centercoords[1][0]])

        subsizey = 50
        subsizex = 50
        # Clamp to the frame's real shape. These bounds were hardcoded to
        # 1024/1280, which silently truncated the sub-window (or missed part of
        # it) on any focus camera or crop that is not exactly that size.
        frame_h, frame_w = imagearraygf.shape[:2]
        xlow = max(0, (centercoords2[0] - subsizex))
        xhigh = min(frame_h, (centercoords2[0] + subsizex))
        ylow = max(0, (centercoords2[1] - subsizey))
        yhigh = min(frame_w, (centercoords2[1] + subsizey))

        imagearraygfsub = imagearraygf[xlow:xhigh, ylow:yhigh]
        massCenter = self._spotCentre(imagearraygfsub, imagearraygf)
        if massCenter is None or not np.isfinite(massCenter):
            return None
        self._lastFiltered = imagearraygf
        self._lastPeak = (int(centercoords2[0]), int(centercoords2[1]))
        # Re-reference the window-local centroid to the frame by adding where
        # the window actually starts. This added the *peak* coordinate instead,
        # which is 'subsizex' further along, so the reported position sat a
        # constant 50 px from the spot -- visible as the marker line never
        # lining up with the maximum.
        #
        # Worse than cosmetic within 'subsizex' of the low edge, where the
        # window is clipped and the peak coordinate stops tracking the window
        # start: there the error became signal-dependent and the loop gain
        # nearly doubled, so the lock was non-linear exactly where the spot
        # ran close to the edge of the crop.
        massCenterGlobal = massCenter + xlow
        return massCenterGlobal


class FocusCalibThread(Thread):
    sigCalibrationFinished = Signal(float)

    def __init__(self, controller, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self._controller = controller
        self._stopRequested = threading.Event()
        self._yieldActuator = threading.Event()
        self._dataLock = threading.Lock()
        self.fromVal = None
        self.toVal = None
        self.scan_list = np.array([])
        self.signalData = []
        self.positionData = []
        self.poly = np.array([])
        self.calibrationResult = np.array([])
        self.calibratedAt = None

    def configure(self, fromVal, toVal):
        self.fromVal = float(fromVal)
        self.toVal = float(toVal)
        self._stopRequested.clear()
        self._yieldActuator.clear()

    def stop(self):
        self._stopRequested.set()

    def stopAndYieldActuator(self):
        """Cancel without the usual restore-to-start move.

        Normal cancellation ends by driving the axis back to where calibration
        found it. That is exactly wrong when the reason for cancelling is that
        a scan has taken the actuator: the restore would be one more command
        fighting the scan waveform, issued from a worker thread. The scan owns
        the axis from here, so this abandons the sweep where it stands and
        lets the scan's own return-to-center define the final position.
        """
        self._yieldActuator.set()
        self._stopRequested.set()

    def run(self):
        if self.fromVal is None or self.toVal is None:
            return

        signalData = []
        positionData = []
        scan_list = np.round(np.linspace(self.fromVal, self.toVal, 20), 2)
        startPosition = None
        completed = False
        failed = False
        cancelled = False
        poly = None
        calibrationResult = None
        cal_nm = None

        def setAbsolutePosition(target):
            setter = getattr(self._controller, 'setPositionerAbs', None)
            if setter is not None:
                setter(target)
                return
            current = self._controller.getPositionerAbs()
            self._controller.movePositioner(target - current)

        try:
            startPosition = self._controller.getPositionerAbs()
            for offset in scan_list:
                if self._stopRequested.is_set():
                    cancelled = True
                    break
                setAbsolutePosition(startPosition + offset)
                # Event.wait makes the former fixed sleep cooperatively
                # cancellable during controller shutdown.
                if self._stopRequested.wait(0.5):
                    cancelled = True
                    break
                signalData.append(self._controller.setPointSignal)
                positionData.append(self._controller.getPositionerAbs())

            if not cancelled and not self._stopRequested.is_set():
                # A target outside the axis's travel is refused or clipped and
                # the readback stays at the end stop: a fit through that is a
                # slope of the wrong axis, not a calibration of this one.
                requested = abs(self.toVal - self.fromVal)
                reached = float(np.ptp(positionData))
                if reached < 0.5 * requested:
                    raise ValueError(
                        f'the focus axis moved only {reached:.3g} µm of the requested '
                        f'{requested:.3g} µm (at the end of its travel?); '
                        'calibrate over a range it can reach')
                poly = np.polyfit(positionData, signalData, 1)
                if poly[0] == 0:
                    raise ValueError('focus calibration slope is zero')
                calibrationResult = np.around(poly, 4)
                cal_nm = float(np.round(1000 / poly[0], 1))
                completed = True
            else:
                cancelled = True
        except Exception as e:
            failed = True
            self._controller._logger.error(
                f'Focus calibration failed: {e}', exc_info=True
            )
        finally:
            if self._yieldActuator.is_set():
                # A scan took the axis. Restoring our own start position here
                # would be one more command fighting the scan waveform.
                self._controller._logger.warning(
                    'Focus calibration was cancelled because a scan took the '
                    'focus axis; its results are discarded and the axis is '
                    'left to the scan.'
                )
            elif startPosition is not None:
                try:
                    setAbsolutePosition(startPosition)
                except Exception as e:
                    failed = True
                    self._controller._logger.error(
                        f'Focus calibration could not restore its starting '
                        f'position: {e}',
                        exc_info=True,
                    )

        if failed or cancelled or not completed:
            return
        with self._dataLock:
            self.scan_list = scan_list
            self.signalData = signalData
            self.positionData = positionData
            self.poly = poly
            self.calibrationResult = calibrationResult
            self.calibratedAt = time.time()

        if not self._stopRequested.is_set():
            # The receiver lives on the GUI thread, so Qt queues the widget
            # update instead of touching it from this worker thread.
            self.sigCalibrationFinished.emit(cal_nm)

    def getData(self):
        with self._dataLock:
            return {
                'signalData': list(self.signalData),
                'positionData': list(self.positionData),
                'poly': np.array(self.poly, copy=True),
                'calibratedAt': self.calibratedAt,
            }


class PI:
    """Simple implementation of a discrete PI controller.
    Taken from http://code.activestate.com/recipes/577231-discrete-pid-controller/
    Author: Federico Barabas"""
    def __init__(self, setPoint, multiplier=1, kp=0, ki=0, nominalDt=0.0,
                 maxIntegralScale=5.0):
        self._kp = multiplier * kp
        self._ki = multiplier * ki
        self._setPoint = setPoint
        self.multiplier = multiplier
        self.error = 0.0
        self.out = 0.0
        self._started = False
        # Interval the gains were tuned at. dt-scaling is relative to this, so
        # existing kp/ki values keep their meaning when the loop runs on time.
        self.nominalDt = nominalDt
        self.maxIntegralScale = maxIntegralScale

    def update(self, currentValue, dt=None):
        """ Advance the loop and return the *increment* to apply.

        The positioner integrates relative moves, so what it needs each tick is
        the change in the controller's command, not the command itself.

        ``dt`` is the interval in seconds since the previous update. The
        integral term is scaled by it so the loop behaves the same whether it
        is running at its nominal rate or has been delayed; pass None to keep
        the historical fixed-interval behaviour. Invalid inputs return zero
        without modifying the controller state. """
        # Validate before mutating *any* controller state. NaN from a missing
        # camera frame must not persist as lastError/out across later frames.
        values = (currentValue, self.setPoint, self.kp, self.ki, self.out)
        if not all(value is not None and np.isfinite(value) for value in values):
            return 0.0
        if dt is not None and not np.isfinite(dt):
            return 0.0
        if self.started and not np.isfinite(self.lastError):
            return 0.0
        error = self.setPoint - currentValue
        if not np.isfinite(error):
            return 0.0
        # Guard against a stalled or non-monotonic clock producing a huge or
        # negative integral kick after a delay.
        scale = 1.0
        if dt is not None and self.nominalDt > 0:
            scale = min(max(dt, 0.0) / self.nominalDt, self.maxIntegralScale)
        if self.started:
            dError = error - self.lastError
            step = self.kp * dError + self.ki * error * scale
        else:
            # This only runs in the first step
            step = self.kp * error
        newOut = self.out + step
        if not np.isfinite(step) or not np.isfinite(newOut):
            return 0.0
        # ``out`` is the running command the loop is asking the actuator to
        # hold. It is kept for diagnostics only: what the caller applies is the
        # *increment*, because the positioner integrates relative moves. This
        # method used to return ``out`` itself, which the caller then applied
        # relatively -- so the actuator integrated an already-integrated
        # command and the loop became a double integrator, marginally stable
        # and prone to wandering on noise.
        self.error = error
        self.out = newOut
        self.lastError = error
        if self.started:
            self.dError = dError
        self.started = True
        return step

    def restart(self):
        self.started = False

    @property
    def started(self):
        return self._started

    @started.setter
    def started(self, value):
        self._started = value

    @property
    def setPoint(self):
        return self._setPoint

    @setPoint.setter
    def setPoint(self, value):
        self._setPoint = value

    @property
    def kp(self):
        return self._kp

    @kp.setter
    def kp(self, value):
        self._kp = value

    @property
    def ki(self):
        return self._ki

    @ki.setter
    def ki(self, value):
        self._ki = value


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
