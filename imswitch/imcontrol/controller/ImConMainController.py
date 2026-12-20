import dataclasses
import functools
import os
from pathlib import Path
from typing import Any, Dict

import h5py
from qtpy import QtCore, QtWidgets
import zarr

from imswitch.imcommon.controller import MainController, PickDatasetsController
from imswitch.imcommon.model import (
    dirtools, ostools, initLogger, generateAPI, generateShortcuts, SharedAttributes,
    isCriticalRestoreWarning,
    memory_limits,
    shutdownState,
)
from imswitch.imcommon.framework import Thread
from imswitch.imcommon.model.zarr_compat import data_group_names
from .server.ImSwitchServer import ImSwitchServer
from imswitch.imcontrol.model import configfiletools, getWidgetStatePersistence
from imswitch.imcontrol.model.resources import get_resource_registry
from imswitch.imcontrol.view import guitools
from .controllers import resolve_controller
from .CommunicationChannel import CommunicationChannel
from .MasterController import MasterController
from .PickSetupController import PickSetupController
from .SetupModeController import SetupModeController
from .SmartMicroscopyModeService import SmartMicroscopyModeService
from imswitch.imcommon.controller.ShortcutManager import ShortcutManager
from .basecontrollers import ImConWidgetControllerFactory
from .runtime_panels import PanelService, reportStartupProblems


_SERVER_THREAD_STOP_TIMEOUT_MS = 5000
#: How long shutdown waits for hardware commands still in flight.
_BUSY_BACKEND_WAIT_S = 5.0

# Seconds a startup/shutdown message box waits for a person before it answers
# itself; any key or mouse activity inside the box restarts the countdown.
_UNATTENDED_DIALOG_TIMEOUT_S = 30


def _activeSetupPath(options):
    """ Where this session's setup file lives, resolved, or None.

    Resolved because it is compared against paths the config editor wrote, and
    the same file can be spelled several ways. None rather than raising: this
    is bookkeeping for a menu item, and nothing about it is worth stopping
    imcontrol from starting over.
    """
    try:
        return str(Path(configfiletools.getSetupFilePath(options.setupFileName)).resolve())
    except Exception:  # noqa: BLE001
        return None


