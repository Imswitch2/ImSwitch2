import copy
import functools
import json
import os
import threading
import traceback

from abc import abstractmethod
from dataclasses import dataclass
from contextlib import contextmanager

from qtpy import QtCore

from imswitch.imcommon.model.errortext import describeError
from imswitch.imcommon.framework import Signal
from imswitch.imcommon.controller.basecontrollers import (
    WidgetController,
    WidgetControllerFactory,
)
from imswitch.imcontrol.model import (
    InvalidChildClassError, LaserPowerMode, ScanDesignRefusedError,
    laserPowerModeFromSetup,
)
from imswitch.imcontrol.model.scan_parameters import scan_axis_provenance
from imswitch.imcontrol.model.managers._scan_execution import (
    FINISH_ABORT, FINISH_GRACEFUL, getSharedScanExecutionCoordinator,
    ScanBusyError,
)
from imswitch.imcontrol.controller.WorkflowServices import (
    ScanRequestCompletion,
)
from imswitch.imcommon.model.state_contracts import (
    ComponentStateApplyMode, RestoreWarning, isCriticalRestoreWarning,
)
from imswitch.imcontrol.model.stop_coordinator import (
    AUTO as STOP_PARENT_AUTO, GRACEFUL as STOP_GRACEFUL,
    request_common_stop, start_refusal, stop_coordinator_of,
)
from .setup_mode_diff import describe_state_changes
from .setup_mode_bindings import bindingCaptureOptions
from . import scan_setup_groups as scanGroups
from .setup_mode_apply_refusal import ComponentStateRefusal
from imswitch.imcommon.model import APIExport, dirtools, initLogger
from imswitch.imcontrol.model.setup_patch import writeTextAtomically
from imswitch.imcommon.model.gui_diagnostics import timedStep

# ``ComponentStateApplyMode`` is re-exported above (defined in
# imcommon.model.state_contracts) so ``from ..basecontrollers import
# ComponentStateApplyMode`` imports keep working.



def _plainNumber(value):
    """``json.dumps`` default: numpy numbers and arrays in a scan's state
    are written as plain numbers and lists."""
    import numpy as np
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(f'Object of type {type(value).__name__} is not JSON serializable')


def scan_engine_of(master):
    """The scan engine a controller runs its scans on: the master's selected
    engine, or -- for a master that predates engines (test doubles) -- the
    NI-DAQ manager seen as one."""
    engine = getattr(master, 'scanEngine', None)
    if engine is not None:
        return engine
    from imswitch.imcontrol.model.managers.scan_engines.NidaqScanEngine import (
        NidaqScanEngine,
    )
    return NidaqScanEngine(nidaqManager=master.nidaqManager,
                           setupInfo=getattr(master, '_MasterController__setupInfo', None))


def same_run_signals(a, b) -> bool:
    """Whether two engines' runs are heard on the same signals: one engine,
    or a composite and its leader (a composite's signals are its leader's)."""
    return getattr(a, 'leader', a) is getattr(b, 'leader', b)


class ImConWidgetControllerFactory(WidgetControllerFactory):
    """ Factory class for creating a ImConWidgetController object. """

    def __init__(self, setupInfo, master, commChannel, moduleCommChannel):
        super().__init__(setupInfo=setupInfo, master=master, commChannel=commChannel,
                         moduleCommChannel=moduleCommChannel)


class ImConWidgetController(WidgetController):
    """ Superclass for all ImConWidgetController.
    All WidgetControllers should have access to the setup information,
    MasterController, CommunicationChannel and the linked Widget. """

    sigInvokeOnControllerThread = Signal(object)

    def __init__(self, setupInfo, commChannel, master, *args, **kwargs):
        # Protected attributes, which should only be accessed from controller and its subclasses
        self._setupInfo = setupInfo
        self._commChannel = commChannel
        self._master = master

        # Init superclass
        super().__init__(*args, **kwargs)
        queuedConnection = getattr(
            QtCore.Qt, 'ConnectionType', QtCore.Qt
        ).QueuedConnection
        try:
            self.sigInvokeOnControllerThread.connect(
                self.__invokeOnControllerThread,
                type=queuedConnection,
            )
        except TypeError:
            self.sigInvokeOnControllerThread.connect(
                self.__invokeOnControllerThread,
                queuedConnection,
            )

    def _invokeOnControllerThread(self, callback) -> None:
        """Queue ``callback`` onto this controller QObject's affinity thread."""
        self.sigInvokeOnControllerThread.emit(callback)

    def _invokeOnControllerThreadIfNeeded(self, callback) -> None:
        """Run now on the affinity thread, otherwise queue to that thread."""
        try:
            if QtCore.QThread.currentThread() is self.thread():
                callback()
                return
        except Exception:
            # Lightweight non-Qt test adapters execute synchronously.
            callback()
            return
        self._invokeOnControllerThread(callback)

    def __invokeOnControllerThread(self, callback) -> None:
        try:
            callback()
        except Exception:
            self._logger.error(
                'A controller-thread lifecycle handoff failed',
                exc_info=True,
            )


class SetupModeApplyPriority:
    """Declarative ordering bands for setup-mode application.

    Components should set ``setupModeApplyPriority`` to one of these bands
    instead of adding their component name to ``SetupModeController``. Lower
    numbers apply first; components with the same priority keep the mode file's
    component order.
    """

    DETECTOR_SETTINGS = 100
    SCAN = 200
    MULTI_SPATIAL_LIGHT_MODULATOR = 300
    SPATIAL_LIGHT_MODULATOR = 310
    MICROSCOPE_STAND = 400
    BEAM_PATH = 410
    EXCITATION = 500
    DEFAULT = 1000


@dataclass(frozen=True)
class SetupModeStateItemSpec:
    """Stable semantic setup-mode item exposed by a stateful component.

    Setup Mode core treats ``id`` as an opaque, controller-owned identifier.
    Components remain responsible for translating the identifier to/from their
    native state payload and for enforcing application safety.

    ``editor`` is optional Manager metadata.  It deliberately describes only
    simple, safe value editors (``bool``, ``int``, ``float``, ``string`` or
    ``enum``), or controller-owned validated semantic editors (e.g. ``roi``).
    Compound mappings may opt into a one-level form with ``kind: fields``,
    ``presentation: dialog`` and field descriptors (key, label, kind, optional
    limits/units/choices). A ``compound_binding`` uses the same canonical
    Fixed/Follow envelope and provides a ``fixedEditor`` fields descriptor.
    Only captured fields are editable; arbitrary state remains read-only.
    """

    id: str
    label: str
    section: str | None = None
    description: str | None = None
    editor: dict | None = None


@dataclass(frozen=True)
class SetupModeComponentApplyResult:
    """Optional explicit apply result for components with hard failures.

    Legacy components return list[str] warnings unchanged. A controller may
    instead report failed=True for a required hardware operation that could
    not be established, without relying on fragile warning-string parsing.
    The consumer still reports warnings and leaves subsequent non-dependent
    component application to the existing component ordering.
    """

    warnings: tuple[str, ...] = ()
    failed: bool = False
    failureReason: str = ''
    failures: tuple[ComponentStateRefusal, ...] = ()


class StatefulComponentMixin:
    """Mixin for controllers that provide unified component state snapshots.
    
    Supersedes both the legacy getWidgetState/setWidgetState interface and
    the SetupModeMixin interface. A single component state payload serves
    both startup persistence and named setup modes, with applyMode controlling
    which activations are allowed.
    """
    
    # Class attributes
    stateSchemaVersion: int = 1
    componentName: str | None = None
    setupModeDisplayName: str | None = None
    legacyStateNames: tuple = ()
    setupModeCategory: str = 'default'
    setupModeApplyPriority: int = SetupModeApplyPriority.DEFAULT
    setupModeHardwareCritical: bool = False
    
    def getComponentState(self) -> dict:
        """Snapshot the current component state.
        
        Returns:
            A JSON-serializable dict. The schema is component-specific but
            must remain compatible within a stateSchemaVersion.
        
        Raises:
            May raise for unrecoverable failures (e.g., required hardware
            unavailable). The registry logs and skips the component.
        """
        raise NotImplementedError
    
    def applyComponentState(
        self,
        state: dict,
        *,
        applyMode: 'ComponentStateApplyMode',
    ) -> list[str] | SetupModeComponentApplyResult:
        """Restore component state from a snapshot.
        
        Args:
            state: A dict previously returned by getComponentState().
            applyMode: Controls which actions are permitted (see spec Section 2).
        
        Returns:
            A list of warnings for recoverable issues (e.g., unavailable
            optional devices, value clamps). For a definite failed operation,
            return SetupModeComponentApplyResult(failed=True, ...), or raise.
            An empty list indicates full success.
        
        Raises:
            MUST NOT raise for recoverable schema mismatches, missing optional
            keys, or unavailable devices. Return a warning instead.
            MAY raise for catastrophic errors (e.g., corrupted state that
            cannot be parsed at all), but this should be rare.
        
        Safety:
            The component MUST enforce the apply-mode safety policy (spec Section 2).
            The consumer provides the mode; the component owns enforcement.
        """
        raise NotImplementedError
    
    def describeComponentState(self, state: dict) -> list[str]:
        """Generate a human-readable summary of a saved state.
        
        Args:
            state: A dict previously returned by getComponentState().
        
        Returns:
            A list of formatted strings suitable for display in a setup-mode
            inspector or update-preview dialog. May be multi-line; each string
            is one logical block.
        
        Examples:
            ["Laser 488nm: ON, 50.0 mW", "Laser 561nm: OFF"]
            ["Detector Camera1: ROI=(0,0,512,512), binning=2x2"]
        
        Notes:
            This replaces the component-specific raw-payload parsing currently
            in SetupModesController._summarizeSaved* methods. The consumer
            calls this instead of parsing the state dict directly.
        """
        raise NotImplementedError
    
    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: 'ComponentStateApplyMode',
        context: dict | None = None,
    ) -> list[dict]:
        """Identify potential hazards in a saved state before applying it.
        
        Args:
            state: A dict previously returned by getComponentState().
            applyMode: The mode in which the state would be applied.
            context: Optional consumer-provided context (e.g., UI thresholds,
                suppressed-warning lists). See spec Section 5.2 for schema.
        
        Returns:
            A list of hazard records (see spec Section 5.3 for schema). An empty
            list means no hazards detected.
        
        Examples:
            High-power laser: severity="warning", kind="high_laser_power"
            Missing device: severity="info", kind="device_unavailable"
        
        Notes:
            The component identifies hazards; the consumer owns the policy
            (thresholds, confirmation dialogs, suppression). This replaces
            the current SetupModesController._getHighPowerLaserEntries logic.
        """
        raise NotImplementedError

    def getSetupModeStateItems(self) -> list[SetupModeStateItemSpec]:
        """Return semantic setup-mode items supported by this component.

        Returning an empty list means the component is intentionally
        indivisible and can only be controlled as ``All settings``.  This is
        the backwards-compatible default for every existing controller.
        """
        return []

    def selectSetupModeStateItems(
        self,
        state: dict,
        *,
        selectedItems: list[str],
        previousState: dict | None = None,
    ) -> dict:
        """Project native setup-mode state onto selected semantic items.

        Components that expose granular items must override this method.  The
        returned payload remains component-native; Setup Mode core never
        edits arbitrary JSON paths.
        """
        raise NotImplementedError(
            f'{type(self).__name__} exposes no granular setup-mode state projector'
        )

    def applySetupModeState(
        self,
        state: dict,
        *,
        applyMode: 'ComponentStateApplyMode',
        selectedItems: list[str] | None = None,
    ) -> list[str]:
        """Apply setup-mode state, optionally restricted to semantic items.

        Whole-component state delegates to :meth:`applyComponentState`,
        preserving current behavior.  Components that expose granular items
        override this method to implement safe partial application.
        """
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        raise NotImplementedError(
            f'{type(self).__name__} exposes no granular setup-mode state apply'
        )

    def getSetupModeStateItemValues(self, state: dict) -> dict[str, object]:
        """Return Manager-facing values for semantic setup-mode items.

        Controllers should return only values they can represent meaningfully.
        Missing items remain visible but display as unavailable/read-only.
        """
        return {}

    def getSetupModeBindingItems(self, state: dict):
        """Opt in to shared effective-value comparison for this component.

        Return a mapping of semantic item IDs to BindingItem (including saved
        bindings whose references/readback are unavailable), or None to retain
        legacy behavior. The mapping may be empty for a scope with only plain
        settings. getSetupModeExpectedItemValues must expose the remaining
        saved semantic controls; bindings override the values for their IDs. Adapters resolve in
        the context of this saved state, not an unrelated mode's configuration.
        """
        return None

    def getSetupModeExpectedItemValues(self, state: dict):
        """Plain comparison controls; default to the Manager projection.

        A binding-enabled component may omit metadata that it does not apply,
        or expose additional applied settings not available as granular items.
        BindingItems take precedence over this projection.
        """
        return self.getSetupModeStateItemValues(state)

    def getSetupModeObservedItemValues(self, rawState: dict):
        """Observed semantic values, never a prepared/captured Setup Mode.

        Binding-enabled components must override this if raw state needs
        special projection or hardware availability checks. Omit unreadable
        items (including when a runtime value is not certified by hardware).
        """
        return self.getSetupModeStateItemValues(rawState)

    def patchSetupModeStateItemValues(
        self, state: dict, values: dict[str, object]
    ) -> dict:
        """Patch saved semantic item values without touching live hardware.

        The default rejects direct editing.  Controllers opt in only for
        values whose validation and native-state mapping are well defined.
        """
        raise NotImplementedError(
            f'{type(self).__name__} does not support direct setup-mode value editing'
        )

    def getSetupModeCaptureOptions(self, previousState: dict | None = None):
        """Return optional component-specific setup-mode capture metadata.

        Item descriptors explicitly opting into bindings use a shared schema.
        Grouped components such as Laser may provide additional capture options.
        """
        items = self.getSetupModeStateItems()
        if not any((item.editor or {}).get('binding') for item in items):
            return None
        previous = self.getSetupModeBindingItems(previousState) if previousState else None
        return bindingCaptureOptions(items, previous)

    def prepareSetupModeState(
        self,
        fullState: dict,
        *,
        captureOptions: dict | None = None,
        previousState: dict | None = None,
    ) -> dict:
        """Convert canonical runtime state into setup-mode state.

        Startup persistence continues to use :meth:`getComponentState` directly.
        This hook exists only for named setup modes so component-specific capture
        semantics do not leak into generic runtime persistence.
        """
        return fullState

    def getSetupModeUpdateCaptureOptions(self, previousState: dict | None = None):
        """Return component-owned capture options for the Update workflow.

        By default Update uses the same options as Save. Components whose
        capture semantics depend on the *current* configuration (notably Laser)
        can override this without teaching the generic setup-mode layer about
        their state schema.
        """
        return self.getSetupModeCaptureOptions(previousState)

    def describeSetupModeUpdate(
        self, oldState: dict | None, candidateState: dict | None
    ) -> dict:
        """Return an ordered, optionally-sectioned Update preview.

        The default contract is deliberately flat. Components may override it
        to expose meaningful subsections while the setup-mode controller stays
        schema-agnostic.
        """
        oldLines = list(self.describeComponentState(oldState or {})) if oldState else []
        newLines = (
            list(self.describeComponentState(candidateState or {}))
            if candidateState is not None else []
        )

        removed = [line for line in oldLines if line not in newLines]
        added = [line for line in newLines if line not in oldLines]
        lines = [*(f"- {line}" for line in removed), *(f"+ {line}" for line in added)]
        if oldState != candidateState and not lines:
            # Some controllers summarize only the main user-facing settings;
            # do not hide real changes in other saved fields.
            lines = describe_state_changes(oldState, candidateState)
        return {
            'changed': oldState != candidateState,
            'lines': lines,
            'sections': [],
            'notice': None,
        }

    def mergeSetupModeState(
        self,
        oldState: dict | None,
        candidateState: dict,
        *,
        selectedParts=None,
    ) -> dict:
        """Merge an Update candidate with an existing saved payload.

        Generic setup-mode components are indivisible: selecting the component
        replaces it with the candidate. Components with meaningful partial
        state may override this hook.
        """
        return candidateState


