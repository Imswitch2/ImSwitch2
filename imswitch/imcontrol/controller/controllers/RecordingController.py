import os
import inspect
import logging
import threading
import time
from io import BytesIO
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Optional, Union, List, Dict, Any
import h5py
import numpy as np
from qtpy import QtCore

from imswitch.imcommon.framework import Signal, Timer
from imswitch.imcommon.model import ostools, APIExport
from imswitch.imcontrol.model import RecMode, SaveMode, SaveFormat, getWidgetStatePersistence
from imswitch.imcontrol.model import storage_profile_editor as _profile_editor
from imswitch.imcontrol.model import storage_profiles as _storage_profiles
from imswitch.imcontrol.model.acquisition_result import (
    AcquisitionResult, acquisitionResultFromFiles,
)
from imswitch.imcontrol.model.managers.RecordingManager import (
    DETECTOR_ARM_TIMEOUT_S, RECORDING_ARM_TIMEOUT, WRITER_OPEN_TIMEOUT_S,
    FailureKind,
)
from ..basecontrollers import ImConWidgetController, StatefulComponentMixin, ComponentStateApplyMode
from ..WorkflowServices import ScanSeriesSettings
from imswitch.imcontrol.model.stop_coordinator import (
    AUTO as STOP_PARENT_AUTO, GRACEFUL as STOP_GRACEFUL,
    request_common_stop, start_refusal, stop_coordinator_of,
)
from imswitch.imcommon.model import initLogger
from ._acquisition_layout_source import with_lapse_partition
from imswitch.imcontrol.model.recording_participants import (
    laser_power_devices, recording_attrs_for,
)

# Poll interval used to wait out a still-finalizing recording before starting
# the next timelapse timepoint (see nextLapse). Small so a Freq=0 lapse advances
# as soon as the previous recording clears, without busy-spinning the GUI thread.
_LAPSE_RECORDING_DRAIN_RETRY_MS = 25
# How long a new recording waits for the previous one's worker to release
# its detector and end (bounded at about 2 s in the manager).
_PREVIOUS_RECORDING_LET_GO_S = 3.0


def _waitForPreviousRecordingToLetGo(manager) -> None:
    """Give the previous recording's worker a moment to finish leaving.

    ``recordingEnded`` is emitted before the worker has released the
    detector (a camera stop, up to about 2 s on real cameras) and its
    thread has ended; until then the manager refuses a new recording. A
    script that starts the next recording from that signal, or a quick
    second click on REC, was refused with "still shutting down" on real
    cameras (a mock stops at once). The wait needs no event loop and is
    bounded; if the worker is still there afterwards the manager's own
    refusal says so. The lapse paths have their own retry and arrive
    here with nothing to wait for."""
    shutdownComplete = getattr(manager, 'shutdownComplete', None)
    if not callable(shutdownComplete):
        return
    deadline = time.monotonic() + _PREVIOUS_RECORDING_LET_GO_S
    try:
        while (not getattr(manager, 'record', False)
               and not shutdownComplete()
               and time.monotonic() < deadline):
            time.sleep(0.01)
    except Exception:
        # startRecording asks again and reports what it finds.
        pass


_EXTERNALLY_PACED_NEEDS_PROVIDER = (
    'An externally paced series needs a positioning provider to hold each '
    'point until it is due.'
)
# QTimer uses a signed 32-bit millisecond interval on supported Qt versions.
# Long camera lapses are scheduled in bounded chunks so intervals longer than
# roughly 24 days cannot wrap into an immediate timer.
_MAX_LAPSE_TIMER_MS = 2_147_000_000


def _compose_recording_savename(base_savename: str, suffix=None) -> str:
    base_savename = str(base_savename or '').strip('_')
    suffix = str(suffix or '').strip('_')

    if base_savename and suffix:
        return f'{base_savename}_{suffix}_rec'
    if suffix:
        return f'{suffix}_rec'
    if base_savename:
        return f'{base_savename}_rec'
    return 'rec'


@dataclass(frozen=True)
class ScanSeriesRecordingResult:
    """What :meth:`RecordingController.recordScanSeries` answered.

    ``accepted`` means the recording is armed and its scan was started; the
    recording then ends as any other does (``sigRecordingEnded`` /
    ``sigRecordingFailed``). A refusal changes nothing and says why.
    """

    accepted: bool
    reason: str = ''


@dataclass(frozen=True)
class _ScanSeriesRequest:
    """A recording a scan panel asked for, alive while that recording runs.

    Read sites that would otherwise ask the Recording widget (which detectors,
    which scan source, how many lapse points, which interval) ask this first,
    so the request never rewrites the user's Recording panel.
    """

    source: Any
    detectorNames: tuple
    frames: int
    intervalSeconds: float
    singleFile: bool
    previousMode: Any
    # 'scan' (a scan panel's series, ``source`` is that panel) or 'camera'
    # (a camera lapse for a caller such as the Timelapse module; ``source`` is
    # None because nothing is being scanned).
    kind: str = 'scan'
    # Frames written per camera-lapse point. Scan series ignore it.
    framesPerPoint: int = 1
    # True when something else decides when each point is due: Recording then
    # starts every next point at once and lets the installed positioning gate
    # hold it. ``intervalSeconds`` is still the operator's interval, reported
    # in the metadata.
    externallyPaced: bool = False
    # Who may stop the series (stopSeries). Defaults to ``source``.
    owner: Any = None
    # Where and how the caller's recording is written, instead of the
    # Recording panel's folder, file name and format (None: the panel's).
    # A caller that names a folder always records to disk, whatever save
    # mode the panel holds: its file is what it asked for.
    folder: Optional[str] = None
    fileName: Optional[str] = None
    saveFormat: Optional[str] = None
    # Attributes added to every recorded detector's metadata, as flat
    # ``Category:key`` names (the SharedAttributes convention).
    extraAttrs: Optional[Dict[str, Any]] = None


def _dispatchWithoutLifecycle(dispatch, *args):
    """Dispatch a scan without letting the dispatcher publish its start.

    A dispatcher predating ``notify_starting`` never published one, which
    is exactly what is being asked for -- so falling back to the positional
    call is the requested behaviour, not a degraded approximation of it.
    The fallback is narrowed to this call's own signature mismatch: an
    adapter that accepts the keyword and then raises ``TypeError`` from
    inside must not be silently re-dispatched, which would start the scan
    twice.
    """
    try:
        return dispatch(*args, notify_starting=False)
    except TypeError as error:
        if 'notify_starting' not in str(error):
            raise
    return dispatch(*args)


def unsupported_memory_save_mode(saveMode, saveFormat):
    """Why this save mode and format cannot be recorded, or ``None``.

    Only HDF5 can be recorded to memory alone: Zarr has no memory store (the
    writer fails at open) and a TIFF in memory fails when it is finalised. A
    Zarr recording kept beside its file is handed over as a group and works;
    a TIFF recording is never handed over, so *keep in memory* would silently
    mean *on disk only*. Refusing before the first frame beats either.
    """
    if saveMode not in (SaveMode.RAM, SaveMode.DiskAndRAM):
        return None
    if saveFormat == SaveFormat.HDF5:
        return None
    if saveFormat == SaveFormat.ZARR and saveMode == SaveMode.DiskAndRAM:
        return None
    if saveMode == SaveMode.RAM:
        return (
            f'"Save in memory" needs the HDF5 format; a {saveFormat.name} '
            f'recording cannot be kept in memory alone. Choose HDF5, '
            f'"Save on disk and keep in memory" (HDF5 or ZARR), or '
            f'"Save on disk".'
        )
    return (
        f'"Save on disk and keep in memory" is not available for the '
        f'{saveFormat.name} format; a {saveFormat.name} recording is never '
        f'handed over in memory. Choose HDF5 or ZARR, or "Save on disk".'
    )


def recording_length_problem(widget, recMode):
    """Why the "Number of frames" / "Time (s)" field cannot start a recording
    (empty, not a number, below 1 frame, not above 0 s), or ``None``.

    Such a recording used to start, write nothing and finish "stopped early"
    without a word to the user.
    """
    try:
        if recMode == RecMode.SpecFrames:
            frames = widget.getNumExpositions()
            if frames < 1:
                return 'Number of frames must be at least 1.'
        elif recMode == RecMode.SpecTime:
            seconds = widget.getTimeToRec()
            if not seconds > 0 or seconds == float('inf'):
                return 'Time (s) must be a number above 0.'
    except ValueError:
        what = 'Number of frames' if recMode == RecMode.SpecFrames else 'Time (s)'
        return f'{what} must be a number.'
    except Exception:
        return None
    return None


def memory_save_mode_problem(widget):
    """Why the widget's selected save mode and format cannot be recorded, or ``None``.

    A widget that cannot answer (a bare test double, or none at all) has no
    selection to check and is not refused.
    """
    try:
        saveMode = SaveMode(widget.getRecSaveMode())
        saveFormat = SaveFormat(widget.getSaveFormat())
    except Exception:
        return None
    return unsupported_memory_save_mode(saveMode, saveFormat)


def _recordingScanBoundary(recMode, source):
    """The scan signal ('built' or 'started') at which a recording bound to
    ``source`` sets its frame boundary, or None: only Scan once / Scan lapse,
    and only for a source that declares ``beadRecBoundary``."""
    if recMode not in (RecMode.ScanOnce, RecMode.ScanLapse):
        return None
    boundary = getattr(source, 'beadRecBoundary', None)
    return boundary if boundary in ('built', 'started') else None