class ImConMainController(MainController):
    def __init__(self, options, setupInfo, mainView, moduleCommChannel):
        self.__logger = initLogger(self)
        self.__logger.info('Initializing')

        self.__options = options
        self.__setupInfo = setupInfo
        self.__mainView = mainView
        self._moduleCommChannel = moduleCommChannel

        # Connect view signals
        self.__mainView.sigLoadParamsFromHDF5.connect(self.loadParamsFromHDF5)
        self.__mainView.sigLoadParamsFromZarr.connect(self.loadParamsFromZarr)
        self.__mainView.sigPickSetup.connect(self.pickSetup)
        self.__mainView.sigClosing.connect(self.closeEvent)
        self.__mainView.sigSaveWidgetState.connect(self.saveWidgetState)
        self.__mainView.sigLoadWidgetState.connect(self.loadWidgetState)
        self.__mainView.sigOpenShortcutEditor.connect(self.openShortcutEditor)
        self.__mainView.sigOpenSessionNotes.connect(self.openSessionNotes)
        self.__mainView.sigOpenConfigEditor.connect(self.openConfigEditor)
        self.__mainView.sigOpenScanCapabilities.connect(self.openScanCapabilities)
        self.__mainView.sigOpenDeviceStore.connect(self.openDeviceStore)
        self.__mainView.sigOpenMemoryLimits.connect(self.openMemoryLimits)
        self.__mainView.memoryLimitsDialog.sigSaveRequested.connect(self.saveMemoryLimits)
        self.__mainView.sigOpenRecordingFolder.connect(self.openRecordingFolder)
        self.__mainView.sigOpenAfterRecording.connect(self.openAfterRecording)
        self.__mainView.sigSaveLayoutAs.connect(self.saveLayoutAs)
        self.__mainView.sigSwitchLayout.connect(self.switchLayout)
        self.__mainView.sigDeleteLayout.connect(self.deleteLayout)
        self.__mainView.afterRecordingDialog.sigSaveRequested.connect(self.saveAfterRecording)
        self.__mainView.afterRecordingDialog.sigDiscardHeldRequested.connect(self.discardHeldScripts)
        self.__mainView.recordingFolderDialog.sigSaveRequested.connect(self.saveRecordingFolder)
        self.__mainView.sigOpenStorageProfiles.connect(self.openStorageProfiles)
        self.__mainView.storageProfilesDialog.sigProfilesChanged.connect(
            self.storageProfilesChanged)
        self.__mainView.sigOpenSetupFolder.connect(self.openSetupFolder)
        self.__mainView.setupFolderDialog.sigSaveRequested.connect(self.saveSetupFolder)
        self.__mainView.sessionNotesDialog.sigNotesChanged.connect(self.setSessionNote)

        # The Config Studio, while it is open. One window at a time: a second
        # copy of the same file in a second editor is how edits get lost.
        self.__configEditor = None
        # The setup file this session is running on, resolved once here. What
        # the options file says can change underneath us -- the editor itself
        # can change it -- but this process keeps running what it loaded at
        # startup, and that is what the restart prompt has to reason about.
        self.__activeSetupPath = _activeSetupPath(options)

        # Init communication channel and master controller
        self.__commChannel = CommunicationChannel(self, self.__setupInfo)
        self.__masterController = None
        self.__factory = None
        self.__masterController = MasterController(self.__setupInfo, self.__commChannel,
                                                   self._moduleCommChannel)
        # The storage profile is a property of this computer (Options.recording),
        # adopted by the recorder; it is resolved, and refused if unusable, when
        # a recording or snap starts.
        recordingManager = getattr(self.__masterController, 'recordingManager', None)
        if hasattr(recordingManager, 'setStorageProfile'):
            recordingManager.setStorageProfile(
                getattr(getattr(options, 'recording', None), 'storageProfile', None))
        # The lab's metadata template (user folder): its fields are filled in
        # under Session notes, and a required one left empty refuses a file.
        from imswitch.imcontrol.model import metadata_template as _template
        self.__metadataTemplate = _template.load_template()
        for problem in self.__metadataTemplate.problems:
            self.__logger.warning(f'Metadata template: {problem}')
        if hasattr(recordingManager, 'addStartCheck') and self.__metadataTemplate.required:
            recordingManager.addStartCheck(
                lambda: _template.refusal(self.__metadataTemplate, self.__commChannel.sharedAttrs.snapshot()))
        self.__mainView.sessionNotesDialog.setTemplate(self.__metadataTemplate)
        self.__mainView.sessionNotesDialog.sigFieldChanged.connect(self.__commChannel.setSessionField)
        self.__commChannel.placement = self._createPlacementService()

        # List of Controllers for the GUI Widgets
        self.__factory = ImConWidgetControllerFactory(
            self.__setupInfo, self.__masterController, self.__commChannel, self._moduleCommChannel
        )
        self.pickSetupController = self.__factory.createController(
            PickSetupController, self.__mainView.pickSetupDialog
        )
        self.pickDatasetsController = self.__factory.createController(
            PickDatasetsController, self.__mainView.pickDatasetsDialog
        )
        self.hardwareStatusController = self.__factory.createController(
            resolve_controller('HardwareStatusController'), self.__mainView.hardwareStatusWidget
        )

        # What start-up has to tell the user (devices that did not start,
        # panels left out, settings and calibrations not applied, fallbacks):
        # one list, shown on the Image viewer's welcome background, in a
        # non-blocking notice in the window and in Hardware status, kept in
        # step with every reconnect.
        self._startupCollector()
        self._reportSetupFileFixes()
        self.hardwareStatusController.addRefreshListener(self._updateHardwareNotice)
        dismissSignal = getattr(self.__mainView.hardwareStatusWidget,
                                'sigStartupDismissRequested', None)
        if dismissSignal is not None:
            dismissSignal.connect(self._dismissStartupMessages)
        self._updateHardwareNotice(self.__masterController.deviceSupervisor.getHardwareStatuses())

        self.controllers = {}

        # One controller per panel the view built -- through the same code
        # that adds a panel while running (runtime_panels.PanelService). A
        # non-core panel that fails is left out and reported below.
        self.__panels = PanelService(
            view=self.__mainView, factory=self.__factory, setupInfo=self.__setupInfo,
            master=self.__masterController, controllers=self.controllers,
            activeSetupPath=self.__activeSetupPath,
        )
        self.__panels.buildStartupControllers()
        #: Panels that could not be built (widgetKey -> error: their widget or
        #: their controller). One mechanism: PanelService left them out; they
        #: are named in the startup message (reportStartupProblems, below) and
        #: in the hardware notice, which the device startup report feeds and
        #: every Hardware status refresh (reconnects) updates
        #: (fix/startup-device-failures).
        self.failedPanels = dict(self.__panels.startupProblems())
        if self.failedPanels:
            self._updateHardwareNotice(
                self.__masterController.deviceSupervisor.getHardwareStatuses())

        self.setupModeController = SetupModeController(self.controllers, self.__setupInfo)
        for controller in self.controllers.values():
            setter = getattr(controller, 'setSetupModeController', None)
            if callable(setter):
                setter(self.setupModeController)

        if 'SetupModes' in self.controllers and 'SLMs' in self.controllers:
            self.controllers['SetupModes'].setSlmHostBridge(
                self.controllers['SLMs'].slm_host_bridge)

        # Smart microscopy mode-switching service. Event controllers receive the
        # handle here; Phase 3 decides when they start using it for transitions.
        self.smartModeService = SmartMicroscopyModeService(
            self.setupModeController,
            getattr(self.__setupInfo, 'smartMicroscopyModes', None),
            policyConfig=getattr(self.__setupInfo, 'smartMicroscopyModePolicies', None),
        )
        for controller in self.controllers.values():
            if hasattr(controller, 'setSmartModeService'):
                controller.setSmartModeService(self.smartModeService)

        # Create API-only controllers (no widget needed)
        # WorkflowFacadeController provides build_facade_from_master via API
        self.workflowFacadeController = self.__factory.createController(
            resolve_controller('WorkflowFacadeController'),
            widget=None,  # API-only, no widget
        )
        
        # ReservationController exports reserve(): exclusive, owner-bound
        # control of audited devices for scripts and measurement runs.
        self.reservationController = self.__factory.createController(
            resolve_controller('ReservationController'),
            widget=None,  # API-only, no widget
        )

        # InstrumentsController exports the setup's instruments to scripts:
        # list / connect / read, and the laser power LUT procedure.
        # With the Instruments panel it is that panel's controller already.
        self.instrumentsController = self.controllers.get('Instruments')
        if self.instrumentsController is None:
            self.instrumentsController = self.__factory.createController(
                resolve_controller('InstrumentsController'),
                widget=None,  # API-only, no widget
            )

        # Replay: loads the settings stored in a recording into this setup
        # (File menu and API), and publishes the setup identity recordings carry.
        self.replayController = self.__factory.createController(
            resolve_controller('ReplayController'),
            getattr(self.__mainView, 'replaySettingsDialog', None),
        )
        self.replayController.setControllers(self.controllers)
        self.replayController.setSetupName(getattr(options, 'setupFileName', None))
        self.replayController.publishSetupMetadata()

        # After recording (Preferences > After recording…): follows the files a
        # recording or snap wrote and runs the user's actions on them. API-only.
        self.afterRecordingController = self.__factory.createController(
            resolve_controller('AfterRecordingController'), widget=None,
            setupName=getattr(options, 'setupFileName', None),
        )
        self.afterRecordingController.setStatusLine(
            self.__mainView.showStatusLine, self.__mainView.showPersistentStatus)
        self.afterRecordingController.setControllers(self.controllers)
        self.refreshLayoutsMenu()

        # Calibrations window (Hardware → Calibrations…): swaps go through the
        # Laser panel's controller, which owns the swap rules.
        self.calibrationsController = self.__factory.createController(
            resolve_controller('CalibrationsController'), self.__mainView.calibrationsWidget,
            laserController=self.controllers.get('Laser'),
        )

        # Laser emission indicator (top right of the menu bar): the shared
        # 'Enabled' attributes and the scan lifecycle; it switches nothing.
        # Built for every setup with lasers, Laser panel or not: a panel added
        # later publishes its lasers then, and until a laser has published a
        # state the indicator says "unknown", never "off".
        self.emissionIndicatorBridge = None
        indicator = getattr(self.__mainView, 'emissionIndicator', None)
        if getattr(self.__setupInfo, 'lasers', None) and indicator is not None:
            from .emission_indicator import EmissionIndicatorBridge
            self.emissionIndicatorBridge = EmissionIndicatorBridge(
                self.__commChannel, self.__setupInfo, indicator,
                parent=self.__mainView)
            indicator.show()

        # Right-click actions of the live view; the panels are looked up when
        # the menu is built, so none is needed here.
        self.viewerActions = None
        imageWidget = self.__mainView.widgets.get('Image')
        if imageWidget is not None and getattr(imageWidget, 'viewerActions', None) is not None:
            from .viewer_actions_imcontrol import ImControlViewerActions
            self.viewerActions = ImControlViewerActions(
                imageWidget, self.controllers, self.__mainView.widgets,
                self.__masterController, self.__setupInfo)
            # One Python file per extra menu entry (<ImSwitchConfig>/viewer_actions/).
            from types import SimpleNamespace
            from imswitch.imcommon.model.viewer_actions import UserActionLoader
            self._userViewerActions = UserActionLoader(
                imageWidget.viewerActions, 'imcontrol',
                lambda: SimpleNamespace(imcontrol=self.api))

        # Measure calibration window (Hardware → Measure calibration…): the
        # scripting API's calibration measurements, from a window.
        self.calibrationRunController = self.__factory.createController(
            resolve_controller('CalibrationRunController'), self.__mainView.calibrationRunWidget,
            instrumentsController=self.instrumentsController,
            calibrationsController=self.calibrationsController,
            setupModeController=self.setupModeController,
        )

        # Detector placement window and Transforms menu. Never stops start-up.
        self.placementController = self._createPlacementController()

        # Generate API
        self.__api = None
        apiObjs = (
            list(self.controllers.values())
            + [self.setupModeController, self.__commChannel,
               self.workflowFacadeController, self.reservationController,
               self.replayController,
               self.calibrationsController, self.calibrationRunController]
            + ([self.placementController] if self.placementController is not None else [])
            + ([self.instrumentsController]
               if self.instrumentsController not in self.controllers.values() else [])
        )
        self.__api = generateAPI(
            apiObjs,
            missingAttributeErrorMsg=lambda attr: f'The imcontrol API does either not have any'
                                                  f' method {attr}, or the widget that defines it'
                                                  f' is not included in your currently active'
                                                  f' hardware setup file.'
        )
        # Generate Shortcuts via ShortcutManager
        shorcutObjs = []
        shorcutObjs.extend(self.__mainView.widgets.values())
        shorcutObjs.extend(self.controllers.values())
        
        # Scan positioner managers (includes GRBLStageManager, etc.)
        for _, positionerMgr in self.__masterController.positionersManager:
            shorcutObjs.append(positionerMgr)
        
        # Additional manager types can be added here as needed
        
        # Build catalog from decorated methods
        catalog = generateShortcuts(shorcutObjs)
        
        # Create ShortcutManager and wire it up
        self.__shortcutManager = ShortcutManager()
        self.__shortcutManager.collect(catalog)
        
        # Register menu actions (Phase 3a migration)
        from imswitch.imcommon.model import ShortcutScope
        self.__shortcutManager.registerAction(
            actionId='app.loadParams',
            displayName='Load parameters from HDF5',
            callback=lambda: self.__mainView.sigLoadParamsFromHDF5.emit(),
            defaultKeySequence='Ctrl+P',
            scope=ShortcutScope.Window,
            owner=self.__mainView
        )
        self.__shortcutManager.registerAction(
            actionId='app.loadParamsZarr',
            displayName='Load parameters from Zarr',
            callback=lambda: self.__mainView.sigLoadParamsFromZarr.emit(),
            defaultKeySequence='Ctrl+Alt+P',
            scope=ShortcutScope.Window,
            owner=self.__mainView
        )
        self.__shortcutManager.registerAction(
            actionId='app.saveWidgetStates',
            displayName='Save Widget States',
            callback=lambda: self.__mainView.sigSaveWidgetState.emit(),
            defaultKeySequence='Ctrl+Shift+S',
            scope=ShortcutScope.Window,
            owner=self.__mainView
        )
        self.__shortcutManager.registerAction(
            actionId='app.loadWidgetStates',
            displayName='Load Widget States',
            callback=lambda: self.__mainView.sigLoadWidgetState.emit(),
            defaultKeySequence='Ctrl+Shift+L',
            scope=ShortcutScope.Window,
            owner=self.__mainView
        )
        
        # Register LeicaStand F2 toggle (Phase 3b migration)
        if 'LeicaStand' in self.controllers:
            leicaController = self.controllers['LeicaStand']
            if hasattr(leicaController, '_widget') and hasattr(leicaController, 'toggleMode'):
                self.__shortcutManager.registerAction(
                    actionId='leica.toggleMode',
                    displayName='Leica: toggle mode',
                    callback=leicaController.toggleMode,
                    defaultKeySequence='F2',
                    scope=ShortcutScope.Window,
                    owner=leicaController._widget
                )
        
        # Register per-positioner axis jog actions (Phase 3c migration)
        self._registerPositionerJogActions()

        # Positioner-wide actions live in the same global shortcut catalog as jog actions.
        if 'Positioner' in self.controllers:
            positionerController = self.controllers['Positioner']
            positionerWidget = positionerController._widget
            self.__shortcutManager.registerAction(
                actionId='positioner.toggleCoarseFine',
                displayName='Positioner: toggle coarse/fine',
                callback=positionerController.toggleStepMode,
                defaultKeySequence=None,
                scope=ShortcutScope.Application,
                owner=positionerWidget,
                initiallyBound=False,
            )
            if positionerController._getJoystickPositionerName() is not None:
                self.__shortcutManager.registerAction(
                    actionId='positioner.toggleJoystick',
                    displayName='Positioner: toggle joystick',
                    callback=positionerController.toggleJoystick,
                    defaultKeySequence=None,
                    scope=ShortcutScope.Application,
                    owner=positionerWidget,
                    initiallyBound=False,
                )
        
        self.__shortcutManager.loadConfigOverrides(self.__setupInfo.shortcuts)
        self.__shortcutManager.computeEffectiveBindings()
        self.__shortcutManager.build(self.__mainView.shortcutsMenu, self.__mainView)
        
        # Update File menu to show effective shortcuts
        self.__mainView.updateMenuActionShortcuts(self.__shortcutManager.getEffectiveBindings())

        # Only the visible module tab's shortcut set may be live: all module
        # tabs share one top-level window, so Window/Application-scoped
        # bindings from a hidden tab would collide with the visible module's.
        if hasattr(self.__mainView, 'sigModuleVisibilityChanged'):
            self.__mainView.sigModuleVisibilityChanged.connect(
                self.__shortcutManager.setBindingsEnabled
            )
            self.__shortcutManager.setBindingsEnabled(self.__mainView.isVisible())

        # Inject ShortcutManager into SetupModesController (Phase 3d)
        if 'SetupModes' in self.controllers:
            self.controllers['SetupModes'].setShortcutManager(
                self.__shortcutManager,
                self.__mainView.shortcutsMenu,
                self.__mainView
            )

        # Panels added later (View > Add panel…) get what startup gave these.
        self.__panels.attach(
            setupModeController=self.setupModeController,
            smartModeService=self.smartModeService,
            shortcutManager=self.__shortcutManager,
        )
        if hasattr(self.__mainView, 'sigOpenAddPanel'):
            self.__mainView.sigOpenAddPanel.connect(self.openAddPanel)

        # The panels only got their rows once their controllers ran, so the
        # dock proportions the view guessed while they were still empty are
        # re-derived here.  Before the saved layout is restored: a saved
        # layout wins over content-derived sizes.
        self.__mainView.applyContentAwareDockSizing()

        self.__guiLayoutStateAdapter = _GuiLayoutStateAdapter(self.__mainView)
        getWidgetStatePersistence().register('GuiLayout', self.__guiLayoutStateAdapter)

        # The setup's default scan (scan.defaultScan), before the saved
        # states: a scan saved for this setup wins over it.
        self._applyDefaultScan()
        self._applyEtSTEDTriggeredScan()

        # Auto-restore widget states after all controllers are ready
        try:
            restoreWarnings = []
            getWidgetStatePersistence().loadAllWidgetStates(
                'default', warnings_out=restoreWarnings
            )
            if restoreWarnings:
                self._showWidgetStateRestoreWarnings(
                    'Some settings could not be restored', restoreWarnings,
                    atStartup=True,
                )
        except Exception as e:
            self.__logger.warning(f'Failed to auto-restore widget states: {e}')

        # Reference-capable open-loop axes deliberately start unreferenced.
        # Arm the existing Positioner reference dialog now that all controllers
        # and persisted widget state are ready, but only show it once the module
        # itself is visible. Merely opening the dialog never commands hardware.
        self._armStartupReferenceDialog()

        # Everything is built and any saved layout has been applied: settle the
        # dock proportions once the window is actually on screen.
        self.__mainView.scheduleInitialDockLayout()

        # The panels left out are start-up messages already (failedPanels);
        # a message box only where nothing else can show them.
        if not self._startupMessagesReachUser():
            reportStartupProblems(
                self.__mainView, self.__panels.startupProblems(),
                lambda view, title, text: guitools.showWarning(
                    view, title, text, unattendedAfterS=_UNATTENDED_DIALOG_TIMEOUT_S),
            )

        if setupInfo.pyroServerInfo.active:
            self._serverWorker = ImSwitchServer(self.__api, setupInfo)
            self.__logger.debug(self.__api)
            self._thread = Thread()
            self._serverWorker.moveToThread(self._thread)
            self._thread.started.connect(self._serverWorker.run)
            self._thread.finished.connect(self._serverWorker.stop)
            self._thread.start()

    @staticmethod
    def _scanFileCandidates(name):
        """Where a scan named in a setup is looked for: a path as given, else
        the user's ``imcontrol_scans`` folder, then the shipped one."""
        from imswitch.imcommon.model import dirtools
        name = os.path.expanduser(str(name))
        return [name] if os.path.isabs(name) else [
            os.path.join(folder, 'imcontrol_scans', name + suffix)
            for folder in (dirtools.UserFileDirs.Root, dirtools.DataFileDirs.UserDefaults)
            for suffix in ('', '.json')]

    def _applyEtSTEDTriggeredScan(self):
        """Give the EtSTED panel the setup's ``etSTED.triggeredScan`` as the
        scan each event gets (the Scan panel keeps its own). Logged and
        skipped when it cannot be read."""
        name = getattr(getattr(self.__setupInfo, 'etSTED', None), 'triggeredScan', None)
        panel = self.controllers.get('EtSTED')
        if not name or panel is None or not callable(getattr(panel, 'loadScanParametersFromFile', None)):
            return
        candidates = self._scanFileCandidates(name)
        path = next((c for c in candidates if os.path.isfile(c)), None)
        if path is None or not panel.loadScanParametersFromFile(path):
            message = (f'The setup\'s etSTED scan {name!r} was not loaded '
                       f'(looked in {", ".join(candidates)}).')
            self.__logger.warning(message)
            self._reportStartupMessage(
                'warning', 'etSTED scan', f'{name!r} not loaded; press Load scan parameters '
                f'in the EtSTED panel', message, source='scan')

    def _applyDefaultScan(self):
        """Open the Scan panel on the setup's ``scan.defaultScan``: a file in
        the user's ``imcontrol_scans`` folder, else the shipped one, or a
        path. Logged and skipped when it cannot be read."""
        name = getattr(getattr(self.__setupInfo, 'scan', None), 'defaultScan', None)
        scan = self.controllers.get('Scan')
        if not name or scan is None or not callable(getattr(scan, 'loadScanParamsFromFile', None)):
            return
        name = os.path.expanduser(str(name))
        candidates = self._scanFileCandidates(name)
        path = next((c for c in candidates if os.path.isfile(c)), None)
        if path is None:
            message = (f'The setup\'s default scan {name!r} was not found '
                       f'(looked in {", ".join(candidates)}).')
            self.__logger.warning(message)
            self._reportStartupMessage(
                'warning', 'Default scan', f'{name!r} not found; the Scan panel '
                f'starts with its own defaults', message, source='scan')
            return
        try:
            scan.loadScanParamsFromFile(path)
        except Exception as error:
            message = f'The setup\'s default scan {path} could not be loaded: {error}'
            self.__logger.warning(message)
            self._reportStartupMessage(
                'warning', 'Default scan', f'{os.path.basename(path)} could not be loaded',
                message, source='scan')

    def _armStartupReferenceDialog(self):
        positionerController = self.controllers.get('Positioner')
        if positionerController is None:
            return
        if not positionerController.hasUnreferencedReferenceAxes():
            return

        self.__startupReferencePromptPending = True
        signal = getattr(self.__mainView, 'sigModuleVisibilityChanged', None)
        if signal is None:
            QtCore.QTimer.singleShot(0, self._showStartupReferenceDialog)
            return

        signal.connect(self._onStartupReferenceVisibilityChanged)
        if self.__mainView.isVisible():
            self._onStartupReferenceVisibilityChanged(True)

    def _onStartupReferenceVisibilityChanged(self, visible):
        if not visible or not getattr(self, '_ImConMainController__startupReferencePromptPending', False):
            return

        self.__startupReferencePromptPending = False
        signal = getattr(self.__mainView, 'sigModuleVisibilityChanged', None)
        if signal is not None:
            try:
                signal.disconnect(self._onStartupReferenceVisibilityChanged)
            except (TypeError, RuntimeError):
                pass
        QtCore.QTimer.singleShot(0, self._showStartupReferenceDialog)

    def _showStartupReferenceDialog(self):
        positionerController = self.controllers.get('Positioner')
        if positionerController is not None:
            positionerController.openStartupReferenceDialogIfNeeded()

    @property
    def api(self):
        return self.__api

    @property
    def shortcutManager(self):
        return self.__shortcutManager

    # -- start-up messages ---------------------------------------------------

    def _startupCollector(self):
        """The start-up messages of this session (created on first use)."""
        collector = self.__dict__.get('startupMessages')
        if collector is None:
            from imswitch.imcontrol.model.devices import StartupMessages
            collector = self.startupMessages = StartupMessages()
            collector.addListener(
                lambda _collector: None if self.__dict__.get('_startupBatch')
                else self._publishStartupMessages())
        return collector

    def _startupMessagesReachUser(self):
        """Whether the window can show start-up messages without a message
        box: its notice and Hardware status (the welcome background comes on
        top where there is an Image viewer on a recent napari)."""
        return callable(getattr(self.__dict__.get('_ImConMainController__mainView'),
                                'setHardwareNotice', None))

    def _reportStartupMessage(self, level, title, text, detail='', source=''):
        try:
            self._startupCollector().report(level, title, text, detail, source)
        except Exception:
            self.__logger.debug('Could not record a start-up message', exc_info=True)

    def _dismissStartupMessages(self, rows=None):
        """Hardware status > Dismiss / Dismiss all: take the messages off
        every list (a publish follows through the collector's listener)."""
        try:
            self._startupCollector().dismiss(rows)
        except Exception:
            self.__logger.debug('Could not dismiss start-up messages', exc_info=True)

    def _reportSetupFileFixes(self):
        """Setup-file values the loader replaced by their default (logged by
        configfiletools when the file was read)."""
        for fix in getattr(self.__setupInfo, 'setupFileFixes', None) or ():
            self._reportStartupMessage(
                'warning', 'Setup file', str(fix),
                f'Setup file {getattr(self.__options, "setupFileName", "")}: {fix}',
                source='setup file')

    def _updateHardwareNotice(self, statuses):
        """Every Hardware status refresh (start-up, reconnects, faults):
        recompute what the devices, the panels and the laser calibrations
        say, and show the start-up messages."""
        from imswitch.imcontrol.model.devices.startup_messages import (
            SOURCE_CALIBRATIONS, SOURCE_DEVICES, SOURCE_PANELS,
            deviceMessages, laserCalibrationMessages, panelMessages,
        )
        from imswitch.imcontrol.model import panels as panelSpecs
        self._lastHardwareStatuses = tuple(statuses)
        collector = self._startupCollector()

        def displayName(key):
            spec = panelSpecs.panelSpec(key)
            return spec.displayName if spec is not None else key

        master = self.__dict__.get('_ImConMainController__masterController')
        self._startupBatch = True   # one publish below, not one per source
        for source, compute in (
            (SOURCE_DEVICES, lambda: deviceMessages(statuses)),
            (SOURCE_PANELS, lambda: panelMessages(
                self.__dict__.get('failedPanels', {}), displayName)),
            (SOURCE_CALIBRATIONS, lambda: laserCalibrationMessages(
                getattr(master, 'lasersManager', None))),
        ):
            try:
                collector.setSource(source, compute())
            except Exception:
                self.__logger.debug(f'Could not collect the {source} start-up messages',
                                    exc_info=True)
        self._startupBatch = False
        self._publishStartupMessages()

    def _publishStartupMessages(self):
        """Show the start-up messages: the notice (devices, panels, the
        number of warnings), the welcome background, Hardware status."""
        from imswitch.imcontrol.model.devices import (
            formatStartupMessages, startupIssues, startupMessagesNoticeText,
        )
        collector = self._startupCollector()
        messages = collector.messages()
        issues = startupIssues(self.__dict__.get('_lastHardwareStatuses', ()))
        text = startupMessagesNoticeText(
            issues, self.__dict__.get('failedPanels', {}), collector.count('warning'))
        if not messages and collector.dismissedCount():
            text = ''    # everything was read and dismissed: no notice either
        detail = formatStartupMessages(messages)
        rows = [message.row() for message in messages]
        key = (text, detail, tuple(rows))
        if key == self.__dict__.get('_publishedStartupMessages'):
            return
        self._publishedStartupMessages = key
        view = self.__mainView
        view.setHardwareNotice(text, detail)
        setter = getattr(view, 'setStartupMessages', None)
        if callable(setter):
            setter(rows)

    @property
    def panelService(self):
        return self.__panels

    def openAddPanel(self):
        """ View > Add panel…: the panels that can be added to this session. """
        self.__panels.openAddPanelDialog()

    def addPanel(self, key):
        """ Add panel ``key`` to this session (see runtime_panels). """
        return self.__panels.addPanel(key)

    def loadParamsFromHDF5(self):
        """ Load the settings stored in a user-picked HDF5 snap/recording into
        this setup, after the user confirmed (and if needed remapped) them in
        the replay dialog. Nothing is applied before Apply; lasers are never
        switched on and stages move only on request. """

        filePath = guitools.askForFilePath(
            self.__mainView, 'Open HDF5 file', nameFilter='HDF5 files (*.h5 *.hdf5)'
        )
        if not filePath:
            return
        try:
            with h5py.File(filePath, 'r') as file:
                datasetToLoad = self._pickDatasetToLoad(filePath, list(file.keys()))
                if datasetToLoad is None:
                    return
                attrs = SharedAttributes.fromHDF5File(file, datasetToLoad)
            parsed = self.replayController.parse(
                attrs, sourceFile=filePath, dataset=datasetToLoad, sourceFormat='HDF5')
        except Exception as exc:  # noqa: BLE001 - a menu slot must not raise
            self._reportLoadParamsFailure(filePath, exc)
            return
        self.replayController.replayInteractive(parsed)

    def loadParamsFromZarr(self):
        """ Twin of loadParamsFromHDF5 for the Zarr recording layout (a store
        is a directory, not a single file). """

        folderPath = guitools.askForFolderPath(self.__mainView, 'Open Zarr store')
        if not folderPath:
            return
        try:
            root = zarr.open(folderPath, mode='r')
            datasetToLoad = self._pickDatasetToLoad(folderPath, data_group_names(root))
            if datasetToLoad is None:
                return
            attrs = SharedAttributes.fromZarrStore(root, datasetToLoad)
            parsed = self.replayController.parse(
                attrs, sourceFile=folderPath, dataset=datasetToLoad, sourceFormat='ZARR')
        except Exception as exc:  # noqa: BLE001 - a menu slot must not raise
            self._reportLoadParamsFailure(folderPath, exc)
            return
        self.replayController.replayInteractive(parsed)

    def _pickDatasetToLoad(self, path, datasets):
        """ The one dataset (detector group) to load settings from, or None. """
        if len(datasets) < 1:
            return None
        if len(datasets) == 1:
            return datasets[0]
        self.pickDatasetsController.setDatasets(path, datasets)
        if not self.__mainView.showPickDatasetsDialogBlocking():
            return None
        selected = self.pickDatasetsController.getSelectedDatasets()
        if len(selected) != 1:
            return None
        return selected[0]

    def _reportLoadParamsFailure(self, path, exc):
        self.__logger.error(f'Could not read settings from {path}', exc_info=True)
        try:
            guitools.showWarning(
                self.__mainView, 'Load parameters',
                f'Could not read the settings stored in {os.path.basename(path)}: {exc}')
        except Exception:  # noqa: BLE001
            pass

    def pickSetup(self):
        """ Let the user change which setup is used. """

        options, _ = configfiletools.loadOptions()

        folder = configfiletools.getSetupFilesDir(options)
        self.pickSetupController.setFolder(folder)
        self.pickSetupController.setSetups(configfiletools.getSetupList(folder))
        self.pickSetupController.setSelectedSetup(options.setupFileName)
        if not self.__mainView.showPickSetupDialogBlocking():
            return
        setupFileName = self.pickSetupController.getSelectedSetup()
        if not setupFileName:
            return

        proceed = guitools.askYesNoQuestion(self.__mainView, 'Warning',
                                            'The software will restart. Continue?')
        if not proceed:
            return

        configfiletools.saveSetupChoice(setupFileName)
        self._restartAfterShutdown(setupChosen=True)

    def saveWidgetState(self):
        """Save widget states to a JSON file selected by the user."""
        filePath = guitools.askForFilePath(
            self.__mainView, 
            'Save Widget States', 
            nameFilter='JSON files (*.json)',
            isSaving=True
        )
        if not filePath:
            return
        
        # Add .json extension if not present
        if not filePath.endswith('.json'):
            filePath = filePath + '.json'
        
        try:
            persistence = getWidgetStatePersistence()
            persistence.save_to_file(filePath)
            self.__logger.info(f'Widget states saved to {filePath}')
            QtWidgets.QMessageBox.information(
                self.__mainView, 
                'Save Successful', 
                f'Widget states saved successfully to:\n{filePath}'
            )
        except Exception as e:
            self.__logger.error(f'Failed to save widget states: {e}')
            QtWidgets.QMessageBox.critical(
                self.__mainView, 
                'Save Failed', 
                f'Failed to save widget states:\n{str(e)}'
            )
    
    def loadWidgetState(self):
        """Load widget states from a JSON file selected by the user."""
        filePath = guitools.askForFilePath(
            self.__mainView, 
            'Load Widget States', 
            nameFilter='JSON files (*.json)'
        )
        if not filePath:
            return
        
        try:
            persistence = getWidgetStatePersistence()
            restoreWarnings = []
            restored = persistence.load_from_file(filePath, warnings_out=restoreWarnings)
            self.__logger.info(f'Widget states loaded from {filePath}')
            if not restored:
                QtWidgets.QMessageBox.warning(
                    self.__mainView,
                    'Nothing loaded',
                    f'{filePath} holds no saved settings for the panels of this '
                    f'setup, so nothing was changed.'
                )
                return
            reported = self._showWidgetStateRestoreWarnings(
                'Settings loaded with warnings', restoreWarnings
            )
            if not reported:
                QtWidgets.QMessageBox.information(
                    self.__mainView,
                    'Load Successful',
                    f'Widget states loaded successfully from:\n{filePath}'
                )
        except Exception as e:
            self.__logger.error(f'Failed to load widget states: {e}')
            QtWidgets.QMessageBox.critical(
                self.__mainView, 
                'Load Failed', 
                f'Failed to load widget states:\n{str(e)}'
            )

    def _showWidgetStateRestoreWarnings(self, title, warnings, atStartup=False):
        """Make state-restore failures visible without crying wolf.

        Only warnings that mean hardware did not take a setting get a dialog.
        The routine ones -- a saved detector that this setup file doesn't have,
        a parameter that no longer exists -- are logged instead: they fire on
        every startup whenever a state file predates a setup change, and a
        dialog the operator dismisses by reflex is worse than no dialog at all
        when a trigger mode really has failed to apply.

        At start-up (``atStartup``) they are start-up messages (orange, on
        the viewer's welcome background, in the notice and in Hardware
        status), not a dialog -- unless the window has nowhere to show them.

        Returns True when they were shown (dialog or start-up messages).
        """
        critical = [warning for warning in warnings if isCriticalRestoreWarning(warning)]
        informational = [warning for warning in warnings
                         if not isCriticalRestoreWarning(warning)]

        if informational:
            self.__logger.info(
                f'{title} -- saved settings that no longer apply: {informational}'
            )

        if not critical:
            return False

        self.__logger.warning(f'{title}: {critical}')
        if atStartup and self._startupMessagesReachUser():
            for warning in critical:
                self._reportStartupMessage(
                    'warning', 'Not applied', str(warning),
                    f'{title}: a saved setting was not applied to the hardware. Check it '
                    f'before acquiring data.\n\n{warning}', source='settings')
            return True
        warningText = '\n'.join(f'• {warning}' for warning in critical)
        # The box closes by itself when nobody attends to it: the details are
        # in the log either way, and a startup launched by a script or left
        # running unattended must not stall on it.
        guitools.showWarning(
            self.__mainView,
            title,
            'Some saved settings were not applied to the hardware. '
            'Check these details before acquiring data.\n\n'
            f'{warningText}',
            unattendedAfterS=_UNATTENDED_DIALOG_TIMEOUT_S,
        )
        return True

    def openShortcutEditor(self):
        """Open the keyboard shortcut editor dialog."""
        from imswitch.imcontrol.view.widgets.ShortcutEditorDialog import ShortcutEditorDialog
        
        actions = getattr(self, 'viewerActions', None)
        registry = getattr(actions, 'registry', None)
        dialog = ShortcutEditorDialog(self.__mainView, self.__shortcutManager, self.__setupInfo,
                                      viewerActionRegistry=registry)
        dialog.exec_()

    def openSessionNotes(self):
        """Show the session-notes editor, seeded with the current note.

        Seeded rather than trusted to remember: the note lives in the shared
        attributes, which the rest of the application can also write -- loading
        parameters from a saved file brings that file's note along with
        everything else it restores.
        """
        dialog = self.__mainView.sessionNotesDialog
        dialog.setNotes(self.__commChannel.getSessionNote())
        dialog.setFieldValues({item.key: self.__commChannel.getSessionField(item.key)
                               for item in self.__metadataTemplate.fields})
        self.__mainView.showSessionNotesDialog()

    def openMemoryLimits(self):
        """Show the memory-limits editor, seeded with what the options file holds."""
        options, _ = configfiletools.loadOptions()
        dialog = self.__mainView.memoryLimitsDialog
        dialog.setValues(getattr(options, 'memory', None))
        self.__mainView.showMemoryLimitsDialog()

    def saveMemoryLimits(self, values):
        """Save the memory limits to the options file and adopt them now.

        Refused while a recording runs: every queue check reads the limit in
        force, so lowering a queue below what it holds would fail the
        recording in progress. The dialog stays open with the reason.
        """
        dialog = self.__mainView.memoryLimitsDialog
        master = self.__masterController
        recordingManager = getattr(master, 'recordingManager', None)
        if recordingManager is not None and getattr(recordingManager, 'record', False):
            dialog.setStatus(
                'A recording is running. Stop it first: a smaller queue '
                'would fail the recording in progress.'
            )
            return

        from imswitch.imcontrol.model.Options import MemoryOptions
        try:
            options, _ = configfiletools.loadOptions()
            # A limit the dialog does not show (memoryRecordingMB) keeps what
            # the file holds.
            memory = dataclasses.replace(
                getattr(options, 'memory', None) or MemoryOptions(),
                **{field: int(value) for field, value in values.items()})
            configfiletools.saveOptions(dataclasses.replace(options, memory=memory))
        except Exception as e:
            self.__logger.error(f'Could not save the memory limits: {e}', exc_info=True)
            dialog.setStatus(f'Could not save the memory limits: {e}')
            return
        memory_limits.configure(memory, logger=self.__logger)
        dialog.setStatus('')
        dialog.accept()

    def openRecordingFolder(self):
        """Show the recordings-folder editor, seeded with what the options file holds."""
        options, _ = configfiletools.loadOptions()
        dialog = self.__mainView.recordingFolderDialog
        dialog.setValues(getattr(options, 'recording', None))
        self.__mainView.showRecordingFolderDialog()

    def openStorageProfiles(self):
        """Show the storage-profile editor, seeded from the profiles file."""
        self.__mainView.storageProfilesDialog.reload()
        self.__mainView.showStorageProfilesDialog()

    def storageProfilesChanged(self):
        """The profiles file was saved: the Recording panel lists the new set."""
        recordingController = self.controllers.get('Recording')
        # A renamed profile that was the chosen one stays the chosen one.
        renames = getattr(self.__mainView.storageProfilesDialog, 'lastRenames', None) or {}
        manager = getattr(self.__masterController, 'recordingManager', None)
        chosen = getattr(manager, 'storageProfileName', None)
        choose = getattr(recordingController, 'storageProfileChosen', None)
        if chosen in renames and callable(choose):
            choose(renames[chosen])
            return
        refresh = getattr(recordingController, 'refreshStorageProfiles', None)
        if callable(refresh):
            refresh()

    def saveRecordingFolder(self, values):
        """Save the default recordings folder and point the Recording widget at it.

        Safe during a recording: a recording works out its file name when it
        starts, so the one running keeps its file and only later recordings
        and snapshots go to the new folder. A folder that cannot be one -- no
        path, a relative path (which would depend on where ImSwitch was
        started), an existing file -- keeps the dialog open with the reason.
        """
        from imswitch.imcontrol.model.Options import RecordingOptions

        dialog = self.__mainView.recordingFolderDialog
        try:
            folder = dirtools.checkedFolderPath(values.get('outputFolder'))
        except ValueError as e:
            dialog.setStatus(str(e))
            return

        try:
            options, _ = configfiletools.loadOptions()
            # Replace the two fields this dialog owns; the others (the storage
            # profile, the legacy-metadata switch) stay as the options file has them.
            recording = dataclasses.replace(
                getattr(options, 'recording', None) or RecordingOptions(),
                outputFolder=folder,
                includeDateInOutputFolder=bool(values.get('includeDateInOutputFolder', True)),
            )
            configfiletools.saveOptions(dataclasses.replace(options, recording=recording))
        except Exception as e:
            self.__logger.error(f'Could not save the recordings folder: {e}', exc_info=True)
            dialog.setStatus(f'Could not save the recordings folder: {e}')
            return

        recordingController = self.controllers.get('Recording')
        if recordingController is not None:
            recordingController.setRecFolder(recording.folderFor())
        self.__logger.info(f'Recordings folder set to {recording.outputFolder}'
                           f'{" (dated subfolders)" if recording.includeDateInOutputFolder else ""}')
        dialog.setStatus('')
        dialog.accept()

    def _createPlacementService(self):
        """ Where each detector's pixels are in the sample
        (controller/placement_service.py). Never stops start-up: without it
        recordings simply carry no placement. """
        try:
            from imswitch.imcontrol.controller.placement_service import PlacementService
            return PlacementService(self.__setupInfo, self.__masterController.detectorsManager,
                                    getattr(self.__options, 'setupFileName', '') or 'setup',
                                    self.__commChannel.sharedAttrs)
        except Exception as e:  # noqa: BLE001
            self.__logger.warning(f'Detector placement is not available: {e}')
            return None

    def _createPlacementController(self):
        """ The Detector placement window's controller, which also owns the
        live overlay behind Transforms > Overlay detectors. Without it the
        menu entries do nothing and the API has no placement calls. """
        try:
            controller = self.__factory.createController(
                resolve_controller('PlacementController'), self.__mainView.placementWidget,
                imageWidget=self.__mainView.widgets.get('Image'),
            )
            self.__mainView.sigDetectorOverlayToggled.connect(controller.setOverlay)
            controller.sigOverlayChanged.connect(self.__mainView.setDetectorOverlayChecked)
            return controller
        except Exception as e:  # noqa: BLE001
            self.__logger.warning(f'The Detector placement window is not available: {e}')
            return None

    # -- View > Layouts: named panel arrangements, per setup ---------------------

    def refreshLayoutsMenu(self):
        from imswitch.imcontrol.model import named_layouts

        self.__mainView.setNamedLayouts(
            named_layouts.listLayouts(getattr(self.__options, 'setupFileName', None)))

    def saveLayoutAs(self):
        """Keep the present arrangement of the panels under a name the user
        chooses (replacing a layout of that name when they agree). Passive."""
        from imswitch.imcontrol.model import named_layouts

        setup = getattr(self.__options, 'setupFileName', None)
        view = self.__mainView
        message = ''
        while True:
            name = view.askLayoutName(message)
            if name is None:
                return
            try:
                name = named_layouts.checkedName(name)
            except ValueError as e:
                message = str(e)
                continue
            if name in named_layouts.listLayouts(setup) and not view.askToReplaceLayout(name):
                message = ''
                continue
            break
        kept = []
        try:
            named_layouts.saveLayout(setup, name, view.getLayoutState(),
                                     onKeptUnreadable=kept.append)
        except (OSError, ValueError, TypeError) as e:
            self.__logger.error(f'Could not save the layout {name!r}: {e}', exc_info=True)
            view.showStatusLine(f'Could not save the layout “{name}”: {e}', error=True)
            return
        self.__logger.info(f'Layout {name!r} saved for {setup}')
        self.refreshLayoutsMenu()
        if kept:
            self.__logger.warning(f'The layouts file could not be read; kept as {kept[0]}')
            view.showStatusLine(
                f'Layout “{name}” saved. The old layouts file could not be read and was kept '
                f'as {kept[0]}; the layouts in it are not in the menu.', error=True)
            return
        view.showStatusLine(f'Layout “{name}” saved.')

    def switchLayout(self, name):
        """Arrange the panels as the saved layout ``name`` has them. Panels
        the layout does not mention go where a fresh layout puts them, and one
        it names that this setup lacks is ignored (``setLayoutState``)."""
        from imswitch.imcontrol.model import named_layouts

        setup = getattr(self.__options, 'setupFileName', None)
        state = named_layouts.loadLayout(setup, name)
        if state is None:
            self.refreshLayoutsMenu()
            self.__mainView.showStatusLine(f'The layout “{name}” could not be read.', error=True)
            return
        self.__mainView.setLayoutState(state)

    def deleteLayout(self):
        from imswitch.imcontrol.model import named_layouts

        setup = getattr(self.__options, 'setupFileName', None)
        names = named_layouts.listLayouts(setup)
        if not names:
            return
        name = self.__mainView.askLayoutToDelete(names)
        if name is None:
            return
        try:
            named_layouts.deleteLayout(setup, name)
        except OSError as e:
            self.__logger.error(f'Could not delete the layout {name!r}: {e}', exc_info=True)
            self.__mainView.showStatusLine(f'Could not delete the layout “{name}”: {e}', error=True)
            return
        self.refreshLayoutsMenu()
        self.__mainView.showStatusLine(f'Layout “{name}” deleted.')

    def openAfterRecording(self):
        """Show the after-recording actions editor, seeded with the saved list."""
        from imswitch.imcontrol.model import recording_actions

        loaded = recording_actions.loadActions()
        self.__mainView.afterRecordingDialog.setActions(
            loaded.actions, loaded.problems,
            setup=getattr(self.__options, 'setupFileName', None))
        self.__mainView.afterRecordingDialog.setHeldRuns(self._heldScriptRuns())
        self.__mainView.showAfterRecordingDialog()

    def _heldScriptRuns(self):
        controller = self.__dict__.get('afterRecordingController')
        return controller.runner.heldScripts() if controller is not None else 0

    def discardHeldScripts(self):
        """After recording dialog: drop the script runs that are held."""
        controller = self.__dict__.get('afterRecordingController')
        if controller is not None:
            controller.discardHeld()
        self.__mainView.afterRecordingDialog.setHeldRuns(self._heldScriptRuns())

    def saveAfterRecording(self, actions):
        """Save the after-recording actions. They apply to the next files
        written: the runner reads the file each time. A file that cannot be
        written keeps the dialog open with the reason."""
        from imswitch.imcontrol.model import recording_actions

        dialog = self.__mainView.afterRecordingDialog
        try:
            recording_actions.saveActions(list(actions))
        except OSError as e:
            self.__logger.error(f'Could not save the after-recording actions: {e}', exc_info=True)
            dialog.setStatus(f'Could not save the after-recording actions: {e}')
            return
        self.__logger.info(f'After-recording actions saved ({len(actions)} action(s))')
        dialog.setStatus('')
        dialog.accept()

    def openScanCapabilities(self):
        """ Show what this setup's scan engines can do. Built afresh each
        time: a board that had not answered may have since. """
        from imswitch.imcontrol.model.managers.scan_engines.capability_report import (
            setup_capabilities,
        )
        engines = getattr(self.__masterController, 'scanEngines', None)
        if engines is None:
            text = 'This setup has no scan engines.'
        else:
            # A board that had not answered is asked again: it may have since
            # (it is not running -- it has never answered).
            for engine in engines.engines.values():
                if getattr(engine, 'unanswered', None) and callable(
                        getattr(engine, 'connect', None)):
                    try:
                        engine.connect()
                    except Exception as e:
                        self.__logger.warning(f'{engine.name} was asked again and did not '
                                              f'answer: {e}')
            try:
                text = setup_capabilities(engines, self.__setupInfo).text()
            except Exception as e:
                self.__logger.error(f'Failed to report what this setup can scan: {e}',
                                    exc_info=True)
                text = f'The report could not be made:\n{e}'
        self.__mainView.scanCapabilitiesDialog.setReport(text)
        self.__mainView.showScanCapabilitiesDialog()

    def openSetupFolder(self):
        """Show the setup-folder editor, seeded with the folder and setup in use."""
        options, _ = configfiletools.loadOptions()
        dialog = self.__mainView.setupFolderDialog
        dialog.setValues(configfiletools.getSetupFilesDir(options), options.setupFileName)
        self.__mainView.showSetupFolderDialog()

    def saveSetupFolder(self, values):
        """Take setups from another folder: save it and the setup chosen from
        it, then restart, as Pick hardware setup does.

        A restart, not a switch in place: the running session keeps writing
        laser presets and ROIs into the setup file it loaded, and only a new
        start makes the new folder's setup the one it runs and writes. A
        folder that cannot be one, or that holds no setup to start with,
        keeps the dialog open with the reason.
        """
        from imswitch.imcontrol.model import setupfolder

        dialog = self.__mainView.setupFolderDialog
        try:
            folder = dirtools.checkedFolderPath(values.get('setupFolder'))
        except ValueError as e:
            dialog.setStatus(str(e))
            return
        setupFileName = str(values.get('setupFileName') or '')
        if not setupFileName or not os.path.isfile(setupfolder.setupFilePath(folder, setupFileName)):
            dialog.setStatus(
                'This folder holds no setup file for ImSwitch to start with. Put one'
                ' there first, e.g. with Save As… in the Config Studio (Hardware >'
                ' Edit hardware configuration…).'
            )
            return

        options, _ = configfiletools.loadOptions()
        setting = setupfolder.setupFolderSetting(folder)
        if (setting == getattr(options, 'setupFolder', '')
                and setupFileName == options.setupFileName):
            dialog.setStatus('')
            dialog.accept()
            return

        if not guitools.askYesNoQuestion(
            self.__mainView, 'Restart ImSwitch?',
            f'ImSwitch will restart using "{setupFileName}" from {folder}. Continue?'
        ):
            return
        try:
            configfiletools.saveOptions(dataclasses.replace(options, setupFolder=setting))
            # Choosing the setup here is choosing it as the one to start with
            # (a --setup this run was started with must not hold it back).
            configfiletools.saveSetupChoice(setupFileName)
        except Exception as e:
            self.__logger.error(f'Could not save the setup folder: {e}', exc_info=True)
            dialog.setStatus(f'Could not save the setup folder: {e}')
            return
        self.__logger.info(f'Setup folder set to {folder}, setup {setupFileName}')
        dialog.setStatus('')
        dialog.accept()
        self._restartAfterShutdown(setupChosen=True)

    def _runtimeCameraIdentity(self, name):
        """Config Studio consumes only cached identity, never camera commands."""
        try:
            manager = self.__masterController.detectorsManager[name]
        except KeyError:
            return None
        return getattr(manager, 'currentCameraIdentity', None)

    def openConfigEditor(self):
        """ Open the Config Studio on this microscope's setup files.

        Not modal: editing a setup file changes nothing about the running
        microscope, so there is no reason to lock the operator out of it while
        they work. Reused rather than reopened, so that two windows can never
        hold different edits of the same file.
        """
        if self.__configEditor is not None:
            self.__configEditor.show()
            self.__configEditor.raise_()
            self.__configEditor.activateWindow()
            return

        try:
            from imswitch.imcontrol.view.configeditor import MainWindow as ConfigEditor
            editor = ConfigEditor(
                start_folder=configfiletools.getSetupFilesDir(),
                parent=self.__mainView,
                runtime_setup_path=self.__activeSetupPath,
                runtime_identity_provider=self._runtimeCameraIdentity,
            )
        except Exception as e:
            self.__logger.error(f'Failed to open the config editor: {e}', exc_info=True)
            QtWidgets.QMessageBox.critical(
                self.__mainView,
                'Could not open the config editor',
                f'The hardware configuration editor failed to start:\n{e}',
            )
            return

        editor.sig_closed.connect(self._onConfigEditorClosed)
        self.__configEditor = editor
        editor.show()

    def _onConfigEditorClosed(self):
        """ Offer a restart if the editor changed what this session is running.

        Only if: a setup file ImSwitch is not using can be edited all day
        without any of it mattering, and a prompt that appears every time the
        editor closes is one the operator learns to dismiss unread.
        """
        editor = self.__configEditor
        if editor is None:
            return
        self.__configEditor = None

        setupChosen = editor.active_config_changed
        needsRestart = (
            setupChosen
            or (self.__activeSetupPath is not None
                and self.__activeSetupPath in editor.saved_files())
        )
        editor.deleteLater()

        if not needsRestart:
            return

        # Off the editor's own closeEvent before touching the main window: the
        # answer may be to close the application, and doing that from inside a
        # widget that is still closing is asking for trouble.
        QtCore.QTimer.singleShot(
            0, functools.partial(self._promptRestartAfterConfigEdit, setupChosen=setupChosen)
        )

    def _promptRestartAfterConfigEdit(self, setupChosen=False):
        proceed = guitools.askYesNoQuestion(
            self.__mainView,
            'Restart ImSwitch?',
            'ImSwitch reads the hardware configuration once, at startup, so the'
            ' changes you just saved are not in effect yet.\n\n'
            'Restart ImSwitch now?'
        )
        if not proceed:
            return
        self._restartAfterShutdown(setupChosen=setupChosen)

    def openDeviceStore(self):
        """ Show the device store (Hardware > Install device packages…). One
        dialog, not modal: an installation runs beside the microscope. """
        dialog = getattr(self, '_deviceStoreDialog', None)
        if dialog is None:
            from imswitch.imcontrol.view.DeviceStoreDialog import DeviceStoreDialog
            dialog = DeviceStoreDialog(self.__mainView, restart=self._restartAfterShutdown)
            self._deviceStoreDialog = dialog
        else:
            dialog.refresh()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _restartAfterShutdown(self, setupChosen=False):
        """ Close the application, then come back up.

        Deliberately not ``ostools.restartSoftware()``: that replaces the
        process there and then, so detectors, stages and lasers are never
        finalized and the new process inherits whatever they were doing. Asking
        for the restart and closing the window runs the ordinary shutdown
        first, and ``launchApp`` re-execs once it is done.

        ``setupChosen``: the user picked the setup to start with, so a
        ``--setup`` this run was started with must not override it.
        """
        arguments = configfiletools.restartArgumentsForSetupChoice() if setupChosen else None
        ostools.restartAfterShutdown(self.__mainView.window().close, arguments=arguments)

    def setSessionNote(self, note: str) -> None:
        """Publish the operator's free-text note for this session.

        Recordings snapshot the shared attributes when they start, so this
        reaches every file saved after it and none saved before.
        """
        self.__commChannel.setSessionNote(note)

    def _registerPositionerJogActions(self):
        """Register dynamic per-positioner axis jog actions with shortcutModifier alias expansion.
        
        Phase 3c: Each positioner's each axis gets plus/minus actions with action IDs like
        `positioner.<name>.<axis>.plus`. The defaultKeySequence is computed from:
        - shortcutModifier "ctrl" -> Ctrl+Arrow/Y/A keys
        - shortcutModifier "ctrl-shift" -> Ctrl+Shift+Arrow/Y/A keys
        - no shortcutModifier -> legacy first-come behavior (first such positioner per axis gets Ctrl keys)
        
        Explicit config in the shortcuts map always overrides these defaults.
        """
        if 'Positioner' not in self.controllers:
            return
        
        positionerController = self.controllers['Positioner']
        positionerWidget = positionerController._widget
        
        if not hasattr(self.__setupInfo, 'positioners') or not self.__setupInfo.positioners:
            return
        
        # Compute default jog key sequences via the shared, unit-tested pure
        # function (shortcutModifier alias expansion + legacy first-come).
        from imswitch.imcommon.model import ShortcutScope
        from imswitch.imcommon.controller.ShortcutManager import computePositionerJogDefaults

        visiblePositioners = {}
        for positionerName, positionerInfo in self.__setupInfo.positioners.items():
            if not positionerInfo.forPositioning or getattr(positionerInfo, 'hide', False):
                continue
            try:
                self.__masterController.positionersManager[positionerName]
            except Exception:
                continue
            # Keep shortcuts registered for configured/visible positioners even
            # when hardware is unavailable at startup. Runtime reconnect can then
            # make the existing widget + actions usable without rebuilding them.
            visiblePositioners[positionerName] = positionerInfo

        jogDefaults = computePositionerJogDefaults(visiblePositioners)

        for positionerName, positionerInfo in visiblePositioners.items():
            for axis in positionerInfo.axes:
                for direction, label in (('plus', '+'), ('minus', '-')):
                    actionId = f'positioner.{positionerName}.{axis}.{direction}'
                    defaultKey = jogDefaults.get(actionId)
                    self.__shortcutManager.registerAction(
                        actionId=actionId,
                        displayName=f'{positionerName} {axis} {label}',
                        callback=(lambda *_, pName=positionerName, ax=axis, d=direction:
                                  positionerWidget.stepAxis(pName, ax, d)),
                        defaultKeySequence=defaultKey,
                        scope=ShortcutScope.Application,
                        owner=positionerWidget,
                        initiallyBound=(defaultKey is not None)
                    )
    
    def closeEvent(self):
        self.__logger.info('Shutting down')
        try:
            saveWidgetState = self._shouldSaveWidgetStateOnClose()
        except Exception as e:
            self.__logger.warning(
                f'Failed to ask whether widget states should be saved; '
                f'saving by default: {e}'
            )
            saveWidgetState = True

        if saveWidgetState:
            try:
                getWidgetStatePersistence().saveAllWidgetStates('default')
            except Exception as e:
                self.__logger.warning(f'Failed to auto-save widget states: {e}')
        
        # Stop server thread before closing hardware managers. A server that is
        # still executing can retain API access into controllers and hardware,
        # so its bounded join is a hard prerequisite for manager finalization.
        serverStopped = True
        if hasattr(self, '_serverWorker') and hasattr(self, '_thread'):
            try:
                self.__logger.debug('Stopping server thread')
                self._serverWorker.stop()
                self._thread.quit()
                if isinstance(self._thread, QtCore.QThread):
                    # framework.Thread intentionally exposes wait() without a
                    # timeout. Call the Qt base implementation so shutdown never
                    # falls back to an unbounded join.
                    serverStopped = bool(
                        QtCore.QThread.wait(
                            self._thread,
                            _SERVER_THREAD_STOP_TIMEOUT_MS,
                        )
                    )
                else:
                    # Lightweight test/fallback threads may expose the bounded
                    # signature directly.
                    serverStopped = (
                        self._thread.wait(
                            _SERVER_THREAD_STOP_TIMEOUT_MS
                        )
                        is not False
                    )
                if not serverStopped:
                    self.__logger.error(
                        'Server thread did not stop within timeout'
                    )
            except Exception as e:
                serverStopped = False
                self.__logger.error(
                    f'Error stopping server thread: {e}',
                    exc_info=True,
                )
        
        # No device reconnect may start once shutdown has begun (API, scripts
        # and the Hardware status window alike); running ones are waited for
        # by the HardwareStatusController's shutdown barrier.
        lifecycleService = getattr(self.__masterController, 'deviceLifecycleService', None)
        if lifecycleService is not None:
            lifecycleService.beginShutdown()

        # Reservations end here, after the scripting drain: the controllers'
        # shutdown safety actions (lasers off) must be admitted.
        registry = get_resource_registry()
        ended = registry.end_all_reservations()
        if ended:
            self.__logger.warning(
                'Ended reservations at shutdown: '
                + ', '.join(f'{r.owner} ({", ".join(sorted(r.resources))})' for r in ended)
            )

        if getattr(self, '_userViewerActions', None) is not None:
            self._userViewerActions.close()
            self._userViewerActions = None
        if getattr(self, 'viewerActions', None) is not None:
            self.viewerActions.close()
            self.viewerActions = None

        controllersClosed = True
        if self.__factory is not None:
            controllersClosed = self.__factory.closeAllCreatedControllers(
                waitTimeoutS=30.0
            )

        # A command still inside a backend (e.g. a move whose deadline passed
        # on a device that cannot stop) makes finalization unsafe: wait, bounded.
        # (Scan holds of the waveform outputs are not commands: the controller
        # drain above already covers scans.)
        commandKeys = {t.key for t in registry.in_flight() if t.reentrant}
        if commandKeys and not registry.wait_idle(commandKeys, _BUSY_BACKEND_WAIT_S):
            busy = sorted({t.key for t in registry.in_flight()
                           if t.reentrant and t.key in commandKeys})
            shutdownState.recordBusyBackends(
                busy, 'hardware commands still running: ' + ', '.join(busy))
        if self.__masterController is not None and not serverStopped:
            self.__logger.error(
                'Skipping hardware-manager finalization because the server '
                'thread did not drain within the shutdown deadline.'
            )
            return False
        if (
            self.__masterController is not None
            and not shutdownState.hardwareFinalizationAllowed()
        ):
            # Same fail-closed rule as for the server thread and controller
            # workers: a script thread that did not drain may still be inside
            # a manager call.
            self.__logger.error(
                'Skipping hardware-manager finalization because a script did '
                'not stop within the shutdown deadline: '
                + '; '.join(shutdownState.reasons)
            )
            return False
        if self.__masterController is not None and controllersClosed is not False:
            hardwareClosed = self.__masterController.closeEvent()
            if hardwareClosed is False:
                self.__logger.error(
                    'Hardware-manager shutdown did not complete; application '
                    'close must remain fail-closed.'
                )
                return False
        elif self.__masterController is not None:
            # Fail closed: retained acquisition leases protect detector
            # refcounts, but they cannot make manager.finalize() safe while a
            # worker is inside a backend call.
            self.__logger.error(
                'Skipping hardware-manager finalization because controller '
                'workers did not drain within the shutdown deadline.'
            )
            return False
        return controllersClosed is not False

    def _shouldSaveWidgetStateOnClose(self):
        """Ask whether to keep the current widget state for the next startup.

        Enter answers *Yes*, for the operator at the keyboard. Left alone the
        box answers *No*: a state nobody chose to keep -- an application closed
        by a script, or from a session someone walked away from -- should not
        silently become tomorrow's defaults.
        """
        return guitools.askYesNoQuestion(
            self.__mainView,
            'Save Widget State',
            'Save the current widget state as the default for the next startup?',
            unattendedAnswer=False,
            unattendedAfterS=_UNATTENDED_DIALOG_TIMEOUT_S,
        )