class LiveUpdatedController(ImConWidgetController):
    """ Superclass for those controllers that will update the widgets with an
    upcoming frame from the camera.  Should be either active or not, and have
    an update function. """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.active = False

    def update(self, detectorName, im, init, isCurrentDetector):
        raise NotImplementedError


class ScanLifecycleMixin:
    """ Announces this controller as the CommunicationChannel's active scan
    source whenever its isRunning flag flips.

    Every scan controller signals its scan lifecycle by setting
    ``self.isRunning`` (True in runScanAdvanced, False in scanDone /
    scanFailed / error handlers). This mixin turns that flag into a property
    so each assignment also announces or withdraws the controller as the
    channel's active scan source — the single authority consumers such as
    BeadRec use to resolve "which controller is running this scan". Using the
    existing flag as the chokepoint means no call site, present or future,
    can be forgotten.

    Requirements on the inheriting controller: it must be an
    ImConWidgetController (so ``self._commChannel`` is set before the first
    isRunning assignment) and must keep maintaining ``isRunning`` around its
    scan lifecycle. The adoption-audit unit test in
    imswitch/imcontrol/_test/unit/test_scan_lifecycle.py enforces that every
    scan controller inherits this mixin. See docs/scan-lifecycle.rst.
    """

    # Class-level default so the getter works before __init__ assigns it
    _isRunningFlag = False
    #: Why the last scan start request was refused (None when it was not).
    _lastScanStartRejection = None

    def _laserScanPreparationError(self):
        """Return a safety-critical laser preparation error, if published.

        LaserController owns the actual preparation.  Scan controllers only
        enforce its veto at the final synchronous pre-arm boundary.
        """
        workflow = getattr(self._commChannel, 'scanWorkflow', None)
        getter = getattr(workflow, 'laser_scan_preparation_error', None)
        return getter() if callable(getter) else None

    def _raiseIfLaserScanPreparationFailed(self):
        error = self._laserScanPreparationError()
        if error:
            raise RuntimeError(
                f'Laser preparation failed; scan will not start: {error}'
            )

    def _recordScanStartRejection(self, reason):
        """ Make a refused start observable (plan A-05).

        Every scan-controller family used to refuse duplicate/busy starts
        with a log line only, so an API caller waiting for ``scanEnded``
        waited forever. The reason is recorded for the API entry point and
        published on ``sigScanRequestRejected``; no other lifecycle signal
        is emitted for a refusal, on purpose (a running scan must not be
        ended on behalf of a request that never started). """
        self._lastScanStartRejection = str(reason)
        channel = self.__dict__.get('_commChannel')  # safe on uninitialised QObject shells
        signal = getattr(channel, 'sigScanRequestRejected', None)
        if signal is None:
            return
        # Emitted directly, not through emitScanSignal: some families gate
        # lifecycle emissions on widget state (continuous-laser mode), and a
        # refusal must be observable unconditionally.
        try:
            signal.emit(self._lastScanStartRejection)
        except Exception:
            self._logger.error('A scan-rejection listener failed', exc_info=True)

    @property
    def isRunning(self) -> bool:
        return self._isRunningFlag

    @isRunning.setter
    def isRunning(self, value: bool) -> None:
        self._isRunningFlag = bool(value)
        # A run starting or ending ends any stop that was in flight for the
        # run before it (the panel's Stop is held off only while one is).
        self.__dict__['_stopInFlight'] = False
        if self._isRunningFlag:
            self._commChannel.setActiveScanSource(self)
        else:
            self._commChannel.clearActiveScanSource(self)


    def _resolveScanActuators(self):
        """Positioners this run will drive, or None when that is not knowable.

        Both sets count. ``_positionersScan`` are the axes the waveform sweeps;
        ``target_device`` additionally covers scanners that are merely parked
        at their centre position before arming, which is still a hardware move
        on that actuator.

        Returning None rather than an empty list matters: a consumer yielding
        hardware to the scan must read that as "unknown" and stay yielded,
        never as "the scan drives nothing".

        KNOWN LIMITATION. Only controllers that populate
        ``_analogParameterDict['target_device']`` are understood, which among
        the TriggerScope family is the raster controller alone; the pLS-RESOLFT,
        LSXYR, galvo-detection and multicolor controllers keep their geometry
        elsewhere and so resolve to None. Those scans are therefore treated as
        conflicting and the focus lock suspends and reacquires around every one
        of them -- safe, but pessimistic. Override this in a controller that
        knows its own positioners to get the precise answer; deliberately not
        guessed at here, since reporting "no conflict" wrongly is the one
        failure this whole mechanism exists to prevent.
        """
        analogParameterDict = getattr(self, '_analogParameterDict', None) or {}
        scannedPositioners = getattr(self, '_positionersScan', None) or []
        targetDevices = analogParameterDict.get('target_device') or []
        if not targetDevices and not scannedPositioners:
            return None

        actuators = set()
        for name in list(scannedPositioners) + list(targetDevices):
            if name and str(name) != 'None':
                actuators.add(str(name))
        return sorted(actuators)

    def _publishScanActuators(self):
        """Announce the positioners this run owns, before it writes to them.

        A failure to resolve must not block the scan: the scan does not depend
        on this publication, only its consumers do. Staying silent leaves them
        on their safe default.
        """
        try:
            actuators = self._resolveScanActuators()
        except Exception:
            self._logger.error(
                'Could not resolve the scan actuator list; consumers that '
                f'yield hardware to the scan are not being notified:\n'
                f'{traceback.format_exc()}'
            )
            return
        if actuators is None:
            return
        try:
            self.emitScanSignal(
                self._commChannel.sigScanActuatorsResolved, actuators
            )
        except Exception:
            self._logger.error(
                'A scan-actuator listener failed', exc_info=True
            )


def scan_state_restore_busy(controller):
    """An acquisition can retain ownership while no iteration is running."""
    state = controller.__dict__
    return bool(controller.isRunning or state.get('_scanRunToken') is not None
                or state.get('_triggerScopeRunToken') is not None
                or state.get('_repeatPending', False)
                or state.get('awaitingPipeline', False))


def legacy_scan_state_refusal(state):
    """Whole-only panels must not reinterpret a partial or richer snapshot."""
    if not isinstance(state, dict):
        return ComponentStateRefusal('Saved scan state is not a dictionary.')
    if scanGroups.MARKER in state:
        return ComponentStateRefusal('This scan panel supports All settings only; scan state was not applied.')
    required = state.get('requiredFeatures', {})
    if not isinstance(required, dict) or required:
        return ComponentStateRefusal('This scan panel cannot restore additional required features; scan state was not applied.')
    return None