class RecordingController(ImConWidgetController, StatefulComponentMixin):
    """ Linked to RecordingWidget. """

    _sigExactScanRequestCompleted = Signal(object)

    componentName = 'Recording'
    stateSchemaVersion = 1
    legacyStateNames = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__logger = initLogger(self)
        self._widget.setDetectorList(
            self._master.detectorsManager.execOnAll(lambda c: c.model,
                                                    condition=lambda c: c.forAcquisition)
        )
        # The widget opens on Auto: show what that mode shows.
        self.detectorChanged()
        self._widget.setLasersList(
            self._master.lasersManager.execOnAll(lambda c: c.name)
        )

        self.settingAttr = False
        self.recording = False
        self.doneScan = False
        self.endedRecording = False
        # Guards the programmatic REC-button reset in recordingCycleEnded() from
        # re-entering toggleREC() as if the user had pressed stop (which would
        # end a scan recording still draining toward its frame target).
        self._finalizingRecCycle = False
        self.lapseCurrent = -1
        self.specLapseCurrent = -1
        self.lapseTotal = 0
        self.stopRequested = False
        self.timer = None
        self._cameraLapseIntervalS = None
        self._cameraLapseNextDeadline = None
        self._cameraLapsePlannedStart = None
        self._scanStartPublished = False
        self._scanRequestAccepted = False
        self._acceptedScanRunToken = None
        self._acceptedScanCompletion = None
        self._exactScanCompletionHandled = False
        self._scanLifecycleEndedObserved = False
        self._recordingScanSource = None
        self._recordingOperationActive = False
        self._autoDetectorChoice = None
        self._recordingManagerGeneration = None
        self._recordingGenerationBeforeOperation = None
        self._recordingFailureHandled = False
        self._recordingFailureAwaitingScanEnd = False
        self._recordingFailedCurrent = False
        self._recordingCycleTerminalHandled = False
        self._hdf5LapseStopAnchor = None
        self._hdf5LapseCompleted = 0
        self._hdf5LapseSealedIndices = set()
        self._shutdownRequested = False
        # See recordScanSeries: set only while a panel-requested recording runs.
        self._seriesRequest = None
        # ``(failed, message)`` callback of the running series; kept beside the
        # request (not in it) because it is stored only once the series was
        # accepted, and fired once from _endScanSeriesRequest.
        self._seriesOnEnded = None
        self._seriesEndOutcome = None
        self._activeScanSeriesSettings = None
        self._lastRecordingFailure = ''
        # Set while a scan-once recording is armed and waiting for the operator
        # to start a scan from one of several scan widgets. The frame
        # expectation is read from whichever controller announces itself, not
        # guessed at arm time. See _activeScanSourceChanged.
        self._awaitingScanSourceArm = False
        # Widget key of the timelapse-scan source, surviving repopulation of
        # the chooser and restored from the saved component state.
        self._scanSourcePreference = ''
        # Set when a late-bound scan owns the run-level lifecycle instead of
        # this controller. _scanStartPublished stays False in that case, so the
        # terminal checks need this to tell "no scan was ever expected" from
        # "a scan was expected and somebody else published its start".
        self._scanStartOwnedByScanSource = False
        self._producerAcquisitionLayouts = None
        self._recordingBaseSavename = None
        self._recordingFilenameSuffix = None
        self._recordingFilenameSuffixFrozen = False

        self._widget.setsaveFormat(SaveFormat.HDF5.value)
        self._widget.setSnapSaveMode(SaveMode.Disk.value)
        self._widget.setSnapSaveModeVisible(self._setupInfo.hasWidget('Image'))

        self._widget.setRecSaveMode(SaveMode.Disk.value)
        self._widget.setRecSaveModeVisible(
            self._moduleCommChannel.isModuleRegistered('improcess')
        )

        self.untilStop()

        # Connect CommunicationChannel signals
        recordingManager = self._master.recordingManager
        detailedRecordingSignals = all(
            hasattr(getattr(recordingManager, name, None), 'connect')
            for name in (
                'sigRecordingStartedDetailed',
                'sigRecordingEndedDetailed',
                'sigRecordingFailedDetailed',
            )
        )
        self._usesDetailedRecordingSignals = detailedRecordingSignals
        if detailedRecordingSignals:
            recordingManager.sigRecordingStartedDetailed.connect(
                self._recordingStartedDetailed
            )
            recordingManager.sigRecordingEndedDetailed.connect(
                self._recordingEndedDetailed
            )
            recordingManager.sigRecordingFailedDetailed.connect(
                self._recordingFailedDetailed
            )
        else:
            self._commChannel.sigRecordingStarted.connect(
                self.recordingStarted
            )
            self._commChannel.sigRecordingEnded.connect(self.recordingEnded)
            self._commChannel.sigRecordingFailed.connect(
                self.recordingFailed
            )
        self._commChannel.sigScanDone.connect(self.scanDone)
        self._commChannel.sigScanEnded.connect(self._scanLifecycleEnded)
        # The scan's frame boundary for a scan-bound recording; which of the
        # two applies is the scan source's own declaration (beadRecBoundary).
        self._commChannel.sigScanBuilt.connect(self._onScanBuiltForRecording)
        self._commChannel.sigScanStarted.connect(self._onScanStartedForRecording)
        self._commChannel.sigUpdateRecFrameNum.connect(self.updateRecFrameNum)
        self._commChannel.sigUpdateRecTime.connect(self.updateRecTime)
        self._commChannel.sharedAttrs.sigAttributeSet.connect(self.attrChanged)
        self._commChannel.sigSnapImg.connect(self.snapFromPanel)
        self._commChannel.sigSnapImgPrev.connect(self.snapImagePrev)
        self._commChannel.sigStartRecordingExternal.connect(self.startRecording)
        self._commChannel.sigStartRecording.connect(self.startRecording)
        self._commChannel.sigStopRecording.connect(self.stopRecording)
        queuedConnection = getattr(
            QtCore.Qt, 'ConnectionType', QtCore.Qt
        ).QueuedConnection
        try:
            self._sigExactScanRequestCompleted.connect(
                self._exactScanRequestCompleted,
                type=queuedConnection,
            )
        except TypeError:
            self._sigExactScanRequestCompleted.connect(
                self._exactScanRequestCompleted,
                queuedConnection,
            )

        # Connect RecordingWidget signals
        self._widget.sigDetectorModeChanged.connect(self.detectorChanged)
        self._widget.sigDetectorSpecificChanged.connect(self.detectorChanged)
        self._widget.sigOpenRecFolderClicked.connect(self.openFolder)
        self._widget.sigSpecFileToggled.connect(self._widget.setCustomFilenameEnabled)

        self._widget.sigSnapSaveModeChanged.connect(self.snapSaveModeChanged)
        self._storageProfileWarning = ''
        self._widget.sigStorageProfileChanged.connect(self.storageProfileChosen)
        self._widget.sigsaveFormatChanged.connect(self.refreshStorageProfiles)
        self._widget.sigRecSaveModeChanged.connect(self.refreshStorageProfiles)
        # The snap format and snap mode have their own file format: the chosen
        # profile must be checked for snaps too, not only for recordings.
        self._widget.sigsaveSnapFormatChanged.connect(self.refreshStorageProfiles)
        self._widget.sigSnapSaveModeChanged.connect(self.refreshStorageProfiles)
        self.refreshStorageProfiles()

        self._widget.sigSpecFramesPicked.connect(self.specFrames)
        self._widget.sigSpecTimePicked.connect(self.specTime)
        self._widget.sigSpecLapsePicked.connect(self.specLapse)
        self._widget.sigScanOncePicked.connect(self.recScanOnce)
        self._widget.sigScanLapsePicked.connect(self.recScanLapse)
        self._widget.sigUntilStopPicked.connect(self.untilStop)

        self._widget.sigSnapRequested.connect(self.snapFromPanel)
        self._widget.sigRecToggled.connect(self.toggleREC)
        # The REC button's click while recording is the common Stop
        # (docs/gui.rst, "Stop"); programmatic REC-off stays immediate.
        recStopClicked = getattr(self._widget, 'sigRecStopClicked', None)
        if (recStopClicked is not None
                and stop_coordinator_of(self._commChannel) is not None):
            recStopClicked.connect(self._onRecStopClicked)
            setInterceptor = getattr(self._widget, 'setRecStopIntercepted', None)
            if callable(setInterceptor):
                setInterceptor(True)
        stopStateChanged = getattr(self._commChannel, 'sigStopStateChanged', None)
        if stopStateChanged is not None:
            stopStateChanged.connect(self._onCommonStopStateChanged)
        self._widget.sigScanSourceChanged.connect(self._refreshScanFilenameSuffixPreview)
        scanSeriesEdited = getattr(
            self._widget, 'sigScanSeriesSettingsEdited', None
        )
        if scanSeriesEdited is not None:
            scanSeriesEdited.connect(self._scanSeriesSettingsEdited)

        recordingWorkflow = getattr(self._commChannel, 'recordingWorkflow', None)
        settingsChanged = getattr(
            recordingWorkflow, 'sigScanSeriesSettingsChanged', None
        )
        if settingsChanged is not None:
            settingsChanged.connect(self._scanSeriesSettingsChanged)
        ownerChanged = getattr(
            recordingWorkflow, 'sigRecordingAcquisitionOwnerChanged', None
        )
        if ownerChanged is not None:
            ownerChanged.connect(self._recordingAcquisitionOwnerChanged)
        self._syncScanSeriesSettingsFromWorkflow()
        self._recordingAcquisitionOwnerChanged(
            self._recordingAcquisitionOwner()
        )
        self._refreshScanFilenameSuffixPreview()

        self._deviceLifecycleListener = None
        lifecycleService = getattr(self._master, 'deviceLifecycleService', None)
        if lifecycleService is not None:
            self._deviceLifecycleListener = self._deviceLifecycleChanged
            lifecycleService.addListener(self._deviceLifecycleListener)

        # Register for unified state persistence (canonical name)
        getWidgetStatePersistence().register('Recording', self)

    def _deviceLifecycleChanged(self, result):
        """Lifecycle results arrive on the worker thread, including failures."""
        names = tuple(
            device_id.name
            for device_id in getattr(result, 'affected_device_ids', ())
            if getattr(device_id, 'kind', None) == 'detector'
        )
        if names:
            self._invokeOnControllerThreadIfNeeded(
                lambda: self._refreshReconnectedDetectorLabels(names)
            )

    def _refreshReconnectedDetectorLabels(self, names):
        if self.__dict__.get('_shutdownRequested', False):
            return
        detectors = self._master.detectorsManager
        known = set(detectors.getAllDeviceNames())
        for name in names:
            if name in known and detectors[name].forAcquisition:
                self._widget.updateDetectorLabel(name, detectors[name].model)

    def openFolder(self):
        """ Opens current folder in File Explorer. """
        folder = self._widget.getRecFolder()
        if not os.path.exists(folder):
            os.makedirs(folder)
        try:
            ostools.openFolderInOS(folder)
        except ostools.OSToolsError as err:
            # No file manager (headless Linux, no xdg-open): say so, do not crash.
            self.__logger.warning(f'Could not open the recording folder {folder}: {err}')

    def _scanSeriesSettingsSnapshot(self) -> ScanSeriesSettings:
        workflow = getattr(
            getattr(self, '_commChannel', None), 'recordingWorkflow', None
        )
        getter = getattr(workflow, 'get_scan_series_settings', None)
        if callable(getter):
            settings = getter()
            return ScanSeriesSettings(
                timepoints=int(settings.timepoints),
                interval_s=float(settings.interval_s),
                single_file=bool(getattr(settings, 'single_file', True)),
            )

        # Compatibility for standalone/lightweight controller tests and older
        # CommunicationChannel adapters. Production owns these values in
        # RecordingWorkflowService.
        return ScanSeriesSettings(
            timepoints=max(1, int(float(self._widget.getTimelapseTime()))),
            interval_s=max(0.0, float(self._widget.getTimelapseFreq())),
            single_file=bool(getattr(
                self._widget, 'getTimelapseSingleFile', lambda: True
            )()),
        )

    def _syncScanSeriesSettingsFromWorkflow(self) -> None:
        try:
            settings = self._scanSeriesSettingsSnapshot()
        except Exception:
            return
        self._scanSeriesSettingsChanged(settings)

    def _scanSeriesSettingsChanged(self, settings) -> None:
        try:
            self._widget.setTimelapseTime(int(settings.timepoints))
            self._widget.setTimelapseFreq(float(settings.interval_s))
            self._widget.setTimelapseSingleFile(bool(settings.single_file))
        except Exception:
            self.__logger.debug(
                'Could not mirror shared scan-series settings into Recording.',
                exc_info=True,
            )

    def _scanSeriesSettingsEdited(self) -> None:
        workflow = getattr(self._commChannel, 'recordingWorkflow', None)
        setter = getattr(workflow, 'set_scan_series_settings', None)
        if not callable(setter):
            return
        try:
            setter(
                timepoints=self._widget.getTimelapseTime(),
                interval_s=self._widget.getTimelapseFreq(),
                single_file=self._widget.getTimelapseSingleFile(),
            )
        except Exception as error:
            self.__logger.warning(
                'Invalid scan-series cadence: %s', error
            )
            self._syncScanSeriesSettingsFromWorkflow()

    def _publishScanSeriesActivity(self, source, active: bool) -> None:
        # The workflow is an optional collaborator during partial construction
        # and teardown. Read it from ``__dict__`` so an absent channel stays a
        # normal no-op instead of reaching Qt's uninitialized attribute lookup.
        workflow = getattr(
            self.__dict__.get('_commChannel'), 'recordingWorkflow', None
        )
        publish = getattr(workflow, 'publish_scan_series_activity', None)
        if callable(publish):
            publish(source, bool(active))

    # -- storage profile ----------------------------------------------------

    def refreshStorageProfiles(self):
        """List the profiles in the Storage combo for the chosen file format,
        greying those this format cannot write here. A chosen profile that is
        not writable stays chosen and the panel says so: the recording would
        be refused at start, so nothing is switched behind the operator's back."""
        manager = self._master.recordingManager
        current = getattr(manager, 'storageProfileName', _storage_profiles.DEFAULT_PROFILE_NAME)
        saveFormat = SaveFormat(self._widget.getSaveFormat())
        ram = self._widget.getRecSaveMode() == SaveMode.RAM.value
        choices = _profile_editor.profile_choices(saveFormat, ram=ram, current=current)
        self._widget.setStorageProfiles(choices, current)
        chosen = next((c for c in choices if c.name == current), None)
        warning = chosen.tooltip if chosen is not None and not chosen.enabled else ''
        if not warning:
            warning = self._snapStorageProfileWarning(current)
        if warning:
            self._storageProfileWarning = warning
            RecordingController._showRecordingStatus(self, warning, 'warning')
        elif self._storageProfileWarning:
            # Only clear what this method put there.
            if self._widget.getRecordingStatus()[0] == self._storageProfileWarning:
                RecordingController._showRecordingStatus(self, '')
            self._storageProfileWarning = ''

    def _snapStorageProfileWarning(self, current) -> str:
        """Why the chosen profile cannot write a snap in the snap format, or ''.
        A snap kept only in memory writes no file."""
        try:
            if SaveMode(self._widget.getSnapSaveMode()) == SaveMode.RAM:
                return ''
            snapFormat = SaveFormat(self._widget.getSaveSnapFormat())
        except Exception:
            return ''
        choices = _profile_editor.profile_choices(snapFormat, current=current)
        chosen = next((c for c in choices if c.name == current), None)
        if chosen is None or chosen.enabled:
            return ''
        return f'Snaps ({snapFormat.name}): {chosen.tooltip}'

    def _showSnapRefusal(self, error) -> None:
        """A snap that was refused before it started (storage profile, metadata
        template): said on the panel's status line, not lost in a Qt slot."""
        self.__logger.warning(f'Snap refused: {error}')
        RecordingController._showRecordingStatus(self, str(error), 'warning')

    def storageProfileChosen(self, name):
        """The operator picked ``name``: use it from the next recording or
        snap on and keep it as this computer's choice (``Options.recording``)."""
        self._master.recordingManager.setStorageProfile(name)
        try:
            from imswitch.imcontrol.model import configfiletools
            from imswitch.imcontrol.model.Options import RecordingOptions
            import dataclasses
            options, _ = configfiletools.loadOptions()
            recording = dataclasses.replace(
                getattr(options, 'recording', None) or RecordingOptions(),
                storageProfile=str(name))
            configfiletools.saveOptions(dataclasses.replace(options, recording=recording))
        except Exception as e:
            self.__logger.error(f'Could not save the storage profile choice: {e}', exc_info=True)
            RecordingController._showRecordingStatus(
                self, f'The storage profile {name!r} is used now but could not be '
                      f'saved as this computer\'s choice: {e}', 'warning')
            return
        self.refreshStorageProfiles()

    def snapSaveModeChanged(self):
        saveMode = SaveMode(self._widget.getSnapSaveMode())
        self._widget.setsaveFormatEnabled(saveMode != SaveMode.RAM)
        if saveMode == SaveMode.RAM:
            self._widget.setsaveFormat(SaveFormat.TIFF.value)

    def snapFromPanel(self):
        """ The Snap button: a snap refused in advance (storage profile,
        metadata template) is said on the status line; any other failure
        propagates as before. """
        try:
            self.snap()
        except _storage_profiles.StorageRefusedError as error:
            self._showSnapRefusal(error)

    def snap(self, *, detectorNames=None):
        """ Take a snap and save it to a file. ``detectorNames`` (for callers
        other than the panel, such as a smart pipeline) snaps exactly those
        detectors instead of the panel's selection, and returns the names of
        those whose frame was taken. """
        if self.__dict__.get('_shutdownRequested', False):
            return False
        self.updateRecAttrs(isSnapping=True)

        folder = self._widget.getRecFolder()
        if (
            SaveMode(self._widget.getSnapSaveMode()) != SaveMode.RAM
            and not os.path.exists(folder)
        ):
            os.makedirs(folder)
        time.sleep(0.01)

        named = detectorNames is not None
        detectorNames = list(detectorNames) if named else self.getDetectorNamesToCapture()
        savename = os.path.join(folder, self.getFileName()) + '_snap'

        attrs = RecordingController._recordingAttrsFor(
            self, detectorNames, recMode='Snap')
        
        # A refusal (StorageRefusedError) propagates: the panel's button says it
        # on the status line (snapFromPanel); a script (api.imcontrol.snapImage)
        # or a smart pipeline (detectorNames=) sees the reason.
        images = self._master.recordingManager.snap(
            detectorNames, savename, SaveMode(self._widget.getSnapSaveMode()),
            SaveFormat(self._widget.getSaveSnapFormat()), attrs)
        if named:
            return [name for name in detectorNames if name in (images or {})]
        return True
        
    def snapNumpy(self):
        if self.__dict__.get('_shutdownRequested', False):
            return False
        self.updateRecAttrs(isSnapping=True)
        detectorNames = self.getDetectorNamesToCapture()
        attrs = RecordingController._recordingAttrsFor(
            self, detectorNames, recMode='Snap')

        return self._master.recordingManager.snap(detectorNames,
                                           "",
                                           SaveMode(4), # for Numpy
                                           "",
                                           attrs)

    def _recordingAttrsFor(self, detectorNames, extra=None, recMode=None):
        """ The attributes each detector's file starts from: the shared
        attribute table as it is now, ``extra`` on top, and the participants
        block that says what took part in that file (see
        ``imswitch.imcontrol.model.recording_participants``). ``recMode`` is
        'Snap' for a snap; left out it is the panel's recording mode.

        Called unbound (``RecordingController._recordingAttrsFor(self, ...)``)
        so the light test doubles of this controller work with it. """
        shared = self._commChannel.sharedAttrs.getHDF5Attributes()
        if recMode is None:
            recMode = getattr(self.__dict__.get('recMode'), 'name', None)
            if not isinstance(recMode, str):
                recMode = None
        master = self.__dict__.get('_master')
        detectors = getattr(master, 'detectorsManager', None)
        units = {}
        try:
            for name, manager in getattr(master, 'positionersManager', None) or ():
                unit = getattr(manager, 'positionUnit', None)
                if isinstance(unit, str) and unit:
                    units[name] = unit
        except Exception:
            units = {}
        options = getattr(self.__dict__.get('_widget'), '_options', None)
        powerDevices = laser_power_devices(self.__dict__.get('_setupInfo'))

        attrs = {}
        for detectorName in detectorNames:
            try:
                scanDriven = getattr(detectors[detectorName], 'isScanDriven', False) is True
            except Exception:
                scanDriven = False
            attrs[detectorName] = recording_attrs_for(
                shared, detectorName, rec_mode=recMode,
                is_scan_driven=scanDriven, options=options,
                positioner_units=units, power_devices=powerDevices,
                extra=extra,
            )
        return attrs

    def snapImagePrev(self, *args):
        """ Snap an already taken image and save it to a file. """
        self.updateRecAttrs(isSnapping=True)

        args = list(args)
        detectorName = (args[0])
        image = args[1]
        suffix = args[2]

        folder = self._widget.getRecFolder()
        if not os.path.exists(folder):
            os.makedirs(folder)
        time.sleep(0.01)

        savename = os.path.join(folder, self.getFileName()) + '_snap_' + suffix
        attrs = RecordingController._recordingAttrsFor(
            self, [detectorName], recMode='Snap')

        try:
            self._master.recordingManager.snapImagePrev(
                detectorName, savename, SaveFormat(self._widget.getSaveSnapFormat()),
                image, attrs)
        except _storage_profiles.StorageRefusedError as error:
            self._showSnapRefusal(error)

    def _recordingAcquisitionOwner(self):
        workflow = getattr(
            self.__dict__.get('_commChannel'), 'recordingWorkflow', None
        )
        getter = getattr(workflow, 'recording_acquisition_owner', None)
        return getter() if callable(getter) else None

    def _recordingAcquisitionStartAllowed(self) -> bool:
        owner = self._recordingAcquisitionOwner()
        if owner is None:
            return True
        request = self.__dict__.get('_seriesRequest')
        return request is not None and request.source is owner

    def _restoreRecordingModeControls(self) -> None:
        mode = getattr(self, 'recMode', None)
        if mode == RecMode.SpecFrames:
            self._widget.setEnabledParams(specFrames=True)
        elif mode == RecMode.SpecTime:
            self._widget.setEnabledParams(specTime=True)
        elif mode == RecMode.CameraLapse:
            self._widget.setEnabledParams(specLapse=True)
        elif mode == RecMode.ScanLapse:
            self._widget.setEnabledParams(scanLapse=True)
        else:
            self._widget.setEnabledParams()

    def _recordingAcquisitionOwnerChanged(self, owner) -> None:
        locked = owner is not None
        setter = getattr(self._widget, 'setAcquisitionControlsLocked', None)
        if callable(setter):
            setter(
                locked,
                'Acquisition is configured by the scan widget while Save is '
                'enabled. Use Acquire/Stop in the scan widget.',
            )
        if not locked:
            self._restoreRecordingModeControls()
        self._refreshScanFilenameSuffixPreview()

    def toggleREC(self, checked):
        """ Start or end recording. """
        if self.__dict__.get('_shutdownRequested', False):
            return
        if checked and not self._recordingAcquisitionStartAllowed():
            message = (
                'Recording acquisition is currently configured by a scan widget; '
                'start it from that scan widget instead.'
            )
            self.__logger.info(message)
            RecordingController._showRecordingStatus(self, message, 'warning')
            self._finalizingRecCycle = True
            try:
                self._widget.setRecButtonChecked(False)
            finally:
                self._finalizingRecCycle = False
            return
        if self._finalizingRecCycle:
            # Programmatic REC-button reset during scan/lapse cycle finalization
            # (recordingCycleEnded), not a user stop. Re-entering here would call
            # endRecording() and truncate a scan recording that is still draining
            # toward its frame target (the worker ends itself via should_stop).
            return
        if checked and self.recording:
            # REC-off no longer waits for the writer: the previous recording
            # is still being finalized in the background. Refuse quietly and
            # keep the button honest; recordingEnded will reset the state.
            message = (
                'The previous recording is still being finalized; wait for '
                'it to end before starting a new one.'
            )
            self.__logger.info(message)
            RecordingController._showRecordingStatus(self, message, 'warning')
            self._finalizingRecCycle = True
            try:
                self._widget.setRecButtonChecked(False)
            finally:
                self._finalizingRecCycle = False
            return
        if checked and not self.recording:
            refusal = start_refusal(self.__dict__.get('_commChannel'), 'The recording')
            if refusal:
                # Nothing starts while the common Stop is stopping something.
                self.__logger.warning(refusal)
                self._lastRecordingFailure = refusal
                RecordingController._showRecordingStatus(
                    self, f'Recording not started: {refusal}', 'warning')
                self._finalizingRecCycle = True
                try:
                    self._widget.setRecButtonChecked(False)
                finally:
                    self._finalizingRecCycle = False
                return
            problem = memory_save_mode_problem(getattr(self, '_widget', None))
            if problem is None:
                problem = recording_length_problem(
                    getattr(self, '_widget', None), self.recMode)
            if problem is not None:
                # Refused before anything is armed; keep the button honest
                # without re-entering the stop path.
                self.__logger.warning(problem)
                self._lastRecordingFailure = problem
                RecordingController._showRecordingStatus(
                    self, f'Recording not started: {problem}', 'warning')
                self._finalizingRecCycle = True
                try:
                    self._widget.setRecButtonChecked(False)
                finally:
                    self._finalizingRecCycle = False
                return
            self.stopRequested = False
            # Open a fresh two-terminal window before the writer can arm. A
            # completed previous ScanOnce must not let an early writer terminal
            # satisfy the new scan, and a synchronous writer terminal must not
            # be overwritten later in this method.
            self.doneScan = False
            self.endedRecording = False
            self._scanRequestAccepted = False
            self._acceptedScanRunToken = None
            self._acceptedScanCompletion = None
            self._exactScanCompletionHandled = False
            self._scanLifecycleEndedObserved = False
            self._recordingScanSource = None
            self._producerAcquisitionLayouts = None
            self._awaitingScanSourceArm = False
            self._scanStartOwnedByScanSource = False
            self._recordingOperationActive = True
            # Auto detector mode is resolved once per recording (below).
            self._autoDetectorChoice = None
            # Every point's manager session, for the lapse-level outcome a
            # gracefully stopped lapse adds to its items at its end.
            self._lapseGenerations = []
            self._lapseStoppedGracefully = False
            RecordingController._registerStopParticipant(self)
            self._recordingManagerGeneration = None
            self._recordingFailureHandled = False
            self._recordingFailureAwaitingScanEnd = False
            self._recordingFailedCurrent = False
            self._recordingCycleTerminalHandled = False
            self._hdf5LapseStopAnchor = None
            self._hdf5LapseCompleted = 0
            self._hdf5LapseSealedIndices = set()
            self._recordingBaseSavename = None
            self._recordingFilenameSuffix = None
            self._recordingFilenameSuffixFrozen = False
            self._activeScanSeriesSettings = None
            try:
                managerGeneration = getattr(
                    self._master.recordingManager,
                    'recordingGeneration',
                    None,
                )
                self._recordingGenerationBeforeOperation = (
                    managerGeneration
                    if isinstance(managerGeneration, int) else None
                )
                if (
                    self.recMode == RecMode.ScanLapse
                    and self.__dict__.get('_seriesRequest') is None
                ):
                    self._activeScanSeriesSettings = (
                        self._scanSeriesSettingsSnapshot()
                    )
                self.updateRecAttrs(isSnapping=False)

                # A caller's series may name its own folder, file name and
                # format (the smart pipeline's triggered scans); the
                # Recording panel's otherwise.
                request = self.__dict__.get('_seriesRequest')
                requestFolder = getattr(request, 'folder', None)
                folder = requestFolder or self._widget.getRecFolder()
                saveMode = (SaveMode.Disk if requestFolder
                            else SaveMode(self._widget.getRecSaveMode()))
                saveFormat = SaveFormat(self._widget.getSaveFormat())
                if getattr(request, 'saveFormat', None):
                    saveFormat = SaveFormat[str(request.saveFormat).upper()]
                # A recording kept in memory only writes nothing there; the
                # folder is created when it is saved from ImProcess.
                if saveMode != SaveMode.RAM and not os.path.exists(folder):
                    os.makedirs(folder)
                time.sleep(0.01)
                self._recordingBaseSavename = os.path.join(
                    folder, getattr(request, 'fileName', None) or self.getFileName()
                )
                self.savename = _compose_recording_savename(
                    self._recordingBaseSavename
                )

                if self.recMode == RecMode.ScanOnce:
                    if not self._preflightNewScanRequest():
                        return
                    seriesRequest = self.__dict__.get('_seriesRequest')
                    if seriesRequest is not None:
                        # The panel that asked is the scan to record; it is not
                        # inferred from which controller holds the 'Scan' key.
                        self._recordingScanSource = seriesRequest.source
                        self._notifyScanStarting()
                    elif self._commChannel.hasScanWidget():
                        self._recordingScanSource = (
                            self._commChannel.getRecordingScanSource()
                        )
                        self._notifyScanStarting()
                    else:
                        # Standalone setups arm here and the operator starts
                        # the scan from its own widget, so the scanner is not
                        # known yet. Reading the geometry now would freeze
                        # whichever controller happens to expose the accessors
                        # — the wrong one as soon as a rig has several. Defer
                        # to _armScanOnceFromActiveSource, and leave both
                        # lifecycle boundaries with the controller that runs.
                        self._awaitingScanSourceArm = True

                if self._recordingScanSource is not None:
                    self._freezeRecordingFilenameSuffix(
                        self._recordingScanSource
                    )

                detectorsBeingCaptured = self.getDetectorNamesToCapture()
                autoChoice = self.__dict__.get('_autoDetectorChoice')
                if autoChoice is not None:
                    self.__logger.info(
                        f'Recording detectors (Auto): '
                        f'{", ".join(autoChoice[0])} -- {autoChoice[1]}.'
                    )

                self.recordingArgs = {
                    'detectorNames': detectorsBeingCaptured,
                    'recMode': self.recMode,
                    'savename': self.savename,
                    'saveMode': saveMode,
                    'saveFormat': saveFormat,
                    'attrs': RecordingController._recordingAttrsFor(
                        self, detectorsBeingCaptured,
                        extra=dict(getattr(request, 'extraAttrs', None) or {}),
                    ),
                    'singleMultiDetectorFile': (
                        len(detectorsBeingCaptured) > 1
                        and self._widget.getMultiDetectorSingleFile()
                    ),
                }
                self._producerAcquisitionLayouts = None
            except Exception as error:
                self._handleRecordingFailure(
                    str(error),
                    abortManager=bool(
                        getattr(
                            self._master.recordingManager,
                            'record',
                            False,
                        )
                    ),
                )
                return

            if self.recMode == RecMode.SpecFrames:
                self.recordingArgs['recFrames'] = self._widget.getNumExpositions()
                if not self._startManagerRecording():
                    return
            elif self.recMode == RecMode.SpecTime:
                self.recordingArgs['recTime'] = self._widget.getTimeToRec()
                if not self._startManagerRecording():
                    return
            elif self.recMode == RecMode.CameraLapse:
                try:
                    cameraRequest = self.__dict__.get('_seriesRequest')
                    if (
                        cameraRequest is not None
                        and cameraRequest.kind == 'camera'
                    ):
                        # A caller's series: its numbers, never the widget's.
                        self.lapseTotal = cameraRequest.frames
                        self._cameraLapseIntervalS = (
                            cameraRequest.intervalSeconds
                        )
                        cameraSingleFile = cameraRequest.singleFile
                    else:
                        cameraRequest = None
                        self.lapseTotal = (
                            self._widget.getTimelapseNumFrames()
                        )
                        self._cameraLapseIntervalS = (
                            self._widget.getSpecTimelapseFrameTime()
                        )
                        cameraSingleFile = (
                            self._widget.getTimelapseSingleFile()
                        )
                    self._validateCameraLapse(
                        detectorsBeingCaptured,
                        self.lapseTotal,
                        self._cameraLapseIntervalS,
                        SaveFormat(self._widget.getSaveFormat()),
                        cameraSingleFile,
                    )
                    self.recordingArgs['singleLapseFile'] = cameraSingleFile
                    self.recordingArgs['recFrames'] = 1
                    self.lapseCurrent = 0
                    self._cameraLapseNextDeadline = time.monotonic()
                    self._cameraLapsePlannedStart = datetime.now(
                        timezone.utc
                    )
                    # Camera lapse is one logical UI operation containing
                    # several short manager sessions.
                    self.recording = True
                    if not self.nextCameraLapse():
                        return
                    return
                except Exception as error:
                    self._handleRecordingFailure(
                        str(error),
                        abortManager=bool(
                            getattr(
                                self._master.recordingManager,
                                'record',
                                False,
                            )
                        ),
                    )
                    return
            elif self.recMode == RecMode.ScanOnce:
                if self._awaitingScanSourceArm:
                    # Setups with standalone scan widgets (e.g. TriggerScope)
                    # register SEVERAL controllers on sigRunScan; broadcasting
                    # run_scan would start all of their scans at once. Arm the
                    # recording only and let the user start the intended scan
                    # from its own widget. The manager is armed once that scan
                    # announces itself, so its geometry is the one recorded.
                    self.__logger.info(
                        'Recording armed (scan-once): start the scan from its '
                        'scan widget to begin acquiring frames.'
                    )
                else:
                    if not self._applyScanGeometryToRecordingArgs():
                        return
                    if not self._startManagerRecording():
                        return
                    if not self._waitForManagerArm():
                        return
                    if not self._requestScanStart(True, False):
                        return
            elif self.recMode == RecMode.ScanLapse:
                seriesRequest = self.__dict__.get('_seriesRequest')
                if (
                    seriesRequest is None
                    and self._activeScanSeriesSettings is None
                ):
                    self._activeScanSeriesSettings = (
                        self._scanSeriesSettingsSnapshot()
                    )
                singleFile = (
                    bool(seriesRequest.singleFile) if seriesRequest is not None
                    else bool(self._activeScanSeriesSettings.single_file)
                )
                if singleFile and SaveFormat(
                    self._widget.getSaveFormat()
                ) == SaveFormat.TIFF:
                    # The same rule the camera timelapse already enforces: a
                    # grouped lapse file has to be reopened per timepoint, and
                    # TIFF cannot be reopened safely.
                    self._handleRecordingFailure(
                        'Single-file scan timelapse supports HDF5 and ZARR; '
                        'select separate files for TIFF.',
                        abortManager=False, kind=FailureKind.WRITER,
                    )
                    return
                self.recordingArgs['singleLapseFile'] = singleFile
                self.lapseTotal = (
                    seriesRequest.frames if seriesRequest is not None
                    else self._activeScanSeriesSettings.timepoints
                )
                self.lapseCurrent = 0
                if not self.nextLapse() and not (
                    # A first point held by its positioning gate is a lapse
                    # that has started and is waiting, not one that failed:
                    # the gate's retry timer is armed and will arm the point.
                    # Returning here would leave that timer running a lapse
                    # nobody records as active.
                    self.__dict__.get('_pendingPositioning') is not None
                    and not self.__dict__.get('_recordingFailedCurrent', False)
                ):
                    return
            else:
                if not self._startManagerRecording():
                    return

            self.recording = True
        else:
            # REC off is the immediate stop: whatever a graceful stop asked
            # before, the lapse did not end gracefully.
            self._lapseStoppedGracefully = False
            if (
                self.recMode == RecMode.CameraLapse
                and self.lapseCurrent != -1
            ):
                self.stopRequested = True
                timer = self.__dict__.get('timer')
                self.timer = None
                if timer is not None:
                    try:
                        timer.stop()
                    except Exception:
                        self.__logger.error(
                            'Failed to stop camera-lapse timer',
                            exc_info=True,
                        )
                managerActive = bool(
                    getattr(
                        self._master.recordingManager, 'record', False
                    )
                )
                if managerActive:
                    try:
                        self._master.recordingManager.abortRecording(
                            emitSignal=False,
                            wait=True,
                        )
                    except Exception as error:
                        self._recordingFailureHandled = False
                        self._handleRecordingFailure(
                            str(error), abortManager=False
                        )
                        return
                self.endedRecording = True
                self._recordingCycleTerminalHandled = False
                self.recordingCycleEnded()
                return
            if self.recMode == RecMode.ScanLapse and self.lapseCurrent != -1:
                # Soft-stop the current point but also terminalize the retained
                # run identity. Non-final lapse parts deliberately keep that
                # reservation between points; merely cancelling the cadence
                # timer would leak it and block every later NI scan.
                self.stopRequested = True

                timerWasActive = (
                    self.timer is not None and hasattr(self.timer, 'isActive') and self.timer.isActive()
                )
                if self.timer is not None:
                    self.timer.stop()
                    self.timer = None

                # The preceding non-final point closed its cycle guard when it
                # scheduled this cadence timer. Re-open it before aborting the
                # retained run: a targeted abort may synchronously emit the
                # run terminal, which must be allowed to finalize the stopped
                # lapse exactly once.
                self._recordingCycleTerminalHandled = False
                recordingManager = self._master.recordingManager
                managerWasActive = bool(
                    getattr(recordingManager, 'record', False)
                )
                if managerWasActive:
                    try:
                        # Stopping the scan without stopping its frame sink
                        # strands the writer at its original frame target.
                        # Stop both sides and classify their terminals as the
                        # expected result of this user stop. The writer ends,
                        # keeping its complete frames (stopped_early): the
                        # stopped scan's unfinished frame never reaches it
                        # (plan scan-stop-now, Lenny 2026-10-18; it used to be
                        # aborted, deleting the file).
                        recordingManager.endRecording(
                            emitSignal=False,
                            wait=True,
                        )
                    except Exception as error:
                        self._handleRecordingFailure(
                            str(error), abortManager=False
                        )
                        return
                    self.endedRecording = True

                scanRunActive = (
                    self._scanRequestAccepted
                    and self._scanRunIsActive()
                )
                abortRetainedRun = (
                    self._scanRequestAccepted
                    and (scanRunActive or timerWasActive)
                )
                if abortRetainedRun:
                    try:
                        self._abortOwnedScanSequence()
                    except Exception:
                        self.__logger.error(
                            'Failed to stop the recording-owned scan lapse',
                            exc_info=True,
                        )
                if (
                    not scanRunActive
                    and (timerWasActive or managerWasActive)
                ):
                    self.doneScan = True
                    self._notifyScanEndedIfPending()
                    self.recordingCycleEnded()
                return
            if (
                self.recMode == RecMode.ScanOnce
                and not self.__dict__.get(
                    '_scanRequestAccepted', False
                )
            ):
                getActiveSource = getattr(
                    self._commChannel, 'getActiveScanSource', None
                )
                try:
                    activeSource = (
                        getActiveSource()
                        if callable(getActiveSource) else None
                    )
                except Exception:
                    activeSource = object()
                if activeSource is None:
                    # Manual standalone ScanOnce may be armed before the user
                    # starts any scan. Pair the pre-arm lifecycle explicitly;
                    # no future scan terminal exists to complete this cancel.
                    self.stopRequested = True
                    self.doneScan = True
                    self._notifyScanEndedIfPending()
                    if self._awaitingScanSourceArm:
                        # Nothing was ever handed to the manager, so its
                        # endRecording() produces no terminal to reset this
                        # operation. Without local cleanup the arm stays
                        # pending and the next scan the operator starts would
                        # begin recording with REC switched off.
                        self._cancelPendingScanSourceArm()
                        return
                    self._stopManagerRecordingInBackground()
                    return
            self._stopManagerRecordingInBackground()

    def _endForStoppedScan(self):
        """The scan this recording waits for was stopped on request (its
        Stop, an API abort): end the recording as its own Stop does, keeping
        the frames it completed -- the writer finalizes them as
        ``stopped_early`` -- instead of failing it; a lapse does not go on
        (plan scan-stop-now, Lenny 2026-10-18)."""
        self.stopRequested = True
        self._lapseStoppedGracefully = False     # stopped now, not gracefully
        timer = self.__dict__.get('timer')
        self.timer = None
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                self.__logger.error('Failed to stop the lapse timer', exc_info=True)
        if bool(getattr(self._master.recordingManager, 'record', False)):
            self._stopManagerRecordingInBackground()

    def _scanSourceWasStopped(self, source) -> bool:
        """Whether the scan source's run was stopped on request
        (SuperScanController.runWasStopped); a source that cannot say was not."""
        wasStopped = getattr(source, 'runWasStopped', None)
        if not callable(wasStopped):
            return False
        try:
            return wasStopped() is True
        except Exception:
            return False

    def _stopManagerRecordingInBackground(self):
        """ Ask the manager to end the recording without waiting for the
        writer to drain and finalize. The worker publishes recordingEnded (or
        recordingFailed) itself once the file is complete, which is what
        resets this controller; waiting here blocked the GUI thread for up to
        30 s on a large backlog and consumed a stopping script's cleanup
        budget. """
        self._master.recordingManager.endRecording(emitSignal=False, wait=False)

    def _validateCameraLapse(
        self,
        detectorNames,
        totalFrames,
        intervalSeconds,
        saveFormat,
        singleLapseFile,
    ) -> None:
        if totalFrames < 1:
            raise ValueError(
                'Camera timelapse requires at least one frame.'
            )
        if intervalSeconds < 0:
            raise ValueError(
                'Camera timelapse interval cannot be negative.'
            )
        if singleLapseFile and saveFormat == SaveFormat.TIFF:
            raise ValueError(
                'Single-file timelapse supports HDF5 and ZARR; '
                'select separate files for TIFF.'
            )

        for detectorName in detectorNames:
            detector = self._master.detectorsManager[detectorName]
            if bool(getattr(detector, 'isScanDriven', False)):
                raise ValueError(
                    f'Camera timelapse cannot use scan-driven detector '
                    f'"{detectorName}".'
                )

            # Cameras exposing ImSwitch's standard trigger parameter can be
            # checked before opening a writer. Managers without that parameter
            # retain their existing free-running contract and are validated by
            # the normal no-progress watchdog.
            parameters = getattr(detector, 'parameters', {}) or {}
            triggerParameter = next(
                (
                    parameter
                    for name, parameter in parameters.items()
                    if str(name).strip().casefold() == 'trigger source'
                ),
                None,
            )
            if triggerParameter is None:
                continue
            triggerValue = getattr(
                triggerParameter, 'value', triggerParameter
            )
            if 'external' in str(triggerValue).casefold():
                raise ValueError(
                    f'Camera timelapse requires an internal/free-running '
                    f'trigger; detector "{detectorName}" is configured as '
                    f'{triggerValue!r}.'
                )

    def _assertCameraLapsePointIsIdle(self) -> None:
        getActiveSource = getattr(
            self._commChannel, 'getActiveScanSource', None
        )
        if callable(getActiveSource) and getActiveSource() is not None:
            raise RuntimeError(
                'Camera timelapse stopped because a scan was active at the '
                'scheduled timepoint.'
            )

        coordinator = getattr(
            self._master, 'scanExecutionCoordinator', None
        )
        if (
            coordinator is not None
            and getattr(coordinator, 'activeRunToken', None) is not None
        ):
            raise RuntimeError(
                'Camera timelapse stopped because a scan run was active at '
                'the scheduled timepoint.'
            )

        if bool(getattr(self._master.recordingManager, 'record', False)):
            raise RuntimeError(
                'Camera timelapse stopped because another recording was '
                'active at the scheduled timepoint.'
            )

    def nextCameraLapse(self):
        """Start one exact one-frame camera-lapse transaction."""
        if self.__dict__.get('_shutdownRequested', False):
            return False

        def failPoint(message, *, abortManager=False):
            self._recordingCycleTerminalHandled = False
            self._recordingFailureHandled = False
            self._handleRecordingFailure(
                message,
                abortManager=abortManager,
            )
            return False

        try:
            checked = bool(self._widget.isRecButtonChecked())
        except Exception as error:
            return failPoint(
                'Could not inspect camera-timelapse state before the next '
                f'timepoint: {error}'
            )
        if self.stopRequested or not checked:
            self._recordingCycleTerminalHandled = False
            self.recordingCycleEnded()
            return False

        recordingManager = self._master.recordingManager
        try:
            managerRecording = bool(recordingManager.record)
        except Exception as error:
            return failPoint(
                'Could not inspect recording-manager state before the next '
                f'camera timepoint: {error}'
            )
        if managerRecording:
            return failPoint(
                'Camera timelapse stopped because another recording was '
                'active at the scheduled timepoint.'
            )

        managerShutdownComplete = getattr(
            recordingManager, 'shutdownComplete', None
        )
        if callable(managerShutdownComplete):
            try:
                previousPointDrained = bool(managerShutdownComplete())
            except Exception as error:
                return failPoint(
                    'Could not inspect the previous camera-timelapse writer '
                    f'drain: {error}'
                )
            if not previousPointDrained:
                try:
                    timer = Timer(singleShot=True)
                    self.timer = timer
                    timer.timeout.connect(self.nextCameraLapse)
                    timer.start(_LAPSE_RECORDING_DRAIN_RETRY_MS)
                    return True
                except Exception as error:
                    timer = self.__dict__.get('timer')
                    if timer is not None:
                        try:
                            timer.stop()
                        except Exception:
                            pass
                    self.timer = None
                    return failPoint(
                        'Could not wait for the previous camera-timelapse '
                        f'writer to drain: {error}'
                    )

        try:
            self._assertCameraLapsePointIsIdle()
        except Exception as error:
            return failPoint(str(error))

        # Whoever owns the stage / lasers gets to prepare this point before the
        # writer is armed -- asked for, never waited on (see nextLapse). Looked
        # up rather than called for the same reason as there: a camera lapse
        # with no provider is the ordinary timed one.
        #
        # Before the point's arguments are built, not after: while the gate is
        # pending this method re-enters every _LAPSE_RECORDING_DRAIN_RETRY_MS,
        # and the attribute snapshot below must describe the instrument as it
        # is when the point is released (a timelapse gate switches the lasers
        # on just before releasing it), not as it was when Recording asked.
        self._recordingCycleTerminalHandled = False
        await_positioning = getattr(self, '_awaitPositioning', None)
        if (
            callable(await_positioning)
            and self.__dict__.get('_positioningProvider') is not None
        ):
            # A point the provider declines (``None``) must not inherit the
            # previous point's attributes. The failure guard is re-opened so a
            # failed, cancelled or timed-out request can terminalise the series.
            self._positionedAttributes = {}
            self._recordingFailureHandled = False
            positioning = await_positioning(retry=self.nextCameraLapse)
            if positioning is not True:
                return positioning

        try:
            self.endedRecording = False
            self.doneScan = True
            self._recordingCycleTerminalHandled = False

            if not self.recordingArgs['singleLapseFile']:
                width = max(1, len(str(self.lapseTotal)))
                index = str(self.lapseCurrent).zfill(width)
                self.recordingArgs['savename'] = (
                    f'{self.savename}_time{index}'
                )
            else:
                self.recordingArgs['savename'] = self.savename

            # Camera-lapse attrs are rebuilt for every point, so the gate's
            # attributes merged here cannot leak into the next point.
            extra = dict(self.__dict__.get('_positionedAttributes') or {})
            self.recordingArgs['attrs'] = RecordingController._recordingAttrsFor(
                self, self.recordingArgs['detectorNames'], extra=extra,
            )
            cameraRequest = self.__dict__.get('_seriesRequest')
            if cameraRequest is not None and cameraRequest.kind != 'camera':
                cameraRequest = None
            self.recordingArgs['recFrames'] = (
                cameraRequest.framesPerPoint
                if cameraRequest is not None else 1
            )
            self.recordingArgs['recLapseTotal'] = self.lapseTotal
            self.recordingArgs['recLapseIndex'] = self.lapseCurrent
            self.recordingArgs['recLapseIntervalS'] = (
                self._cameraLapseIntervalS
            )
            if cameraRequest is not None and cameraRequest.externallyPaced:
                # Externally paced: the gate, not this controller, decided
                # when the point started, so the recorded schedule is the UTC
                # time the gate released it rather than the time Recording
                # asked for it (which is "immediately").
                self.recordingArgs['recLapseScheduledTime'] = (
                    datetime.now(timezone.utc).isoformat()
                )
            else:
                planned = self.__dict__.get('_cameraLapsePlannedStart')
                self.recordingArgs['recLapseScheduledTime'] = (
                    planned.isoformat()
                    if isinstance(planned, datetime) else None
                )
        except Exception as error:
            return failPoint(str(error))

        return self._startManagerRecording()

    def _scheduleCameraLapseTimer(self) -> bool:
        deadline = self.__dict__.get('_cameraLapseNextDeadline')
        if deadline is None:
            raise RuntimeError(
                'Camera timelapse has no next scheduled deadline.'
            )
        remainingSeconds = max(0.0, deadline - time.monotonic())
        delayMs = min(
            _MAX_LAPSE_TIMER_MS,
            max(0, int(round(remainingSeconds * 1000))),
        )
        timer = Timer(singleShot=True)
        self.timer = timer
        timer.timeout.connect(self._cameraLapseTimerFired)
        timer.start(delayMs)
        return True

    def _cameraLapseTimerFired(self):
        """Complete long timer chunks without burst-catching missed points."""
        if (
            self.__dict__.get('_shutdownRequested', False)
            or self.stopRequested
        ):
            return False
        deadline = self.__dict__.get('_cameraLapseNextDeadline')
        if deadline is None:
            return False
        if time.monotonic() + 0.001 < deadline:
            try:
                return self._scheduleCameraLapseTimer()
            except Exception as error:
                self._recordingCycleTerminalHandled = False
                self._recordingFailureHandled = False
                self._handleRecordingFailure(
                    f'Could not continue the camera-timelapse timer: {error}',
                    abortManager=False,
                )
                return False
        self.timer = None
        return self.nextCameraLapse()

    def nextLapse(self):
        if self.__dict__.get('_shutdownRequested', False):
            return False

        def failLapseEntry(message):
            # A cadence timer fires after recordingCycleEnded closed its
            # per-point guard while deliberately retaining the scan owner.
            # Re-open both guards so entry/retry failures can abort that exact
            # run and complete ordinary authoritative cleanup.
            self._recordingCycleTerminalHandled = False
            self._recordingFailureHandled = False
            self._handleRecordingFailure(
                message,
                abortManager=True,
            )
            return False

        try:
            recButtonChecked = bool(
                self._widget.isRecButtonChecked()
            )
        except Exception as error:
            return failLapseEntry(
                'Could not inspect recording-lapse cadence state before the '
                f'next point: {error}'
            )

        if self.stopRequested or not recButtonChecked:
            if (
                not self.stopRequested
                and self.__dict__.get('_scanStartPublished', False)
                and self.__dict__.get('_scanRequestAccepted', False)
            ):
                return failLapseEntry(
                    'Recording lapse cadence was cancelled while its scan run '
                    'was retained.'
                )
            self._recordingCycleTerminalHandled = False
            self.recordingCycleEnded()
            return False

        # Detailed-signal managers advance only after writer finalization, but
        # retain this defensive drain check for legacy managers and shutdown
        # races. Starting a new timepoint while the previous manager still
        # reports ``record`` would violate its single-session guard.
        try:
            managerStillRecording = bool(
                self._master.recordingManager.record
            )
        except Exception as error:
            return failLapseEntry(
                'Could not inspect recording-manager drain state before the '
                f'next lapse point: {error}'
            )
        if managerStillRecording:
            try:
                timer = Timer(singleShot=True)
                self.timer = timer
                timer.timeout.connect(self.nextLapse)
                timer.start(_LAPSE_RECORDING_DRAIN_RETRY_MS)
            except Exception as error:
                timer = self.__dict__.get('timer')
                if timer is not None:
                    try:
                        timer.stop()
                    except Exception:
                        pass
                self.timer = None
                return failLapseEntry(
                    'Could not schedule recording-manager drain retry before '
                    f'the next lapse point: {error}'
                )
            return True

        self.endedRecording = False
        self.doneScan = False
        self._recordingCycleTerminalHandled = False

        isFirstLapse = self.lapseCurrent == 0
        isFinalLapse = self.lapseCurrent + 1 == self.lapseTotal

        if isFirstLapse:
            if not self._preflightNewScanRequest():
                return False
            resolveSource = getattr(
                self._commChannel, 'getRecordingScanSource', None
            )
            seriesRequest = self.__dict__.get('_seriesRequest')
            if seriesRequest is not None:
                # A panel-requested series names its scan explicitly; there is
                # no choice for the chooser to make.
                self._recordingScanSource = seriesRequest.source
            elif callable(resolveSource):
                # A timelapse scan is started by the recording, so unlike
                # scan-once there is no operator gesture to infer the scanner
                # from. The chooser is that gesture — and an unmade choice is
                # refused rather than defaulted, because the default would
                # command whichever hardware is registered first.
                selectedKey = self._selectedScanSourceKey()
                if not selectedKey and self._scanSourceChoiceRequired():
                    self._handleRecordingFailure(
                        'Select a scan source in the Recording widget before '
                        'starting a timelapse scan: this setup has more than '
                        'one scan widget that could be driven.',
                        abortManager=False,
                        kind=FailureKind.SCAN,
                    )
                    return False
                try:
                    self._recordingScanSource = resolveSource(selectedKey)
                except Exception as error:
                    self._handleRecordingFailure(
                        str(error), abortManager=False,
                        kind=FailureKind.SCAN,
                    )
                    return False

            if self._recordingScanSource is not None:
                self._freezeRecordingFilenameSuffix(
                    self._recordingScanSource
                )

        if not self.recordingArgs['singleLapseFile']:
            lapseCurrentStr = str(self.lapseCurrent).zfill(len(str(self.lapseTotal)))
            self.recordingArgs['savename'] = f'{self.savename}_scan{lapseCurrentStr}'

        try:
            # Every timepoint records the settings it was acquired with
            # (lasers, positions, detector parameters), as the camera lapse
            # does; a snapshot from the first point would mislabel the rest.
            self.recordingArgs['attrs'] = RecordingController._recordingAttrsFor(
                self, self.recordingArgs['detectorNames'],
            )
            # What this point's attributes start from; a positioned point
            # adds its own on top (_applyPositionedAttributes).
            self._lapseBaseAttrs = None
            if isFirstLapse:
                # Read through the pinned source, never the global accessors:
                # nothing is scanning yet, so a rig with several capable
                # controllers cannot be resolved by the channel.
                if not self._applyScanGeometryToRecordingArgs():
                    return False

            # Set lapse metadata for this timepoint
            self.recordingArgs['recLapseTotal'] = self.lapseTotal
            self.recordingArgs['recLapseIndex'] = self.lapseCurrent
            RecordingController._applyAcquisitionLayoutPartitions(self)
        except Exception as error:
            self._handleRecordingFailure(
                str(error),
                abortManager=bool(
                    getattr(
                        self._master.recordingManager,
                        'record',
                        False,
                    )
                ),
            )
            return False

        # Whoever owns the stage gets to put it where this point belongs
        # before anything is armed. Asked for, not called: the answer arrives
        # on that owner's own thread, and blocking this one would stop the
        # event loop these timepoints are advanced by -- starving, among other
        # things, the focus lock.
        # Looked up rather than called directly: nextLapse is also exercised
        # against lightweight doubles that mirror only the surface they need,
        # and a lapse with no provider is the ordinary timed one.
        await_positioning = getattr(self, '_awaitPositioning', None)
        if callable(await_positioning):
            positioning = await_positioning()
            if positioning is not True:
                return positioning
            apply_attributes = getattr(self, '_applyPositionedAttributes', None)
            if callable(apply_attributes):
                apply_attributes()

        # Every timepoint, not just the first. Each one runs its own scan and
        # publishes its own ``sigScanEnded``, so a start published once for the
        # whole lapse leaves every later point ending a scan that never began:
        # the focus lock yields for timepoint one, resumes at its end, and then
        # drives the focus axis straight through timepoint two's waveform. The
        # published flag is cleared as each end arrives, so this stays one
        # start per point rather than one per re-entry of this method.
        #
        # After the positioning gate, deliberately. Placing the sample is not
        # part of the scan, and consumers that hold an axis for us should keep
        # holding it while the stage travels -- yielding early would spend the
        # move unlocked for no benefit.
        self._notifyScanStarting()

        if not self._startManagerRecording():
            return False
        if not self._waitForManagerArm():
            return False

        # The source is resolved once before the first timepoint and targeted
        # directly for every continuation. Never broadcast ScanLapse on a
        # standalone setup: several controllers can synchronously command the
        # same firmware before post-dispatch ambiguity is observable.
        if not self._requestScanStart(
            isFirstLapse, not isFinalLapse
        ):
            return False
        return True

    def setPositioningProvider(self, provider, *, partitionKind='position') -> None:
        """Let a workflow place the sample before each timepoint.

        ``provider(index)`` returns a :class:`PositioningRequest` that it
        resolves from its own thread once the stage is there and settled. A
        lapse with a provider arms only on ``RESOLVED``; the other three
        terminals end the session with the reason they carry.

        This is what makes a tiling run a lapse: the points differ by where
        the stage is rather than by when the timer fires. That difference is
        what ``partitionKind`` records -- ``tile`` for a tiling grid,
        ``position`` otherwise -- in every item's acquisition layout, which
        used to call each tile a timepoint.
        """
        self._positioningProvider = provider
        self._positioningPartitionKind = str(partitionKind)
        self._pendingPositioning = None
        self._positionedAttributes = {}

    def clearPositioningProvider(self) -> None:
        self._positioningProvider = None
        self._positioningPartitionKind = None
        self._pendingPositioning = None
        self._positionedAttributes = {}
        self._cycleTerminalCallback = None

    def _lapsePartitionKind(self) -> str:
        """What one lapse item is: a timepoint, unless a workflow positions it."""
        if self.__dict__.get('_positioningProvider') is None:
            return 'time'
        return self.__dict__.get('_positioningPartitionKind') or 'position'

    def _applyPositionedAttributes(self) -> None:
        """Merge this point's own attributes into every detector's, for this point only.

        Rebuilt from the lapse's base attributes each time, so a key one point
        set can never leak into the next.
        """
        attrs = self.recordingArgs.get('attrs')
        if not isinstance(attrs, dict):
            return
        base = self.__dict__.get('_lapseBaseAttrs')
        if base is None:
            base = {name: dict(values or {}) for name, values in attrs.items()}
            self._lapseBaseAttrs = base
        extra = dict(self.__dict__.get('_positionedAttributes') or {})
        self.recordingArgs['attrs'] = {
            name: {**base.get(name, {}), **extra} for name in attrs
        }

    def setCycleTerminalCallback(self, callback) -> None:
        """Called when a point is wholly finished -- writer *and* scan.

        The manager's writer terminal fires earlier, while scan lifecycle
        cleanup is still running, so a caller that may move hardware must wait
        for this one instead.
        """
        self._cycleTerminalCallback = callback

    def _awaitPositioning(self, retry=None):
        """True to proceed, False to stop; re-arms the timer while pending.

        ``retry`` is what the timer re-enters: ``nextLapse`` by default, the
        camera lapse passes ``nextCameraLapse``.
        """
        provider = self.__dict__.get('_positioningProvider')
        if provider is None:
            return True

        request = self.__dict__.get('_pendingPositioning')
        if request is None:
            try:
                request = provider(self.lapseCurrent)
            except Exception as error:
                self._handleRecordingFailure(
                    f'Could not request positioning for point '
                    f'{self.lapseCurrent}: {error}',
                    abortManager=False, kind=FailureKind.HARDWARE,
                )
                return False
            if request is None:
                # No positioning wanted for this point.
                return True
            self._pendingPositioning = request

        outcome = request.outcome
        if not outcome.settled:
            # Still moving. Come back to it without holding the event loop,
            # exactly as the drain retry below does.
            try:
                timer = Timer(singleShot=True)
                self.timer = timer
                timer.timeout.connect(
                    retry if retry is not None else self.nextLapse
                )
                timer.start(_LAPSE_RECORDING_DRAIN_RETRY_MS)
            except Exception as error:
                self._handleRecordingFailure(
                    f'Could not schedule the positioning retry: {error}',
                    abortManager=False, kind=FailureKind.HARDWARE,
                )
                return False
            return False

        self._pendingPositioning = None
        if outcome.mayProceed:
            self._positionedAttributes = dict(
                getattr(request, 'attributes', None) or {}
            )
            return True

        # Cancelled, failed or timed out: all three mean this point cannot be
        # acquired where it was meant to be, so none of them may arm.
        self._handleRecordingFailure(
            f'Positioning for point {request.index} '
            f'{outcome.value}: {request.message or "no reason given"}',
            abortManager=False, kind=FailureKind.HARDWARE,
        )
        return False

    def _scanBoundaryForRecording(self):
        """Which scan signal sets this recording's frame boundary, or None.

        Only a recording bound to a scan (Scan once, Scan lapse) whose source
        declares ``beadRecBoundary`` -- the same per-source rule BeadRec uses
        ('built' for the NI-DAQ scans, 'started' for the TriggerScope).
        Everything else (free-running, camera lapse, snaps, a scan source that
        declares nothing) records exactly as before.
        """
        return _recordingScanBoundary(
            self.recMode, self.__dict__.get('_recordingScanSource'))

    def _onScanBuiltForRecording(self, *_args):
        self._markRecordingScanBoundary('built')

    def _onScanStartedForRecording(self, *_args):
        self._markRecordingScanBoundary('started')

    def _markRecordingScanBoundary(self, signalName: str) -> None:
        """Hand the recording its scan's frame boundary, once, for the scan it
        is bound to (never for another controller's scan). Runs from the scan's
        own signal, before that scan's first trigger."""
        if self.__dict__.get('_pendingScanBoundary') != signalName:
            return
        source = self.__dict__.get('_recordingScanSource')
        if source is not None and self._commChannel.getActiveScanSource() is not source:
            return
        self._pendingScanBoundary = None
        try:
            self._master.recordingManager.markScanBoundary()
        except Exception:
            self.__logger.error('Could not set the recording\'s scan boundary',
                                exc_info=True)

    def _startManagerRecording(self) -> bool:
        managerGeneration = getattr(
            self._master.recordingManager,
            'recordingGeneration',
            None,
        )
        if isinstance(managerGeneration, int):
            # Open a fresh identity window for every ScanLapse timepoint. A
            # queued terminal from the preceding generation must not be
            # adopted while startRecording is creating the next worker.
            self._recordingGenerationBeforeOperation = managerGeneration
        self._recordingManagerGeneration = None
        self._pendingScanBoundary = None
        _waitForPreviousRecordingToLetGo(self._master.recordingManager)
        try:
            boundary = _recordingScanBoundary(
                getattr(self, 'recMode', None),
                getattr(self, '_recordingScanSource', None))
            args = self.recordingArgs
            if boundary is not None:
                args = dict(args, holdUntilScanBoundary=True)
                self._pendingScanBoundary = boundary
            generation = self._master.recordingManager.startRecording(**args)
            if isinstance(generation, int) and not isinstance(
                generation, bool
            ):
                self._recordingManagerGeneration = generation
                self.__dict__.setdefault('_lapseGenerations', []).append(generation)
            else:
                managerGeneration = getattr(
                    self._master.recordingManager,
                    'recordingGeneration',
                    None,
                )
                if isinstance(managerGeneration, int):
                    self._recordingManagerGeneration = managerGeneration
            baseline = self.__dict__.get(
                '_recordingGenerationBeforeOperation'
            )
            if (
                self.__dict__.get('_usesDetailedRecordingSignals', False)
                and isinstance(baseline, int)
                and (
                    not isinstance(self._recordingManagerGeneration, int)
                    or self._recordingManagerGeneration <= baseline
                )
            ):
                raise RuntimeError(
                    'Recording manager did not create a new session identity.'
                )
            return True
        except Exception as error:
            self._handleRecordingFailure(
                str(error),
                abortManager=bool(
                    getattr(
                        self._master.recordingManager,
                        'record',
                        False,
                    )
                ),
            )
            return False

    def _waitForManagerArm(self) -> bool:
        try:
            armed = self._master.recordingManager.waitForAcquisitionStarted(
                RECORDING_ARM_TIMEOUT
            )
        except Exception as error:
            self._handleRecordingFailure(str(error), abortManager=True,
                                         kind=FailureKind.HARDWARE)
            return False
        if armed:
            return True
        self._handleRecordingFailure(
            f'Recording did not report armed within '
            f'{RECORDING_ARM_TIMEOUT:.0f}s (the writer has '
            f'{WRITER_OPEN_TIMEOUT_S:.0f}s of that to create the file, the '
            f'detectors {DETECTOR_ARM_TIMEOUT_S:.0f}s to arm); scan was not '
            f'started.',
            abortManager=True,
        )
        return False

    def _applyScanGeometryToRecordingArgs(self) -> bool:
        """Read the scan geometry into ``recordingArgs``. False on failure.

        The accessors resolve through the CommunicationChannel, which prefers
        the active scan source over any registration-order guess, so calling
        this once a scanner has announced itself binds the recording to that
        exact scanner.
        """
        try:
            for key, methodName in (
                ('recFrames', 'getNumScanPositions'),
                ('numCamTTL', 'getNumCamTTL'),
            ):
                accessor = self._scanAccessor(methodName)
                if accessor is None:
                    raise RuntimeError(
                        f'The scan source for this recording does not provide '
                        f'{methodName}(), so the number of frames to record '
                        f'cannot be determined.'
                    )
                self.recordingArgs[key] = accessor()
            # Optional: absent on scan sources that are not BeadRec-capable.
            # A recording without these is uncalibrated, not wrong.
            self.recordingArgs['scanDims'] = self._scanDimsForRecording()
            self.recordingArgs['scanStepSizes'] = (
                self._scanStepSizesForRecording()
            )
            RecordingController._applyProducerAcquisitionLayouts(self)
        except Exception as error:
            self._handleRecordingFailure(str(error), abortManager=False)
            return False
        return True

    def _applyProducerAcquisitionLayouts(self) -> None:
        """Read layouts from the pinned producer, when it declares support."""
        accessor = self._scanAccessor('getAcquisitionLayouts')
        if accessor is None:
            self._producerAcquisitionLayouts = None
            self.recordingArgs.pop('acquisitionLayouts', None)
            return

        detectorNames = tuple(self.recordingArgs['detectorNames'])
        layouts = dict(accessor(detectorNames))
        requested = set(detectorNames)
        supplied = set(layouts)
        if supplied != requested:
            missing = sorted(requested - supplied)
            extra = sorted(supplied - requested)
            raise ValueError(
                'Scan source returned an incomplete acquisition-layout mapping; '
                f'missing={missing}, extra={extra}'
            )
        self._producerAcquisitionLayouts = layouts
        RecordingController._applyAcquisitionLayoutPartitions(self)

    def _applyAcquisitionLayoutPartitions(self) -> None:
        """Apply the current partition-local lapse identity to cached layouts."""
        layouts = self.__dict__.get('_producerAcquisitionLayouts')
        if layouts is None:
            return
        if self.recMode != RecMode.ScanLapse:
            self.recordingArgs['acquisitionLayouts'] = dict(layouts)
            return
        kind_of = getattr(self, '_lapsePartitionKind', None)
        kind = kind_of() if callable(kind_of) else 'time'
        self.recordingArgs['acquisitionLayouts'] = {
            detectorName: with_lapse_partition(
                layout,
                kind=kind,
                index=max(0, int(self.lapseCurrent)),
                planned_count=(
                    int(self.lapseTotal) if self.lapseTotal else None
                ),
                single_file=bool(
                    self.recordingArgs.get('singleLapseFile', False)
                ),
            )
            for detectorName, layout in layouts.items()
        }

    def _scanRunTokenFor(self, source):
        """The coordinator's run reservation held by ``source``, or None."""
        coordinator = getattr(
            self._master, 'scanExecutionCoordinator', None
        )
        runForOwner = getattr(coordinator, 'runForOwner', None)
        if not callable(runForOwner):
            return None
        try:
            return runForOwner(source)
        except Exception:
            return None

    def _cancelPendingScanSourceArm(self) -> None:
        """Tear down a scan-once arm that no scan ever claimed.

        The manager was never handed a session, so ``endRecording()`` produces
        no terminal to run the ordinary cleanup. Close the operation locally
        instead, clearing the pending arm first so a scan started during
        teardown cannot bind to a recording that is going away.
        """
        self._awaitingScanSourceArm = False
        self._recordingScanSource = None
        self.recordingCycleEnded()

    def prepareForScanSource(self, source) -> bool:
        """Bind an armed scan-once recording to the scan about to start.

        Called synchronously by the scan controller before it announces itself
        or touches hardware, so a failure here can still stop the scan. False
        means "do not start": a scan that ran anyway would bleach the sample
        with nothing recording, and the geometry it was armed with would be
        another scanner's.
        """
        if source is None or not self._awaitingScanSourceArm:
            return True
        self._awaitingScanSourceArm = False
        self._recordingScanSource = source
        # The source reserves its run before asking, so pin the exact
        # reservation now: a later abort must target this run and not whichever
        # generation that controller happens to be running by then.
        self._acceptedScanRunToken = self._scanRunTokenFor(source)
        self._scanRequestAccepted = True
        self._freezeRecordingFilenameSuffix(source)
        if not self._applyScanGeometryToRecordingArgs():
            return False
        if not self._startManagerRecording():
            return False
        if not self._waitForManagerArm():
            return False
        # The scan source publishes sigScanStarting itself right after this
        # returns, so the run-level lifecycle is pending even though this
        # controller did not open it.
        self._scanStartOwnedByScanSource = True
        self.__logger.info(
            'Scan-once recording bound to the scan source that started: '
            '%s frame(s) expected.',
            self.recordingArgs.get('recFrames'),
        )
        return True

    def _notifyScanStarting(self) -> None:
        if self._scanStartPublished:
            return
        # Mark first so a signal-slot failure can still be paired.
        self._scanStartPublished = True
        self._scanLifecycleEndedObserved = False
        self._commChannel.scanWorkflow.notify_scan_starting()

    def _scanLifecycleEnded(self) -> None:
        expected = self.__dict__.get('_acceptedScanRunToken')
        coordinator = getattr(
            self.__dict__.get('_master'),
            'scanExecutionCoordinator',
            None,
        )
        if expected is not None and coordinator is not None:
            try:
                expectedStillActive = (
                    getattr(coordinator, 'activeRunToken', None) is expected
                )
            except Exception:
                # An unreadable coordinator state is not proof that the exact
                # accepted owner has released its reservation.
                expectedStillActive = True
            heldForThisEndPublication = (
                expectedStillActive
                and bool(getattr(expected, 'releaseRequested', False))
                and bool(getattr(expected, 'releaseBarrierCleared', False))
                and bool(
                    getattr(expected, 'holdReleaseUntilFinalized', False)
                )
            )
            if expectedStillActive and not heldForThisEndPublication:
                # ``sigScanEnded`` is global and queued deliveries can outlive
                # the run that emitted them. The exact token for this recording
                # is still executing, so this event cannot be its terminal. A
                # physically drained token held solely across this synchronous
                # end publication is the one deliberate exception.
                return

        source = self.__dict__.get('_recordingScanSource')
        if (
            expected is None
            and source is not None
            and self.__dict__.get('_scanRequestAccepted', False)
        ):
            try:
                sourceStillRunning = bool(
                    getattr(source, 'isRunning', False)
                )
            except Exception:
                # A malformed adapter must not let a global compatibility
                # terminal clear its still-pinned ownership identity.
                sourceStillRunning = True
            if sourceStillRunning:
                return
        timer = self.__dict__.get('timer')
        timerActive = False
        if timer is not None:
            try:
                timerActive = bool(timer.isActive())
            except Exception:
                timerActive = True
        if (
            (expected is None or coordinator is None)
            and source is not None
            and self.__dict__.get('_scanRequestAccepted', False)
            and self.recMode == RecMode.ScanLapse
            and timerActive
            and not self.__dict__.get('stopRequested', False)
        ):
            # A non-final targeted legacy part keeps one run-level lifecycle
            # open while its source is idle between points. The same is true for
            # an exact third-party adapter whose request token is not registered
            # in the shared coordinator: without owner identity, a foreign
            # queued global end must not close that retained run.
            return

        exactCompletion = self.__dict__.get(
            '_acceptedScanCompletion'
        )
        if exactCompletion is not None:
            # A controller publishes sigScanEnded immediately before resolving
            # its exact request terminal. Record the lifecycle observation but
            # leave success/failure and cadence advancement to that identity-
            # scoped terminal rather than this global compatibility signal.
            # The active-token checks above remain essential: a stale global
            # end must not be attributed to the current exact request.
            self._scanLifecycleEndedObserved = True
            self._scanStartPublished = False
            if (
                self.__dict__.get(
                    '_exactScanCompletionHandled', False
                )
                and (
                    self.endedRecording
                    or not self.__dict__.get(
                        '_usesDetailedRecordingSignals', False
                    )
                )
            ):
                self.doneScan = True
                self.recordingCycleEnded()
            return

        # A late-bound scan-once recording never published the start itself —
        # its scan source did — so the terminal checks below must treat that
        # as just as pending, or a scanner that fails after the manager was
        # armed leaves the writer waiting for frames until its stall watchdog.
        wasPending = (
            self._scanStartPublished or self._scanStartOwnedByScanSource
        )
        accepted = self._scanRequestAccepted
        if accepted:
            self._scanLifecycleEndedObserved = True
        self._scanStartPublished = False
        self._scanStartOwnedByScanSource = False
        self._scanRequestAccepted = False
        self._acceptedScanRunToken = None
        if (
            (self.__dict__.get('stopRequested', False)
             or self.__dict__.get('_shutdownRequested', False))
            and accepted
        ):
            self.doneScan = True
            if (
                self.endedRecording
                or not self.__dict__.get(
                    '_usesDetailedRecordingSignals', False
                )
            ):
                self.recordingCycleEnded()
            return
        if (
            wasPending
            and accepted
            and self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse)
            and not self.doneScan
            and not self._recordingFailureHandled
        ):
            if RecordingController._scanSourceWasStopped(self, source):
                # Stopped on request, not failed: keep what it completed.
                RecordingController._endForStoppedScan(self)
                self.doneScan = True
                if (
                    self.endedRecording
                    or not self.__dict__.get(
                        '_usesDetailedRecordingSignals', False
                    )
                ):
                    self.recordingCycleEnded()
                return
            # A build/arm failure has no sigScanDone. Without this terminal
            # check, Recording stays armed until its frame-stall watchdog even
            # though the scan controller has already rejected the run.
            self._handleRecordingFailure(
                'Scan ended before acquisition completed.',
                abortManager=True,
            )

    def _notifyScanEndedIfPending(self) -> None:
        if not self._scanStartPublished:
            return
        self._scanStartPublished = False
        try:
            self._commChannel.scanWorkflow.notify_scan_ended()
        except Exception:
            # Writer teardown must continue, but a failed publication is not a
            # paired terminal. Restore the marker so shutdown stays fail-closed
            # and a later close retry can publish the end again.
            self._scanStartPublished = True
            self.__logger.error(
                'Failed to publish the recording-owned scan lifecycle end',
                exc_info=True,
            )

    def _scanRunIsActive(self) -> bool:
        coordinator = getattr(
            self._master, 'scanExecutionCoordinator', None
        )
        expected = self.__dict__.get('_acceptedScanRunToken')
        exactCompletion = self.__dict__.get('_acceptedScanCompletion')
        if (
            exactCompletion is not None
            and not self.__dict__.get(
                '_exactScanCompletionHandled', False
            )
        ):
            # The owner can clear isRunning/the coordinator token before its
            # exact detector-barrier terminal is consumed on the UI thread.
            return True
        if expected is not None:
            if coordinator is not None:
                try:
                    return (
                        getattr(
                            coordinator, 'activeRunToken', None
                        ) is expected
                    )
                except Exception:
                    # Unknown is active: shutdown/failure cleanup must retain
                    # and target the exact accepted owner, never declare idle.
                    return True
            # Some targeted third-party adapters provide an exact request token
            # without using ImSwitch's shared NI coordinator. The pinned source
            # remains an identity-safe fallback in that compatibility case.
            source = self.__dict__.get('_recordingScanSource')
            if (
                source is None
                or not self.__dict__.get(
                    '_scanRequestAccepted', False
                )
            ):
                return False
            try:
                return bool(getattr(source, 'isRunning', False))
            except Exception:
                return True

        source = self.__dict__.get('_recordingScanSource')
        if (
            source is not None
            and self.__dict__.get('_scanRequestAccepted', False)
        ):
            try:
                return bool(getattr(source, 'isRunning', False))
            except Exception:
                return True

        # An unacknowledged legacy broadcast conveys no ownership identity.
        # Never infer abort authority from whichever unrelated run happens to
        # be globally active now.
        return False

    def _finalScanLifecycleEndPending(self) -> bool:
        """Whether this exact part must still close the run-level lifecycle."""
        if not self.__dict__.get('_scanStartPublished', False):
            return False
        if self.recMode == RecMode.ScanOnce:
            return True
        if self.recMode != RecMode.ScanLapse:
            return False
        if (
            self.__dict__.get('stopRequested', False)
            or self.__dict__.get('_shutdownRequested', False)
        ):
            return True
        return self.lapseCurrent + 1 >= self.lapseTotal

    def _preflightNewScanRequest(self) -> bool:
        """Refuse before arming Recording when another scan owns the source."""
        getActiveSource = getattr(
            self._commChannel, 'getActiveScanSource', None
        )
        activeSource = (
            getActiveSource() if callable(getActiveSource) else None
        )
        if activeSource is not None:
            self._handleRecordingFailure(
                'Cannot start scan recording while another scan source is '
                'active.',
                abortManager=False,
            )
            return False

        coordinator = getattr(
            self._master, 'scanExecutionCoordinator', None
        )
        active = (
            getattr(coordinator, 'activeRunToken', None)
            if coordinator is not None else None
        )
        if active is None:
            return True
        self._handleRecordingFailure(
            'Cannot start scan recording while another scan run is active.',
            abortManager=False,
        )
        return False

    def _requestScanStart(self, recalculateSignals: bool,
                          isNonFinalPartOfSequence: bool) -> bool:
        """Request a scan and require an explicit result when supported."""
        source = self.__dict__.get('_recordingScanSource')

        def runTokenForOwner(owner):
            coordinator = getattr(
                getattr(self, '_master', None),
                'scanExecutionCoordinator',
                None,
            )
            try:
                runForOwner = getattr(coordinator, 'runForOwner', None)
            except Exception:
                return None
            if not callable(runForOwner):
                return None
            try:
                return runForOwner(owner)
            except Exception:
                return None

        def retainTargetedAbortAuthority(requestResult=None):
            if source is None:
                return
            token = runTokenForOwner(source)
            if token is None and requestResult is not None:
                try:
                    reportedTokens = [
                        candidate
                        for owner, candidate in tuple(
                            getattr(
                                requestResult, 'acceptedTokens', ()
                            ) or ()
                        )
                        if owner is source and candidate is not None
                    ]
                except Exception:
                    reportedTokens = []
                if len(reportedTokens) == 1:
                    token = reportedTokens[0]
            try:
                sourceRunning = bool(
                    getattr(source, 'isRunning', False)
                )
            except Exception:
                # State inspection failed after targeted dispatch. Retain the
                # exact source as abort authority and treat its state as unknown
                # (therefore active) rather than abandoning armed hardware.
                sourceRunning = True
            if token is not None or sourceRunning:
                self._scanRequestAccepted = True
                self._acceptedScanRunToken = token

        try:
            runFrom = getattr(
                self._commChannel.scanWorkflow, 'run_scan_from', None
            )
            if source is not None:
                if not callable(runFrom):
                    raise RuntimeError(
                        'Targeted scan dispatch is unavailable for the '
                        'selected recording source.'
                    )
                # This controller published the start itself, one per
                # timepoint, and its own bookkeeping pairs it. Letting the
                # dispatcher publish a second one would leave every consumer
                # yielded a level deeper than the single end can unwind.
                result = _dispatchWithoutLifecycle(
                    runFrom,
                    source,
                    recalculateSignals,
                    isNonFinalPartOfSequence,
                )
            else:
                result = _dispatchWithoutLifecycle(
                    self._commChannel.scanWorkflow.run_scan,
                    recalculateSignals,
                    isNonFinalPartOfSequence,
                )
        except Exception as error:
            # The exact targeted source may have partially started before
            # raising. Retain only its identity, never whichever global run is
            # active.
            try:
                attachedResult = getattr(
                    error, 'scanRequestResult', None
                )
            except Exception:
                attachedResult = None
            retainTargetedAbortAuthority(attachedResult)
            self._handleRecordingFailure(str(error), abortManager=True)
            return False

        try:
            handled = bool(getattr(result, 'handled', False))
            accepted = bool(getattr(result, 'accepted', False))
        except Exception as error:
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                f'Scan controller returned a malformed acceptance envelope: '
                f'{error}',
                abortManager=True,
            )
            return False
        if handled and not accepted:
            retainTargetedAbortAuthority(result)
            try:
                message = str(
                    getattr(
                        result,
                        'rejectionMessage',
                        'No scan controller accepted the recording request.',
                    )
                    or 'No scan controller accepted the recording request.'
                )
            except Exception as error:
                message = (
                    'Scan controller returned a malformed rejection report: '
                    f'{error}'
                )
            self._handleRecordingFailure(message, abortManager=True)
            return False

        if not handled:
            if source is not None:
                # Exact/coordinated sources can already be idle while their
                # run-level reservation is still draining behind detector
                # finalization. Pin that identity before inspecting isRunning
                # so the failure path can still target the real owner instead
                # of synthesizing an early lifecycle end.
                retainTargetedAbortAuthority()
                # A directly invoked standalone controller has no coordinator
                # acknowledgement API. Its synchronous isRunning transition is
                # nevertheless identity-safe because only this exact source
                # was called.
                try:
                    sourceRunning = bool(
                        getattr(source, 'isRunning', False)
                    )
                except Exception as error:
                    self._handleRecordingFailure(
                        'Could not inspect whether the selected scan source '
                        f'started: {error}',
                        abortManager=True,
                    )
                    return False
                if not sourceRunning:
                    self._handleRecordingFailure(
                        'The selected scan source did not start.',
                        abortManager=True,
                    )
                    return False
                try:
                    requiresExactCompletion = bool(
                        getattr(
                            source,
                            'supportsExactScanRequestCompletion',
                            False,
                        )
                    )
                except Exception as error:
                    self._handleRecordingFailure(
                        'Could not inspect the selected scan source completion '
                        f'capability: {error}',
                        abortManager=True,
                    )
                    return False
                if requiresExactCompletion:
                    self._handleRecordingFailure(
                        'The selected exact scan source started without an '
                        'acceptance/completion report.',
                        abortManager=True,
                    )
                    return False
                self._scanRequestAccepted = True
                self._acceptedScanRunToken = None
                return True

            # TriggerScope-family/third-party controllers still use the legacy
            # fire-and-forget signal. Preserve that path, but never mistake it
            # for verified ownership or grant it scan-abort authority.
            self.__logger.warning(
                'Scan controller did not provide a start acknowledgement; '
                'continuing in legacy compatibility mode.'
            )
            self._scanRequestAccepted = False
            self._acceptedScanRunToken = None
            return True

        try:
            acceptedTokens = tuple(
                getattr(result, 'acceptedTokens', ()) or ()
            )
            acceptedOwners = [
                owner for owner, wasAccepted, _message
                in tuple(getattr(result, 'reports', ()) or ())
                if wasAccepted
            ]
        except Exception:
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                'Scan controller returned a malformed acceptance report.',
                abortManager=True,
            )
            return False
        if len(acceptedOwners) != 1:
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                'A handled scan request must have exactly one accepting '
                'controller.',
                abortManager=True,
            )
            return False
        acceptedOwner = acceptedOwners[0]
        if (
            source is not None
            and acceptedOwner is not source
        ):
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                'A scan controller other than the selected recording source '
                'acknowledged the request.',
                abortManager=True,
            )
            return False
        try:
            foreignTokens = [
                token for owner, token in acceptedTokens
                if token is not None and owner is not acceptedOwner
            ]
            exactTokens = [
                token for owner, token in acceptedTokens
                if token is not None and owner is acceptedOwner
            ]
        except Exception:
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                'Scan controller returned a malformed run-identity report.',
                abortManager=True,
            )
            return False
        ownerRunToken = runTokenForOwner(acceptedOwner)
        if foreignTokens or len(exactTokens) > 1:
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                'Scan controller acknowledged the request with conflicting '
                'run identities.',
                abortManager=True,
            )
            return False
        if len(exactTokens) == 1:
            if (
                ownerRunToken is not None
                and exactTokens[0] is not ownerRunToken
            ):
                retainTargetedAbortAuthority(result)
                self._handleRecordingFailure(
                    'Scan controller reported a run identity that does not '
                    'match its active reservation.',
                    abortManager=True,
                )
                return False
        else:
            # Compatibility with early acknowledgement providers that report
            # an owner but not the token: resolve it through that exact owner,
            # never through the global active-run slot.
            exactTokens = (
                [ownerRunToken] if ownerRunToken is not None else []
            )

        if len(exactTokens) != 1:
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                'Scan controller acknowledged the request without one '
                'unambiguous run identity.',
                abortManager=True,
            )
            return False

        runToken = exactTokens[0]
        # Preserve abort authority before validating optional capability and
        # completion descriptors: a property getter can itself be broken after
        # the source has already armed hardware.
        self._scanRequestAccepted = True
        self._acceptedScanRunToken = runToken
        try:
            completionEntries = tuple(
                getattr(result, 'acceptedCompletions', ()) or ()
            )
            exactCompletions = [
                completion
                for owner, completionToken, completion in completionEntries
                if (
                    owner is acceptedOwner
                    and completionToken is runToken
                    and completion is not None
                )
            ]
        except Exception:
            retainTargetedAbortAuthority(result)
            self._handleRecordingFailure(
                'Scan controller returned a malformed completion report.',
                abortManager=True,
            )
            return False
        try:
            requiresExactCompletion = bool(
                getattr(
                    acceptedOwner,
                    'supportsExactScanRequestCompletion',
                    False,
                )
            )
        except Exception as error:
            self._handleRecordingFailure(
                f'Could not inspect scan completion capability: {error}',
                abortManager=True,
            )
            return False
        if (
            len(completionEntries) > 1
            or (completionEntries and len(exactCompletions) != 1)
            or (requiresExactCompletion and len(exactCompletions) != 1)
        ):
            self._handleRecordingFailure(
                'Scan controller acknowledged the recording request without '
                'one matching exact completion terminal.',
                abortManager=True,
            )
            return False

        self._acceptedScanCompletion = (
            exactCompletions[0] if exactCompletions else None
        )
        self._exactScanCompletionHandled = False
        completion = self._acceptedScanCompletion
        if completion is not None:
            try:
                completionValid = (
                    getattr(completion, 'owner', None) is acceptedOwner
                    and getattr(completion, 'runToken', None) is runToken
                    and callable(
                        getattr(completion, 'add_done_callback', None)
                    )
                    and callable(getattr(completion, 'wait', None))
                )
            except Exception as error:
                self._handleRecordingFailure(
                    f'Could not inspect exact scan completion terminal: '
                    f'{error}',
                    abortManager=True,
                )
                return False
            if not completionValid:
                self._handleRecordingFailure(
                    'Scan controller reported a mismatched exact completion '
                    'terminal.',
                    abortManager=True,
                )
                return False
            try:
                completion.add_done_callback(
                    lambda _resolved, expected=completion:
                        self._sigExactScanRequestCompleted.emit(expected)
                )
            except Exception as error:
                self._handleRecordingFailure(
                    f'Could not observe exact scan completion: {error}',
                    abortManager=True,
                )
                return False
        return True

    def _exactScanRequestCompleted(self, completion) -> None:
        """Consume only the terminal bound to the currently recorded part."""
        if (
            completion is not self.__dict__.get(
                '_acceptedScanCompletion'
            )
            or self.__dict__.get(
                '_exactScanCompletionHandled', False
            )
        ):
            return
        try:
            if not completion.wait(timeout=0):
                return
        except Exception as error:
            self._exactScanCompletionHandled = True
            self._handleRecordingFailure(
                f'Could not consume exact scan completion: {error}',
                abortManager=True,
            )
            return
        self._exactScanCompletionHandled = True

        try:
            successful = getattr(completion, 'successful', None)
            message = str(getattr(completion, 'message', '') or '')
            stopped = getattr(completion, 'stopped', False) is True
        except Exception as error:
            self._handleRecordingFailure(
                f'Could not inspect exact scan completion result: {error}',
                abortManager=True,
            )
            return

        if successful is True:
            RecordingController._markRecordingScanCompleted(self)
            self.doneScan = True
            if RecordingController._finalScanLifecycleEndPending(self):
                # Non-final ScanLapse parts deliberately retain one run-level
                # start/token and must advance on their per-part exact terminal.
                # Only ScanOnce, the final lapse part, or an explicit stop waits
                # for the paired run-level end before clearing abort authority.
                return
            if (
                self.__dict__.get(
                    '_recordingFailureAwaitingScanEnd', False
                )
                and not self.__dict__.get(
                    '_scanLifecycleEndedObserved', False
                )
            ):
                return
            if (
                self.endedRecording
                or not self.__dict__.get(
                    '_usesDetailedRecordingSignals', False
                )
            ):
                self.recordingCycleEnded()
            return

        if stopped and not (
            self.stopRequested
            or self.__dict__.get('_shutdownRequested', False)
        ):
            RecordingController._endForStoppedScan(self)
        if (
            self.stopRequested
            or self.__dict__.get('_shutdownRequested', False)
        ):
            # A targeted user/shutdown abort is an expected terminal. The
            # writer still owns its own exact generation and may finish after
            # this callback; advance cleanup only when both have completed.
            self.doneScan = True
            if RecordingController._finalScanLifecycleEndPending(self):
                return
            if (
                self.__dict__.get(
                    '_recordingFailureAwaitingScanEnd', False
                )
                and not self.__dict__.get(
                    '_scanLifecycleEndedObserved', False
                )
            ):
                return
            if (
                self.endedRecording
                or not self.__dict__.get(
                    '_usesDetailedRecordingSignals', False
                )
            ):
                self.recordingCycleEnded()
            return

        self._handleRecordingFailure(
            message or 'Scan ended before successful acquisition completion.',
            abortManager=True,
        )

    def _abortOwnedScanSequence(self) -> None:
        source = self.__dict__.get('_recordingScanSource')
        abortFrom = getattr(
            self._commChannel.scanWorkflow, 'abort_scan_from', None
        )
        if source is not None:
            if not callable(abortFrom):
                raise RuntimeError(
                    'Targeted scan abort is unavailable for the selected '
                    'recording source.'
                )
            runToken = self.__dict__.get('_acceptedScanRunToken')
            try:
                inspect.signature(abortFrom).bind(source, runToken)
            except (TypeError, ValueError):
                abortFrom(source)
            else:
                abortFrom(source, runToken)
            return

        abortScan = getattr(
            self._commChannel.scanWorkflow, 'abort_scan', None
        )
        if callable(abortScan):
            abortScan()
        else:
            self._commChannel.sigAbortScan.emit()

    def _handleRecordingFailure(self, message, *, abortManager,
                                kind=None) -> None:
        """Terminalise this recording session.

        ``kind`` is a :class:`FailureKind` describing what went wrong, for
        callers that survive some failures and not others. Omitting it means
        UNKNOWN, which is deliberately not recoverable: a caller deciding
        whether to continue must be told what it would be continuing past,
        and inferring that from the message text would be worse than not
        classifying at all.
        """
        if self._recordingFailureHandled:
            return
        self._recordingFailureHandled = True
        # Early failures publish no sigRecordingFailed (no manager generation
        # yet), so recordScanSeries returns this to its caller instead.
        self._lastRecordingFailure = str(message)
        self._recordingFailureAwaitingScanEnd = False
        self._recordingFailedCurrent = True
        self.stopRequested = True
        self.__logger.error('Recording failed: %s', message)

        recordingManager = self._master.recordingManager
        generation = self.__dict__.get('_recordingManagerGeneration')
        reportFailure = getattr(
            recordingManager, 'reportRecordingFailure', None
        )
        operationActive = self.__dict__.get('_recordingOperationActive', False)
        if operationActive and not isinstance(generation, int):
            # Refused before this operation had a manager session of its own
            # (preflight, scan geometry, a scan the designer will not build).
            # A session the manager opened and then failed while starting is
            # still the one to report into; it publishes at most once.
            started = getattr(recordingManager, 'recordingGeneration', None)
            baseline = self.__dict__.get('_recordingGenerationBeforeOperation')
            if (
                isinstance(started, int) and isinstance(baseline, int)
                and started > baseline
            ):
                generation = started
        RecordingController._showRecordingStatus(
            self, f'Recording failed: {message}'
            if isinstance(generation, int) or not operationActive
            else f'Recording not started: {message}',
            'error',
        )
        if (
            operationActive
            and isinstance(generation, int)
            and callable(reportFailure)
        ):
            try:
                reportFailure(message, generation,
                              kind or FailureKind.UNKNOWN)
            except Exception:
                self.__logger.error(
                    'Failed to publish recording-session failure',
                    exc_info=True,
                )
        elif operationActive:
            # No manager session exists to carry the terminal, so publish it
            # here: a caller waiting on recordingEnded/recordingFailed would
            # otherwise wait forever for a recording that never started.
            try:
                self._commChannel.sigRecordingFailed.emit(str(message))
            except Exception:
                self.__logger.error(
                    'Failed to publish recording failure', exc_info=True,
                )

        try:
            if (
                self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse)
                and self._scanStartPublished
            ):
                try:
                    scanRunActive = (
                        self._scanRequestAccepted
                        and self._scanRunIsActive()
                    )
                except Exception:
                    # Unknown is active. Keep the exact source pinned and still
                    # attempt its targeted abort instead of synthesizing an end.
                    scanRunActive = bool(self._scanRequestAccepted)
                    self.__logger.error(
                        'Could not inspect the recording-owned scan state',
                        exc_info=True,
                    )
                # Keep the exact accepted owner pinned until its real run
                # terminal. Otherwise shutdownComplete() and a quick retry can
                # mistake a still-draining detector/NI barrier for an idle scan.
                self._recordingFailureAwaitingScanEnd = scanRunActive
                if self._scanRequestAccepted and scanRunActive:
                    # Release only the run identity accepted for this recording.
                    # A rejected/stale recording failure must never broadcast an
                    # abort into another controller's newer scan.
                    try:
                        self._abortOwnedScanSequence()
                    except Exception:
                        self.__logger.error(
                            'Failed to abort recording-owned scan sequence',
                            exc_info=True,
                        )
                # abort_scan() is a request, not proof that NI-DAQ and detector
                # finish barriers are complete. The owning scan controller
                # emits the real end once its run reservation clears. Only
                # synthesize the pair when there is no active accepted run.
                if not scanRunActive:
                    self._notifyScanEndedIfPending()
        except Exception:
            # No scan-side compatibility failure may skip writer teardown. Keep
            # any accepted identity pinned so shutdown remains fail-closed.
            self._recordingFailureAwaitingScanEnd = bool(
                self._scanRequestAccepted
            )
            self.__logger.error(
                'Failed while terminalizing the recording-owned scan',
                exc_info=True,
            )

        if abortManager:
            try:
                recordingManager.abortRecording(
                    emitSignal=False, wait=True
                )
            except Exception:
                self.__logger.error(
                    'Failed to abort recording after arm failure',
                    exc_info=True,
                )

        self.endedRecording = True
        self.doneScan = True
        if self._recordingFailureAwaitingScanEnd:
            if self.__dict__.get(
                '_scanLifecycleEndedObserved', False
            ):
                self.recordingCycleEnded()
            return
        self.recording = False
        self.recordingCycleEnded()

    def _scanAccessor(self, methodName):
        """Bind a scan accessor to this recording's own source when pinned.

        The CommunicationChannel accessors resolve globally, which is only
        unambiguous while a scan is running. A recording reads its geometry
        before anything starts, so on a rig with several capable scanners the
        global lookup would answer for the wrong one.

        Returns None when a pinned source does not provide the accessor.
        Falling back to the channel there would be worse than having no
        answer: the optional BeadRec accessors exist on the raster controller
        only, so a pinned RESOLFT scan would silently be labelled with the
        raster's dimensions and step sizes.
        """
        source = self.__dict__.get('_recordingScanSource')
        if source is not None:
            accessor = getattr(source, methodName, None)
            return accessor if callable(accessor) else None
        return getattr(self._commChannel, methodName, None)

    def _scanDimsForRecording(self):
        """(Nx, Ny, Nz) scan pixel counts for OME axis labeling (None if no scan)."""
        accessor = self._scanAccessor('getDimsScan')
        if accessor is None:
            return None
        try:
            return tuple(int(d) for d in accessor())
        except Exception:
            return None

    def _scanStepSizesForRecording(self):
        """Scan step sizes matching getDimsScan(), used for OME calibration."""
        accessor = self._scanAccessor('getScanStepSizes')
        if accessor is None:
            return None
        try:
            return tuple(float(s) for s in accessor())
        except Exception:
            return None

    def recordingStarted(self):
        self._widget.setFieldsEnabled(False)
        # A new recording is under way: what the last one said is history.
        RecordingController._showRecordingStatus(self, '')

    def _showRecordingStatus(self, text, level='info'):
        """The Recording panel's status line (empty clears it); the log keeps
        its own line. Never fails a recording over a widget that has none."""
        setStatus = getattr(self.__dict__.get('_widget'), 'setRecordingStatus', None)
        if not callable(setStatus):
            return
        try:
            setStatus(str(text or ''), level)
        except Exception:
            logging.getLogger(__name__).debug(
                'Could not update the recording status line', exc_info=True)

    def _showRecordingOutcome(self, generation):
        """After a session ended: why it stopped early, or where it went."""
        try:
            manager = self._master.recordingManager
            stoppedEarly = getattr(manager, 'stoppedEarlyReason', None)
            reason = stoppedEarly(generation) if callable(stoppedEarly) else None
            if reason:
                RecordingController._showRecordingStatus(
                    self, f'Recording stopped early: {reason}', 'warning')
                return
            locators = getattr(manager, 'payloadLocators', None)
            found = locators(generation) if callable(locators) else {}
            paths = sorted({str(locator.path) for locator in found.values()})
        except Exception:
            logging.getLogger(__name__).debug(
                'No outcome to show for the recording', exc_info=True)
            return
        if not paths:
            return
        args = self.__dict__.get('recordingArgs') or {}
        if args.get('saveMode') == SaveMode.RAM:
            RecordingController._showRecordingStatus(
                self, 'Kept in memory: '
                + ', '.join(os.path.basename(path) for path in paths))
        else:
            # Only what is there: an aborted recording removed its file.
            paths = [path for path in paths if os.path.exists(path)]
            if paths:
                RecordingController._showRecordingStatus(
                    self, 'Saved to ' + ', '.join(paths))

    def _recordingSignalMatches(self, generation) -> bool:
        if not self.__dict__.get('_recordingOperationActive', False):
            return False
        expected = self.__dict__.get('_recordingManagerGeneration')
        if expected is None:
            current = getattr(
                self._master.recordingManager,
                'recordingGeneration',
                None,
            )
            baseline = self.__dict__.get(
                '_recordingGenerationBeforeOperation'
            )
            if (
                current == generation
                and (
                    not isinstance(baseline, int)
                    or generation > baseline
                )
            ):
                self._recordingManagerGeneration = generation
                return True
        return expected == generation

    def _recordingStartedDetailed(self, generation):
        if self._recordingSignalMatches(generation):
            self.recordingStarted()

    def _recordingEndedDetailed(self, generation):
        if self._recordingSignalMatches(generation):
            # This signal is emitted only after the writer successfully
            # finalized. A graceful scan-series STOP can occur *before* the
            # active point finishes; an abort emits no successful terminal.
            reason = getattr(self._master.recordingManager, 'stoppedEarlyReason', None)
            outcome = reason(generation) if callable(reason) else None
            interrupted = isinstance(outcome, str) and bool(outcome)
            if interrupted and self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse):
                self.stopRequested = True
            if not interrupted and self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse):
                getattr(self, '_hdf5LapseSealedIndices', set()).add(
                    int(self.lapseCurrent)
                )
            RecordingController._showRecordingOutcome(self, generation)
            self.recordingEnded()

    def _recordingFailedDetailed(self, message, generation):
        if self._recordingSignalMatches(generation):
            self.recordingFailed(message)

    def recordingCycleEnded(self):
        if self.__dict__.get(
            '_recordingCycleTerminalHandled', False
        ):
            return
        self._recordingCycleTerminalHandled = True

        # Count only sealed generations; an aborted current timepoint is never
        # considered complete. The first public path identifies the operation
        # for an optional terminal marker without rewriting scientific data.
        arguments = getattr(self, 'recordingArgs', {}) or {}
        disk_lapse = (
            self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse)
            and arguments.get('saveFormat') in (SaveFormat.HDF5, SaveFormat.ZARR)
            and (arguments.get('saveMode') == SaveMode.Disk
                 or (arguments.get('saveFormat') == SaveFormat.ZARR
                     and arguments.get('saveMode') == SaveMode.DiskAndRAM))
        )
        sealed = int(self.lapseCurrent) in getattr(
            self, '_hdf5LapseSealedIndices', set()
        )
        if disk_lapse and int(self.lapseCurrent) >= 0:
            if ((sealed or not self.stopRequested)
                    and not self.__dict__.get('_recordingFailedCurrent', False)):
                self._hdf5LapseCompleted = max(
                    int(getattr(self, '_hdf5LapseCompleted', 0)), self.lapseCurrent + 1
                )
            if getattr(self, '_hdf5LapseStopAnchor', None) is None:
                manager = self._master.recordingManager
                generation = self.__dict__.get('_recordingManagerGeneration')
                try:
                    locators = manager.payloadLocators(generation) if generation is not None else {}
                    self._hdf5LapseStopAnchor = next(
                        (locator.path for locator in locators.values()), None
                    )
                except (AttributeError, TypeError, ValueError):
                    self.__logger.warning('Could not capture lapse anchor', exc_info=True)

        # The point is finished here and not before: this terminal is reached
        # only once the writer has drained *and* the scan has completed. A
        # workflow that moves the stage on the writer terminal alone would move
        # it while scan lifecycle cleanup was still running.
        onCycleTerminal = self.__dict__.get('_cycleTerminalCallback')
        if callable(onCycleTerminal):
            try:
                onCycleTerminal()
            except Exception:
                self.__logger.error(
                    'Recording cycle-terminal callback failed', exc_info=True
                )

        scheduleNext = False
        nextDelayMs = 0
        isCameraLapse = self.recMode == RecMode.CameraLapse
        hasMoreScanLapsePoints = (
            not self.__dict__.get('_shutdownRequested', False)
            and self.recMode == RecMode.ScanLapse
            and not self.stopRequested
            and 0 < self.lapseCurrent + 1 < self.lapseTotal
        )
        hasMoreCameraLapsePoints = (
            not self.__dict__.get('_shutdownRequested', False)
            and isCameraLapse
            and not self.stopRequested
            and 0 <= self.lapseCurrent
            and self.lapseCurrent + 1 < self.lapseTotal
        )
        cadenceFailure = None
        if hasMoreScanLapsePoints:
            try:
                scheduleNext = bool(
                    self._widget.isRecButtonChecked()
                )
                if not scheduleNext:
                    cadenceFailure = (
                        'Recording lapse cadence was cancelled before the '
                        'retained scan run reached its final part.'
                    )
                else:
                    seriesRequest = self.__dict__.get('_seriesRequest')
                    if seriesRequest is not None:
                        interval_s = seriesRequest.intervalSeconds
                    else:
                        settings = self.__dict__.get('_activeScanSeriesSettings')
                        if settings is None:
                            settings = self._scanSeriesSettingsSnapshot()
                        interval_s = settings.interval_s
                    nextDelayMs = int(float(interval_s) * 1000)
                    if (
                        seriesRequest is not None
                        and getattr(seriesRequest, 'externallyPaced', False)
                    ):
                        # The installed gate holds each point until it is due.
                        nextDelayMs = 0
            except Exception as error:
                cadenceFailure = (
                    'Could not inspect recording-lapse cadence state while its '
                    f'scan run was retained: {error}'
                )
                scheduleNext = False
        elif hasMoreCameraLapsePoints:
            try:
                scheduleNext = bool(
                    self._widget.isRecButtonChecked()
                )
                if not scheduleNext:
                    cadenceFailure = (
                        'Camera timelapse was cancelled before all requested '
                        'timepoints completed.'
                    )
            except Exception as error:
                cadenceFailure = (
                    'Could not inspect camera-timelapse cadence state: '
                    f'{error}'
                )
                scheduleNext = False

        if cadenceFailure is not None:
            # ScanLapse may retain a run-level owner; CameraLapse retains only
            # logical controller state. Both still require one authoritative
            # failure cleanup.
            self._recordingCycleTerminalHandled = False
            self._recordingFailureHandled = False
            self._handleRecordingFailure(
                cadenceFailure,
                abortManager=True,
            )
            return

        if scheduleNext:
            completedCameraFrames = (
                self.lapseCurrent + 1 if isCameraLapse else None
            )
            self.lapseCurrent += 1
            self._acceptedScanCompletion = None
            self._exactScanCompletionHandled = False
            self._scanLifecycleEndedObserved = False
            self._recordingFailureHandled = False
            self._recordingFailureAwaitingScanEnd = False
            self._recordingFailedCurrent = False
            try:
                if isCameraLapse:
                    self._widget.updateCameraLapseNum(
                        completedCameraFrames
                    )
                else:
                    self._widget.updateRecLapseNum(self.lapseCurrent)
            except Exception:
                self.__logger.error(
                    'Failed to update recording-lapse progress',
                    exc_info=True,
                )
            try:
                if isCameraLapse:
                    interval = float(self._cameraLapseIntervalS)
                    now = time.monotonic()
                    previousDeadline = self.__dict__.get(
                        '_cameraLapseNextDeadline'
                    )
                    pacedRequest = self.__dict__.get('_seriesRequest')
                    if (
                        pacedRequest is not None
                        and getattr(pacedRequest, 'externallyPaced', False)
                    ):
                        # Due now: the gate holds the point until it really is.
                        # ``interval`` stays the operator's, for the metadata.
                        nextDeadline = now
                    elif previousDeadline is None:
                        nextDeadline = now + interval
                    else:
                        nextDeadline = previousDeadline + interval
                        # A delayed Qt callback, suspended workstation, or a
                        # capture taking longer than the interval must never
                        # cause rapid catch-up frames.
                        if interval > 0 and nextDeadline <= now:
                            nextDeadline = now + interval
                        elif interval == 0:
                            nextDeadline = now
                    self._cameraLapseNextDeadline = nextDeadline
                    remaining = max(0.0, nextDeadline - now)
                    self._cameraLapsePlannedStart = (
                        datetime.now(timezone.utc)
                        + timedelta(seconds=remaining)
                    )
                    self._scheduleCameraLapseTimer()
                else:
                    timer = Timer(singleShot=True)
                    self.timer = timer
                    timer.timeout.connect(self.nextLapse)
                    timer.start(nextDelayMs)
            except Exception as error:
                timer = self.__dict__.get('timer')
                if timer is not None:
                    try:
                        timer.stop()
                    except Exception:
                        pass
                self.timer = None
                # Re-open both guards so the scheduling failure can drive the
                # ordinary targeted scan + writer failure terminal.
                self._recordingCycleTerminalHandled = False
                self._recordingFailureHandled = False
                self._handleRecordingFailure(
                    f'Could not schedule the next '
                    f'{"camera-" if isCameraLapse else "recording-"}lapse '
                    f'point: '
                    f'{error}',
                    abortManager=True,
                )
            return

        # A shared disk-HDF5 timelapse is physically staged across every
        # timepoint. The writer finalized each completed scanN group, but
        # only the *operation* terminal (normal completion or early STOP)
        # may make the shared file visible under its final name.
        recordingArgs = getattr(self, 'recordingArgs', {}) or {}
        if (
            self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse)
            and recordingArgs.get('singleLapseFile')
            and recordingArgs.get('saveFormat') == SaveFormat.HDF5
            and recordingArgs.get('saveMode') == SaveMode.Disk
        ):
            manager = self._master.recordingManager
            publish = getattr(manager, 'publishPendingHdf5Lapse', None)
            if callable(publish):
                try:
                    publish(generation=self.__dict__.get('_recordingManagerGeneration'))
                except Exception as error:
                    # The staged file is already finalized and must remain
                    # recoverable. Publication failure is a terminal error,
                    # not a reason to invoke writer-abort cleanup.
                    self._recordingFailedCurrent = True
                    self._lastRecordingFailure = str(error)
                    self.__logger.error(
                        'Could not publish finalized HDF5 lapse; staged data '
                        'retained for recovery: %s', error, exc_info=True,
                    )
                    report = getattr(manager, 'reportRecordingFailure', None)
                    if callable(report):
                        try:
                            report(error, self.__dict__.get('_recordingManagerGeneration'))
                        except Exception:
                            self.__logger.error(
                                'Could not publish HDF5 publication failure',
                                exc_info=True,
                            )

        # A lapse into one Zarr store that is stopped before its last timepoint
        # announced nothing (a point announces only the last one): announce the
        # store now, marked stopped early, so after-recording actions can copy it.
        if (
            self.recMode in (RecMode.ScanLapse, RecMode.CameraLapse)
            and recordingArgs.get('singleLapseFile')
            and recordingArgs.get('saveFormat') == SaveFormat.ZARR
            and recordingArgs.get('saveMode') in (SaveMode.Disk, SaveMode.DiskAndRAM)
            and not self.__dict__.get('_recordingFailedCurrent', False)
        ):
            announce = getattr(self._master.recordingManager, 'announceStoppedLapseFile', None)
            if callable(announce):
                try:
                    announce(generation=self.__dict__.get('_recordingManagerGeneration'))
                except Exception:
                    self.__logger.error('Could not announce the stopped Zarr lapse',
                                        exc_info=True)

        # A scan recording's public recordingEnded is published here, once,
        # when the writer has drained and the scan has ended. The worker
        # publishes only the detailed terminal in the scan modes: it has held
        # the legacy signal back since 48a6ae31 (2022), when this controller
        # still ended its cycle on it and a scan cycle has to end on the scan.
        # The controller now listens to the detailed terminal instead, so
        # nothing else published it -- scripts waiting for it after a scan
        # recording hung, and the joystick stayed disabled.
        emitRecordingEnded = (
            self.recMode in (RecMode.ScanOnce, RecMode.ScanLapse)
            and not self.__dict__.get(
                '_recordingFailedCurrent', False
            )
        )

        # HDF5 and Zarr both publish an operation-level terminal only after
        # the writer has finalized/aborted its current physical partition.
        # Each earlier scan remains independently sealed; this marker never
        # grants readiness to absent or partially written frames.
        if disk_lapse and self.stopRequested:
            completed = int(getattr(self, '_hdf5LapseCompleted', 0))
            anchor = getattr(self, '_hdf5LapseStopAnchor', None)
            failed = bool(self.__dict__.get('_recordingFailedCurrent', False))
            if anchor is not None and os.path.exists(anchor) and 0 <= completed < int(self.lapseTotal):
                try:
                    from imswitch.imcommon.model.hdf5_lapse_terminal import write_lapse_terminal
                    write_lapse_terminal(
                        anchor, completed=completed, planned=self.lapseTotal,
                        outcome='aborted' if failed else 'stopped_early',
                    )
                except (OSError, ValueError) as error:
                    self.__logger.error('Could not record lapse terminal: %s',
                                        error, exc_info=True)

        # Clear authoritative operation/ownership state before best-effort UI
        # work. A deleted widget or plugin signal must never make this terminal
        # permanently unrepeatable with a live accepted owner still pinned.
        timer = self.__dict__.get('timer')
        # Read before the flags below are cleared: the series' end callback is
        # told whether the series failed and why.
        seriesFailed = bool(self.__dict__.get('_recordingFailedCurrent', False))
        try:
            RecordingController._markGracefullyStoppedLapse(self, failed=seriesFailed)
        except Exception:
            # Best effort: the outcome of the files never blocks this terminal.
            pass
        self._seriesEndOutcome = (
            seriesFailed,
            str(self.__dict__.get('_lastRecordingFailure', '') or '')
            if seriesFailed else '',
        )
        self.timer = None
        self.recording = False
        self.lapseCurrent = -1
        self.stopRequested = False
        self._scanRequestAccepted = False
        self._acceptedScanRunToken = None
        self._acceptedScanCompletion = None
        self._exactScanCompletionHandled = False
        self._scanLifecycleEndedObserved = False
        self._recordingScanSource = None
        self._producerAcquisitionLayouts = None
        self._recordingBaseSavename = None
        self._recordingFilenameSuffix = None
        self._recordingFilenameSuffixFrozen = False
        self._awaitingScanSourceArm = False
        self._scanStartOwnedByScanSource = False
        self._recordingOperationActive = False
        self._autoDetectorChoice = None
        self._recordingManagerGeneration = None
        self._recordingGenerationBeforeOperation = None
        self._recordingFailureAwaitingScanEnd = False
        self._recordingFailedCurrent = False
        RecordingController._endScanSeriesRequest(self)
        RecordingController._endStopParticipant(self)
        self._activeScanSeriesSettings = None
        self._cameraLapseIntervalS = None
        self._cameraLapseNextDeadline = None
        self._cameraLapsePlannedStart = None

        if timer is not None:
            try:
                timer.stop()
            except Exception:
                self.__logger.error(
                    'Failed to stop the recording-lapse timer during cleanup',
                    exc_info=True,
                )

        cleanupOperations = [
            (
                lambda: self._widget.updateRecFrameNum(0),
                'reset recording frame progress',
            ),
            (
                lambda: self._widget.updateRecTime(0),
                'reset recording time progress',
            ),
            (
                lambda: self._widget.updateRecLapseNum(0),
                'reset recording-lapse progress',
            ),
        ]
        updateCameraLapseNum = getattr(
            self._widget, 'updateCameraLapseNum', None
        )
        if callable(updateCameraLapseNum):
            cleanupOperations.append(
                (
                    lambda: updateCameraLapseNum(0),
                    'reset camera-timelapse progress',
                )
            )
        for operation, description in cleanupOperations:
            try:
                operation()
            except Exception:
                self.__logger.error(
                    'Failed to %s during recording cleanup',
                    description,
                    exc_info=True,
                )

        self._finalizingRecCycle = True
        try:
            try:
                self._widget.setRecButtonChecked(False)
            except Exception:
                self.__logger.error(
                    'Failed to reset the recording button during cleanup',
                    exc_info=True,
                )
        finally:
            self._finalizingRecCycle = False

        try:
            self._widget.setFieldsEnabled(True)
        except Exception:
            self.__logger.error(
                'Failed to enable recording fields during cleanup',
                exc_info=True,
            )

        if emitRecordingEnded:
            try:
                # See emitRecordingEnded above: the scan modes' only public
                # terminal. (A soft ScanLapse stop also never reaches
                # recordingManager.endRecording(), so it needs this as well.)
                self._commChannel.sigRecordingEnded.emit()
            except Exception:
                self.__logger.error(
                    'Failed to publish the scan-recording end terminal',
                    exc_info=True,
                )

    def scanDone(self):
        if self.__dict__.get('_acceptedScanCompletion') is not None:
            # Modern coordinated requests are completed exclusively by their
            # owner/token-scoped terminal. A queued global sigScanDone may
            # belong to an older or standalone scan.
            return
        source = self.__dict__.get('_recordingScanSource')
        sourceStillRunning = False
        if (
            source is not None
            and self.__dict__.get('_scanRequestAccepted', False)
        ):
            try:
                sourceStillRunning = bool(
                    getattr(source, 'isRunning', False)
                )
            except Exception:
                sourceStillRunning = True
        if sourceStillRunning:
            # A targeted legacy source clears isRunning before publishing its
            # own completion. While it is still running, any global done is
            # stale or belongs to another source. Unreadable state likewise
            # fails closed instead of accepting a compatibility success.
            return
        RecordingController._markRecordingScanCompleted(self)
        self.doneScan = True
        if (
            self.__dict__.get(
                '_recordingFailureAwaitingScanEnd', False
            )
            and not self.__dict__.get(
                '_scanLifecycleEndedObserved', False
            )
        ):
            return
        if (
            self.recMode in (RecMode.ScanLapse, RecMode.ScanOnce)
            and (
                self.endedRecording
                or not self.__dict__.get(
                    '_usesDetailedRecordingSignals', False
                )
            )
        ):
            self.recordingCycleEnded()

    def recordingEnded(self):
        self.endedRecording = True
        if self.__dict__.get('_acceptedScanCompletion') is not None:
            if not self.__dict__.get(
                '_exactScanCompletionHandled', False
            ):
                # Global/stale sigScanDone can set doneScan during the narrow
                # arm/dispatch window before the exact terminal is assigned.
                # Once an exact request exists, only that terminal can satisfy
                # the scan side of this recording generation.
                return
            if RecordingController._finalScanLifecycleEndPending(self):
                # The exact request terminal and writer terminal are both
                # necessary, but neither substitutes for the final run-level
                # end paired with the recording's published start.
                return
        if (
            self.__dict__.get(
                '_recordingFailureAwaitingScanEnd', False
            )
            and not self.__dict__.get(
                '_scanLifecycleEndedObserved', False
            )
        ):
            return
        if (
            self.doneScan
            or self.recMode not in (RecMode.ScanLapse, RecMode.ScanOnce)
        ):
            self.recordingCycleEnded()

    def recordingFailed(self, message):
        """Terminal manager failure; reset UI without claiming success."""
        self._handleRecordingFailure(message, abortManager=False)

    def _markRecordingScanCompleted(self):
        """Anchor point-detector watchdogs to this recording's scan terminal."""
        if self.recMode not in (RecMode.ScanOnce, RecMode.ScanLapse):
            return False
        manager = getattr(
            getattr(self, '_master', None), 'recordingManager', None
        )
        if manager is None:
            return False
        marker = getattr(manager, 'markScanCompleted', None)
        if not callable(marker):
            return False
        generation = self.__dict__.get('_recordingManagerGeneration')
        if not isinstance(generation, int):
            generation = getattr(manager, 'recordingGeneration', None)
        if not isinstance(generation, int):
            return False
        try:
            return bool(marker(generation))
        except Exception:
            self.__logger.error(
                'Failed to mark the scan recording complete',
                exc_info=True,
            )
            return False

    def closeEvent(self) -> bool:
        """Cancel lapse callbacks and drain this controller's exact owners."""
        if self.__dict__.get('_shutdownRequested', False):
            if self.__dict__.get('_scanStartPublished', False):
                try:
                    scanRunActive = (
                        self.__dict__.get(
                            '_scanRequestAccepted', False
                        )
                        and self._scanRunIsActive()
                    )
                except Exception:
                    scanRunActive = bool(
                        self.__dict__.get(
                            '_scanRequestAccepted', False
                        )
                    )
                if not scanRunActive:
                    self._notifyScanEndedIfPending()
            return self.shutdownComplete()

        self._shutdownRequested = True
        listener = self.__dict__.get('_deviceLifecycleListener')
        if listener is not None:
            self._master.deviceLifecycleService.removeListener(listener)
            self._deviceLifecycleListener = None
        self.stopRequested = True
        self._recordingCycleTerminalHandled = False
        timer = self.__dict__.get('timer')
        timerWasActive = False
        if timer is not None:
            try:
                timerWasActive = bool(timer.isActive())
            except Exception:
                timerWasActive = True
            try:
                timer.stop()
            except Exception:
                self.__logger.error(
                    'Failed to stop recording-lapse timer during shutdown',
                    exc_info=True,
                )
            self.timer = None

        scanRunActive = (
            self.__dict__.get('_scanRequestAccepted', False)
            and self._scanRunIsActive()
        )
        abortRetainedRun = (
            self.__dict__.get('_scanRequestAccepted', False)
            and (scanRunActive or timerWasActive)
        )
        if abortRetainedRun:
            try:
                self._abortOwnedScanSequence()
            except Exception:
                self.__logger.error(
                    'Failed to abort recording-owned scan during shutdown',
                    exc_info=True,
                )
        if (
            not scanRunActive
            and self.__dict__.get('_scanStartPublished', False)
        ):
            self._notifyScanEndedIfPending()

        try:
            self._master.recordingManager.abortRecording(
                emitSignal=False,
                wait=True,
            )
        except Exception:
            self.__logger.error(
                'Failed to drain recording manager during controller shutdown',
                exc_info=True,
            )

        self.recording = False
        self.endedRecording = True
        if not scanRunActive:
            self.doneScan = True
            self.recordingCycleEnded()
        return self.shutdownComplete()

    def shutdownComplete(self) -> bool:
        """Whether no cadence, writer, or accepted scan owner remains."""
        timer = self.__dict__.get('timer')
        timerActive = False
        if timer is not None:
            try:
                timerActive = bool(timer.isActive())
            except Exception:
                timerActive = True

        recordingManager = getattr(
            self.__dict__.get('_master'),
            'recordingManager',
            None,
        )
        try:
            managerComplete = not bool(
                getattr(recordingManager, 'record', False)
            )
            managerShutdownComplete = getattr(
                recordingManager, 'shutdownComplete', None
            )
        except Exception:
            managerComplete = False
            managerShutdownComplete = None
        if callable(managerShutdownComplete):
            try:
                managerComplete = bool(managerShutdownComplete())
            except Exception:
                managerComplete = False

        return (
            self.__dict__.get('_shutdownRequested', False)
            and not timerActive
            and managerComplete
            and not self._scanRunIsActive()
            and not self.__dict__.get('_scanStartPublished', False)
            and (
                self.__dict__.get('_acceptedScanCompletion') is None
                or self.__dict__.get(
                    '_exactScanCompletionHandled', False
                )
            )
        )

    def updateRecFrameNum(self, recFrameNum):
        if self.recMode == RecMode.SpecFrames:
            self._widget.updateRecFrameNum(recFrameNum)

    def updateRecTime(self, recTime):
        if self.recMode == RecMode.SpecTime:
            self._widget.updateRecTime(recTime)

    def specFrames(self):
        self._widget.checkSpecFrames()
        self._widget.setEnabledParams(specFrames=True)
        self.recMode = RecMode.SpecFrames
        self._refreshScanFilenameSuffixPreview()

    def specTime(self):
        self._widget.checkSpecTime()
        self._widget.setEnabledParams(specTime=True)
        self.recMode = RecMode.SpecTime
        self._refreshScanFilenameSuffixPreview()

    def specLapse(self):
        self._widget.checkSpecLapse()
        self._widget.setEnabledParams(specLapse=True)
        self.recMode = RecMode.CameraLapse
        self._refreshScanFilenameSuffixPreview()

    def recScanOnce(self):
        self._widget.checkScanOnce()
        self._widget.setEnabledParams()
        self.recMode = RecMode.ScanOnce
        self._refreshScanFilenameSuffixPreview()

    def recScanLapse(self):
        self._widget.checkScanLapse()
        self._widget.setEnabledParams(scanLapse=True)
        self._refreshScanSourceOptions()
        self.recMode = RecMode.ScanLapse
        self._refreshScanFilenameSuffixPreview()

    def _refreshScanSourceOptions(self) -> None:
        """Repopulate the timelapse-scan source chooser.

        Refreshed on demand rather than at construction: controllers are built
        one widget at a time, so the registry is still incomplete while this
        controller is being created. The chooser stays hidden unless the rig
        actually has a choice to make.
        """
        listSources = getattr(
            self._commChannel, 'getRecordingScanSourceNames', None
        )
        try:
            sources = list(listSources()) if callable(listSources) else []
        except Exception:
            self.__logger.error(
                'Could not list the scan sources available for recording',
                exc_info=True,
            )
            sources = []
        self._widget.setScanSourceOptions(sources, self._scanSourcePreference)
        # A saved choice for a scanner this setup no longer has must not
        # survive as a preference that later silently rebinds.
        if self._scanSourcePreference not in sources:
            self._scanSourcePreference = ''
        self._widget.setScanSourceVisible(len(sources) > 1)

    def _scanSourceChoiceRequired(self) -> bool:
        """Whether this setup offers a choice the operator has to make.

        One capable scanner is not a choice, so single-scanner rigs are never
        asked and keep resolving automatically.
        """
        listSources = getattr(
            self._commChannel, 'getRecordingScanSourceNames', None
        )
        if not callable(listSources):
            return False
        try:
            return len(list(listSources())) > 1
        except Exception:
            self.__logger.error(
                'Could not list the scan sources available for recording',
                exc_info=True,
            )
            return False

    def _selectedScanSourceKey(self) -> str:
        """The chosen timelapse-scan source, or '' to resolve automatically.

        Falls back to the remembered preference when the chooser has not been
        populated yet, so a restored selection survives a startup in which the
        operator never opened the timelapse mode.
        """
        getSource = getattr(self._widget, 'getScanSource', None)
        if not callable(getSource):
            return self._scanSourcePreference
        try:
            selected = getSource() or ''
        except Exception:
            self.__logger.error(
                'Could not read the selected scan source', exc_info=True
            )
            return self._scanSourcePreference
        if selected:
            self._scanSourcePreference = selected
            return selected
        return self._scanSourcePreference

    def untilStop(self):
        self._widget.checkUntilStop()
        self._widget.setEnabledParams()
        self.recMode = RecMode.UntilStop
        self._refreshScanFilenameSuffixPreview()

    def setRecMode(self, recMode):
        if recMode == RecMode.SpecFrames:
            self.specFrames()
        elif recMode == RecMode.SpecTime:
            self.specTime()
        elif recMode == RecMode.CameraLapse:
            self.specLapse()
        elif recMode == RecMode.ScanOnce:
            self.recScanOnce()
        elif recMode == RecMode.ScanLapse:
            self.recScanLapse()
        elif recMode == RecMode.UntilStop:
            self.untilStop()
        else:
            raise ValueError(f'Invalid RecMode {recMode} specified')

    def detectorChanged(self):
        detectorMode = self._widget.getDetectorMode()
        self._widget.setSpecificDetectorListVisible(detectorMode == -3)
        self._widget.setMultiDetectorSingleFileVisible(
            detectorMode in [-2, -3, -4]
        )

    def getDetectorNamesToCapture(self):
        """ Returns a list of which detectors the user has selected to be captured. """
        seriesRequest = self.__dict__.get('_seriesRequest')
        if seriesRequest is not None:
            return list(seriesRequest.detectorNames)
        detectorMode = self._widget.getDetectorMode()
        if detectorMode == -1:  # Current detector at start
            return [self._master.detectorsManager.getCurrentDetectorName()]
        elif detectorMode == -2:  # All acquisition detectors
            return list(
                self._master.detectorsManager.execOnAll(
                    lambda c: c.name,
                    condition=lambda c: c.forAcquisition
                ).values()
            )
        elif detectorMode == -3:  # A specific detector
            return self._widget.getSelectedSpecificDetectors()
        elif detectorMode == -4:  # Auto: the detectors that are acquiring
            # Resolved once per recording: once the recording has leased its
            # detectors, the leases no longer say what the user had running.
            running = self.__dict__.get('_recordingOperationActive', False)
            choice = self.__dict__.get('_autoDetectorChoice')
            if running and choice is not None:
                return list(choice[0])
            choice = self._resolveAutoDetectors()
            if running:
                self._autoDetectorChoice = choice
            return list(choice[0])

    def _resolveAutoDetectors(self):
        """ Auto detector mode: ``(names, rule)`` of the acquisition
        detectors that deliver data, in the detectors manager's order.

        In a scan recording (Scan once, Scan lapse) these are the detectors
        the scan drives: the cameras its ``getNumCamTTL()`` gates with a
        positive pulse count plus the scan-assembled ones (``isScanDriven``);
        a detector that is live but not part of the scan is left out, and the
        rule says so. When the scan source cannot say (no ``getNumCamTTL``, or
        it is not known yet), or in any other mode, the rule is the first that
        gives a detector: (1) those holding an acquisition lease, (2) those
        ticked under "Acquire with", (3) the current detector. A scan that
        drives no acquisition detector raises ValueError: its recording would
        save free-running frames as scan positions. Otherwise never empty. """
        manager = self._master.detectorsManager
        available = list(manager.execOnAll(
            lambda c: c.name, condition=lambda c: c.forAcquisition
        ).values())

        try:
            leased = [n for n in available if manager.isDetectorLeased(n)]
        except Exception:
            leased = []

        prefix = ''
        if (
            self.__dict__.get('_recordingOperationActive', False)
            and self.__dict__.get('recMode')
            in (RecMode.ScanOnce, RecMode.ScanLapse)
        ):
            driven, why = self._scanDrivenDetectors(available)
            if driven is not None:
                if not driven:
                    raise ValueError(
                        'Detector mode Auto found no detector driven by this '
                        'scan: the scan gates no camera (getNumCamTTL() has no '
                        'positive pulse count) and fills no scan-assembled '
                        'detector, so there is nothing to save. Gate a camera '
                        "in the scan's TTL cycle, choose the detector "
                        'explicitly, or record in a non-scan mode.'
                    )
                rule = 'the scan drives them'
                leftOut = [n for n in leased if n not in driven]
                if leftOut:
                    rule += (
                        f'; left out (live, not part of the scan): '
                        f'{", ".join(leftOut)}'
                    )
                return driven, rule
            prefix = f'{why}; '

        if leased:
            return leased, prefix + 'they hold an acquisition lease'

        try:
            selected = set(manager.getSelectedDetectors())
            ticked = [n for n in available if n in selected]
        except Exception:
            ticked = []
        if ticked:
            return ticked, (
                prefix + 'live view is off; ticked under "Acquire with"'
            )

        return ([manager.getCurrentDetectorName()],
                prefix + 'nothing acquiring or ticked; the current detector')

    def _scanDrivenDetectors(self, available):
        """ ``(names, why)``: which of ``available`` the scan of this recording
        drives, in their order, or ``(None, why)`` when its source cannot say
        (``why`` then names the reason). """
        if self.__dict__.get('_awaitingScanSourceArm', False):
            return None, 'the scan source is not known yet'
        source = self.__dict__.get('_recordingScanSource')
        if source is None and self.recMode == RecMode.ScanLapse:
            source = self._scanSourceForFilenamePreview()
        if source is None:
            return None, 'the scan source is not known yet'
        getter = getattr(source, 'getNumCamTTL', None)
        if not callable(getter):
            return None, 'the scan source cannot say which detectors it drives'
        try:
            pulses = dict(getter())
            gated = {n for n, count in pulses.items() if int(count) > 0}
        except Exception:
            self.__logger.warning(
                'Could not read getNumCamTTL() from the scan source.',
                exc_info=True,
            )
            return None, 'the scan source could not say which detectors it drives'
        manager = self._master.detectorsManager
        assembled = set(manager.execOnAll(
            lambda c: c.name,
            condition=lambda c: c.forAcquisition
            and bool(getattr(c, 'isScanDriven', False)),
        ).values())
        return [n for n in available if n in gated or n in assembled], ''

    def _scanFilenameSuffixFromSource(self, source):
        getter = getattr(source, 'getRecordingFilenameSuffix', None)
        if not callable(getter):
            return None
        try:
            suffix = getter()
        except Exception:
            self.__logger.warning(
                'Could not read recording filename suffix from scan source.',
                exc_info=True,
            )
            return None
        suffix = str(suffix or '').strip('_')
        return suffix or None

    def _scanSourceForFilenamePreview(self):
        owner = self._recordingAcquisitionOwner()
        if owner is not None:
            return owner
        seriesRequest = self.__dict__.get('_seriesRequest')
        if seriesRequest is not None:
            return seriesRequest.source
        source = self.__dict__.get('_recordingScanSource')
        if source is not None:
            return source
        if getattr(self, 'recMode', None) not in (RecMode.ScanOnce, RecMode.ScanLapse):
            return None
        resolve = getattr(self._commChannel, 'getRecordingScanSource', None)
        if not callable(resolve):
            return None
        try:
            if self.recMode == RecMode.ScanLapse:
                selected = self._widget.getScanSource()
                if selected:
                    return resolve(selected)
                if self._scanSourceChoiceRequired():
                    return None
                return resolve()
            # Scan-once has no chooser. A canonical Scan controller or a lone
            # standalone source can still be previewed safely; ambiguous
            # standalone sources remain unknown until one starts.
            return resolve()
        except Exception:
            return None

    def _refreshScanFilenameSuffixPreview(self, *args):
        setter = getattr(self._widget, 'setScanFilenameSuffix', None)
        if not callable(setter):
            return
        source = self._scanSourceForFilenamePreview()
        setter(self._scanFilenameSuffixFromSource(source) if source is not None else None)

    def scanFilenameSuffixChanged(self, source=None) -> None:
        """Optional scan-source notification used only for the UI preview."""
        self._refreshScanFilenameSuffixPreview()

    def _freezeRecordingFilenameSuffix(self, source) -> None:
        """Snapshot one source suffix before this recording opens a writer."""
        if self.__dict__.get('_recordingFilenameSuffixFrozen', False):
            return
        base = self.__dict__.get('_recordingBaseSavename')
        if not base:
            return
        suffix = self._scanFilenameSuffixFromSource(source)
        self._recordingFilenameSuffix = suffix
        self._recordingFilenameSuffixFrozen = True
        self.savename = _compose_recording_savename(base, suffix)
        recordingArgs = self.__dict__.get('recordingArgs')
        if isinstance(recordingArgs, dict):
            recordingArgs['savename'] = self.savename
        self._refreshScanFilenameSuffixPreview()

    @APIExport(runOnUIThread=True)
    def getFileName(self):
        """ Gets the filename of the data to save. """
        filename = self._widget.getCustomFilename()
        if filename is None:
            filename = time.strftime('%Hh%Mm%Ss')
        return filename

    def attrChanged(self, key, value):
        if self.settingAttr or len(key) != 2 or key[0] != _attrCategory or value == 'null':
            return

        if key[1] == _recModeAttr:
            if value == 'Snap':
                return
            if value == 'SpecLapse':
                self.specLapse()
                return
            self.setRecMode(RecMode[value])
        elif key[1] == _framesAttr:
            if self.recMode == RecMode.CameraLapse:
                self._widget.setCameraTimelapseNumFrames(value)
            else:
                self._widget.setNumExpositions(value)
        elif key[1] == _timeAttr:
            self._widget.setTimeToRec(value)
        elif key[1] == _lapseTimeAttr:
            workflow = getattr(self._commChannel, 'recordingWorkflow', None)
            setter = getattr(workflow, 'set_scan_series_settings', None)
            if callable(setter):
                setter(timepoints=value)
            else:
                self._widget.setTimelapseTime(value)
        elif key[1] == _freqAttr:
            if self.recMode == RecMode.CameraLapse:
                self._widget.setCameraTimelapseInterval(value)
            else:
                workflow = getattr(self._commChannel, 'recordingWorkflow', None)
                setter = getattr(workflow, 'set_scan_series_settings', None)
                if callable(setter):
                    setter(interval_s=value)
                else:
                    self._widget.setTimelapseFreq(value)

    def setSharedAttr(self, attr, value):
        self.settingAttr = True
        try:
            self._commChannel.sharedAttrs[(_attrCategory, attr)] = value
        finally:
            self.settingAttr = False

    def updateRecAttrs(self, *, isSnapping):
        self.setSharedAttr(_framesAttr, 'null')
        self.setSharedAttr(_timeAttr, 'null')
        self.setSharedAttr(_lapseTimeAttr, 'null')
        self.setSharedAttr(_freqAttr, 'null')

        if isSnapping:
            self.setSharedAttr(_recModeAttr, 'Snap')
        else:
            self.setSharedAttr(_recModeAttr, self.recMode.name)
            if self.recMode == RecMode.SpecFrames:
                self.setSharedAttr(_framesAttr, self._widget.getNumExpositions())
            elif self.recMode == RecMode.SpecTime:
                self.setSharedAttr(_timeAttr, self._widget.getTimeToRec())
            elif self.recMode == RecMode.CameraLapse:
                request = self.__dict__.get('_seriesRequest')
                if request is not None and request.kind == 'camera':
                    self.setSharedAttr(_framesAttr, request.frames)
                    self.setSharedAttr(_freqAttr, request.intervalSeconds)
                else:
                    self.setSharedAttr(
                        _framesAttr,
                        self._widget.getTimelapseNumFrames(),
                    )
                    self.setSharedAttr(
                        _freqAttr,
                        self._widget.getSpecTimelapseFrameTime(),
                    )
            elif self.recMode == RecMode.ScanLapse:
                request = self.__dict__.get('_seriesRequest')
                if request is not None:
                    timepoints = request.frames
                    interval_s = request.intervalSeconds
                else:
                    settings = self.__dict__.get('_activeScanSeriesSettings')
                    if settings is None:
                        settings = self._scanSeriesSettingsSnapshot()
                    timepoints = settings.timepoints
                    interval_s = settings.interval_s
                self.setSharedAttr(_lapseTimeAttr, timepoints)
                self.setSharedAttr(_freqAttr, interval_s)

    def getTimelapseFreq(self):
        return self._scanSeriesSettingsSnapshot().interval_s

    @APIExport(runOnUIThread=True)
    def snapImage(self, output: bool = False) -> Optional[np.ndarray]:
        """ Take a snap and save it to a .tiff file at the set file path. """
        if output:
            return self.snapNumpy()
        else:
            self.snap()

    @APIExport(runOnUIThread=True)
    def startRecording(self) -> None:
        """ Starts recording with the set settings to the set file path. """
        if self.__dict__.get('_shutdownRequested', False):
            return
        self._widget.setRecButtonChecked(True)

    @APIExport(runOnUIThread=True)
    def isRecording(self) -> bool:
        """ Whether a recording is currently active. """
        return bool(self.recording)

    @APIExport(runOnUIThread=True)
    def stopRecording(self) -> bool:
        """ Stops recording. Idempotent: returns True if a recording was
        active and its stop was requested (``recordingEnded`` or
        ``recordingFailed`` will follow), False if nothing was recording (no
        signal will follow, so do not wait for one). """
        wasRecording = bool(self.recording)
        self._widget.setRecButtonChecked(False)
        return wasRecording

    @APIExport()
    def recordScanToMemory(self, detectorName: Union[List[str], str, int, None] = None,
                           timeout: float = 600.0, keep: bool = False,
                           structured: bool = False
                           ) -> Union[np.ndarray, Dict[str, np.ndarray], AcquisitionResult]:
        """ Runs the scan the Scan widget holds once and returns the frames
        it triggers as a NumPy array ``(frames, rows, columns)``, without
        writing a file: the recording goes to memory, is read back, and is
        dropped. With several detectors the result is a dict that maps each
        detector's name to its array.

        ``detectorName`` is a detector's name, a list of names, ``-1`` for
        the current detector, ``-2`` for all of them, or None for what the
        Recording widget has selected. The call blocks until the scan and
        the recording are over, at most ``timeout`` seconds; it raises
        ``RuntimeError`` when the recording is refused or fails and
        ``TimeoutError`` when it does not finish (the recording is stopped).
        The Recording widget's settings are put back afterwards. With
        ``keep=True`` the recording also stays listed in ImProcess, as a
        recording to RAM does. It runs on the caller's thread, which must
        not be the GUI thread (a script's is not).

        ``structured=True`` returns an AcquisitionResult instead: the frames
        of every detector with their axes and pixel size, which scan
        position each frame was taken at (recorded by the scan, or
        reconstructed from its plan -- the result says which), the settings
        the recording wrote down, its start time and whether it is
        complete, with show() and save(). """
        if not self._commChannel.hasScanWidget():
            raise RuntimeError(
                'This setup has no Scan widget: a scan-once recording is only '
                'armed here and started from the scan widget of the setup'
            )
        return self._recordToMemory(detectorName, timeout, keep,
                                    self.recScanOnce, 'The scan recording', structured)

    @APIExport()
    def recordFramesToMemory(self, detectorName: Union[List[str], str, int, None],
                             numFrames: int, timeout: float = 600.0, keep: bool = False,
                             structured: bool = False
                             ) -> Union[np.ndarray, Dict[str, np.ndarray], AcquisitionResult]:
        """ Records ``numFrames`` frames of a detector, as the Recording
        widget's *Number of frames* does, and returns them as a NumPy array
        ``(frames, rows, columns)`` without writing a file. Everything else
        is as for recordScanToMemory: ``detectorName`` (a name, a list, -1,
        -2 or None), the result for several detectors, ``timeout``,
        ``keep``, ``structured`` and the errors. """
        if int(numFrames) < 1:
            raise ValueError('numFrames must be at least 1')
        return self._recordToMemory(
            detectorName, timeout, keep,
            lambda: self.setRecModeSpecFrames(int(numFrames)), 'The recording',
            structured,
        )

    def _recordToMemory(self, detectorName, timeout, keep, setRecMode, what,
                        structured=False):
        """The body of the record*ToMemory API calls: a recording to RAM in
        the mode ``setRecMode`` selects, waited for, read back and dropped,
        on the caller's thread. ``what`` names it in errors; ``structured``
        returns an AcquisitionResult, read before the recording is dropped."""
        if self.__dict__.get('_shutdownRequested', False):
            raise RuntimeError('ImSwitch is shutting down')
        if self._isControllerThread():
            raise RuntimeError(
                f'{what} blocks until it is over and cannot run on the GUI '
                'thread; call it from a script'
            )
        if self.recording:
            raise RuntimeError('A recording is already running; stop it first')

        manager = self._master.recordingManager
        files: Dict[str, BytesIO] = {}    # memory recording name -> its bytes
        filesLock = threading.Lock()
        ended = threading.Event()
        failure: List[str] = []

        # These slots only record what arrived, so they run directly on the
        # emitting thread. Queued to the caller's thread instead, they would
        # never run on a plain Python thread (the REST server's, a workflow's):
        # it has no Qt event loop to deliver them, and the wait would time out
        # although the recording had ended. The files are announced by the
        # writer before the end is published (once the writer has drained and
        # the scan has ended), so every file is in ``files`` by the time
        # ``ended`` is set.
        def onFile(name, file, _filePath, _savedToDisk):
            with filesLock:
                files[str(name)] = file

        def onEnded():
            ended.set()

        def onFailed(message):
            failure.append(str(message))
            ended.set()

        connections = (
            (manager.sigMemoryRecordingAvailable, onFile),
            (self._commChannel.sigRecordingEnded, onEnded),
            (self._commChannel.sigRecordingFailed, onFailed),
        )
        for signal, slot in connections:
            try:
                signal.connect(slot, QtCore.Qt.DirectConnection)
            except TypeError:
                signal.connect(slot)    # a signal stand-in without types
        previous = None
        try:
            previous, names = self._onControllerThread(
                lambda: self._startRecordingToMemory(detectorName, setRecMode, what),
                timeout,
            )
            deadline = time.monotonic() + float(timeout)
            while True:
                if ended.is_set():
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        f'{what} did not finish within {timeout} s'
                    )
                # The script waiters' poll: short, so that a Stop pressed in
                # ImScripting (an asynchronous exception) lands during the scan.
                time.sleep(0.05)
            if failure:
                raise RuntimeError(f'{what} failed: {failure[0]}')
            if structured:
                result = acquisitionResultFromFiles(
                    {name: file.getvalue() for name, file in files.items()}, names,
                    show=self._showInImageView,
                )
            else:
                arrays = self._readMemoryRecordings(files.values(), names)
        finally:
            try:
                if previous is not None:
                    if self.recording and not ended.is_set():
                        # Timed out or cancelled: stop what is still running,
                        # and give it time to end, so the memory recording
                        # its writer announces is known here and dropped
                        # below instead of staying in RAM.
                        self._onControllerThread(
                            lambda: self._widget.setRecButtonChecked(False),
                            timeout,
                        )
                        ended.wait(min(float(timeout), 30.0))
                    self._onControllerThread(
                        lambda: self._restoreRecordingSettings(previous), timeout
                    )
            finally:
                for signal, slot in connections:
                    try:
                        signal.disconnect(slot)
                    except (TypeError, RuntimeError):
                        pass
            with filesLock:
                announced = dict(files)
            if not keep and announced:
                self._onControllerThread(
                    lambda: self._dropMemoryRecordings(announced), timeout
                )
        if structured:
            return result
        return arrays[names[0]] if len(names) == 1 else arrays

    def _showInImageView(self, name, image, scale):
        """AcquisitionResult.show(): an array to ImControl's image view, as a
        script's show() sends it."""
        channel = self._moduleCommChannel
        signal = getattr(channel, 'sigShowImage', None)
        try:
            listening = signal is not None and channel.receivers(signal) > 0
        except (AttributeError, TypeError):
            listening = signal is not None
        if not listening:
            raise RuntimeError("Nothing can show the image: load ImControl's Image widget")
        signal.emit(str(name), np.array(image, copy=True),
                    None if scale is None else tuple(float(v) for v in scale))

    def _startRecordingToMemory(self, detectorName, setRecMode, what):
        """GUI thread: points the Recording widget at a recording to RAM in
        the mode ``setRecMode`` selects and starts it. Returns the settings
        it replaced and the detectors recorded; when it cannot, the settings
        are put back and it raises."""
        widget = self._widget
        previous = {
            'saveMode': widget.getRecSaveMode(),
            'saveFormat': widget.getSaveFormat(),
            'recMode': self.recMode,
            'numFrames': widget.getNumExpositions(),
            'detectorMode': widget.getDetectorMode(),
            'detectors': list(widget.getSelectedSpecificDetectors() or []),
            'singleFile': widget.getMultiDetectorSingleFile(),
            'filename': widget.getCustomFilename(),
        }
        try:
            if detectorName is not None:
                self.setDetectorToRecord(detectorName)
            names = list(self.getDetectorNamesToCapture() or [])
            if not names:
                raise RuntimeError('No detector is selected to record')
            widget.setRecSaveMode(SaveMode.RAM.value)
            # The recording is read back from HDF5, the one format a
            # recording to memory can use, whatever the widget shows.
            widget.setSaveFormatByName(SaveFormat.HDF5.name)
            setRecMode()
            widget.clearCustomFilename()      # named by the time, as any RAM recording
            widget.setRecButtonChecked(True)  # toggleREC: self.recording on success
            if not self.recording:
                # Refused on this thread (a scan is running, the scan manager
                # said no, ...): nothing will be published for it.
                raise RuntimeError(f'{what} did not start; the log says why')
        except Exception:
            self._restoreRecordingSettings(previous)
            raise
        return previous, names

    def _restoreRecordingSettings(self, previous):
        """GUI thread: the Recording widget as ``_startRecordingToMemory``
        found it."""
        widget = self._widget
        {RecMode.SpecFrames: self.specFrames, RecMode.SpecTime: self.specTime,
         RecMode.CameraLapse: self.specLapse, RecMode.ScanOnce: self.recScanOnce,
         RecMode.ScanLapse: self.recScanLapse, RecMode.UntilStop: self.untilStop,
         }[previous['recMode']]()
        widget.setNumExpositions(previous['numFrames'])
        widget.setRecSaveMode(previous['saveMode'])
        widget.setSaveFormatByName(SaveFormat(previous['saveFormat']).name)
        widget.setDetectorMode(previous['detectorMode'])
        widget.setSelectedSpecificDetectors(previous['detectors'])
        widget.setMultiDetectorSingleFile(previous['singleFile'])
        if previous['filename']:
            widget.setCustomFilename(previous['filename'])
        else:
            widget.clearCustomFilename()

    @staticmethod
    def _readMemoryRecordings(files, names) -> Dict[str, np.ndarray]:
        """The frames of ``names`` from the HDF5 files of a recording to RAM.
        Each is read from a copy of its bytes: ImProcess may be reading the
        same BytesIO, and a file position shared between threads would
        corrupt both reads."""
        arrays: Dict[str, np.ndarray] = {}
        for file in files:
            with h5py.File(BytesIO(file.getvalue()), 'r') as handle:
                for name in names:
                    node = handle.get(f'{name}/data')
                    if isinstance(node, h5py.Dataset) and name not in arrays:
                        arrays[name] = node[()]
        missing = [name for name in names if name not in arrays]
        if missing:
            raise RuntimeError(
                f'The recording holds no frames for {", ".join(missing)}: '
                'did the scan trigger the detector?'
            )
        return arrays

    def _dropMemoryRecordings(self, files):
        """GUI thread: unlists the recordings from ImProcess, which closes
        their bytes."""
        recordings = self._moduleCommChannel.memoryRecordings
        for name in files:
            if name in recordings:
                del recordings[name]

    def _isControllerThread(self) -> bool:
        try:
            return QtCore.QThread.currentThread() is self.thread()
        except Exception:
            return False  # a lightweight non-Qt test adapter

    def _onControllerThread(self, func, timeout: float):
        """Runs ``func`` on this controller's (GUI) thread and returns its
        value, or raises its exception, in the caller's thread; waits at most
        ``timeout`` seconds for the GUI thread to get to it."""
        done = threading.Event()
        box: Dict[str, Any] = {}

        def run():
            try:
                box['value'] = func()
            except BaseException as error:  # noqa: BLE001 - re-raised below
                box['error'] = error
            finally:
                done.set()

        self._invokeOnControllerThreadIfNeeded(run)
        if not done.wait(timeout):
            raise TimeoutError('The GUI thread did not respond')
        if 'error' in box:
            raise box['error']
        return box.get('value')

    @APIExport(runOnUIThread=True)
    def setRecModeSpecFrames(self, numFrames: int) -> None:
        """ Sets the recording mode to record a specific number of frames. """
        self.specFrames()
        self._widget.setNumExpositions(numFrames)

    @APIExport(runOnUIThread=True)
    def setRecModeSpecTime(self, secondsToRec: Union[int, float]) -> None:
        """ Sets the recording mode to record for a specific amount of time.
        """
        self.specTime()
        self._widget.setTimeToRec(secondsToRec)

    @APIExport(runOnUIThread=True)
    def setRecModeCameraTimelapse(
        self,
        framesToRec: int,
        intervalSeconds: Union[int, float],
        timelapseSingleFile: bool = False,
    ) -> None:
        """Configure a camera-only timelapse of discrete one-frame captures."""
        self.specLapse()
        self._widget.setCameraTimelapseNumFrames(framesToRec)
        self._widget.setCameraTimelapseInterval(intervalSeconds)
        self._widget.setTimelapseSingleFile(timelapseSingleFile)

    def recordScanSeries(
        self, source, detectorNames, frames: int = 1, intervalSeconds: float = 0.0,
        singleFile: bool = True, *, externallyPaced: bool = False,
        onEnded=None, folder: Optional[str] = None, fileName: Optional[str] = None,
        saveFormat: Optional[str] = None, extraAttrs: Optional[Dict[str, Any]] = None,
    ) -> ScanSeriesRecordingResult:
        """Record ``frames`` scans of ``source`` at a snapshotted cadence.

        For a scan panel's "Acquire and save": it runs the Recording
        controller's own transaction -- bind the source, read its geometry
        and layouts, arm the writer, wait for the arm, then request the scan
        -- exactly as the REC button does, and answers synchronously. One
        frame is a Scan-once recording; more are a scan timelapse using
        ``intervalSeconds`` as the delay after each completed point. ``singleFile``
        chooses one grouped HDF5/Zarr file versus one file per timepoint.

        The source and detectors are the caller's, not the Recording widget's
        selection, and the widget's mode, detector choice and lapse settings
        are left as the user set them. Folder, file name and save format are
        the Recording panel's.

        Refused, with the reason and nothing changed, when a recording is
        running or finalizing, when ``frames`` is below 1, when no detector
        is named, or when a grouped multi-timepoint series is asked for in TIFF (it is
        not reopenable as one lapse file). A failure while arming
        or starting ends the attempt exactly as a REC press would, and its
        reason is returned.

        ``externallyPaced`` makes Recording start each next point at once and
        leaves the wait to the installed positioning provider (see
        :meth:`setPositioningProvider`), while the metadata still reports
        ``intervalSeconds``. Without that gate the points would run back to
        back, so it is refused unless a provider is installed. ``onEnded`` is
        called once as ``onEnded(failed, message)`` when an accepted series
        has ended; a refused one never calls it.

        ``folder``, ``fileName`` and ``saveFormat`` ('HDF5', 'ZARR' or
        'TIFF') put this recording elsewhere than the Recording panel says,
        without changing the panel; with a ``folder`` it is always written to
        disk. ``extraAttrs`` (flat ``Category:key`` names) are added to every
        recorded detector's metadata. The written file's base name is
        :attr:`savename` while the recording runs.
        """
        def refuse(reason):
            return ScanSeriesRecordingResult(False, reason)

        if saveFormat is not None and str(saveFormat).upper() not in SaveFormat.__members__:
            return refuse(f'Unknown recording format {saveFormat!r}; use HDF5, TIFF or ZARR.')
        try:
            frames_number = float(frames)
        except (TypeError, ValueError):
            return refuse(f'The number of frames must be a whole number, not {frames!r}.')
        if not np.isfinite(frames_number) or not frames_number.is_integer():
            return refuse(f'The number of frames must be a whole number, not {frames!r}.')
        frames = int(frames_number)
        if frames < 1:
            return refuse(f'The number of frames must be at least 1, not {frames}.')
        try:
            intervalSeconds = float(intervalSeconds)
        except (TypeError, ValueError):
            return refuse(
                f'The interval must be a finite number >= 0, not {intervalSeconds!r}.'
            )
        if not np.isfinite(intervalSeconds) or intervalSeconds < 0:
            return refuse(
                f'The interval must be a finite number >= 0, not {intervalSeconds!r}.'
            )
        names = tuple(str(name) for name in (detectorNames or ()))
        if not names:
            return refuse('Choose at least one detector to save.')
        refusal = start_refusal(self.__dict__.get('_commChannel'), 'The recording')
        if refusal:
            return refuse(refusal)
        owner = self._recordingAcquisitionOwner()
        if owner is not None and owner is not source:
            return refuse(
                'Recording acquisition is currently configured by another scan widget.'
            )
        if (
            self.__dict__.get('_seriesRequest') is not None
            or self.recording
            or self.__dict__.get('_awaitingScanSourceArm', False)
            or self._widget.isRecButtonChecked()
        ):
            return refuse(
                'A recording is already running or being finalized; wait for '
                'it to end.'
            )
        singleFile = bool(singleFile)
        if (
            frames > 1
            and singleFile
            and SaveFormat(self._widget.getSaveFormat()) == SaveFormat.TIFF
        ):
            return refuse(
                f'Saving {frames} frames in one file needs HDF5 or Zarr; '
                'select separate files or change the Recording format.'
            )
        if externallyPaced and not self._hasPositioningProvider():
            return refuse(_EXTERNALLY_PACED_NEEDS_PROVIDER)

        self._seriesRequest = _ScanSeriesRequest(
            source=source,
            detectorNames=names,
            frames=frames,
            intervalSeconds=intervalSeconds,
            singleFile=singleFile,
            previousMode=self.recMode,
            externallyPaced=bool(externallyPaced),
            owner=source,
            folder=str(folder) if folder else None,
            fileName=str(fileName) if fileName else None,
            saveFormat=str(saveFormat).upper() if saveFormat else None,
            extraAttrs=dict(extraAttrs) if extraAttrs else None,
        )
        self._publishScanSeriesActivity(source, True)
        self.recMode = RecMode.ScanOnce if frames == 1 else RecMode.ScanLapse
        self._refreshScanFilenameSuffixPreview()
        self._lastRecordingFailure = ''
        try:
            # The REC press itself: the button shows the recording and Stop
            # ends it through the path every recording uses.
            self._widget.setRecButtonChecked(True)
        except Exception as error:
            self.__logger.error(
                'Starting the requested scan recording failed', exc_info=True
            )
            self._lastRecordingFailure = self._lastRecordingFailure or str(error)

        if self.recording and not self.__dict__.get('_recordingFailedCurrent', False):
            # Stored only now that the series is accepted, so a refusal can
            # never also report an end.
            self._seriesOnEnded = onEnded
            return ScanSeriesRecordingResult(True)
        reason = self._lastRecordingFailure or 'The recording did not start.'
        if not self.recording:
            # A refusal that ended before the operation opened leaves nothing
            # for the terminal reset to clear.
            RecordingController._endScanSeriesRequest(self, notify=False)
        return refuse(reason)

    def _hasPositioningProvider(self) -> bool:
        return self.__dict__.get('_positioningProvider') is not None

    def recordCameraSeries(
        self, detectorNames, timepoints: int, intervalSeconds: float = 0.0,
        singleFile: bool = True, *, framesPerPoint: int = 1,
        externallyPaced: bool = False, owner=None, onEnded=None,
    ) -> ScanSeriesRecordingResult:
        """Record ``timepoints`` camera-lapse points of the caller's detectors.

        The camera twin of :meth:`recordScanSeries`, for a caller such as the
        Timelapse module: it runs the ordinary camera-lapse transaction by
        pressing REC, for the caller's detectors, and answers synchronously.
        Every point is ``framesPerPoint`` frames. The Recording widget's mode,
        detector selection and lapse settings are left as the user set them,
        and no scan-series activity is published (nothing is scanned). Folder,
        file name and save format are the Recording panel's. Runs on the GUI
        thread, like :meth:`recordScanSeries`; not an API export because
        ``onEnded`` is a callable.

        ``intervalSeconds`` is the delay between point starts. With
        ``externallyPaced`` Recording starts each next point at once and the
        installed positioning provider (:meth:`setPositioningProvider`) holds
        it until it is due, while the metadata still reports
        ``intervalSeconds``; without that gate the points would run back to
        back, so it is refused unless a provider is installed.

        ``owner`` is who may stop the series with :meth:`stopSeries`.
        ``onEnded(failed, message)`` is called once when an accepted series
        has ended (``failed`` False and an empty message for a completed or
        operator-stopped one); a refused series never calls it.

        Refused, with the reason and nothing changed, for a bad number, no
        detector, a recording running, finalizing or armed, an acquisition
        owned by a scan widget, a grouped TIFF lapse, a scan-driven or
        externally triggered detector, or ``framesPerPoint`` below 1.
        """
        def refuse(reason):
            return ScanSeriesRecordingResult(False, reason)

        def whole(value, what, minimum):
            try:
                number = float(value)
            except (TypeError, ValueError):
                number = float('nan')
            if not np.isfinite(number) or not number.is_integer():
                return None, (
                    f'The number of {what} must be a whole number, '
                    f'not {value!r}.'
                )
            number = int(number)
            if number < minimum:
                return None, (
                    f'The number of {what} must be at least {minimum}, '
                    f'not {number}.'
                )
            return number, None

        timepoints, problem = whole(timepoints, 'timepoints', 1)
        if problem:
            return refuse(problem)
        framesPerPoint, problem = whole(framesPerPoint, 'frames per point', 1)
        if problem:
            return refuse(problem)
        try:
            intervalSeconds = float(intervalSeconds)
        except (TypeError, ValueError):
            intervalSeconds = float('nan')
        if not np.isfinite(intervalSeconds) or intervalSeconds < 0:
            return refuse(
                'The interval must be a finite number >= 0, '
                f'not {intervalSeconds!r}.'
            )
        names = tuple(str(name) for name in (detectorNames or ()))
        if not names:
            return refuse('Choose at least one detector to save.')
        if self._recordingAcquisitionOwner() is not None:
            return refuse(
                'Recording acquisition is currently configured by another '
                'scan widget.'
            )
        if (
            self.__dict__.get('_seriesRequest') is not None
            or self.recording
            or self.__dict__.get('_awaitingScanSourceArm', False)
            or self._widget.isRecButtonChecked()
        ):
            return refuse(
                'A recording is already running or being finalized; wait for '
                'it to end.'
            )
        singleFile = bool(singleFile)
        if externallyPaced and not self._hasPositioningProvider():
            return refuse(_EXTERNALLY_PACED_NEEDS_PROVIDER)
        try:
            self._validateCameraLapse(
                names, timepoints, intervalSeconds,
                SaveFormat(self._widget.getSaveFormat()), singleFile,
            )
        except Exception as error:
            return refuse(str(error))

        self._seriesRequest = _ScanSeriesRequest(
            source=None,
            detectorNames=names,
            frames=timepoints,
            intervalSeconds=intervalSeconds,
            singleFile=singleFile,
            previousMode=self.recMode,
            kind='camera',
            framesPerPoint=framesPerPoint,
            externallyPaced=bool(externallyPaced),
            owner=owner,
        )
        # Even one timepoint is a camera lapse, so that its frames-per-point
        # and gate apply; no scan-series activity is published.
        self.recMode = RecMode.CameraLapse
        self._lastRecordingFailure = ''
        try:
            self._widget.setRecButtonChecked(True)
        except Exception as error:
            self.__logger.error(
                'Starting the requested camera series failed', exc_info=True
            )
            self._lastRecordingFailure = (
                self._lastRecordingFailure or str(error)
            )

        if (
            self.recording
            and not self.__dict__.get('_recordingFailedCurrent', False)
        ):
            self._seriesOnEnded = onEnded
            return ScanSeriesRecordingResult(True)
        reason = self._lastRecordingFailure or 'The recording did not start.'
        if not self.recording:
            RecordingController._endScanSeriesRequest(self, notify=False)
        return refuse(reason)

    def _endScanSeriesRequest(
        self, *, failed=None, message=None, notify: bool = True,
    ) -> None:
        """Forget a panel-requested recording; restore the user's mode.

        Tells the series' ``onEnded`` callback, once, how it ended: by default
        with the outcome recordingCycleEnded captured before it cleared its
        failure flags (``_seriesEndOutcome``), or with ``failed``/``message``
        when a caller passes them.
        """
        request = self.__dict__.get('_seriesRequest')
        outcome = self.__dict__.get('_seriesEndOutcome') or (False, '')
        self._seriesEndOutcome = None
        if request is None:
            return
        if failed is None:
            failed = outcome[0]
        if message is None:
            message = outcome[1]
        self._seriesRequest = None
        self.recMode = request.previousMode
        if getattr(request, 'kind', 'scan') == 'scan':
            self._publishScanSeriesActivity(request.source, False)
        self._refreshScanFilenameSuffixPreview()
        onEnded = self.__dict__.get('_seriesOnEnded')
        self._seriesOnEnded = None
        if notify and callable(onEnded):
            try:
                onEnded(bool(failed), str(message or ''))
            except Exception:
                self.__logger.error(
                    'The series end callback failed', exc_info=True
                )

    def getActiveSeriesInfo(self):
        """What a UI needs about the running series, or None when idle."""
        request = self.__dict__.get('_seriesRequest')
        if request is None:
            return None
        return {
            'kind': request.kind,
            'timepoints': int(request.frames),
            'current': max(0, int(self.__dict__.get('lapseCurrent', -1))),
            'externallyPaced': bool(request.externallyPaced),
        }

    def stopSeries(self, owner) -> bool:
        """Gracefully stop the series ``owner`` started; False if it owns none.

        A point being recorded is never aborted: it finishes, and the series
        then ends instead of starting the next. Between points the series ends
        now.
        """
        request = self.__dict__.get('_seriesRequest')
        if request is None:
            return False
        if request.kind == 'scan':
            return self.stopScanSeries(request.source) if (
                owner is request.owner or owner is request.source
            ) else False
        if owner is not request.owner:
            return False
        if self.__dict__.get('stopRequested', False):
            return True
        self.stopRequested = True
        self._lapseStoppedGracefully = True
        timer = self.__dict__.get('timer')
        # A single-shot retry timer that already fired stays referenced while
        # its point runs, so "a timer exists" does not mean "between points";
        # only a timer still counting down does.
        timerPending = False
        if timer is not None:
            try:
                timerPending = bool(timer.isActive())
            except Exception:
                timerPending = False
        if timerPending:
            # Waiting between points (cadence or gate retry): end it now
            # through the ordinary terminal.
            self.timer = None
            try:
                timer.stop()
            except Exception:
                self.__logger.error(
                    'Could not cancel the camera-series timer',
                    exc_info=True,
                )
            self._pendingPositioning = None
            self._recordingCycleTerminalHandled = False
            self.recordingCycleEnded()
        # Otherwise a point is active: it finishes and recordingCycleEnded
        # sees stopRequested.
        return True

    def stopScanSeries(self, source) -> bool:
        """Gracefully stop a panel-requested timelapse owned by ``source``.

        An active timepoint is allowed to finish normally, including its
        writer. The current scan part is merely promoted to the final part of
        the retained scan run. If the lapse is waiting between timepoints, the
        cadence timer and retained run are closed immediately.
        """
        request = self.__dict__.get('_seriesRequest')
        if request is None or request.source is not source:
            return False
        if int(getattr(request, 'frames', 1)) <= 1:
            return False
        return RecordingController._finishScanLapseAfterCurrentPoint(self)

    def _finishScanLapseAfterCurrentPoint(self) -> bool:
        """A scan timelapse's graceful stop (the Recording panel's or a scan
        panel's series): the timepoint in progress -- its scan and its writer
        -- finishes normally, no further one starts, and the recording ends
        with the timepoints it completed. False when it cannot be done (the
        common Stop then stops now)."""
        if self.__dict__.get('stopRequested', False):
            return True

        self.stopRequested = True
        self._lapseStoppedGracefully = True
        timer = self.__dict__.get('timer')
        if timer is not None:
            self.timer = None
            try:
                timer.stop()
            except Exception:
                self.__logger.error(
                    'Could not cancel the requested scan-series cadence timer',
                    exc_info=True,
                )
            # A completed point closes this guard before scheduling the next
            # cadence callback. Re-open it so the retained run-level end can
            # finalize the stopped series exactly once.
            self._recordingCycleTerminalHandled = False

        if self.__dict__.get('_scanRequestAccepted', False):
            request = self.__dict__.get('_seriesRequest')
            source = (request.source if request is not None
                      else self.__dict__.get('_recordingScanSource'))
            scanWorkflow = getattr(self._commChannel, 'scanWorkflow', None)
            runToken = self.__dict__.get('_acceptedScanRunToken')
            finish = getattr(
                scanWorkflow, 'finish_scan_run_after_current_from', None
            )
            if (source is not None
                    and not callable(getattr(source, 'finishScanRunAfterCurrent', None))
                    and callable(getattr(source, '_requestTriggerScopeStop', None))):
                # TriggerScope: its own stop already lets the firmware finish
                # the scan in flight and starts no further one.
                finish = getattr(scanWorkflow, 'abort_scan_from', None)
            if not callable(finish) or source is None:
                self.stopRequested = False
                return False
            try:
                finish(source, runToken=runToken)
            except Exception:
                self.stopRequested = False
                self.__logger.error(
                    'Could not gracefully stop the requested scan series',
                    exc_info=True,
                )
                return False
            return True

        # A timelapse normally has an accepted scan by the time it can be
        # stopped. Fail closed if that invariant is broken rather than
        # switching REC off and truncating an unrelated writer.
        self.stopRequested = False
        return False

    def _finishCameraLapseAfterCurrentPoint(self) -> bool:
        """A camera timelapse's graceful stop: the timepoint being captured
        (one frame per camera, already requested) is written, no further one
        starts; waiting between timepoints, the lapse ends now -- the same
        end REC-off gives it then."""
        self.stopRequested = True
        self._lapseStoppedGracefully = True
        timer = self.__dict__.get('timer')
        self.timer = None
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                self.__logger.error('Failed to stop camera-lapse timer', exc_info=True)
        if bool(getattr(self._master.recordingManager, 'record', False)):
            # recordingCycleEnded follows the point's writer and, with
            # stopRequested, schedules nothing more.
            return True
        self.endedRecording = True
        self._recordingCycleTerminalHandled = False
        self.recordingCycleEnded()
        return True

    # ------------------------------------------------------------------
    # The common Stop (docs/gui.rst, "Stop")
    # ------------------------------------------------------------------

    def _markGracefullyStoppedLapse(self, *, failed: bool) -> None:
        """A timelapse ended by a graceful stop (the common Stop's first
        stage, a series' own Stop) before its last timepoint: its items say
        so. Every recorded timepoint is complete; the lapse records
        ``recording:lapse_completion_outcome = stopped_early`` with the
        timepoints it has (``recording:actual_timepoints``) beside the plan
        (``recording:num_timepoints``) and ``recording:stop_kind = graceful``
        (acquisition_metadata.normalize_lapse_outcome). A lapse stopped now,
        aborted or failed is not marked: its own outcomes already say it."""
        from imswitch.imcommon.model.acquisition_metadata import (
            LAPSE_ACTUAL_KEY, LAPSE_OUTCOME_KEY, LAPSE_STOP_KIND_KEY,
            STOP_KIND_GRACEFUL,
        )
        graceful = bool(self.__dict__.get('_lapseStoppedGracefully', False))
        self._lapseStoppedGracefully = False
        generations = list(self.__dict__.get('_lapseGenerations') or ())
        self._lapseGenerations = []
        if (not graceful or failed
                or getattr(self, 'recMode', None) not in (RecMode.ScanLapse, RecMode.CameraLapse)):
            return
        planned = int(self.__dict__.get('lapseTotal') or 0)
        actual = len(generations)
        if not generations or actual >= planned:
            return      # it had already recorded its last timepoint
        attrs = {
            LAPSE_OUTCOME_KEY: 'stopped_early',
            LAPSE_ACTUAL_KEY: actual,
            LAPSE_STOP_KIND_KEY: STOP_KIND_GRACEFUL,
        }
        from imswitch.imcontrol.model.managers.recording_annotation import (
            annotate_recorded_item,
        )
        manager = self._master.recordingManager
        for generation in generations:
            try:
                locators = manager.payloadLocators(generation)
            except Exception:
                locators = {}
            for locator in locators.values():
                try:
                    annotate_recorded_item(locator.path, locator.group, attrs)
                except Exception:
                    self.__logger.error(
                        f'Could not mark {locator.path} as a timelapse stopped '
                        f'after {actual} of {planned} timepoints', exc_info=True)
        self.__logger.info(
            f'Timelapse stopped by the user after {actual} of {planned} '
            'timepoints; its files say so (recording:lapse_completion_outcome).')

    def _stopUnitForMode(self):
        return {
            RecMode.ScanLapse: 'timepoint',
            RecMode.CameraLapse: 'timepoint',
            RecMode.ScanOnce: 'scan',
        }.get(self.recMode)

    def _registerStopParticipant(self):
        coordinator = stop_coordinator_of(self.__dict__.get('_commChannel'))
        if coordinator is None:
            return
        RecordingController._endStopParticipant(self)
        mode = self.recMode
        self.__dict__['_stopParticipant'] = coordinator.register(
            'Recording',
            unit=RecordingController._stopUnitForMode(self),
            requestGraceful=lambda: self._requestRecordingGracefulStop(mode),
            requestNow=self._requestRecordingStopNow,
            parent=STOP_PARENT_AUTO,
            drives=mode in (RecMode.ScanOnce, RecMode.ScanLapse),
            alive=lambda: bool(
                self.__dict__.get('_recordingOperationActive', False)
                or self.__dict__.get('recording', False)),
        )

    def _endStopParticipant(self):
        participant = self.__dict__.pop('_stopParticipant', None)
        if participant is not None:
            participant.end()
        if self.__dict__.get('_commonStopShown'):
            self.__dict__['_commonStopShown'] = False
            show = getattr(self._widget, 'setStopState', None)
            if callable(show):
                show('idle')

    def _requestRecordingGracefulStop(self, mode) -> bool:
        """Graceful per mode: a scan timelapse or camera timelapse ends after
        its current timepoint; a Scan-once recording ends with its scan, which
        the scan's own graceful stop lets finish. (Modes without a unit --
        frames, time, until stop -- are stopped now by the coordinator.)"""
        if mode == RecMode.ScanLapse:
            return RecordingController._finishScanLapseAfterCurrentPoint(self)
        if mode == RecMode.CameraLapse:
            request = self.__dict__.get('_seriesRequest')
            if request is not None and getattr(request, 'kind', 'scan') == 'camera':
                # A caller's camera series (the Timelapse panel's): its own
                # graceful stop, which also releases a point held at the gate.
                return self.stopSeries(request.owner)
            return RecordingController._finishCameraLapseAfterCurrentPoint(self)
        if mode == RecMode.ScanOnce:
            if self.__dict__.get('_awaitingScanSourceArm', False):
                # Armed for a scan nobody started: nothing to finish.
                return self._requestRecordingStopNow()
            return True
        return self._requestRecordingStopNow()

    def _requestRecordingStopNow(self) -> bool:
        """The recording's immediate stop: REC off, as it always was."""
        if not self._widget.isRecButtonChecked():
            return True     # already off: the recording is finalizing
        self._widget.setRecButtonChecked(False)
        return True

    def _onRecStopClicked(self):
        """The REC button clicked while recording: the common Stop. Nothing
        registered with it (it cannot be): REC off, as always."""
        try:
            request_common_stop(
                self._commChannel,
                fallback=lambda: self._widget.setRecButtonChecked(False))
        except Exception:
            self.__logger.error('Stop failed', exc_info=True)

    def _onCommonStopStateChanged(self):
        participant = self.__dict__.get('_stopParticipant')
        coordinator = stop_coordinator_of(self.__dict__.get('_commChannel'))
        show = getattr(self._widget, 'setStopState', None)
        if not callable(show):
            return
        if (participant is not None and coordinator is not None
                and participant.stopping and self._widget.isRecButtonChecked()):
            state = coordinator.state()
            if state.stage == STOP_GRACEFUL:
                self.__dict__['_commonStopShown'] = True
                show('graceful', state.buttonText())
                return
        if self.__dict__.get('_commonStopShown'):
            self.__dict__['_commonStopShown'] = False
            show('idle')

    @APIExport(runOnUIThread=True)
    def setRecModeScanOnce(self) -> None:
        """ Sets the recording mode to record a single scan. """
        self.recScanOnce()

    @APIExport(runOnUIThread=True)
    def setRecModeScanTimelapse(self, lapsesToRec: int, freqSeconds: float,
                                timelapseSingleFile: bool = False) -> None:
        """ Sets the recording mode to record a timelapse of scans. """
        self.recScanLapse()
        workflow = getattr(self._commChannel, 'recordingWorkflow', None)
        setter = getattr(workflow, 'set_scan_series_settings', None)
        if callable(setter):
            setter(
                timepoints=lapsesToRec, interval_s=freqSeconds,
                single_file=timelapseSingleFile,
            )
        else:
            self._widget.setTimelapseTime(lapsesToRec)
            self._widget.setTimelapseFreq(freqSeconds)
            self._widget.setTimelapseSingleFile(timelapseSingleFile)

    @APIExport(runOnUIThread=True)
    def getRecordingSettings(self) -> Dict[str, Any]:
        """ What the Recording widget is set to: ``mode`` (``'SpecFrames'``,
        ``'SpecTime'``, ``'ScanOnce'``, ``'ScanLapse'``, ``'UntilStop'`` or
        ``'CameraLapse'``), ``frames`` (its *Number of frames*), ``seconds``
        (its *Time to record*), ``lapses`` and ``lapseIntervalSeconds`` (a
        scan time-lapse), ``detectors`` (the names it records),
        ``fileFormat`` and ``folder``. The setRecMode functions set them. """
        widget = self._widget
        return {
            'mode': self.recMode.name,
            'frames': int(widget.getNumExpositions()),
            'seconds': float(widget.getTimeToRec()),
            'lapses': int(widget.getTimelapseTime()),
            'lapseIntervalSeconds': float(widget.getTimelapseFreq()),
            'detectors': list(self.getDetectorNamesToCapture() or []),
            'fileFormat': SaveFormat(widget.getSaveFormat()).name,
            'folder': widget.getRecFolder(),
        }

    @APIExport(runOnUIThread=True)
    def setRecModeUntilStop(self) -> None:
        """ Sets the recording mode to record until recording is manually
        stopped. """
        self.untilStop()

    @APIExport(runOnUIThread=True)
    def setDetectorToRecord(self, detectorName: Union[List[str], str, int],
                            multiDetectorSingleFile: bool = False) -> None:
        """ Sets which detectors to record. One can also pass -1 as the
        argument to record the current detector, -2 to record all detectors, or
        -4 for Auto: in a scan recording (Scan once, Scan lapse) the
        detectors the scan drives; otherwise only the detectors that are
        acquiring (holding an acquisition lease, else those ticked under
        "Acquire with", else the current detector).
        """
        if isinstance(detectorName, int):
            self._widget.setDetectorMode(detectorName)
        else:
            if isinstance(detectorName, str):
                detectorName = [detectorName]
            listNames = getattr(self._master.detectorsManager, 'getAllDeviceNames', None)
            known = set(listNames()) if callable(listNames) else None
            unknown = [] if known is None else [n for n in detectorName if n not in known]
            if unknown:
                raise ValueError(f'Unknown detector(s) {unknown}; this setup has {sorted(known)}.')
            self._widget.setDetectorMode(-3)
            self._widget.setSelectedSpecificDetectors(detectorName)
            self._widget.setMultiDetectorSingleFile(multiDetectorSingleFile)

    @APIExport(runOnUIThread=True)
    def setRecFilename(self, filename: Optional[str]) -> None:
        """ Sets the name of the file to record to. This only sets the name of
        the file, not the full path. One can also pass None as the argument to
        use a default time-based filename. """
        if filename is not None:
            self._widget.setCustomFilename(filename)
        else:
            self._widget.clearCustomFilename()

    @APIExport(runOnUIThread=True)
    def setRecFolder(self, folderPath: str) -> None:
        """ Sets the folder to save recordings into. Raises ValueError for an
        empty path. """
        if not str(folderPath or '').strip():
            raise ValueError('The recording folder must not be empty.')
        self._widget.setRecFolder(folderPath)
    
    @APIExport(runOnUIThread=True)
    def setSpecifyFileName(self, enable=True) -> None:
        """ Ticks (True) or clears *Specify file name* in the Recording
        widget: ticked, recordings are named by setRecFilename; cleared, by
        the time of day. """
        self._widget.specifyfile.setChecked(enable)
    
    @APIExport(runOnUIThread=True)
    def setRecFileFormat(self, fileFormat: str) -> None:
        """ Sets the file format recordings are saved in: 'HDF5', 'TIFF' or
        'ZARR' (any case) -- the Recording widget's "File format". Raises
        ValueError for any other name, and RuntimeError while snaps are set
        to go to the image display, which fixes the format to TIFF. """
        if not self._widget.isSaveFormatEditable():
            raise RuntimeError(
                'The recording file format is fixed to TIFF while the snap '
                'save mode sends snaps to the image display.'
            )
        if not self._widget.setSaveFormatByName(fileFormat):
            raise ValueError(
                f'Unknown recording format {fileFormat!r}; use HDF5, TIFF or ZARR.'
            )

    @APIExport(runOnUIThread=True)
    def getRecFileFormat(self) -> str:
        """ Returns the file format recordings are saved in: 'HDF5', 'TIFF'
        or 'ZARR'. """
        return SaveFormat(self._widget.getSaveFormat()).name

    @APIExport(runOnUIThread=True)
    def setSnapModeSave(self, mode="tiff") -> None:
        """ Sets the file format snaps are saved in: 'HDF5', 'TIFF' or 'ZARR'
        (any case). Raises ValueError for any other name. """
        if not self._widget.setSaveSnapFormat(mode):
            raise ValueError(
                f'Unknown snap format {mode!r}; use HDF5, TIFF or ZARR.'
            )
    
    @APIExport(runOnUIThread=True)
    def getRecFolder(self) -> str:
        """ Returns the folder recordings and snaps are saved into. """
        return self._widget.folderEdit.text()
    
    # Unified State Persistence Interface (StatefulComponentMixin)
    
    def getComponentState(self) -> dict:
        """Snapshot current recording settings for both startup and setup modes.
        
        Returns recording output settings.
        Does NOT include filename, recording status, detector/laser selections,
        or scan-series cadence. Timepoints/interval are runtime-owned by
        RecordingWorkflowService and deliberately survive scan/setup state loads.
        
        The output folder is deliberately absent: it defaults to today's date
        (options.recording.includeDateInOutputFolder), so persisting it would
        pin every later session to the day this snapshot was taken.
        
        Returns:
            {
                'saveFormat': int,
                'snapSaveMode': int,
                'recSaveMode': int,
                'recMode': str (enum name),
                'numFrames': int,
                'timeToRec': float,
                'cameraLapseFrames': int,
                'cameraLapseInterval': float,
                'timelapseSingleFile': bool,
                'scanSource': str (scan widget key, '' when unset)
            }
        """
        state = {
            'saveFormat': self._widget.getSaveFormat(),
            'snapSaveMode': self._widget.getSnapSaveMode(),
            'recSaveMode': self._widget.getRecSaveMode(),
            'recMode': self.recMode.name if hasattr(self, 'recMode') else 'UntilStop',
            'numFrames': self._widget.getNumExpositions(),
            'timeToRec': self._widget.getTimeToRec(),
            'cameraLapseFrames': self._widget.getTimelapseNumFrames(),
            'cameraLapseInterval': self._widget.getSpecTimelapseFrameTime(),
            'timelapseSingleFile': self._widget.getTimelapseSingleFile(),
            'scanSource': self._selectedScanSourceKey()
                          or self._scanSourcePreference,
        }

        return state
    
    def applyComponentState(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode
    ) -> list[str]:
        """Restore recording settings from a snapshot.
        
        IDENTICAL behavior in both STARTUP_RESTORE and SETUP_MODE_APPLY:
        - Restore save format and save mode settings
        - Restore recording mode (frames vs time)
        - Restore frame count and time values
        
        The output folder is never restored: the widget derives it from the
        options (today's date by default), and a snapshot taken yesterday
        would otherwise keep sending today's recordings to yesterday's folder.
        
        NEVER (in either mode):
        - Start recording
        - Start acquisition
        - Activate hardware
        
        Per spec Section 0 D2: settings only, never activation.
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: STARTUP_RESTORE or SETUP_MODE_APPLY (no behavioral difference)
        
        Returns:
            List of warning strings (empty if fully successful)
        """
        warnings = []
        
        saveFormat = state.get('saveFormat', SaveFormat.HDF5.value)
        try:
            self._widget.setsaveFormat(saveFormat)
        except Exception as e:
            warnings.append(f'Failed to restore save format: {e}')
        
        snapSaveMode = state.get('snapSaveMode', SaveMode.Disk.value)
        try:
            self._widget.setSnapSaveMode(snapSaveMode)
        except Exception as e:
            warnings.append(f'Failed to restore snap save mode: {e}')
        
        recSaveMode = state.get('recSaveMode', SaveMode.Disk.value)
        try:
            self._widget.setRecSaveMode(recSaveMode)
        except Exception as e:
            warnings.append(f'Failed to restore rec save mode: {e}')
        
        # 'recFolder' is ignored, including in states written by older
        # versions that still recorded it. The folder is session-scoped and is
        # created on demand when a recording starts, so neither restoring it
        # nor warning that it is missing would help anyone.
        
        numFrames = state.get('numFrames', 100)
        try:
            self._widget.numExpositionsEdit.setText(str(numFrames))
        except Exception as e:
            warnings.append(f'Failed to restore num frames: {e}')
        
        timeToRec = state.get('timeToRec', 1)
        try:
            self._widget.timeToRec.setText(str(timeToRec))
        except Exception as e:
            warnings.append(f'Failed to restore time to record: {e}')

        cameraLapseFrames = state.get('cameraLapseFrames', 5)
        try:
            self._widget.setCameraTimelapseNumFrames(cameraLapseFrames)
        except Exception as e:
            warnings.append(
                f'Failed to restore camera timelapse frame count: {e}'
            )

        cameraLapseInterval = state.get('cameraLapseInterval', 0)
        try:
            self._widget.setCameraTimelapseInterval(cameraLapseInterval)
        except Exception as e:
            warnings.append(
                f'Failed to restore camera timelapse interval: {e}'
            )

        timelapseSingleFile = state.get('timelapseSingleFile', False)
        try:
            self._widget.setTimelapseSingleFile(timelapseSingleFile)
        except Exception as e:
            warnings.append(
                f'Failed to restore timelapse file grouping: {e}'
            )
        
        # Restored before the rec mode: switching to ScanLapse repopulates the
        # chooser, which reapplies this preference to the refreshed entries.
        scanSource = state.get('scanSource', '')
        if isinstance(scanSource, str):
            self._scanSourcePreference = scanSource
        else:
            warnings.append(
                f'Ignored a non-text scan source {scanSource!r}.'
            )

        recModeName = state.get('recMode', 'UntilStop')
        try:
            if recModeName == 'SpecFrames':
                self.specFrames()
            elif recModeName == 'SpecTime':
                self.specTime()
            elif recModeName in ('SpecLapse', 'CameraLapse'):
                # SpecLapse is the saved name used by the previously disabled
                # camera-timelapse prototype.
                self.specLapse()
            elif recModeName == 'ScanOnce':
                self.recScanOnce()
            elif recModeName == 'ScanLapse':
                self.recScanLapse()
            else:
                self.untilStop()
        except Exception as e:
            warnings.append(f'Failed to restore rec mode: {e}')
        
        return warnings
    
    def describeComponentState(self, state: dict) -> list[str]:
        """Generate human-readable summary of saved recording settings.
        
        Args:
            state: Dict returned by getComponentState()
        
        Returns:
            List of formatted strings suitable for setup-mode inspector
        """
        summaries = []
        
        saveFormatVal = state.get('saveFormat')
        if saveFormatVal is not None:
            try:
                formatName = SaveFormat(saveFormatVal).name
            except (ValueError, KeyError):
                formatName = str(saveFormatVal)
            summaries.append(f'  save format: {formatName}')
        
        recMode = state.get('recMode', 'UntilStop')
        summaries.append(f'  recording mode: {recMode}')
        
        if recMode == 'SpecFrames':
            numFrames = state.get('numFrames', 'N/A')
            summaries.append(f'    frames: {numFrames}')
        elif recMode == 'SpecTime':
            timeToRec = state.get('timeToRec', 'N/A')
            summaries.append(f'    duration: {timeToRec} s')
        elif recMode in ('SpecLapse', 'CameraLapse'):
            frames = state.get('cameraLapseFrames', 5)
            interval = state.get('cameraLapseInterval', 0)
            summaries.append(f'    timepoints: {frames}')
            summaries.append(f'    interval: {interval} s')
        
        return summaries or ['  no recording settings saved']
    
    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None
    ) -> list[dict]:
        """Identify potential hazards in saved recording state.
        
        Recording settings have no hazards (they do not start recording).
        
        Args:
            state: Dict returned by getComponentState()
            applyMode: STARTUP_RESTORE or SETUP_MODE_APPLY
            context: Optional consumer-provided context (unused)
        
        Returns:
            Empty list (no hazards)
        """
        return []


_attrCategory = 'Rec'
_recModeAttr = 'Mode'
_framesAttr = 'Frames'
_timeAttr = 'Time'
_lapseTimeAttr = 'LapseTime'
_freqAttr = 'LapseFreq'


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