class _GuiLayoutStateAdapter:
    """Persistence adapter for passive imcontrol dock layout state.
    
    GuiLayout is STARTUP_RESTORE-only and layout-only: applyComponentState
    restores dock/splitter layout in both modes (layout is passive), and it is
    excluded from setup modes by SetupModeController discovery.
    """
    
    # Unified interface attributes
    componentName = 'GuiLayout'
    stateSchemaVersion = 1
    legacyStateNames = ()

    def __init__(self, view: Any) -> None:
        self._view = view

    def getComponentState(self) -> Dict[str, Any]:
        """Snapshot the current GUI layout state."""
        return self._view.getLayoutState()

    def applyComponentState(
        self,
        state: Dict[str, Any],
        *,
        applyMode: Any,
    ) -> list:
        """Restore GUI layout state without triggering hardware actions.
        
        GuiLayout is passive and applies in both modes (layout restoration
        does not activate hardware).
        
        Args:
            state: Layout state dict from getComponentState()
            applyMode: ComponentStateApplyMode (ignored, layout is passive)
        
        Returns:
            Empty list (no warnings, layout is passive)
        """
        self._view.setLayoutState(state)
        return []

    def describeComponentState(self, state: Dict[str, Any]) -> list[str]:
        """Generate human-readable summary of saved GUI layout state.
        
        Args:
            state: Layout state dict from getComponentState()
        
        Returns:
            Simple summary line
        """
        return ["GUI layout: dock/splitter configuration saved"]

    def getComponentStateHazards(
        self,
        state: Dict[str, Any],
        *,
        applyMode: Any,
        context: Dict[str, Any] | None = None,
    ) -> list[dict]:
        """Identify hazards in GUI layout state (always none).
        
        Args:
            state: Layout state dict from getComponentState()
            applyMode: ComponentStateApplyMode (ignored)
            context: Optional context (ignored)
        
        Returns:
            Empty list (layout restoration has no hazards)
        """
        return []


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