class SuperScanController(StatefulComponentMixin, ScanLifecycleMixin, ImConWidgetController):
    componentName = 'Scan'
    supportsExactScanRequestCompletion = True
    stateSchemaVersion = 1
    legacyStateNames = ('ScanController', 'ScanControllerAdvanced', 'ScanControllerMoNaLISA', 'ScanControllerPointScan')
    setupModeCategory = 'scan'
    setupModeApplyPriority = SetupModeApplyPriority.SCAN
    # Saved-state features this controller can run beyond the common scan
    # dicts; see _unsupportedStateFeatureRefusal.
    supportedStateFeatures = frozenset()
    #: Which lifecycle signal BeadRec may take as "every frame from here on
    #: belongs to this scan". NI-DAQ scans emit ``sigScanBuilt`` after the
    #: detectors are leased and before the first output sample; their
    #: ``sigScanStarted`` follows the task starts, by when the first frame can
    #: already be in the camera.
    beadRecBoundary = 'built'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Make non-overwritable functions
        self.isValidScanController = self.__isValidScanController
        self.isValidChild = self.isValidScanController

        self._logger = initLogger(self)

        self.settingAttr = False
        self.settingParameters = False

        self._analogParameterDict = {}
        self._digitalParameterDict = {}
        self._positionersScan = []
        self.signalDict = None
        self.scanInfoDict = None
        self.isRunning = False
        self.doingNonFinalPartOfSequence = False
        # True between a repeat-scan frame finishing and the next frame arming.
        # See _armRepeatScan for why the re-arm is deferred.
        self._repeatPending = False
        # Run-level ownership deliberately outlives each NI-DAQ iteration. It
        # spans repeat gaps and non-final sequence parts
        # and is released exactly once with sigScanEnded.
        self._scanRunToken = None
        self._scanRunStartingPublished = False
        self._scanStopRequested = False
        # True from the moment a Stop is handed to the engine until the run's
        # end arrives (scanDone / scanFailed): the stop works on devices, so
        # it takes as long as they take, and Stop and Start are held off for
        # that time instead of re-entering a half-stopped run.
        self._stopInFlight = False
        self._scanRunFailed = False
        self._scanClosing = False
        # Per-broadcast acknowledgement state. Recording uses this synchronous
        # result to distinguish a scan that reserved/armed from a legacy signal
        # that was emitted but refused by every controller.
        self._externalScanRequestInProgress = False
        self._externalScanRequestAccepted = False
        self._externalScanRequestFailed = False
        self._externalScanRequestFailureMessage = ''
        self._externalScanRequestRunToken = None
        self._externalScanRequestCompletion = None
        self._pendingExternalScanRequestCompletions = []
        self._scanCompletionPublishing = False
        # Terminal ownership is claimed atomically before local run identity is
        # cleared. Close, failure and completion paths can otherwise race,
        # capture the same token, and publish the same run-level end twice.
        self._scanRunTerminalLock = threading.RLock()
        # True means "nothing to park". Only _armScanIteration clears it, so a
        # run that fails in getParameters or signal construction -- and never
        # drove a waveform -- does not have its terminal issue a hardware move,
        # possibly from a half-rebuilt parameter dict.
        self._scanPositionersRestored = True

        self.positioners = {
            pName: pManager for pName, pManager in self._setupInfo.positioners.items()
            if pManager.forScanning
        }
        self.TTLDevices = self._setupInfo.getTTLDevices()

        self.scanDir = os.path.join(dirtools.UserFileDirs.Root, 'imcontrol_scans')
        os.makedirs(self.scanDir, exist_ok=True)

        # All NI-DAQ entry points share one global iteration owner. Ownership is
        # recorded on the token, so the broadcast completion signals are acted
        # on only by the controller that armed the scan.
        self._scanCoordinator = getSharedScanExecutionCoordinator(
            self._master.detectorsManager,
            self._master.nidaqManager,
            logger=self._logger,
            scheduleTimeout=lambda delayS, callback: QtCore.QTimer.singleShot(
                int(delayS * 1000), callback
            ),
        )

        # The engine that runs this controller's scans. On the NI-DAQ its
        # signals are the NI-DAQ manager's own, so nothing about when or how
        # often they arrive changes.
        self._scanEngine = None
        self._bindScanEngine(scan_engine_of(self._master))

        # Connect CommunicationChannel signals
        self._commChannel.sigRunScan.connect(self.runScanExternal)
        self._commChannel.sigAbortScan.connect(self.abortScan)
        self._commChannel.sharedAttrs.sigAttributeSet.connect(self.attrChanged)
        self._commChannel.sigToggleBlockScanWidget.connect(lambda block: self.toggleBlockWidget(block))
        self._commChannel.sigSetAxisCenters.connect(lambda devices, centers: self.setCenterParameters(devices, centers))

        # Connect ScanWidget signals
        self._widget.sigSaveScanClicked.connect(self.saveScan)
        self._widget.sigLoadScanClicked.connect(self.loadScan)
        self._widget.sigRunScanClicked.connect(self.runScan)
        stopClicked = getattr(self._widget, 'sigStopClicked', None)
        if stopClicked is not None:
            stopClicked.connect(self._onPanelStopClicked)
        stopStateChanged = getattr(self._commChannel, 'sigStopStateChanged', None)
        if stopStateChanged is not None:
            stopStateChanged.connect(self._onCommonStopStateChanged)
        self._widget.sigSeqTimeParChanged.connect(self.updateScanTTLAttrs)
        self._widget.sigStageParChanged.connect(self.updatePixels)
        self._widget.sigStageParChanged.connect(self.updateScanStageAttrs)
        self._widget.sigSignalParChanged.connect(self.updateScanTTLAttrs)

        # warning suppresion per-session
        self._suppressUnreferencedScanWarning = False

    @property
    def parameterDict(self):
        return None

    def __isValidScanController(self):
        if self.parameterDict is None:
            raise InvalidChildClassError('ScanController needs to return a valid parameterDict')
        else:
            return True
    
    def runScanExternal(self, recalculateSignals, isNonFinalPartOfSequence):
        """ Run scan from external non-scan-widget trigger. """
        requestCompletion = ScanRequestCompletion(self)
        self._lastScanStartRejection = None
        self._externalScanRequestInProgress = True
        self._externalScanRequestAccepted = False
        self._externalScanRequestFailed = False
        self._externalScanRequestFailureMessage = ''
        self._externalScanRequestRunToken = None
        self._externalScanRequestCompletion = requestCompletion
        try:
            refusalMessage = SuperScanController._externalScanStartRefusal(
                self
            )
            if refusalMessage:
                self._externalScanRequestFailureMessage = refusalMessage
                return
            self._widget.setScanMode()
            self._widget.setRepeatEnabled(False)
            # Its own run, though its caller emitted the starting signal: the
            # detectors start a blank image (ScanControllerAdvanced
            # ._stampRunOnGeometry), not the last scan's.
            self.__dict__['_geometryNewRun'] = True
            self.runScanAdvanced(
                recalculateSignals=recalculateSignals,
                isNonFinalPartOfSequence=isNonFinalPartOfSequence,
                sigScanStartingEmitted=True,
            )
        except Exception as error:
            self._externalScanRequestFailed = True
            self._externalScanRequestFailureMessage = str(error)
            coordinator = getattr(self, '_scanCoordinator', None)
            if coordinator is not None:
                ownedRun = coordinator.runForOwner(self)
                activeIteration = coordinator.tokenForOwner(self)
                if ownedRun is not None and activeIteration is None:
                    # A continuation can fail in setScanMode/setRepeatEnabled
                    # before _beginScanRun binds this request. Its earlier
                    # non-final part still owns one published lifecycle, so
                    # terminalize that idle retained run instead of leaking it.
                    try:
                        self.scanFailed()
                    except Exception:
                        self._logger.error(
                            'Failed to terminalize an idle scan continuation',
                            exc_info=True,
                        )
                        self._finishScanRun()
            raise
        finally:
            # Acceptance means this request obtained an exact run identity, not
            # that arming later completed successfully.  A controller can bind
            # the request and then fail while its detector-finish barrier is
            # still draining.  Reporting that case as an unowned rejection
            # would let the caller synthesize an early terminal and would
            # resolve the exact completion before the run is really released.
            accepted = (
                self._externalScanRequestAccepted
                and requestCompletion.runToken is not None
            )
            message = self._externalScanRequestFailureMessage
            if not accepted and not message:
                # A refusal recorded by _beginScanRun (busy, duplicate, a
                # refused scan design) says why better than the fallback.
                message = (
                    getattr(self, '_lastScanStartRejection', None)
                    or 'Scan controller refused the request or failed to arm.'
                )
            reportResult = getattr(
                self._commChannel.scanWorkflow,
                'report_scan_request_result',
                None,
            )
            try:
                if callable(reportResult):
                    reportResult(
                        self,
                        accepted,
                        message,
                        getattr(
                            self, '_externalScanRequestRunToken', None
                        )
                        if accepted else None,
                        requestCompletion if accepted else None,
                    )
            finally:
                if not accepted:
                    runToken = requestCompletion.runToken
                    if runToken is not None:
                        requestCompletion.resolve(
                            runToken,
                            False,
                            message,
                        )
                    pending = self.__dict__.setdefault(
                        '_pendingExternalScanRequestCompletions', []
                    )
                    if requestCompletion in pending:
                        pending.remove(requestCompletion)
                self._externalScanRequestInProgress = False
                self._externalScanRequestRunToken = None
                self._externalScanRequestCompletion = None

    def _externalScanStartRefusal(self) -> str:
        """Return a side-effect-free refusal reason, or ``''`` if safe to arm.

        External requests configure widget scan/repeat state before concrete
        controllers enter ``_beginScanRun``. Ownership therefore has to be
        preflighted here; otherwise a duplicate request can disable Repeat on
        the acquisition it is about to reject. A same-owner run with no active
        iteration is the intentional non-final/repeat-gap continuation.
        """
        if bool(getattr(self, '_scanCompletionPublishing', False)):
            return (
                'The previous scan completion is still being published.'
            )
        if bool(getattr(self, 'isRunning', False)):
            return 'This scan controller already has an active iteration.'

        coordinator = getattr(self, '_scanCoordinator', None)
        if coordinator is None:
            return self._unreferencedScanStartRefusal()
        try:
            activeIteration = getattr(coordinator, 'activeToken')
        except Exception:
            tokenForOwner = getattr(coordinator, 'tokenForOwner', None)
            try:
                activeIteration = (
                    tokenForOwner(self)
                    if callable(tokenForOwner) else None
                )
            except Exception:
                return 'Unable to verify current scan-iteration ownership.'
        if activeIteration is not None:
            return 'A scan iteration is already active or still finishing.'

        try:
            activeRun = getattr(coordinator, 'activeRunToken')
        except Exception:
            runForOwner = getattr(coordinator, 'runForOwner', None)
            try:
                activeRun = (
                    runForOwner(self)
                    if callable(runForOwner) else None
                )
            except Exception:
                return 'Unable to verify current scan-run ownership.'
        if activeRun is None:
            return self._unreferencedScanStartRefusal()

        localToken = getattr(self, '_scanRunToken', None)
        if activeRun is not localToken:
            return 'Another or mismatched scan run is already reserved.'
        if (
            bool(getattr(self, '_repeatPending', False))
            or bool(getattr(self, 'awaitingPipeline', False))
        ):
            return 'The current scan run already has an internal continuation.'
        for completion in tuple(getattr(
            self, '_pendingExternalScanRequestCompletions', ()
        ) or ()):
            if getattr(completion, 'runToken', None) is not activeRun:
                continue
            wait = getattr(completion, 'wait', None)
            try:
                unresolved = not callable(wait) or not wait(timeout=0)
            except Exception:
                unresolved = True
            if unresolved:
                return (
                    'The current scan run already has an unresolved external '
                    'request.'
                )
        if (
            bool(getattr(self, '_scanRunFailed', False))
            or bool(getattr(self, '_scanStopRequested', False))
            or bool(getattr(activeRun, 'releaseRequested', False))
        ):
            return 'The current scan run is failed, stopped, or releasing.'
        return self._unreferencedScanStartRefusal()

    def _detachExternalScanRequestCompletions(self, runToken):
        """Remove and return the requests pending for this exact run.

        Detaching before a compatibility signal is emitted prevents a
        re-entrant continuation from being swept into the previous part's
        completion merely because both parts intentionally share a run token.
        """
        if runToken is None:
            return ()
        pending = self.__dict__.setdefault(
            '_pendingExternalScanRequestCompletions', []
        )
        matched = tuple(
            completion for completion in pending
            if completion.runToken is runToken
        )
        if matched:
            pending[:] = [
                completion for completion in pending
                if completion not in matched
            ]
        return matched

    def _completeExternalScanRequest(
        self, runToken, *, successful: bool, message: str = '',
        completions=None, stopped: bool = False,
    ) -> bool:
        """Resolve request terminals detached for this exact scan part.
        ``stopped``: it was stopped on request (ScanRequestCompletion)."""
        if runToken is None:
            return False
        if completions is None:
            completions = self._detachExternalScanRequestCompletions(
                runToken
            )
        resolved = False
        for completion in tuple(completions):
            if (completion.resolve(runToken, successful, message, stopped=True)
                    if stopped else completion.resolve(runToken, successful, message)):
                resolved = True
        return resolved

    def _requeueExternalScanRequestCompletions(
        self, runToken, completions
    ) -> None:
        """Restore unresolved terminals after an unproven run release.

        Final success/failure callbacks are detached before compatibility
        signals are emitted to make signal re-entry identity-safe. If the
        coordinator then cannot prove release, those terminals must be put back
        so a later abort/close retry can resolve them after the real barrier.
        """
        if runToken is None:
            return
        pending = self.__dict__.setdefault(
            '_pendingExternalScanRequestCompletions', []
        )
        for completion in tuple(completions):
            if getattr(completion, 'runToken', None) is not runToken:
                continue
            wait = getattr(completion, 'wait', None)
            if callable(wait) and wait(timeout=0):
                continue
            if completion not in pending:
                pending.append(completion)

    def _publishScanDone(self, *, isFinalPart: bool) -> None:
        """Publish success for this controller's exact external request."""
        runToken = getattr(self, '_scanRunToken', None)
        completions = self._detachExternalScanRequestCompletions(runToken)
        self._scanCompletionPublishing = True
        signalError = None
        try:
            with timedStep('scan end', 'sigScanDone to its listeners', self._logger):
                self.emitScanSignal(self._commChannel.sigScanDone)
        except Exception as error:
            signalError = error
            self._logger.error(
                'A scan-completion listener failed',
                exc_info=True,
            )
        finally:
            completionLock = threading.Lock()
            completionPublished = False

            def completeRequest(finishError=None):
                nonlocal completionPublished
                with completionLock:
                    if completionPublished:
                        return
                    completionPublished = True
                if (
                    finishError is not None
                    and not SuperScanController._scanRunReleaseProven(
                        self, runToken
                    )
                ):
                    # A held reservation whose finalization failed is not an
                    # exact terminal yet. Keep the request attached to this
                    # identity so abort/timeout/close can retry finalization;
                    # waking it now would only make its next start hit Busy.
                    self._scanRunFailed = True
                    if not getattr(
                        self, '_externalScanRequestFailureMessage', ''
                    ):
                        self._externalScanRequestFailureMessage = (
                            'Failed to finalize the scan-run lifecycle.'
                        )
                    self._requeueExternalScanRequestCompletions(
                        runToken, completions
                    )
                    self._scanCompletionPublishing = False
                    return
                aborted = bool(
                    getattr(self, '_scanStopRequested', False)
                )
                failed = bool(getattr(self, '_scanRunFailed', False))
                terminalError = signalError or finishError
                # Clear the re-entry gate before waking completion waiters or
                # invoking callbacks. A worker can otherwise wake, dispatch the
                # next scan on the UI thread, and be spuriously refused while
                # this terminal is already physically complete.
                self._scanCompletionPublishing = False
                self._completeExternalScanRequest(
                    runToken,
                    successful=(
                        not aborted
                        and not failed
                        and terminalError is None
                    ),
                    stopped=aborted and not failed,
                    message=(
                        'Scan was stopped.'
                        if aborted else
                        (
                            getattr(
                                self,
                                '_externalScanRequestFailureMessage',
                                '',
                            )
                            or 'Scan failed before successful completion.'
                        )
                        if failed else
                        'A scan-completion listener failed.'
                        if signalError is not None else
                        'Failed to finalize the scan-run lifecycle.'
                        if finishError is not None else ''
                    ),
                    completions=completions,
                )

            mustFinalizeRun = (
                isFinalPart
                or signalError is not None
                or bool(getattr(self, '_scanStopRequested', False))
                or bool(getattr(self, '_scanRunFailed', False))
            )
            if mustFinalizeRun:
                try:
                    # The exact request terminal belongs after the run release
                    # callback.  releaseRun may defer that callback until every
                    # detector has acknowledged its final-frame barrier.
                    self._finishScanRun(
                        onReleased=completeRequest,
                        expectedRunToken=runToken,
                    )
                except Exception:
                    self._logger.error(
                        'Failed to finalize the scan-run lifecycle',
                        exc_info=True,
                    )
                    # Make one failure-path retry while retaining the outer
                    # publication gate and the captured run identity. If the
                    # coordinator still cannot prove release, scanFailed
                    # restores the exact terminal for an abort/close retry.
                    self.scanFailed(
                        _terminalRunToken=runToken,
                        _terminalCompletions=completions,
                        _forceFinalizeDuringPublication=True,
                    )
            else:
                # A non-final sequence part deliberately retains the run-level
                # reservation. Its exact part terminal is nevertheless ready
                # once sigScanDone publication has returned.
                completeRequest()
    
    def _unreferencedScanStartRefusal(self) -> str:
        """Return a non-interactive refusal for unreferenced scan axes."""
        if self._suppressUnreferencedScanWarning:
            return ''

        unreferenced = self._getUnreferencedScanAxes()
        if not unreferenced:
            return ''

        axesText = ', '.join(
            f'{positionerName} ({axis})'
            for positionerName, axis in unreferenced
        )
        return (
            'This scan uses unreferenced open-loop positioners: '
            f'{axesText}. Reference them before starting an external scan.'
        )

    def _confirmUnreferencedScanIfNeeded(self) -> bool:
        """Ask the user before scanning with unreferenced open-loop axes."""
        if self._suppressUnreferencedScanWarning:
            return True

        unreferenced = self._getUnreferencedScanAxes()
        if not unreferenced:
            return True

        proceed, suppressWarning = self._widget.confirmUnreferencedScan(
            unreferenced
        )
        if proceed and suppressWarning:
            self._suppressUnreferencedScanWarning = True
        return proceed
    
    def _getUnreferencedScanAxes(self):
        unreferenced = []
        for positionerName in self.positioners:
            manager = _positionerNamed(self._master, positionerName)
            if not manager.isReferenceActionable:
                continue
            
            positionerInfo = self._setupInfo.positioners[positionerName]
            axes = list(getattr(positionerInfo, 'axes', None)or manager.axes)
            
            for axis in axes:
                if not manager.isAxisReferenced(axis):
                    unreferenced.append((positionerName, axis))
        
        return unreferenced
    
    @abstractmethod
    def setParameters(self):
        """ Set scan parameters from analog and digital parameter dictionaries. """
        pass

    @abstractmethod
    def getParameters(self):
        """ Get scan parameters from widget GUI fields. """
        pass

    @abstractmethod
    def updatePixels(self):
        """ Update number of pixels field in GUI. """
        pass

    @abstractmethod
    def emitScanSignal(self, signal, *args):
        """ Emit general scan signal. """
        pass

    @abstractmethod
    def runScanAdvanced(self, *, recalculateSignals=True, isNonFinalPartOfSequence=False,
                        sigScanStartingEmitted):
        """ Run a scan with the set scanning parameters. """
        pass

    @abstractmethod
    def scanDone(self):
        """ Called when scan is done, clean up and toggle GUI. """
        pass

    @APIExport(runOnUIThread=True)
    def saveScanParamsToFile(self, filePath: str) -> None:
        """ Saves the set scanning parameters to the specified file. Raises
        OSError when the file cannot be written and TypeError when the
        parameters cannot be; an existing file is then left as it was. """
        if not filePath.endswith('.json'):
            filePath += '.json'
        state = self.getComponentState()
        # The text first, then one replace: a failure must not leave the
        # file (a script's backup of the scan, say) emptied.
        text = json.dumps(state, indent=2, default=_plainNumber)
        writeTextAtomically(filePath, text)
        self._logger.info(f'Scan parameters saved to {filePath}')

    @APIExport(runOnUIThread=True)
    def loadScanParamsFromFile(self, filePath: str) -> None:
        """ Loads scanning parameters from the specified file. Raises
        OSError when the file cannot be read, and ValueError when it is not
        a scan file or does not fit the setup (a device the setup lacks,
        say), naming what could not be applied. Notes on a scan that was
        applied (shown on another page, say) are only logged. """
        payload = self._read_scan_file(filePath)
        if payload is None:
            return
        warnings = self.applyComponentState(payload, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY)
        for warning in warnings:
            if not isCriticalRestoreWarning(warning):
                self._logger.warning(warning)
        problems = [str(w) for w in warnings if isCriticalRestoreWarning(w)]
        if problems:
            raise ValueError(f'Scan file {filePath}: ' + '; '.join(problems))

    @APIExport(runOnUIThread=True)
    def getScanParameters(self) -> dict:
        """ Returns the scan the Scan widget holds as a dict, the same
        content saveScanParamsToFile writes: ``analogParameterDict`` (the
        scanned devices with ``axis_length``, ``axis_step_size`` and
        ``axis_centerpos`` per device, in µm, and ``sequence_time`` in s),
        ``digitalParameterDict`` (the pulsed devices with ``TTL_start`` and
        ``TTL_end`` in s) and ``positionersScan``. Edit it and give it back
        with setScanParameters. """
        return self.getComponentState()

    @APIExport(runOnUIThread=True)
    def setScanParameters(self, parameters: dict) -> None:
        """ Puts a dict from getScanParameters, edited or not, into the Scan
        widget, as loadScanParamsFromFile does with a file. Raises
        ValueError, naming what could not be applied, when the dict does
        not fit the setup (a device the setup lacks, say). """
        warnings = self.applyComponentState(
            parameters, applyMode=ComponentStateApplyMode.SETUP_MODE_APPLY
        )
        if warnings:
            raise ValueError('; '.join(str(w) for w in warnings))

    def _read_scan_file(self, filePath: str):
        """Read a scan file, returning a component state dict. Raises
        OSError when it cannot be read, ValueError when it is not JSON."""
        with open(filePath, 'r', encoding='utf-8') as f:
            text = f.read()
        try:
            return json.loads(text)
        except ValueError as e:
            raise ValueError(f'Scan file {filePath} is not a scan parameter file: {e}') from e

    @staticmethod
    def _countRisingEdges(ttl):
        count = 0
        previous = 0
        for value in ttl:
            current = 1 if value else 0
            if current == 1 and previous == 0:
                count += 1
            previous = current
        return count

    def getNumCamTTL(self):
        numCamTTL = {}
        ttlSignals = self._master.scanManager.getTTLCycleSignalsDict(
            self._digitalParameterDict
        )
        for detector in self._setupInfo.detectors.keys():
            ttl = ttlSignals.get(detector, None)
            if ttl is not None:
                numCamTTL[detector] = self._countRisingEdges(ttl)
        return numCamTTL

    def getNumScanPositions(self):
        """ Returns the number of scan positions for the configured scan. """
        with self._positionSnapshotForScanDesign():
            _, positions, scanInfoDict = self._master.scanManager.getScanSignalsDict(
                self._analogParameterDict
            )
        # a recording asks before it starts: its file gets the played dwell
        self._publishRealizedDwell(scanInfoDict)
        numPositions = functools.reduce(lambda x, y: x * y, positions)
        return numPositions

    def _publishRealizedDwell(self, scanInfoDict):
        """The dwell the scan plays -- whole samples of the waveform clock
        (scan timing plan, rule 4) -- as ``ScanStage:dwell_time``, beside the
        dwell asked for (``ScanStage:sequence_time``): a file says what its
        pixels integrated, 20 µs where 15 µs was typed on a 10 µs clock."""
        try:
            dwell = scanInfoDict.get('dwell_time') if scanInfoDict is not None else None
        except AttributeError:
            dwell = None
        if dwell is not None:
            self.setSharedAttr(_attrCategoryStage, 'dwell_time', float(dwell))

    def saveScan(self):
        """ Save scan parameters template. """
        from imswitch.imcontrol.view import guitools

        fileName = guitools.askForFilePath(
            self._widget, 'Save scan', self.scanDir,
            nameFilter='Scan parameters (*.json)', isSaving=True
        )
        if not fileName:
            return
        try:
            self.saveScanParamsToFile(fileName)
        except (OSError, TypeError, ValueError) as e:
            self._logger.error(f'Scan parameters not saved: {e}')
            guitools.showWarning(self._widget, 'Scan not saved', describeError(e, 'Scan not saved'))

    def loadScan(self):
        """ Load scan parameters template. """
        from imswitch.imcontrol.view import guitools

        fileName = guitools.askForFilePath(
            self._widget, 'Load scan', self.scanDir,
            nameFilter='Scan parameters (*.json)'
        )
        if not fileName:
            return
        try:
            self.loadScanParamsFromFile(fileName)
        except (OSError, ValueError) as e:
            self._logger.error(f'Scan parameters not loaded: {e}')
            guitools.showWarning(self._widget, 'Scan not loaded', describeError(e, 'Scan not loaded'))

    def finishScanRunAfterCurrent(self, untickRepeat=True):
        """Gracefully make the current scan part the final part of its run.

        This is deliberately different from :meth:`abortScan`: an active
        NI-DAQ iteration is not marked aborted and completes normally. If the
        run is retained between sequence parts, its run-level reservation is
        released immediately without publishing a synthetic extra scan-done
        iteration. ``untickRepeat=False`` (the common Stop) leaves the panel's
        Repeat box as the user set it; the graceful-stop flag ends the repeat.
        """
        runToken = getattr(self, '_scanRunToken', None)
        if runToken is None:
            return False
        try:
            if self._scanCoordinator.runForOwner(self) is not runToken:
                return False
        except Exception:
            return False

        self._repeatPending = False
        self.doingNonFinalPartOfSequence = False
        setRepeatEnabled = (getattr(self._widget, 'setRepeatEnabled', None)
                            if untickRepeat else None)
        if callable(setRepeatEnabled):
            try:
                setRepeatEnabled(False)
            except Exception:
                self._logger.error(
                    'Failed to disable scan repeat while finishing the run',
                    exc_info=True,
                )

        if self.isRunning:
            # scanDone() will now publish this physically completing iteration
            # as the final successful part and release the run normally.
            return True

        # A non-final external sequence retains its run reservation between
        # iterations. There is no next NI-DAQ terminal to release it, so close
        # only the run-level lifecycle now; the preceding exact part terminal
        # has already been published.
        try:
            self._widget.setScanButtonChecked(False)
        except Exception:
            self._logger.error(
                'Failed to reset the scan widget while finishing the run',
                exc_info=True,
            )
        self._finishScanRun(expectedRunToken=runToken)
        return True

    def abortScan(self):
        """ Abort scan. """
        # Decided before the flags below are cleared (a repeat gap is only
        # visible through _repeatPending until then).
        idle = not self.isRunning and not self._holdsScanRunBetweenIterations()
        # An abort can arrive while an iteration is still running.  Remember
        # it at run scope so the eventual NI-DAQ completion cannot re-arm a
        # repeat/continuous/sequence continuation.
        self._scanStopRequested = True
        self._repeatPending = False  # Cancel any pending repeat re-arm
        self.doingNonFinalPartOfSequence = False  # So that sigScanEnded is emitted
        if self.isRunning:
            # Stop now (plan scan-stop-now, Lenny 2026-10-18): the engine ends
            # the iteration in progress; its end arrives as the engine's
            # stopped-then-done and the run ends through its usual path --
            # FINISH_ABORT drops the unfinished frame, no repeat follows.
            self._stopInFlight = self._stopEngineNow()
            if self._stopInFlight:
                self._showStopState('stopping')
            return
        if idle:
            # Nothing to fail: the usual state at shutdown (closeEvent aborts
            # unconditionally) and for every non-owner of a broadcast
            # sigAbortScan. scanFailed() would log an error for a scan that
            # never ran.
            self._scanStopRequested = False
            try:
                self._widget.setScanButtonChecked(False)
            except Exception:
                self._logger.error(
                    'Failed to reset the scan widget after an idle abort',
                    exc_info=True,
                )
            return
        # A run retained between iterations -- repeat gap, non-final sequence
        # part -- or a request still arming has no
        # NI-DAQ completion left to end it, so terminalize it here.
        self.scanFailed()

    def _onPanelStopClicked(self):
        """The panel's Stop is the common Stop of ImControl (docs/gui.rst,
        "Stop"): the first click lets the scan finish its frame and start no
        further one, a second click stops it now. Without a registered run
        (nothing the common Stop knows of) it is this panel's own stop now."""
        try:
            request_common_stop(self._commChannel,
                                fallback=self._requestScanStopNow)
        except Exception as error:
            # A Qt slot must not let an exception escape.
            self._logger.error('Stop failed', exc_info=True)
            self._showStopState('failed', str(error) or type(error).__name__)

    def _requestScanStopNow(self) -> bool:
        """The scan's immediate stop -- the panel's Stop as it always was
        (plan scan-stop-now): the iteration in progress ends now and its
        unfinished frame is dropped. False when it failed (the panel says
        "Stop failed"; the user can try again).

        Between two repeat frames nothing runs: the pending re-arm sees the
        stop and ends the run as done, stopped. Aborting there failed the run
        instead (an error logged, waiting requests told it failed) for what is
        an ordinary stop -- the Simple panel's Stop does the same (#83).
        """
        if self.__dict__.get('_stopInFlight', False):
            # A stop is already taking the devices down; a second click (or a
            # click queued behind a slow one) has nothing to add.
            self._logger.info('Stop ignored: the scan is already stopping.')
            return True
        self.__dict__['_stopFailed'] = False
        try:
            if getattr(self, '_repeatPending', False):
                self._scanStopRequested = True
                return True
            self.abortScan()
        except Exception as error:
            # Say it in the log and on the panel, and let the user try again.
            self._stopInFlight = False
            self._logger.error('Stop failed', exc_info=True)
            self._showStopState('failed', str(error) or type(error).__name__)
            return False
        return not self.__dict__.get('_stopFailed', False)

    def _requestScanGracefulStop(self) -> bool:
        """The scan's graceful stop: the iteration in flight (the frame)
        completes normally and nothing further starts -- no repeat frame, no
        further sequence part. A MoNaLISA axial follow-up of the frame just
        taken still runs: the volume is the unit there. Between two repeat
        frames the pending re-arm ends the run as done."""
        self.__dict__['_gracefulStopRequested'] = True
        if (getattr(self, '_repeatPending', False)
                or self.__dict__.get('awaitingPipeline', False)):
            return True
        if getattr(self, '_scanRunToken', None) is None:
            # Arming, or already ended: nothing retained to close.
            return True
        self.finishScanRunAfterCurrent(untickRepeat=False)
        return True

    #: How the common Stop names this activity and the unit it finishes.
    stopActivityName = 'Scan'
    stopUnit = 'frame'

    def _registerStopParticipant(self, *, external):
        """Take part in the common Stop for the run just granted."""
        coordinator = stop_coordinator_of(self.__dict__.get('_commChannel'))
        if coordinator is None:
            return
        previous = self.__dict__.get('_stopParticipant')
        if previous is not None:
            previous.end()
        self.__dict__['_stopParticipant'] = coordinator.register(
            self.stopActivityName,
            unit=self.stopUnit,
            requestGraceful=lambda: self._onControllerThreadForStop(
                self._requestScanGracefulStop),
            requestNow=lambda: self._onControllerThreadForStop(
                self._requestScanStopNow),
            parent=STOP_PARENT_AUTO if external else None,
            alive=self._scanRunIsAliveForStop,
        )

    def _onControllerThreadForStop(self, stop):
        """Run a stop on this controller's thread: synchronously when the
        request came from it (the usual case: a panel's click, the API), else
        queued (a stop that fails there reports itself)."""
        try:
            onThread = QtCore.QThread.currentThread() is self.thread()
        except Exception:
            onThread = True
        if onThread:
            return stop()
        participant = self.__dict__.get('_stopParticipant')

        def run():
            ok = stop()
            if ok is False and participant is not None:
                participant.reportFailure(
                    'graceful' if stop == self._requestScanGracefulStop else 'now')
        self._invokeOnControllerThread(run)
        return True

    def _scanRunIsAliveForStop(self) -> bool:
        """Whether the run the common Stop knows of still holds anything:
        the controller's run, an iteration, or the global reservation."""
        if getattr(self, '_scanRunToken', None) is not None or self.isRunning:
            return True
        try:
            return self._scanCoordinator.runForOwner(self) is not None
        except Exception:
            return True

    def _endStopParticipant(self):
        participant = self.__dict__.pop('_stopParticipant', None)
        if participant is not None:
            participant.end()

    def _onCommonStopStateChanged(self):
        """Show the common Stop on this panel's Stop button while it stops
        this panel's run: "Stopping after this frame... (click again to stop
        now)" -- clickable -- while graceful, today's "Stopping..." while now."""
        participant = self.__dict__.get('_stopParticipant')
        coordinator = stop_coordinator_of(self.__dict__.get('_commChannel'))
        shown = self.__dict__.get('_commonStopShown')
        if participant is not None and coordinator is not None and participant.stopping:
            state = coordinator.state()
            if state.stage == STOP_GRACEFUL:
                self.__dict__['_commonStopShown'] = 'graceful'
                self._showStopState('graceful', state.buttonText())
                return
            if participant.nowFailed:
                self.__dict__['_commonStopShown'] = 'failed'
                self._showStopState('failed', participant.failureMessage
                                    or self.__dict__.get('_stopFailedMessage', ''))
                return
            if self.__dict__.get('_stopInFlight', False):
                self.__dict__['_commonStopShown'] = 'stopping'
                self._showStopState('stopping')
                return
        if shown == 'graceful':
            self.__dict__['_commonStopShown'] = None
            self._showStopState('idle')

    def _showStopState(self, state, message=''):
        """Tell the panel its Stop is ``'graceful'`` (a stop after this
        frame is pending: ``message`` is the button text), ``'stopping'``,
        ``'failed'`` or ``'idle'`` again; a widget without the display is
        left alone."""
        if state == 'failed':
            self.__dict__['_stopFailed'] = True
            if message:
                self.__dict__['_stopFailedMessage'] = message
        show = getattr(self._widget, 'setStopState', None)
        if not callable(show):
            return
        try:
            show(state, message)
        except Exception:
            self._logger.error('Failed to show the scan stop state', exc_info=True)

    def runWasStopped(self) -> bool:
        """Whether this controller's current or last run was stopped on
        request -- Stop, a recording's stop, an API abort -- rather than
        finished or failed: what it completed is good (plan scan-stop-now).
        Reset when the next run starts."""
        return bool(getattr(self, '_scanStopRequested', False))

    def _stopEngineNow(self) -> bool:
        """Tell the streaming engine this controller runs on to stop its
        iteration now. A step engine is stopped by the panel that runs it
        (ScanControllerExpert), at its step boundary.

        Returns whether the stop is still in flight: an engine that waits for
        its devices off the GUI thread (the NI-DAQ) says so with
        ``stopInFlight``, and its end arrives as its signals. An engine that
        stopped before ``abort`` returned, or that refused, has none to wait
        for."""
        try:
            engine = self._engineForScans()
            if getattr(engine, 'run_signals', None) is None:
                return False
            with timedStep('scan stop', 'ask the engine to stop', self._logger):
                engine.abort()
            return bool(getattr(engine, 'stopInFlight', False))
        except Exception as error:
            self._logger.error('The scan engine did not stop', exc_info=True)
            self._showStopState('failed', str(error) or type(error).__name__)
            return False

    def _holdsScanRunBetweenIterations(self) -> bool:
        """Whether an abort outside an iteration still has a run to fail.

        Fails closed: ``shutdownComplete`` reports ownership it cannot verify
        as held.
        """
        return (
            getattr(self, '_scanRunToken', None) is not None
            or bool(getattr(self, '_externalScanRequestInProgress', False))
            or not self.shutdownComplete()
        )

    def _beginScanRun(self, *, sigScanStartingEmitted, prepareNewRun=None):
        """Reserve one complete run, or reject a duplicate from this owner.

        ``sigScanStartingEmitted=True`` identifies an internal continuation
        (repeat, sequence or axial follow-up). A new user/API start while this
        controller already owns a run is a no-op; it must never fall through
        to ``arm()``, be refused, and then call ``scanFailed()`` on the
        original still-running scan.

        ``prepareNewRun()`` runs once a *new* run has been granted and before
        anything about it is published or bound to a request. If it raises
        ScanDesignRefusedError the start is refused exactly like a busy
        coordinator refuses it: the reservation is given back, the reason is
        recorded and published on ``sigScanRequestRejected``, and no lifecycle
        signal fires.
        """
        self._lastScanStartRejection = None
        if getattr(self, '_scanCompletionPublishing', False):
            reason = (
                'Ignoring a re-entrant scan start while the previous '
                'completion is still being published.'
            )
            self._logger.warning(reason)
            self.isRunning = False
            ScanLifecycleMixin._recordScanStartRejection(self, reason)
            return None

        localToken = getattr(self, '_scanRunToken', None)
        activeRun = self._scanCoordinator.runForOwner(self)
        activeIteration = self._scanCoordinator.tokenForOwner(self)
        if (
            localToken is not None
            and activeRun is localToken
            and (
                bool(getattr(self, '_scanRunFailed', False))
                or bool(getattr(self, '_scanStopRequested', False))
                or bool(getattr(activeRun, 'releaseRequested', False))
            )
        ):
            reason = (
                'Ignoring a scan continuation while the current run is '
                'failed, stopped, or still releasing.'
            )
            self._logger.warning(reason)
            self.isRunning = activeIteration is not None
            ScanLifecycleMixin._recordScanStartRejection(self, reason)
            return None
        if localToken is not None and activeRun is localToken:
            if activeIteration is not None or not sigScanStartingEmitted:
                reason = (
                    'Ignoring duplicate scan start from the active owner: a '
                    'scan (possibly started by tiling or a workflow) is '
                    'already in progress.'
                )
                self._logger.warning(reason)
                # Callers historically mark isRunning before entering this
                # helper.  Restore the real iteration state so a duplicate
                # during a repeat/axial gap cannot suppress the legitimate
                # deferred continuation.
                self.isRunning = activeIteration is not None
                ScanLifecycleMixin._recordScanStartRejection(self, reason)
                return None
        elif localToken is not None:
            # A released token retained by a stale UI path must not be reused.
            self._scanRunToken = None
            self._scanRunStartingPublished = False

        isNewRun = activeRun is None
        if isNewRun:
            # Nothing starts while the common Stop is stopping something.
            refusal = start_refusal(self.__dict__.get('_commChannel'), 'The scan')
            if refusal:
                self._logger.warning(refusal)
                self.isRunning = activeIteration is not None
                ScanLifecycleMixin._recordScanStartRejection(self, refusal)
                return None
        try:
            token = self._scanCoordinator.reserveRun(self)
        except ScanBusyError as error:
            # Another controller's run still owns the coordinator. This is
            # contention, not a failure of this controller: refuse without
            # touching the scan button or run state (the TriggerScope family
            # has always done the same).
            reason = f'Scan start refused: {error}'
            self._logger.warning(reason)
            self.isRunning = activeIteration is not None
            ScanLifecycleMixin._recordScanStartRejection(self, reason)
            return None
        if isNewRun and prepareNewRun is not None:
            try:
                prepareNewRun()
            except ScanDesignRefusedError as error:
                reason = str(error)
                self._logger.error(f'Scan not started: {reason}')
                SuperScanController._giveBackUnpublishedRun(self, token)
                self.isRunning = activeIteration is not None
                ScanLifecycleMixin._recordScanStartRejection(self, reason)
                return None
            except BaseException:
                # Nothing was published for this run yet, so the caller's
                # failure path has no lifecycle to pair; only the
                # reservation needs giving back.
                SuperScanController._giveBackUnpublishedRun(self, token)
                raise
        if getattr(self, '_externalScanRequestInProgress', False):
            self._externalScanRequestAccepted = True
            self._externalScanRequestRunToken = token
            completion = getattr(
                self, '_externalScanRequestCompletion', None
            )
            if completion is not None:
                completion.bind(token)
                pending = self.__dict__.setdefault(
                    '_pendingExternalScanRequestCompletions', []
                )
                if completion not in pending:
                    pending.append(completion)
        if isNewRun:
            self._scanStopRequested = False
            self._scanRunFailed = False
            self.__dict__['_gracefulStopRequested'] = False
        self._scanRunToken = token
        if isNewRun:
            SuperScanController._registerStopParticipant(
                self, external=bool(sigScanStartingEmitted))
        # Announce the active source only after the global coordinator has
        # granted this exact run. A losing controller must never replace the
        # source of the scan that actually owns the hardware.
        self.isRunning = True
        if sigScanStartingEmitted:
            # An external workflow published the run-level start before asking
            # this controller to arm.
            self._scanRunStartingPublished = True
        elif not self._scanRunStartingPublished:
            # Mark first so a signal-slot exception is still paired by the
            # failure path.
            self._scanRunStartingPublished = True
            self.emitScanSignal(self._commChannel.sigScanStarting)
        return token

    def _giveBackUnpublishedRun(self, token):
        """Release a run this start reserved but never published.

        No iteration was armed and no request was bound to it, so the release
        is immediate and there is no end to publish.
        """
        SuperScanController._endStopParticipant(self)
        try:
            self._scanCoordinator.releaseRun(token)
        except Exception:
            self._logger.error(
                'Failed to give back a refused scan-run reservation',
                exc_info=True,
            )

    def _capturePositionersBeforeScan(self):
        self._analogParameterDict['axis_position_before_scan'] = (
            self._positionsBeforeScan(self._analogParameterDict)
        )

    def _positionsBeforeScan(self, analogParameterDict):
        positionsBeforeScan = []
        for positionerName in analogParameterDict.get( 'target_device', []):
            if not positionerName or positionerName == 'None':
                positionsBeforeScan.append([])
                continue
            manager = _positionerNamed(self._master, positionerName)
            info = self._setupInfo.positioners[positionerName]
            axes = list(getattr(info, 'axes', None) or manager.axes)
            positionsBeforeScan.append([manager.position[axis]for axis in axes])
        return positionsBeforeScan

    def _forgetPositionersBeforeScan(self):
        self._analogParameterDict.pop('axis_position_before_scan', None)

    @contextmanager
    def _positionSnapshotForScanDesign(self):
        """Temporarily expose current tracked positions to scan designers.

        Preserve any pre-existing snapshot so nested/re-entrant design calls
        cannot erase the caller's runtime context. The snapshot is transient:
        it is never retained in ``_analogParameterDict`` after the outermost
        design scope exits.
        """
        key = 'axis_position_before_scan'
        missing = object()
        previous = self._analogParameterDict.get(key, missing)

        try:
            self._capturePositionersBeforeScan()
            yield
        finally:
            if previous is missing:
                self._analogParameterDict.pop(key, None)
            else:
                self._analogParameterDict[key] = previous

    def _setNonScanPositionersToCenter(self):
        """Preserve legacy parking for non-Beta scans only.

        BetaScanDesigner interprets ``axis_centerpos`` as a relative
        offset from the position captured immediately before the scan.
        Pre-positioning an inactive Beta axis to that raw center value would
        therefore move it to the wrong absolute position before the waveform
        starts.
        """
        if getattr(self._setupInfo.scan, 'scanDesigner', None) == 'BetaScanDesigner':
            return

        for index, positionerName in enumerate(
            self._analogParameterDict.get('target_device', [])
        ):
            if positionerName in self._positionersScan:
                continue
            try:
                position = self._analogParameterDict['axis_centerpos'][index]
                manager = self._master.positionersManager[positionerName]
                # Managers address axes by name ('Z'), not by index.
                manager.setPosition(position, manager.axes[0])
            except Exception:
                self._logger.warning(
                    'Failed to set %s to center before scan:\n%s',
                    positionerName,
                    traceback.format_exc(),
                )

    def _buildScanSignals(self):
        """Read the scan parameters and build ``(signalDict, scanInfoDict)``.

        Raises ScanDesignRefusedError, with the reason, when the scan manager
        refuses the design.
        """
        self.getParameters()
        with self._positionSnapshotForScanDesign():
            return self._master.scanManager.makeFullScan(
                self._analogParameterDict, self._digitalParameterDict
            )

    def buildTriggeredScanSignals(self, analogParameterDict, digitalParameterDict):
        """Signals for one externally triggered scan (event-triggered etSTED).

        ``analogParameterDict`` / ``digitalParameterDict`` are the parameter
        dictionaries this panel sent with ``sigSendScanParameters``, with the
        scan-axis centres already replaced by the event position. A scan
        source builds them with its OWN designer chain, so a triggered scan
        carries exactly the signals the panel would play for the same
        parameters; callers must not assume that the scan manager's generic
        ``makeFullScan`` interprets them the same way (the Advanced designers
        do not). The default is the Base path: the scan manager, moving
        axes (``staticPositioner=False``).

        Returns ``(signalDict, scanInfoDict)``; raises ScanDesignRefusedError
        with the reason when the design is refused (voltage range, duration).
        """
        return self._master.scanManager.makeFullScan(
            analogParameterDict, digitalParameterDict, False
        )

    def _beginScanRunWithDesign(self, *, sigScanStartingEmitted,
                                recalculateSignals):
        """``_beginScanRun`` plus the run's scan signals.

        The signals are (re)built by ``_buildScanSignals`` when
        ``recalculateSignals`` asks for it or none exist yet. For a new run
        that happens after the run is granted but before anything about it is
        published, so a design the scan manager refuses -- too long for
        ``scan.maxScanTimeMin``, voltages outside a scanner's range -- refuses
        the start: the reason goes out on ``sigScanRequestRejected`` and to the
        request, which an API caller receives as ScanRequestRejectedError. A
        continuation of a run already underway (a repeat frame, a sequence
        part, an axial follow-up) can no longer be refused; its refused design
        fails the run, with the reason as the request's failure message.

        Returns the run token, or None when nothing may be armed.
        """
        needsSignals = (
            recalculateSignals
            or self.signalDict is None
            or self.scanInfoDict is None
        )
        builtForNewRun = False

        def buildForNewRun():
            nonlocal builtForNewRun
            if needsSignals:
                self.signalDict, self.scanInfoDict = self._buildScanSignals()
                self._publishRealizedDwell(self.scanInfoDict)
                builtForNewRun = True

        token = self._beginScanRun(
            sigScanStartingEmitted=sigScanStartingEmitted,
            prepareNewRun=buildForNewRun,
        )
        if token is None or not needsSignals or builtForNewRun:
            return token
        try:
            self.signalDict, self.scanInfoDict = self._buildScanSignals()
        except ScanDesignRefusedError as error:
            self._logger.error(f'Scan stopped: {error}')
            self.scanFailed(message=str(error))
            return None
        self._publishRealizedDwell(self.scanInfoDict)
        return token

    def _scanRunReleaseProven(self, token) -> bool:
        if token is None:
            return True
        if bool(getattr(token, 'released', False)):
            return True
        try:
            return self._scanCoordinator.activeRunToken is not token
        except Exception:
            return False

    def _claimScanRunTerminal(self, expectedRunToken=None):
        """Atomically take the one local terminal-publication claim.

        The coordinator makes release idempotent, but it cannot decide which of
        two controller callbacks owns ``sigScanEnded`` and the exact request
        terminal. Clearing the local identity under this lock gives exactly one
        path that publication authority.
        """
        terminalLock = self.__dict__.setdefault(
            '_scanRunTerminalLock', threading.RLock()
        )
        with terminalLock:
            token = getattr(self, '_scanRunToken', None)
            startingPublished = bool(
                getattr(self, '_scanRunStartingPublished', False)
            )
            if expectedRunToken is not None and token is not expectedRunToken:
                if not SuperScanController._scanRunReleaseProven(
                    self, expectedRunToken
                ):
                    raise RuntimeError(
                        'The captured scan run is still active but the '
                        'controller no longer holds its exact local identity.'
                    )
                return None, False, False
            if token is None and not startingPublished:
                return None, False, False

            # Clear before emitting: a re-entrant failure/end callback must be a
            # no-op, and a stale callback must never release a later run.
            self._scanRunToken = None
            self._scanRunStartingPublished = False
            return token, startingPublished, True

    def _finishScanRun(self, onReleased=None, *, expectedRunToken=None):
        """Release one exact run, then publish its end and optional terminal.

        ``onReleased(error)`` runs after ``sigScanEnded`` and only after the
        coordinator's detector-finish barrier has actually released the run.
        ``error`` is the end-signal publication failure, if any. It is also
        called for an already-absent/stale lifecycle so callers cannot strand
        an exact request terminal. ``expectedRunToken`` binds a terminal path
        to the run it captured before emitting compatibility signals, so
        re-entrant code can never make it release a newer run.
        """
        def deliverOnControllerThread(callback):
            invoke = getattr(
                self, '_invokeOnControllerThreadIfNeeded', None
            )
            if callable(invoke):
                try:
                    invoke(callback)
                    return
                except Exception:
                    # A deleted QObject or failed queued-signal handoff must
                    # not leave a holdUntilFinalized reservation permanently
                    # active. The publication callback is idempotent, so a
                    # handoff that queued and then raised is safe to replay.
                    self._logger.error(
                        'Failed to hand off scan terminal publication to the '
                        'controller thread; publishing through the fail-safe '
                        'path',
                        exc_info=True,
                    )
            callback()

        token, startingPublished, terminalClaimed = (
            SuperScanController._claimScanRunTerminal(
                self, expectedRunToken
            )
        )
        if not terminalClaimed:
            if onReleased is not None:
                deliverOnControllerThread(onReleased)
            return False
        callbackLock = threading.Lock()
        callbackDelivered = False
        finalizeRunRelease = getattr(
            self._scanCoordinator, 'finalizeRunRelease', None
        )
        holdUntilFinalized = bool(
            callable(finalizeRunRelease)
            and (startingPublished or onReleased is not None)
        )

        def publishEnded():
            nonlocal callbackDelivered
            with callbackLock:
                if callbackDelivered:
                    return
                callbackDelivered = True
            # Park before the terminal, not after: sigScanEnded is what hands
            # the focus axis back to the focus lock, which must not start
            # correcting against an actuator the scan left mid-waveform. A
            # no-op when the success path already did it for this run.
            restorePositioners = getattr(
                self, '_restoreScanPositionersIfPending', None
            )
            if callable(restorePositioners):
                restorePositioners()
            endError = None
            try:
                if startingPublished:
                    with timedStep('scan end', 'sigScanEnded to its listeners',
                                   self._logger):
                        self.emitScanSignal(self._commChannel.sigScanEnded)
            except Exception as error:
                endError = error
                self._logger.error(
                    'Failed to publish the scan-run end signal',
                    exc_info=True,
                )
            finalizeError = None
            if holdUntilFinalized:
                try:
                    finalized = finalizeRunRelease(token)
                    if (
                        not finalized
                        and not SuperScanController._scanRunReleaseProven(
                            self, token
                        )
                    ):
                        raise RuntimeError(
                            'Scan coordinator did not finalize the held '
                            'run reservation after terminal publication.'
                        )
                except Exception as error:
                    finalizeError = error
                    self._logger.error(
                        'Failed to finalize the published scan-run release',
                        exc_info=True,
                    )
                    # The run-level end has already been attempted, so retain
                    # only the exact token identity. A later abort/shutdown can
                    # retry finalization without publishing a duplicate end.
                    if not SuperScanController._scanRunReleaseProven(
                        self, token
                    ):
                        if getattr(self, '_scanRunToken', None) is None:
                            self._scanRunToken = token
            # The run has ended physically and publicly: the common Stop is
            # done with it (it resets once everything it stopped has ended).
            SuperScanController._endStopParticipant(self)
            if onReleased is not None:
                onReleased(endError or finalizeError)

        def publishEndedFromReleaseThread():
            deliverOnControllerThread(publishEnded)

        if token is not None:
            releaseAccepted = False
            try:
                releaseKwargs = {
                    'onReleased': (
                        publishEndedFromReleaseThread
                        if startingPublished or onReleased is not None
                        else None
                    ),
                }
                if holdUntilFinalized:
                    releaseKwargs['holdUntilFinalized'] = True
                releaseAccepted = self._scanCoordinator.releaseRun(
                    token, **releaseKwargs
                )
            except Exception:
                self._logger.error(
                    'Failed to release scan-run reservation',
                    exc_info=True,
                )
                releaseProven = SuperScanController._scanRunReleaseProven(
                    self, token
                )
                if not releaseProven:
                    # Restore the exact local lifecycle so a later failure,
                    # abort, or close can retry this same reservation. Never
                    # synthesize sigScanEnded or resolve an exact request while
                    # the coordinator may still own the token.
                    if getattr(self, '_scanRunToken', None) is None:
                        self._scanRunToken = token
                    if startingPublished:
                        self._scanRunStartingPublished = True
                    raise
                if not callbackDelivered:
                    publishEndedFromReleaseThread()
                return True
            # A stale/already-released reservation still needs its published
            # start paired.  A live deferred release accepted the callback and
            # will publish only after the participant barrier clears.
            if (
                (startingPublished or onReleased is not None)
                and not releaseAccepted
            ):
                releaseProven = SuperScanController._scanRunReleaseProven(
                    self, token
                )
                if not releaseProven:
                    if getattr(self, '_scanRunToken', None) is None:
                        self._scanRunToken = token
                    if startingPublished:
                        self._scanRunStartingPublished = True
                    raise RuntimeError(
                        'Scan coordinator did not accept or prove release of '
                        'the active run reservation.'
                    )
                publishEndedFromReleaseThread()
        else:
            publishEndedFromReleaseThread()
        return True

    def scanFailed(
        self, *, message=None, _terminalRunToken=None,
        _terminalCompletions=None, _forceFinalizeDuringPublication=False,
    ):
        """ Called when scan failed. ``message`` is why, for the requests
        waiting on this run. """
        publicationAlreadyInProgress = bool(
            getattr(self, '_scanCompletionPublishing', False)
        )
        self._scanRunFailed = True
        if message:
            self._externalScanRequestFailureMessage = str(message)
        if getattr(self, '_externalScanRequestInProgress', False):
            self._externalScanRequestFailed = True
            if not self._externalScanRequestFailureMessage:
                self._externalScanRequestFailureMessage = (
                    'Scan controller failed before the requested run armed.'
                )
        self._logger.error('Scan failed')
        self._repeatPending = False  # Cancel any pending repeat re-arm
        self.isRunning = False
        self.doingNonFinalPartOfSequence = False
        runToken = (
            _terminalRunToken
            if _terminalRunToken is not None else
            getattr(self, '_scanRunToken', None)
        )
        try:
            self._widget.setScanButtonChecked(False)
        except Exception:
            # Cosmetic cleanup must never bypass the exact hardware terminal.
            self._logger.error(
                'Failed to reset the scan widget after scan failure',
                exc_info=True,
            )
        if (
            publicationAlreadyInProgress
            and not _forceFinalizeDuringPublication
        ):
            # The outer success publisher owns the detached exact terminal and
            # release callback. Marking failure is sufficient; clearing its
            # gate or starting a second finish path would let a later listener
            # re-arm hardware before the outer signal emission returns.
            return
        completions = (
            tuple(_terminalCompletions)
            if _terminalCompletions is not None else
            self._detachExternalScanRequestCompletions(runToken)
        )
        self._scanCompletionPublishing = True

        def completeFailure(finishError=None):
            if (
                finishError is not None
                and not SuperScanController._scanRunReleaseProven(
                    self, runToken
                )
            ):
                # Finalization is still unproven. Preserve retry authority and
                # the exact request instead of reporting a terminal while the
                # global reservation remains held.
                self._requeueExternalScanRequestCompletions(
                    runToken, completions
                )
                self._scanCompletionPublishing = False
                return
            self._scanCompletionPublishing = False
            self._completeExternalScanRequest(
                runToken,
                successful=False,
                message=(
                    getattr(
                        self,
                        '_externalScanRequestFailureMessage',
                        '',
                    )
                    or 'Scan failed before successful completion.'
                ),
                completions=completions,
            )

        try:
            self._finishScanRun(
                onReleased=completeFailure,
                expectedRunToken=runToken,
            )
        except Exception:
            self._logger.error(
                'Failed to finalize the failed scan-run lifecycle',
                exc_info=True,
            )
            self._requeueExternalScanRequestCompletions(
                runToken, completions
            )
            self._scanCompletionPublishing = False

    def _armScanIteration(self, signalDict, scanInfoDict):
        """Publish the participating device list, then arm the iteration.

        Arming an iteration means this one has not parked its positioners yet.
        Clearing the flag here (rather than per run) keeps multi-part and
        repeat sequences parking per part exactly as they always have, while
        still letting the run terminal park a run that never reached its
        completion path at all.

        The publication has to happen HERE, before ``arm``. ``runScan`` marks
        the NI-DAQ manager busy and only then emits ``sigScanBuilt``, so any
        consumer that must issue a one-shot DAQ write in response to scan
        membership — laser arming above all — is already too late by the time
        ``sigScanBuilt`` arrives and its write is refused. Publishing first
        gives those consumers a window while the DAQ is still free.

        In separated laser-power mode, membership is part of the hardware
        handoff: it decides which Live paths are suppressed and where Scan
        power is applied, so resolution failure must abort before arming.
        Coupled mode deliberately preserves the pre-work behavior: resolution
        failure is logged and membership consumers are skipped, but laser
        ownership alone does not make acquisition refusal fatal.
        """
        self._scanPositionersRestored = False
        # Published here rather than alongside sigScanStarting, which fires
        # from _beginScanRun *before* getParameters has run: the parameter
        # dicts still describe the previous scan at that point, so a run that
        # newly added a Z axis could have been announced as not touching it.
        # Consumers have already yielded on sigScanStarting and this only ever
        # releases them, so arriving later is safe -- arriving wrong is not.
        self._publishScanActuators()
        laserPowerMode = laserPowerModeFromSetup(self._setupInfo)
        separatedLaserPower = laserPowerMode is LaserPowerMode.SEPARATED
        if separatedLaserPower:
            self._raiseIfLaserScanPreparationFailed()
        try:
            devices = self._engineForScans().resolveScanTTLDevices(signalDict)
        except Exception as error:
            if separatedLaserPower:
                self._logger.error(
                    'Could not resolve the scan device list; refusing to arm '
                    f'acquisition because laser ownership is undefined:\n'
                    f'{traceback.format_exc()}'
                )
                raise RuntimeError(
                    'Could not resolve scan laser/device membership before arming.'
                ) from error
            self._logger.error(
                'Could not resolve the scan device list; lasers and other '
                f'membership consumers are not being notified:\n'
                f'{traceback.format_exc()}'
            )
        else:
            self.emitScanSignal(
                self._commChannel.sigScanDevicesResolved, devices
            )
        if separatedLaserPower:
            self._raiseIfLaserScanPreparationFailed()
        recordingManager = getattr(self._master, 'recordingManager', None)
        markScanStarted = getattr(
            recordingManager, 'markScanStarted', None
        )
        if callable(markScanStarted):
            try:
                markScanStarted(scanInfoDict)
            except Exception:
                # Recording liveness diagnostics must never prevent the scan
                # itself from arming.
                self._logger.error(
                    'Could not initialize the scan-recording watchdog',
                    exc_info=True,
                )
        runSignals = getattr(self._engineForScans(), 'run_signals', None)
        if runSignals is None:
            raise ScanDesignRefusedError(
                f'This panel builds sampled waveforms, which the scan engine '
                f'{self._engineForScans().name!r} does not run: it does not stream. '
                'Run the panel on a streaming engine (scan.engine), such as the NI-DAQ.'
            )
        return self._scanCoordinator.armWithStarter(
            lambda: runSignals(signalDict, scanInfoDict),
            owner=self, scanInfoDict=scanInfoDict,
        )

    def _engineForScans(self):
        engine = self.__dict__.get('_scanEngine')
        if engine is None:
            engine = scan_engine_of(self._master)
            self._scanEngine = engine
        return engine

    def _engineSignalSlots(self):
        """``(signal name, slot)``: what this controller hears from the engine
        it runs on. The engine is authoritative: abortScan() asks it to stop,
        and the run's end still arrives as its signals, so ownership is
        released on sigScanDone rather than at the user's abort click."""
        return (('sigScanBuilt', self._onEngineScanBuilt),
                ('sigScanStarted', self._onEngineScanStarted),
                ('sigScanDone', self.__onNidaqScanDone),
                ('sigScanBuildFailed', self.__onNidaqScanBuildFailed))

    def _bindScanEngine(self, engine):
        """Run on ``engine`` and hear its run signals instead of the bound
        engine's."""
        old = self.__dict__.get('_scanEngine')
        if old is engine:
            return
        self._scanEngine = engine
        for name, slot in self._engineSignalSlots():
            if old is not None and getattr(old, name, None) is not None:
                try:
                    getattr(old, name).disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
            if getattr(engine, name, None) is not None:
                getattr(engine, name).connect(slot)

    def _onEngineScanBuilt(self, _signals, _info, deviceList):
        self.emitScanSignal(self._commChannel.sigScanBuilt, deviceList)

    def _onEngineScanStarted(self):
        self.emitScanSignal(self._commChannel.sigScanStarted)

    def __onNidaqScanDone(self):
        """NI-DAQ finished a scan iteration.

        For the controller that armed it, ``scanDone`` — which ends the scan
        for the UI and arms the next repeat frame — is held back until every
        participant has acknowledged its end-of-scan work. Releasing the lease
        and re-arming while a detector is still reading out its final frame
        tears the worker down mid-read and loses that frame.

        Other scan controllers see the same NI-DAQ signal but do nothing: they
        do not own this iteration and must not publish an early sigScanEnded.
        """
        token = self._scanCoordinator.tokenForOwner(self)
        if token is None:
            return
        runToken = self._scanCoordinator.runForOwner(self)
        finishMode = (
            FINISH_ABORT
            if getattr(self, '_scanStopRequested', False)
            else FINISH_GRACEFUL
        )
        # A stopped run's detectors tear their scan threads and input tasks
        # down and are then stopped on release, each a driver call that can
        # take seconds: that is asked from a worker thread, not from the GUI
        # thread this slot runs on. The barrier's end is queued back to the
        # controller thread below, as for a detector acknowledging late.
        extra = {'background': True} if finishMode == FINISH_ABORT else {}
        self._scanCoordinator.resolve(
            token,
            finishMode,
            onComplete=lambda: self.__afterScanFinishBarrier(runToken),
            **extra,
        )

    def __onNidaqScanBuildFailed(self):
        token = self._scanCoordinator.tokenForOwner(self)
        if token is None:
            return
        runToken = self._scanCoordinator.runForOwner(self)
        self._scanCoordinator.resolve(
            token,
            FINISH_ABORT,
            onComplete=lambda: self.__afterScanBuildFailureBarrier(runToken),
        )

    def __afterScanFinishBarrier(self, runToken):
        # The last acknowledgement may arrive on a detector's worker thread;
        # queue through this QObject's affinity before touching the widget or
        # re-arming. A static singleShot created on a plain worker can be lost.
        self._invokeOnControllerThread(
            lambda: self.__deliverScanDone(runToken)
        )

    def __afterScanBuildFailureBarrier(self, runToken):
        self._invokeOnControllerThread(
            lambda: self.__deliverScanFailed(runToken)
        )

    def __deliverScanDone(self, runToken):
        if (
            runToken is None
            or getattr(self, '_scanRunToken', None) is not runToken
            or self._scanCoordinator.runForOwner(self) is not runToken
        ):
            return
        self.scanDone()

    def __deliverScanFailed(self, runToken):
        if (
            runToken is None
            or getattr(self, '_scanRunToken', None) is not runToken
            or self._scanCoordinator.runForOwner(self) is not runToken
        ):
            return
        self.scanFailed()

    def _armRepeatScan(self):
        """Schedule the next repeat-scan frame on the next event-loop turn.

        ``scanDone`` runs inside the NidaqManager ``sigScanDone`` handler, which
        itself fires from the just-finished scan's task-completion slot. Calling
        ``runScanAdvanced`` (and therefore ``nidaqManager.runScan``) directly
        from there re-enters the scan machinery while the previous scan's NI-DAQ
        tasks, WaitThreads and per-detector scan QThreads are still tearing down.
        On real hardware that recreates/reassigns those objects while the old
        ones are mid-shutdown — a QThread destroyed while still running — which
        crashes the GUI when 'Repeat' is enabled.

        Deferring the re-arm with a zero-delay timer lets the current signal
        chain unwind and the previous scan fully release its resources before
        the next frame arms. ``_repeatPending`` is cleared by ``abortScan`` /
        ``scanFailed`` so a stop/abort in the gap cancels the pending frame.
        """
        self._repeatPending = True
        QtCore.QTimer.singleShot(0, self._fireRepeatScan)

    def _fireRepeatScan(self):
        """Deferred continuation of a repeat scan (see _armRepeatScan)."""
        if not self._repeatPending:
            return  # Aborted or superseded while the re-arm was pending
        self._repeatPending = False
        if self.isRunning:
            return  # A scan is already running; don't stack another
        try:
            # A graceful common Stop: the frame just taken was the last.
            shouldContinue = (
                not self.__dict__.get('_gracefulStopRequested', False)
                and self._shouldContinueRepeat()
            )
        except Exception:
            self._logger.error(
                'Failed to determine whether the repeat scan should continue',
                exc_info=True,
            )
            self.scanFailed()
            return
        if not shouldContinue:
            # ``scanDone`` retained the run reservation because repeat was
            # enabled at that instant. If the user disables it before this
            # deferred callback, terminalize exactly as scanDone would have.
            isFinalPart = not self.doingNonFinalPartOfSequence
            if isFinalPart:
                try:
                    self._widget.setScanButtonChecked(False)
                except Exception:
                    self._logger.error(
                        'Failed to reset the scan widget after completion',
                        exc_info=True,
                    )
            self._publishScanDone(isFinalPart=isFinalPart)
            return
        self.runScanAdvanced(sigScanStartingEmitted=True)

    def _shouldContinueRepeat(self) -> bool:
        """Whether a deferred repeat frame should still fire when it comes due.

        Default: only while the widget's 'Repeat' box is checked. Controllers
        that also loop in continuous-laser mode override this to keep looping
        there too.
        """
        if getattr(self, '_scanStopRequested', False):
            return False
        repeatEnabled = getattr(self._widget, 'repeatEnabled', None)
        return bool(repeatEnabled()) if callable(repeatEnabled) else False

    def closeEvent(self) -> bool:
        """Cancel this run and report whether its NI/detector barrier drained."""
        self._scanClosing = True
        self.abortScan()
        super().closeEvent()
        return self.shutdownComplete()

    def shutdownComplete(self) -> bool:
        """Whether this controller owns no iteration or run-level reservation."""
        coordinator = getattr(self, '_scanCoordinator', None)
        pendingCompletion = False
        for completion in tuple(getattr(
            self, '_pendingExternalScanRequestCompletions', ()
        ) or ()):
            wait = getattr(completion, 'wait', None)
            try:
                if not callable(wait) or not wait(timeout=0):
                    pendingCompletion = True
                    break
            except Exception:
                pendingCompletion = True
                break
        coordinatorComplete = True
        if coordinator is not None:
            try:
                coordinatorComplete = (
                    coordinator.tokenForOwner(self) is None
                    and coordinator.runForOwner(self) is None
                )
            except Exception:
                # Teardown must fail closed if exact coordinator ownership
                # cannot be inspected. Reporting success here would allow the
                # application to destroy a controller whose hardware terminal
                # may still be pending.
                coordinatorComplete = False
                logger = getattr(self, '_logger', None)
                if logger is not None:
                    try:
                        logger.error(
                            'Unable to verify scan ownership',
                            exc_info=True,
                        )
                    except Exception:
                        pass
        return (
            coordinatorComplete
            and not getattr(self, '_repeatPending', False)
            and not getattr(self, 'isRunning', False)
            and not getattr(self, '_scanCompletionPublishing', False)
            and not getattr(self, '_scanRunStartingPublished', False)
            and not pendingCompletion
        )

    def setCenterParameters(self, devices, centers):
        """ Set center parameter for all axes. """
        for centerpos, scannerSet in zip(centers, devices):
            # for every incoming device, listed in order of scanAxes
            for scannerAxis in self.positioners:
                # for every device, listed in order as device list
                if scannerSet == scannerAxis:
                    self._widget.setScanCenterPos(scannerSet, centerpos)

    def attrChanged(self, key, value):
        if self.settingAttr or len(key) != 2:
            return

        if key[0] == _attrCategoryStage:
            self._analogParameterDict[key[1]] = value
            self.setParameters()
        elif key[0] == _attrCategoryTTL:
            self._digitalParameterDict[key[1]] = value
            self.setParameters()
            
    def toggleBlockWidget(self, block):
        """ Blocks/unblocks scan widget if scans are run from elsewhere. """
        self._widget.setEnabled(block)

    def setSharedAttr(self, category, attr, value):
        self.settingAttr = True
        try:
            self._commChannel.sharedAttrs[(category, attr)] = value
        finally:
            self.settingAttr = False

    def updateScanStageAttrs(self):
        self.getParameters()

        for key, value in self._analogParameterDict.items():
            self.setSharedAttr(_attrCategoryStage, key, value)

        positiveDirections = []
        for i in range(len(self.positioners)):
            positionerName = self._analogParameterDict['target_device'][i]
            if positionerName != 'None':
                positiveDirection = self._setupInfo.positioners[positionerName].isPositiveDirection
                positiveDirections.append(positiveDirection)

        self.setSharedAttr(_attrCategoryStage, 'positive_direction', positiveDirections)

        # Write-only recording provenance: which devices scan which dims and
        # their physical stage axes. Recordings store compatibility YX even
        # for a 1-axis scan, so without this a Z-only profile's file would
        # say PhysicalSizeX = Z step with nothing preserving that physical Z
        # was scanned. Follows the positive_direction precedent above; every
        # storer persists shared attrs; nothing in ImSwitch reads these back.
        # Derived from the analog dict (device/length/step aligned) so an
        # assigned axis the designer collapses to one step is not claimed.
        analogParameterDict = getattr(self, '_analogParameterDict', None) or {}
        targetDevices = analogParameterDict.get('target_device')
        if targetDevices:
            devices, physical = scan_axis_provenance(
                targetDevices,
                self._setupInfo.positioners,
                axis_lengths=analogParameterDict.get('axis_length'),
                axis_step_sizes=analogParameterDict.get('axis_step_size'),
            )
        else:
            devices, physical = scan_axis_provenance(
                getattr(self, '_positionersScan', []) or [],
                self._setupInfo.positioners,
            )
        self.setSharedAttr(_attrCategoryStage, 'scan_axis_devices', devices)
        self.setSharedAttr(_attrCategoryStage, 'scan_axis_physical', physical)

    def updateScanTTLAttrs(self):
        self.getParameters()

        for key, value in self._digitalParameterDict.items():
            self.setSharedAttr(_attrCategoryTTL, key, value)


    def runScan(self) -> None:
        """ Runs a scan with the set scanning parameters (GUI Scan button).
        The API entry point is WorkflowFacadeController.runScan, exported once
        so rigs with several scanners do not collide on the name. """
        if self.__dict__.get('_stopInFlight', False):
            # Start straight after Stop: the devices are still being taken
            # down, and the run's end has not arrived. Refused visibly (the
            # panel says "Stopping..."), never started on a half-stopped run.
            self._logger.info('Start ignored: the previous scan is still stopping.')
            self._recordScanStartRejection('The previous scan is still stopping.')
            return
        if not self._confirmUnreferencedScanIfNeeded():
            return
        self.runScanAdvanced(sigScanStartingEmitted=False)
        
    def getScanParametersSnapshot(self):
        """The loaded ``(analogParams, digitalParams, positionersScan)``."""
        self.getParameters()
        return self._analogParameterDict, self._digitalParameterDict, self._positionersScan

    def _getPositionerManagerProperties(self, positionerName):
        positionerInfo = self._setupInfo.positioners.get(positionerName)
        if positionerInfo is None:
            return {}
        return getattr(positionerInfo, 'managerProperties', {}) or {}

    def _getReturnToCenterAxis(self, positionerName):
        """Axis to park on, defaulting to the positioner's own first axis.

        The default used to be the integer ``0``. Managers key their tracked
        position by axis *name* -- ``NidaqPositionerManager`` builds
        ``{axis: 0 for axis in axes}`` -- so parking an unconfigured positioner
        still wrote the voltage but recorded it under a brand-new ``0`` key,
        leaving ``position["Z"]`` stale and any later relative move computed
        from the wrong origin. ``example_sted.json`` sets
        ``returnToCenterAfterScan`` without an axis, so this was the shipped
        path.
        """
        properties = self._getPositionerManagerProperties(positionerName)
        axis = properties.get('returnToCenterAfterScanAxis')
        if axis is not None:
            return axis
        positionerInfo = self._setupInfo.positioners.get(positionerName)
        axes = list(getattr(positionerInfo, 'axes', None) or [])
        return axes[0] if axes else 0

    def _positionerReturnsToCenterAfterScan(self, positionerName):
        properties = self._getPositionerManagerProperties(positionerName)
        return bool(properties.get('returnToCenterAfterScan', False))

    def _resetReturnToCenterPositionersAfterScan(self):
        targetDevices = self._analogParameterDict.get('target_device', [])
        centerPositions = self._analogParameterDict.get('axis_centerpos', [])

        for index, positionerName in enumerate(targetDevices):
            if positionerName == 'None':
                continue
            if not self._positionerReturnsToCenterAfterScan(positionerName):
                continue
            if index >= len(centerPositions):
                self._logger.warning(
                    'Cannot reset %s after scan because no center position is configured.',
                    positionerName,
                )
                continue

            position = centerPositions[index]
            axis = self._getReturnToCenterAxis(positionerName)
            self._master.positionersManager[positionerName].setPosition(position, axis)

    def _restoreScanPositioners(self):
        """Park marked positioners at their centre after an iteration.

        Two orderings have to hold at once. The parked stage must be real
        before ``sigScanDone``, which per-iteration consumers and the UI react
        to; and before ``sigScanEnded``, which is what hands the focus axis
        back to the focus lock -- resuming a lock against an actuator still
        sitting wherever the waveform ended is the whole problem this exists
        to avoid.

        A stage that refuses to park is a warning, never a reason to strand
        the run without a terminal.
        """
        self._scanPositionersRestored = True
        try:
            with timedStep('scan end', 'park the return-to-center positioners',
                           self._logger):
                self._resetReturnToCenterPositionersAfterScan()
        except Exception:
            self._logger.warning(
                "Failed to reset positioners after scan:\n%s",
                traceback.format_exc(),
            )

    def _restoreScanPositionersIfPending(self):
        """Park at the run terminal, unless the finished iteration already did.

        Only the completion path used to park, and only in two of the scan
        controllers, so a failed or aborted run released the actuator wherever
        the waveform left it -- and then released the focus lock onto it. The
        flag is cleared as each iteration arms, so a normal multi-part or
        repeat sequence still parks per part exactly as before and this adds
        no second hardware write.
        """
        if self.__dict__.get('_scanPositionersRestored', True):
            return
        self._restoreScanPositioners()

    def getComponentState(self) -> dict:
        """Snapshot the current scan parameter dictionaries for component state persistence."""
        self.getParameters()

        mode = {
            'repeatEnabled': (
                self._widget.repeatEnabled() if hasattr(self._widget, 'repeatEnabled') else None
            )
        }

        if hasattr(self._widget, 'isScanMode'):
            mode['scanMode'] = self._widget.isScanMode()
        if hasattr(self._widget, 'isContLaserMode'):
            mode['contLaserMode'] = self._widget.isContLaserMode()
        if hasattr(self._widget, 'progressEnabled'):
            mode['progressEnabled'] = self._widget.progressEnabled()

        scanInfo = getattr(self._setupInfo, 'scan', None)

        return {
            'controller': type(self).__name__,
            'scanWidgetType': getattr(scanInfo, 'scanWidgetType', None),
            'analogParameterDict': copy.deepcopy(self._analogParameterDict),
            'digitalParameterDict': copy.deepcopy(self._digitalParameterDict),
            'positionersScan': list(self._positionersScan),
            'mode': mode,
        }

    def _unsupportedStateFeatureRefusal(self, state: dict) -> str:
        """Why this controller must not apply ``state``, or ``''``.

        A saved scan state may declare ``requiredFeatures``: a mapping from a
        feature name to a sentence saying what it needs ("10 T frames"). The
        SimplePointScan panel declares features the other scan panels cannot
        run, so that loading such a file elsewhere is refused with the reason
        instead of quietly running part of it. A state without the key (every
        file the other panels write) is unaffected.
        """
        required = state.get('requiredFeatures', {})
        if not isinstance(required, dict):
            return 'Saved scan state declares its required features in an unreadable form; it was not applied.'
        unsupported = [
            str(reason) for feature, reason in required.items()
            if feature not in self.supportedStateFeatures
        ]
        if not unsupported:
            return ''
        panel = getattr(
            getattr(self._setupInfo, 'scan', None), 'scanWidgetType', None
        ) or type(self).__name__
        return (
            f'This scan needs {"; ".join(unsupported)}, which the {panel} scan '
            f'panel cannot run. Scan state was not applied.'
        )

    # Only scan panels with an audited native dictionary layout opt in.
    setupModeGroupedScan = False

    def getSetupModeStateItems(self):
        if not self.setupModeGroupedScan:
            return []
        return [SetupModeStateItemSpec(id=item, label=label) for item, label in scanGroups.GROUPS.items()]

    def getSetupModeCaptureOptions(self, previousState=None):
        if not self.setupModeGroupedScan:
            return None
        return {'kind': 'snapshot_groups', 'allowAll': True,
                'items': [{'id': item, 'label': label} for item, label in scanGroups.GROUPS.items()]}

    def getSetupModeUpdateCaptureOptions(self, previousState=None):
        return None  # The existing ownership, not new capture choices, governs Update.

    def getSetupModeExplicitItemScope(self, state):
        if scanGroups.MARKER in (state or {}):
            return list(state[scanGroups.MARKER])
        return None

    def prepareScopedSetupModeState(self, fullState, *, captureOptions=None,
                                    previousState=None, selectedItems=None):
        if captureOptions and captureOptions.get('kind') == 'snapshot_groups':
            if not self.setupModeGroupedScan:
                raise ValueError('This scan panel supports All settings only.')
            if not captureOptions.get('all', False):
                requested = list(captureOptions.get('items') or [])
                if not requested:
                    raise ValueError('Select at least one Scan setting.')
                if selectedItems is not None and not set(requested) <= set(selectedItems):
                    raise ValueError('Requested Scan settings exceed group permissions.')
                selectedItems = requested
        if selectedItems is None:
            return fullState, []
        return self.selectSetupModeStateItems(fullState, selectedItems=selectedItems), []

    def getSetupModeStateItemValues(self, state):
        return scanGroups.group_values(state) if self.setupModeGroupedScan else {}

    def selectSetupModeStateItems(self, state, *, selectedItems, previousState=None):
        if not self.setupModeGroupedScan:
            raise ValueError('This scan panel supports All settings only.')
        projected = scanGroups.project(state, selectedItems)
        if set(selectedItems) != set(projected[scanGroups.MARKER]):
            raise ValueError('Cannot capture the requested Scan controls.')
        return projected

    def selectSetupModeHazardState(self, state, *, selectedItems):
        # Scan's existing hazard hook does not depend on selected groups. Do
        # not run the capture validator during hazard preflight: an invalid
        # saved scan must reach the structured refusal in applySetupModeState.
        # Passing the entire payload is conservative if hazards are added later.
        return state

    def prepareSetupModeItemDraft(self, state, *, selectedItems):
        # Manager add/remove never promotes a sparse snapshot to All settings.
        return scanGroups.project(state, selectedItems)

    def _scanStateRestoreBusy(self):
        # isRunning alone is false at some repeat/axial/pipeline boundaries.
        # A retained run token covers deferred and graceful-stop completion.
        return scan_state_restore_busy(self)

    def _prepareMergedScanSetupState(self, state):
        """Controller hook for metadata derived from the combined native state."""
        return state

    def applySetupModeState(self, state, *, applyMode, selectedItems=None):
        if selectedItems is None:
            return self.applyComponentState(state, applyMode=applyMode)
        if not self.setupModeGroupedScan:
            return [ComponentStateRefusal('This scan panel supports All settings only; scan state was not applied.')]
        if self._scanStateRestoreBusy():
            return [ComponentStateRefusal('A scan acquisition is active; scan parameters were not changed.',
                                          operation='restore', code='acquisition_active')]
        try:
            merged = scanGroups.merge(self.getComponentState(), state, selectedItems, for_apply=True)
            merged = self._prepareMergedScanSetupState(merged)
        except (ValueError, TypeError, KeyError, IndexError, ArithmeticError) as error:
            return [ComponentStateRefusal(f'Scan state was not applied: {error}')]
        return self.applyComponentState(merged, applyMode=applyMode)

    def mergeSetupModeState(self, oldState, candidateState, *, selectedParts=None):
        if selectedParts is None:
            return copy.deepcopy(candidateState)
        return scanGroups.merge(oldState, candidateState, selectedParts)

    def describeSetupModeUpdate(self, oldState, candidateState):
        # All settings intentionally remains a full snapshot, including any
        # controller-specific extras that do not belong to these three groups.
        if not self.setupModeGroupedScan or scanGroups.MARKER not in (oldState or {}):
            return super().describeSetupModeUpdate(oldState, candidateState)
        old = scanGroups.group_values(oldState)
        new = scanGroups.group_values(candidateState)
        sections = []
        for item, label in scanGroups.GROUPS.items():
            if item not in old and item not in new:
                continue
            before, after = old.get(item), new.get(item)
            changed = before != after
            oldLines = self.describeComponentState(before or {}) if before else []
            newLines = self.describeComponentState(after or {}) if after else []
            lines = ([f'- {line.strip()}' for line in oldLines if line not in newLines] +
                     [f'+ {line.strip()}' for line in newLines if line not in oldLines]) if changed else []
            if changed and not lines:
                lines = describe_state_changes(before, after)
            sections.append({'id': item, 'label': label, 'changed': changed, 'lines': lines})
        return {'changed': any(s['changed'] for s in sections), 'lines': [],
                'sections': sections, 'itemScoped': True, 'notice': None}

    def getSetupModeItemValueText(self, item, value):
        if item == scanGroups.GEOMETRY:
            return self.getSetupModeCompactSummary(value).removeprefix('Scan · ')
        if item == scanGroups.PULSES:
            analog = value.get('analogParameterDict') or {}
            digital = value.get('digitalParameterDict') or {}
            dwell = analog.get('sequence_time', digital.get('sequence_time'))
            devices = digital.get('target_device') or []
            parts = [self._fmtMilliseconds(dwell)] if dwell is not None else []
            if devices:
                parts.append(', '.join(map(str, devices)))
            if digital.get('n_linesteps') is not None:
                parts.append(f"{digital['n_linesteps']} line step(s)")
            return ' · '.join(parts) or 'Captured pulse program'
        if item == scanGroups.MODE:
            return ' · '.join(line.strip() for line in self._summarizeSavedScanMode(value.get('mode') or {}))
        return None

    def applyComponentState(self, state: dict, *, applyMode: ComponentStateApplyMode) -> list[str]:
        """Apply scan parameter dictionaries from component state.
        
        CRITICAL SAFETY INVARIANT: This method MUST NEVER start a scan in either mode.
        It only restores scan parameters (analogParameterDict, digitalParameterDict, mode flags).
        Starting a scan requires explicit user action (runScan/runScanAdvanced).
        
        Args:
            state: Component state dict from getComponentState().
            applyMode: STARTUP_RESTORE or SETUP_MODE_APPLY (behavior is identical for scan params).
        
        Returns:
            List of warning strings for recoverable issues.
        """
        warnings = []

        if self._scanStateRestoreBusy():
            return [ComponentStateRefusal('Scan is currently running; scan parameters were not changed.' if self.isRunning else 'A scan acquisition is active; scan parameters were not changed.',
                                          operation='restore', code='acquisition_active')]

        if not isinstance(state, dict):
            return [ComponentStateRefusal('Saved scan state is not a dictionary.')]

        if scanGroups.MARKER in state:
            return [ComponentStateRefusal('A grouped Scan snapshot requires explicit item ownership; not applied.')]

        refusal = self._unsupportedStateFeatureRefusal(state)
        if refusal:
            return [ComponentStateRefusal(refusal)]

        savedWidgetType = state.get('scanWidgetType')
        currentWidgetType = getattr(getattr(self._setupInfo, 'scan', None), 'scanWidgetType', None)
        if savedWidgetType and currentWidgetType and savedWidgetType != currentWidgetType:
            # A note: the scan is applied all the same.
            warnings.append(RestoreWarning(
                f'Saved scan widget type "{savedWidgetType}" differs from current '
                f'"{currentWidgetType}".', critical=False
            ))

        analogParameterDict = copy.deepcopy(state.get('analogParameterDict', {}))
        digitalParameterDict = copy.deepcopy(state.get('digitalParameterDict', {}))

        if not isinstance(analogParameterDict, dict):
            return warnings + [ComponentStateRefusal('Saved analog scan parameters are not a dictionary.')]
        if not isinstance(digitalParameterDict, dict):
            return warnings + [ComponentStateRefusal('Saved digital scan parameters are not a dictionary.')]

        for parameters, key in ((analogParameterDict, 'target_device'),
                                (analogParameterDict, 'scan_dim_target_device'),
                                (digitalParameterDict, 'target_device')):
            if key in parameters and not isinstance(parameters[key], (list, tuple)):
                return warnings + [ComponentStateRefusal(f'Saved scan device selection {key!r} is invalid.')]

        missingPositioners = self._getMissingScanDevices(
            analogParameterDict.get('target_device', []),
            set(self.positioners.keys())
        )
        if missingPositioners:
            warnings.append(ComponentStateRefusal(
                f'Missing scan positioner(s): {", ".join(missingPositioners)}. '
                'Scan state was not applied.'
            ))
            return warnings

        scanDimDevices = analogParameterDict.get('scan_dim_target_device', [])
        missingScanDims = self._getMissingScanDevices(scanDimDevices, set(self.positioners.keys()))
        if missingScanDims:
            warnings.append(ComponentStateRefusal(
                f'Missing scan dimension positioner(s): {", ".join(missingScanDims)}. '
                'Scan state was not applied.'
            ))
            return warnings

        missingTTLDevices = self._getMissingScanDevices(
            digitalParameterDict.get('target_device', []),
            set(self.TTLDevices.keys())
        )
        if missingTTLDevices:
            warnings.append(ComponentStateRefusal(
                f'Missing TTL device(s): {", ".join(missingTTLDevices)}. '
                'Scan state was not applied.'
            ))
            return warnings

        positionersScan = state.get(
            'positionersScan',
            analogParameterDict.get('scan_dim_target_device', self._positionersScan)
        )
        if positionersScan is not None and not isinstance(positionersScan, (list, tuple)):
            return warnings + [ComponentStateRefusal('Saved scan dimension selection is invalid; scan state was not applied.')]
        mode = state.get('mode', {}) or {}
        if not isinstance(mode, dict):
            return warnings + [ComponentStateRefusal('Saved scan mode is not a dictionary.')]
        self._analogParameterDict = analogParameterDict
        self._digitalParameterDict = digitalParameterDict
        if isinstance(positionersScan, (list, tuple)):
            self._positionersScan = list(positionersScan)
        try:
            if mode.get('scanMode') is True and hasattr(self._widget, 'setScanMode'):
                self._widget.setScanMode()
            elif mode.get('contLaserMode') is True and hasattr(self._widget, 'setContLaserMode'):
                self._widget.setContLaserMode()

            if mode.get('repeatEnabled') is not None and hasattr(self._widget, 'setRepeatEnabled'):
                self._widget.setRepeatEnabled(bool(mode['repeatEnabled']))
            if mode.get('progressEnabled') is not None and hasattr(self._widget, 'setProgressEnabled'):
                self._widget.setProgressEnabled(bool(mode['progressEnabled']))

            self.setParameters()
            self.signalDict = None
            self.scanInfoDict = None

            try:
                self.updateScanStageAttrs()
                self.updateScanTTLAttrs()
            except Exception:
                self._logger.error('Failed to update shared scan attributes after component state apply')
                self._logger.error(traceback.format_exc())
                warnings.append(
                    'Scan parameters were applied, but shared scan attributes could not be updated.'
                )
        except Exception as e:
            self._logger.error('Failed to apply scan component state')
            self._logger.error(traceback.format_exc())
            warnings.append(ComponentStateRefusal(f'Failed to apply scan state: {e}'))

        return warnings

    def getSetupModeCompactSummary(self, state: dict) -> str:
        """Scanner-agnostic, saved-only overview for the Setup Mode Manager.

        Scanner-specific controllers can override this hook. Avoid assuming
        units or the XY/YZ mapping of a particular scanner implementation.
        """
        state = state or {}
        analog = state.get('analogParameterDict') or {}
        title = state.get('scanWidgetType') or state.get('controller') or 'Scan'
        parts = [str(title)]
        axes = state.get('positionersScan') or analog.get('scan_dim_target_device')
        if axes:
            if isinstance(axes, (list, tuple)):
                parts.append('axes: ' + ', '.join(map(str, axes)))
            else:
                parts.append('axes: ' + str(axes))
        steps = analog.get('axis_step_size')
        if steps is not None and steps != []:
            if isinstance(steps, (list, tuple)):
                parts.append('steps: ' + ', '.join(map(str, steps)))
            else:
                parts.append('step: ' + str(steps))
        if not axes and not steps and isinstance(state.get('mode'), dict):
            scanMode = state['mode'].get('scanMode')
            if scanMode is not None:
                parts.append('mode: ' + str(scanMode))
        return ' · '.join(parts[:3])

    def describeComponentState(self, state: dict) -> list[str]:
        """Generate a human-readable summary of a saved scan state.
        
        Lifted from SetupModesController._summarizeSavedScanState and helpers.
        """
        if not isinstance(state, dict) or not state:
            return ["  no scan state"]

        if scanGroups.MARKER in state:
            lines = []
            for item, value in scanGroups.group_values(state).items():
                lines.append(f'  {scanGroups.GROUPS[item]}:')
                lines.extend('  ' + line for line in self.describeComponentState(value))
            return lines or ['  no scan state']

        analog = state.get("analogParameterDict") or {}
        digital = state.get("digitalParameterDict") or {}
        mode = state.get("mode") or {}
        summaries = []

        if state.get("controller"):
            summaries.append(f"  controller: {self._fmt(state.get('controller'))}")
        if state.get("scanWidgetType"):
            summaries.append(f"  widget type: {self._fmt(state.get('scanWidgetType'))}")

        modeLines = self._summarizeSavedScanMode(mode)
        if modeLines:
            summaries.append("  mode:")
            summaries.extend(modeLines)

        sequenceTime = analog.get("sequence_time", digital.get("sequence_time"))
        if sequenceTime is not None:
            summaries.append(f"  sequence time: {self._fmt(sequenceTime)}")

        scanDimensions = state.get("positionersScan") or analog.get("scan_dim_target_device")
        if scanDimensions:
            summaries.append(f"  scan dimensions: {self._fmt(scanDimensions)}")

        axisLines = self._summarizeSavedScanAxes(analog)
        if axisLines:
            summaries.append("  axes:")
            summaries.extend(axisLines)

        digitalOverviewLines = self._summarizeSavedScanDigitalOverview(digital)
        if digitalOverviewLines:
            summaries.append("  digital:")
            summaries.extend(digitalOverviewLines)

        ttlLines = self._summarizeSavedScanTTL(digital)
        if ttlLines:
            summaries.append("  TTL:")
            summaries.extend(ttlLines)

        analogExtraLines = self._summarizeSavedScanExtras(
            analog,
            {
                "target_device", "axis_length", "axis_step_size",
                "axis_centerpos", "axis_startpos", "scan_dim_target_device",
                "sequence_time",
            }
        )
        if analogExtraLines:
            summaries.append("  analog extras:")
            summaries.extend(analogExtraLines)

        digitalExtraLines = self._summarizeSavedScanExtras(
            digital,
            {
                "target_device", "TTL_start", "TTL_end", "TTL_sequence",
                "TTL_sequence_axis", "sequence_time", "n_linesteps", "Nx", "Ny",
                "advanced_mode", "linestep_enable", "pulse_starts_s",
                "pulse_ends_s", "linestep_power_percent",
            }
        )
        if digitalExtraLines:
            summaries.append("  digital extras:")
            summaries.extend(digitalExtraLines)

        return summaries or ["  no scan state"]

    def getComponentStateHazards(
        self,
        state: dict,
        *,
        applyMode: ComponentStateApplyMode,
        context: dict | None = None,
    ) -> list[dict]:
        """Identify potential hazards in a saved scan state.
        
        Scan parameters carry no laser-power-like hazards; laser hazards belong
        to the Laser component. Returns an empty list.
        """
        return []

    def _summarizeSavedScanMode(self, mode):
        """Lifted from SetupModesController."""
        if not isinstance(mode, dict):
            return []

        labels = {
            "repeatEnabled": "repeat",
            "scanMode": "scan mode",
            "contLaserMode": "continuous laser mode",
            "progressEnabled": "progress bar",
        }
        summaries = []
        for key in ("repeatEnabled", "scanMode", "contLaserMode", "progressEnabled"):
            value = mode.get(key)
            if value is not None:
                summaries.append(f"    {labels[key]}: {self._fmt(value)}")
        return summaries

    def _summarizeSavedScanAxes(self, analog):
        """Lifted from SetupModesController."""
        if not isinstance(analog, dict):
            return []

        devices = analog.get("target_device") or []
        if not isinstance(devices, list):
            devices = [devices]

        axisKeys = [
            ("length", "axis_length"),
            ("step", "axis_step_size"),
            ("center", "axis_centerpos"),
            ("start", "axis_startpos"),
        ]
        maxAxisCount = max(
            [len(devices)]
            + [
                len(analog.get(key) or [])
                for _, key in axisKeys
                if isinstance(analog.get(key), list)
            ]
        )

        summaries = []
        for index in range(maxAxisCount):
            device = self._scanListValue(devices, index, f"axis {index + 1}")
            parts = []
            for label, key in axisKeys:
                value = self._scanListValue(analog.get(key), index)
                if value is not None:
                    parts.append(f"{label} {self._fmt(value)}")

            if parts:
                summaries.append(f"    {device}: " + ", ".join(parts))

        return summaries

    def _summarizeSavedScanDigitalOverview(self, digital):
        """Lifted from SetupModesController."""
        if not isinstance(digital, dict):
            return []

        labels = {
            "Nx": "Nx",
            "Ny": "Ny",
            "n_linesteps": "line steps",
            "advanced_mode": "advanced mode",
        }
        summaries = []
        for key in ("Nx", "Ny", "n_linesteps", "advanced_mode"):
            if key in digital:
                summaries.append(f"    {labels[key]}: {self._fmt(digital.get(key))}")
        return summaries

    def _summarizeSavedScanTTL(self, digital):
        """Lifted from SetupModesController."""
        if not isinstance(digital, dict):
            return []

        deviceNames = self._scanTTLDeviceNames(digital)
        if not deviceNames:
            return []

        summaries = []
        for index, deviceName in enumerate(deviceNames):
            parts = []

            ttlStart = self._scanListValue(digital.get("TTL_start"), index)
            ttlEnd = self._scanListValue(digital.get("TTL_end"), index)
            if ttlStart is not None:
                parts.append(f"start {self._fmtMilliseconds(ttlStart)}")
            if ttlEnd is not None:
                parts.append(f"end {self._fmtMilliseconds(ttlEnd)}")

            ttlSequence = self._scanListValue(digital.get("TTL_sequence"), index)
            ttlAxis = self._scanListValue(digital.get("TTL_sequence_axis"), index)
            if ttlSequence is not None:
                parts.append(f"sequence {self._fmtShort(ttlSequence)}")
            if ttlAxis is not None:
                parts.append(f"axis {self._fmtShort(ttlAxis)}")

            self._appendDictTTLPart(parts, digital.get("linestep_enable"), deviceName, "enabled")
            self._appendDictTTLPart(
                parts, digital.get("pulse_starts_s"), deviceName, "starts",
                formatter=self._fmtMilliseconds
            )
            self._appendDictTTLPart(
                parts, digital.get("pulse_ends_s"), deviceName, "ends",
                formatter=self._fmtMilliseconds
            )
            self._appendDictTTLPart(
                parts, digital.get("linestep_power_percent"), deviceName, "power"
            )

            summaries.append(f"    {deviceName}: " + (", ".join(parts) if parts else "saved"))

        return summaries

    def _scanTTLDeviceNames(self, digital):
        """Lifted from SetupModesController."""
        names = []

        targetDevices = digital.get("target_device") or []
        if not isinstance(targetDevices, list):
            targetDevices = [targetDevices]
        names.extend([name for name in targetDevices if name is not None])

        for key in ("linestep_enable", "pulse_starts_s", "pulse_ends_s", "linestep_power_percent"):
            value = digital.get(key)
            if isinstance(value, dict):
                names.extend(value.keys())

        uniqueNames = []
        seen = set()
        for name in names:
            key = str(name)
            if key in seen:
                continue
            uniqueNames.append(name)
            seen.add(key)

        return uniqueNames

    def _appendDictTTLPart(self, parts, valuesByDevice, deviceName, label, formatter=None):
        """Lifted from SetupModesController."""
        if not isinstance(valuesByDevice, dict) or deviceName not in valuesByDevice:
            return
        formatter = formatter or self._fmtShort
        parts.append(f"{label} {formatter(valuesByDevice.get(deviceName))}")

    def _summarizeSavedScanExtras(self, values, excludedKeys):
        """Lifted from SetupModesController."""
        if not isinstance(values, dict):
            return []

        summaries = []
        for key in sorted(set(values.keys()) - set(excludedKeys), key=str):
            summaries.append(f"    {key}: {self._fmtShort(values.get(key))}")
        return summaries

    def _scanListValue(self, value, index, default=None):
        """Lifted from SetupModesController."""
        if isinstance(value, list):
            if 0 <= index < len(value):
                return value[index]
            return default
        return value if value is not None else default

    def _fmt(self, value):
        """Lifted from SetupModesController."""
        if value is None:
            return "None"
        if isinstance(value, bool):
            return self._onOff(value)
        if isinstance(value, float):
            return f"{value:.4g}"
        if isinstance(value, (list, tuple)):
            return "[" + ", ".join(self._fmt(item) for item in value) + "]"
        return str(value)

    def _fmtShort(self, value, maxLength=140):
        """Lifted from SetupModesController."""
        text = self._fmt(value)
        if len(text) <= maxLength:
            return text
        return text[:maxLength - 3] + "..."

    def _fmtMilliseconds(self, value):
        """Lifted from SetupModesController."""
        if isinstance(value, (list, tuple)):
            return "[" + ", ".join(self._fmtMilliseconds(item) for item in value) + "]"

        seconds = self._asFloat(value)
        if seconds is None:
            return self._fmtShort(value)

        return f"{self._fmtDecimal(seconds * 1000)} ms"

    def _fmtDecimal(self, value):
        """Lifted from SetupModesController."""
        text = f"{value:.6f}".rstrip("0").rstrip(".")
        return "0" if text in ("", "-0") else text

    def _onOff(self, value):
        """Lifted from SetupModesController."""
        return "ON" if bool(value) else "OFF"

    def _asFloat(self, value):
        """Lifted from SetupModesController."""
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _getMissingScanDevices(self, deviceNames, availableNames):
        missing = []
        for deviceName in deviceNames or []:
            if deviceName in (None, 'None'):
                continue
            if deviceName not in availableNames:
                missing.append(str(deviceName))
        return sorted(set(missing))

_attrCategoryStage = 'ScanStage'
_attrCategoryTTL = 'ScanTTL'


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


def _positionerNamed(master, name):
    """The positioner manager called ``name``. One that failed to start is
    named with its reason (``getDevice``) instead of a bare KeyError."""
    positioners = master.positionersManager
    getDevice = getattr(positioners, 'getDevice', None)
    return getDevice(name) if callable(getDevice) else positioners[name]


def _missingDevices(master, *, detector=None, positioner=None):
    """Reasons for the devices a controller's setup section names that did not
    start (or do not exist); an empty list when all are there. The reason of a
    device that failed at startup is its failure."""
    reasons = []
    for label, group, name in (('detector', 'detectorsManager', detector),
                               ('positioner', 'positionersManager', positioner)):
        if not name:
            continue
        devices = getattr(master, group, None)
        getDevice = getattr(devices, 'getDevice', None)
        try:
            if callable(getDevice):
                getDevice(name)
            else:
                devices[name]
        except Exception as error:
            reasons.append(f'{label} {name!r}: {error}')
    return reasons
