from dataclasses import dataclass
from typing import Any, Dict, Optional

from pyqtgraph.dockarea import DockArea
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.view.guitools.docks import titledDock
from pyqtgraph.dockarea.Container import HContainer, VContainer
from pyqtgraph.dockarea.DockArea import TempAreaWindow
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.model.setup_summary import viewerSetupSummary
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view import PickDatasetsDialog
from imswitch.imcommon.view.LogWidget import LogWidget
from imswitch.imcontrol.model import panels
from imswitch.imcontrol.model.scan_cloak import resolve_scan_info
from . import panel_docks, widgets
from imswitch.imcontrol.model.SetupInfo import retiredScanWidgetTypeError
from .PickSetupDialog import PickSetupDialog
from .SessionNotesDialog import SessionNotesDialog
from .MemoryLimitsDialog import MemoryLimitsDialog
from .AfterRecordingDialog import AfterRecordingDialog
from .RecordingFolderDialog import RecordingFolderDialog
from .StorageProfilesDialog import StorageProfilesDialog
from .ScanCapabilitiesDialog import ScanCapabilitiesDialog
from .ReplaySettingsDialog import ReplaySettingsDialog
from .SetupFolderDialog import SetupFolderDialog


class _ResizeOnlyWhatMoved:
    """ Mixin: a descendant's stretch change must not re-divide our own panes.

    pyqtgraph turns stretch factors into splitter sizes in
    ``Container.updateStretch()``, and every container between the dock and
    the top runs it whenever a *descendant's* stretch changes -- which any
    dock move does, because a column's stretch is the sum of its docks'.  So
    dragging a dock inside the right-hand column re-divided the whole window
    width from stretch factors alone and threw away every splitter the user
    had dragged, including ones nowhere near the dock they moved.

    The stretch value still has to travel upward (the containers above need it
    for the next real layout), so this suppresses only the resize.  Containers
    whose own children changed reach ``updateStretch()`` through
    ``insert()`` / ``childEvent_()`` instead, and still lay themselves out --
    room has to be made for a dock that just arrived.
    """

    _suppressResize = False

    def childStretchChanged(self):
        self._suppressResize = True
        try:
            self.updateStretch()
        finally:
            self._suppressResize = False

    def setSizes(self, sizes):
        if self._suppressResize:
            return
        super().setSizes(sizes)


class _StableVContainer(_ResizeOnlyWhatMoved, VContainer):
    pass


class _StableHContainer(_ResizeOnlyWhatMoved, HContainer):
    pass


class _LayoutPreservingDockArea(DockArea):
    """ A DockArea that only re-lays-out the part of the layout you changed. """

    def makeContainer(self, typ):
        if typ == 'vertical':
            return _StableVContainer(self)
        if typ == 'horizontal':
            return _StableHContainer(self)
        return super().makeContainer(typ)

    def addTempArea(self):
        """ Float docks into an area that preserves layout the same way.

        pyqtgraph hard-codes ``DockArea`` here, so without this the window a
        dock is floated into behaves like stock pyqtgraph -- and, more to the
        point, the area the dock *left* is resized by that area's ``addDock``
        rather than this class's.
        """
        if self.home is not None:
            return self.home.addTempArea()

        area = type(self)(temporary=True, home=self)
        self.tempAreas.append(area)
        window = TempAreaWindow(area)
        area.win = window
        window.show()
        return area

    def addDock(self, dock=None, position='bottom', relativeTo=None, **kwds):
        """ Add or move a dock without resizing the parts of the layout it left alone.

        Suppressing the stretch-change resize (see ``_ResizeOnlyWhatMoved``)
        is not enough on its own, because rearranging docks *restructures* the
        containers above them.  Tabbing the two docks of a column together,
        for instance, leaves that column holding a single tab container, so
        pyqtgraph dissolves the column and puts the tab container in its place
        -- a genuine child change for the splitter that holds the columns,
        which then re-divided the whole window width and undid the widths the
        user had dragged on the *other* side of the window.

        A container that ends up with the same number of children as it
        started with did not really gain or lose a pane, whatever happened
        inside it, so it keeps the sizes it had.  One that did (a new column
        was split off, or the last dock left one) is laid out by pyqtgraph as
        before -- the space has to come from somewhere.

        The area the dock is *leaving* gets the same protection.  Whoever
        gains a dock is the one running, so floating a dock out (pyqtgraph
        runs this on the new window's area) and dragging one back in are both
        covered from here, rather than needing every method that can move a
        dock to be wrapped.
        """
        areas = [self]
        source = getattr(dock, 'area', None)
        if source is not self and isinstance(source, _LayoutPreservingDockArea):
            areas.append(source)
        sizes = [(area, area._containerSizes()) for area in areas]
        try:
            return super().addDock(dock, position, relativeTo, **kwds)
        finally:
            for area, previous in sizes:
                area._restoreContainerSizes(previous)

    def _containerSizes(self):
        """ {container: sizes} for every splitter currently in the tree.

        A temporary area is torn down as its last dock leaves, so by the time
        this runs again its containers can be deleted C++ objects; touching
        one raises RuntimeError rather than AttributeError, which ``hasattr``
        does not catch.
        """
        sizes = {}

        def walk(container):
            if container is None:
                return
            if hasattr(container, 'sizes') and hasattr(container, 'count'):
                sizes[container] = container.sizes()
            if hasattr(container, 'count') and hasattr(container, 'widget'):
                for i in range(container.count()):
                    walk(container.widget(i))

        try:
            walk(self.topContainer)
        except RuntimeError:
            return {}
        return sizes

    def _restoreContainerSizes(self, sizes):
        # Walks the tree as it is *now*, so containers that were closed during
        # the move are never touched -- their Qt objects are already gone.
        for container in self._containerSizes():
            previous = sizes.get(container)
            if previous is not None and len(previous) == container.count():
                container.setSizes(previous)


class ImConMainView(QtWidgets.QMainWindow):
    sigLoadParamsFromHDF5 = QtCore.Signal()
    sigLoadParamsFromZarr = QtCore.Signal()
    sigPickSetup = QtCore.Signal()
    sigClosing = QtCore.Signal()
    sigSaveWidgetState = QtCore.Signal()
    sigLoadWidgetState = QtCore.Signal()
    sigOpenShortcutEditor = QtCore.Signal()
    sigOpenSessionNotes = QtCore.Signal()
    sigOpenConfigEditor = QtCore.Signal()
    sigOpenScanCapabilities = QtCore.Signal()
    sigOpenDeviceStore = QtCore.Signal()
    sigOpenMemoryLimits = QtCore.Signal()
    sigOpenRecordingFolder = QtCore.Signal()
    sigOpenStorageProfiles = QtCore.Signal()
    sigOpenAfterRecording = QtCore.Signal()
    #: View > Layouts: save the panel arrangement under a name / switch to a
    #: saved one (its name) / delete one.
    sigSaveLayoutAs = QtCore.Signal()
    sigSwitchLayout = QtCore.Signal(str)
    sigDeleteLayout = QtCore.Signal()
    sigOpenSetupFolder = QtCore.Signal()
    sigOpenAddPanel = QtCore.Signal()
    sigDetectorOverlayToggled = QtCore.Signal(bool)
    # Emitted on show/hide (i.e. module tab switches in the multi-module
    # window) so the ShortcutManager only keeps the visible module's set live.
    sigModuleVisibilityChanged = QtCore.Signal(bool)

    # Set when a saved dock layout has been restored: its splitter sizes are
    # the user's own and must not be replaced by content-derived ones.
    _layoutRestored = False
    _initialDockLayoutPending = False

    def __init__(self, options, viewSetupInfo, *args, **kwargs):
        self.__logger = initLogger(self)
        self.__logger.debug('Initializing')
        
        super().__init__(*args, **kwargs)

        self.pickSetupDialog = PickSetupDialog(self)
        self.pickDatasetsDialog = PickDatasetsDialog(self, allowMultiSelect=False)
        self.sessionNotesDialog = SessionNotesDialog(self)
        self.memoryLimitsDialog = MemoryLimitsDialog(self)
        self.recordingFolderDialog = RecordingFolderDialog(self)
        self.storageProfilesDialog = StorageProfilesDialog(self)
        self.afterRecordingDialog = AfterRecordingDialog(self)
        self.scanCapabilitiesDialog = ScanCapabilitiesDialog(self)
        self.replaySettingsDialog = ReplaySettingsDialog(self)
        self.setupFolderDialog = SetupFolderDialog(
            self, appliesWhen='Saving restarts ImSwitch with the setup chosen here.'
        )

        self.viewSetupInfo = viewSetupInfo
        self._setupSummary = viewerSetupSummary(options.setupFileName, viewSetupInfo)

        # Widget factory
        self.factory = widgets.WidgetFactory(options)
        self.docks = {}
        self.widgets = {}
        # Panels that failed to build at startup ({key: error}), and the
        # placeholders standing in docks for panels whose section is missing.
        self.panelBuildErrors = {}
        self.panelPlaceholders = {}

        # Menu bar. Each menu answers one question:
        #   File        -- what goes into, or comes back out of, saved files
        #   Hardware    -- which microscope this is, and how it is described
        #   Transforms  -- where each detector's pixels are in the sample
        #   View        -- how the panels are arranged
        #   Shortcuts   -- the key bindings
        #   Preferences -- settings of this computer, kept in
        #                  imcontrol_options.json; MultiModuleWindow appends
        #                  the application-wide ones, and the Help menu.
        menuBar = self.menuBar()
        file = menuBar.addMenu('&File')
        hardware = menuBar.addMenu('&Hardware')
        transforms = menuBar.addMenu('&Transforms')
        view = menuBar.addMenu('&View')
        self.shortcutsMenu = menuBar.addMenu('&Shortcuts')
        preferences = menuBar.addMenu('&Preferences')
        for menu in (file, hardware, transforms, view, preferences):
            menu.setToolTipsVisible(True)

        self.sessionNotesAction = QtWidgets.QAction('Session notes…', self)
        self.sessionNotesAction.setToolTip(
            'Free text attached to the metadata of every recording saved'
            ' during this session'
        )
        self.sessionNotesAction.triggered.connect(self.sigOpenSessionNotes)
        file.addAction(self.sessionNotesAction)

        file.addSeparator()

        self.loadParamsAction = QtWidgets.QAction('Load parameters from saved HDF5 file…', self)
        self.loadParamsAction.triggered.connect(self.sigLoadParamsFromHDF5)
        file.addAction(self.loadParamsAction)

        self.loadParamsZarrAction = QtWidgets.QAction('Load parameters from saved Zarr store…', self)
        self.loadParamsZarrAction.triggered.connect(self.sigLoadParamsFromZarr)
        file.addAction(self.loadParamsZarrAction)

        file.addSeparator()

        self.saveWidgetStateAction = QtWidgets.QAction('Save Widget States…', self)
        self.saveWidgetStateAction.triggered.connect(self.sigSaveWidgetState)
        file.addAction(self.saveWidgetStateAction)

        self.loadWidgetStateAction = QtWidgets.QAction('Load Widget States…', self)
        self.loadWidgetStateAction.triggered.connect(self.sigLoadWidgetState)
        file.addAction(self.loadWidgetStateAction)

        self.pickSetupAction = QtWidgets.QAction('Pick hardware setup…', self)
        self.pickSetupAction.setToolTip(
            'Choose which setup file this microscope runs on. ImSwitch restarts.'
        )
        self.pickSetupAction.triggered.connect(self.sigPickSetup)
        hardware.addAction(self.pickSetupAction)

        self.configEditorAction = QtWidgets.QAction('Edit hardware configuration…', self)
        self.configEditorAction.setToolTip(
            'Open the Config Studio on this microscope’s setup files.'
            ' Saved changes take effect when ImSwitch is restarted.'
        )
        self.configEditorAction.triggered.connect(self.sigOpenConfigEditor)
        hardware.addAction(self.configEditorAction)

        self.deviceStoreAction = QtWidgets.QAction('Install device packages…', self)
        self.deviceStoreAction.setToolTip(
            'Install, update or remove device plugins and vendor Python packages'
            ' (the user packages folder of a standalone installation).'
            ' Changes take effect when ImSwitch is restarted.'
        )
        self.deviceStoreAction.triggered.connect(self.sigOpenDeviceStore)
        hardware.addAction(self.deviceStoreAction)

        hardware.addSeparator()

        self.scanCapabilitiesAction = QtWidgets.QAction('What this setup can scan…', self)
        self.scanCapabilitiesAction.setToolTip(
            'Every scan engine of this setup and what it can do: native,'
            ' emulated or impossible, and why.'
        )
        self.scanCapabilitiesAction.triggered.connect(self.sigOpenScanCapabilities)
        hardware.addAction(self.scanCapabilitiesAction)

        self.addPanelAction = QtWidgets.QAction('Add panel…', self)
        self.addPanelAction.setToolTip(
            'Add a panel to this session without restarting, and optionally'
            ' save it to the setup file.'
        )
        self.addPanelAction.triggered.connect(self.sigOpenAddPanel)
        view.addAction(self.addPanelAction)

        # Checkable, but left unconnected until the dock it toggles exists --
        # the menu bar is built before the dock area.
        self.logAction = QtWidgets.QAction('Log', self, checkable=True)
        self.logAction.setToolTip(
            'Show the ImSwitch2 log. Records are buffered from startup at Debug'
            ' level, so opening this shows what already happened.'
        )
        view.addAction(self.logAction)

        self.resetLayoutAction = QtWidgets.QAction('Reset panel layout', self)
        self.resetLayoutAction.setToolTip(
            'Put every panel back where this hardware setup puts it, at the'
            ' sizes its contents ask for.'
        )
        self.resetLayoutAction.triggered.connect(self.resetDockLayout)
        view.addAction(self.resetLayoutAction)

        # Named layouts: the arrangement of the panels, kept under a name per
        # setup (model/named_layouts.py). The saved names are put in by
        # setNamedLayouts once the controller has read them.
        self.layoutsMenu = view.addMenu('Layouts')
        self.layoutsMenu.setToolTipsVisible(True)
        self.layoutsMenu.setToolTip(
            'Save the way the panels are arranged under a name, and switch between'
            ' saved arrangements. Kept per hardware setup on this computer; never'
            ' touches hardware.'
        )
        self.setNamedLayouts([])

        # Imported by class, not through the lazy ``widgets`` namespace: once
        # anything imports the HardwareStatusWidget *module* directly, the
        # package attribute of that name is the module, not the class.
        from .widgets.HardwareStatusWidget import HardwareStatusWidget
        self.hardwareStatusWidget = self.factory.createWidget(HardwareStatusWidget)
        self.hardwareStatusWidget.hide()
        self.hardwareStatusAction = QtWidgets.QAction('Hardware status…', self)
        self.hardwareStatusAction.setToolTip(
            'Connection state of every device in this setup.'
        )
        self.hardwareStatusAction.triggered.connect(self.showHardwareStatus)
        hardware.addAction(self.hardwareStatusAction)

        from .widgets.CalibrationsWidget import CalibrationsWidget
        self.calibrationsWidget = self.factory.createWidget(CalibrationsWidget)
        self.calibrationsWidget.hide()
        self.calibrationsAction = QtWidgets.QAction('Calibrations…', self)
        self.calibrationsAction.setToolTip(
            'Laser power calibrations: which one each laser uses, their details,'
            ' swapping, import and export.'
        )
        self.calibrationsAction.triggered.connect(self.showCalibrations)
        hardware.addAction(self.calibrationsAction)

        from .widgets.CalibrationRunWidget import CalibrationRunWidget
        self.calibrationRunWidget = self.factory.createWidget(CalibrationRunWidget)
        self.calibrationRunWidget.hide()
        self.calibrationRunAction = QtWidgets.QAction('Measure calibration…', self)
        self.calibrationRunAction.setToolTip(
            'Measure a calibration with an instrument: waveplate polarisation, laser power.'
        )
        self.calibrationRunAction.triggered.connect(self.showCalibrationRun)
        hardware.addAction(self.calibrationRunAction)

        # Never stops start-up: without the window the entry is disabled.
        try:
            from .widgets.PlacementWidget import PlacementWidget
            self.placementWidget = self.factory.createWidget(PlacementWidget)
            self.placementWidget.hide()
        except Exception as e:  # noqa: BLE001
            self.__logger.warning(f'The Detector placement window could not be built: {e}')
            self.placementWidget = None
        self.placementAction = QtWidgets.QAction('Detector placement…', self)
        self.placementAction.setToolTip(
            'Which detector is the reference and which calibration places each'
            ' other detector in the sample')
        self.placementAction.triggered.connect(self.showPlacement)
        self.placementAction.setEnabled(self.placementWidget is not None)
        transforms.addAction(self.placementAction)
        self.detectorOverlayAction = QtWidgets.QAction('Overlay detectors on the reference', self)
        self.detectorOverlayAction.setCheckable(True)
        self.detectorOverlayAction.setToolTip(
            'Draw every placed detector\'s live image over the reference detector\'s')
        self.detectorOverlayAction.toggled.connect(self.sigDetectorOverlayToggled)
        transforms.addAction(self.detectorOverlayAction)
        self.transformCalibrationAction = QtWidgets.QAction('Transform calibration panel', self)
        self.transformCalibrationAction.triggered.connect(self.showTransformCalibration)
        transforms.addAction(self.transformCalibrationAction)
        transforms.aboutToShow.connect(self._refreshTransformsMenu)
        self._refreshTransformsMenu()

        # Add Configure Shortcuts action to Shortcuts menu
        self.configureShortcutsAction = QtWidgets.QAction('Configure Shortcuts…', self)
        self.configureShortcutsAction.triggered.connect(self.sigOpenShortcutEditor)
        self.shortcutsMenu.addAction(self.configureShortcutsAction)
        self.shortcutsMenu.addSeparator()

        self.recordingFolderAction = QtWidgets.QAction('Recordings folder…', self)
        self.recordingFolderAction.setToolTip(
            'Where recordings and snapshots are saved by default on this'
            ' computer. Applied when saved.'
        )
        self.recordingFolderAction.triggered.connect(self.sigOpenRecordingFolder)
        preferences.addAction(self.recordingFolderAction)

        self.storageProfilesAction = QtWidgets.QAction('Storage profiles…', self)
        self.storageProfilesAction.setToolTip(
            'How recordings are compressed and chunked: create and edit the'
            ' storage profiles offered in the Recording panel on this computer.'
        )
        self.storageProfilesAction.triggered.connect(self.sigOpenStorageProfiles)
        preferences.addAction(self.storageProfilesAction)

        self.setupFolderAction = QtWidgets.QAction('Setup folder…', self)
        self.setupFolderAction.setToolTip(
            'Which folder this computer takes hardware setup files from'
            ' (subfolders included), and the setup to use from it.'
            ' ImSwitch restarts.'
        )
        self.setupFolderAction.triggered.connect(self.sigOpenSetupFolder)
        preferences.addAction(self.setupFolderAction)

        self.memoryLimitsAction = QtWidgets.QAction('Memory limits…', self)
        self.memoryLimitsAction.setToolTip(
            'How much memory ImSwitch may use on this computer for recording'
            ' buffers and automatic ImProcess work. Applied when saved.'
        )
        self.memoryLimitsAction.triggered.connect(self.sigOpenMemoryLimits)
        preferences.addAction(self.memoryLimitsAction)

        self.afterRecordingAction = QtWidgets.QAction('After recording…', self)
        self.afterRecordingAction.setToolTip(
            'What to do with the files a recording or snapshot has written: copy'
            ' them (verified), open them in ImProcess, run a script. Applied when saved.'
        )
        self.afterRecordingAction.triggered.connect(self.sigOpenAfterRecording)
        preferences.addAction(self.afterRecordingAction)

        # Window
        self.setWindowTitle('ImSwitch')

        # Hide the QMainWindow status bar — it is unused and wastes vertical
        # space when this window is embedded inside MultiModuleWindow's tab widget.
        self.statusBar().hide()

        self.cwidget = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        self.cwidget.setLayout(layout)
        self.setCentralWidget(self.cwidget)

        # Which panels are built, in which order (controllers are built in
        # the order of self.widgets, as they always were), and their titles:
        # the setup's widgetLayout first, then the default tables.
        if viewSetupInfo.widgetLayout is None:
            rightDockInfos = dict(_DEFAULT_RIGHT_DOCK_INFOS)
            leftDockInfos = dict(_DEFAULT_LEFT_DOCK_INFOS)
            layoutRows = {}
        else:
            rightDockInfos = dict(_build_dock_infos_from_layout(viewSetupInfo.widgetLayout.right))
            leftDockInfos = dict(_build_dock_infos_from_layout(viewSetupInfo.widgetLayout.left))
            layoutRows = {
                panels.DockZone.RIGHT: _layoutRows(viewSetupInfo.widgetLayout.right),
                panels.DockZone.LEFT: _layoutRows(viewSetupInfo.widgetLayout.left),
            }
            # Widgets not mentioned in the explicit layout still get built,
            # and docked where their default placement puts them, so nothing
            # enabled is silently dropped.
            placed = set(rightDockInfos) | set(leftDockInfos)
            for key, info in _DEFAULT_RIGHT_DOCK_INFOS.items():
                if key not in placed:
                    rightDockInfos[key] = info
            for key, info in _DEFAULT_LEFT_DOCK_INFOS.items():
                if key not in placed:
                    leftDockInfos[key] = info

        # Where each dock goes is not decided by these tables: the setup's
        # widgetLayout places the panels it names, and every other panel goes
        # to its default stack (model/panels.py STACKS) -- see panel_docks.
        self._explicitPlacements = panel_docks.explicitPlacements(layoutRows)
        self._panelTitles = {key: info.name
                             for key, info in {**rightDockInfos, **leftDockInfos}.items()}

        otherDockKeys = ['Image']
        allDockKeys = list(rightDockInfos.keys()) + list(leftDockInfos.keys()) + otherDockKeys

        self.dockArea = _LayoutPreservingDockArea()
        enabledDockKeys = self.viewSetupInfo.availableWidgets
        if enabledDockKeys is False:
            enabledDockKeys = []
        elif enabledDockKeys is True:
            enabledDockKeys = allDockKeys
        else:
            enabledDockKeys = _renameRetiredWidgetKeys(enabledDockKeys, self.__logger)
        # A setup with instruments always gets their panel: without it a
        # connected power meter or polarimeter shows no reading anywhere.
        if getattr(self.viewSetupInfo, 'instruments', None) and 'Instruments' not in enabledDockKeys:
            enabledDockKeys = list(enabledDockKeys) + ['Instruments']

        if 'Image' in enabledDockKeys:
            self.docks['Image'] = titledDock('Image Display', size=(1, 1))
            self.widgets['Image'] = self.factory.createWidget(
                widgets.ImageWidget, setupSummary=self._setupSummary
            )
            self.docks['Image'].addWidget(self.widgets['Image'])
            self.factory.setArgument('napariViewer', self.widgets['Image'].napariViewer)
            # The viewer keeps the centre; every column and strip is put
            # beside or under it.
            self.dockArea.addDock(self.docks['Image'])

        builtKeys = self._buildPanelDocks(
            {k: v for k, v in rightDockInfos.items() if k in enabledDockKeys})
        builtKeys += self._buildPanelDocks(
            {k: v for k, v in leftDockInfos.items() if k in enabledDockKeys})

        # --- Log panel ---
        # Deliberately not a _DEFAULT_*_DOCK_INFOS entry: those drive the widget
        # and controller factories by name, and the log view is a plain view onto
        # the process-wide buffer with no controller behind it.  For the same
        # reason it stays out of self.widgets, which ImConMainController iterates
        # to build a <Key>Controller for every entry.
        #
        # Built even when hidden -- it costs an empty text view, and a standalone
        # bundle has no console behind it, so on macOS the log is otherwise
        # unreachable.  The records it shows were buffered from startup, long
        # before anyone opens the panel.
        self.docks['Log'] = titledDock('Log', size=(1, _LOG_HEIGHT_STRETCH))
        self.logWidget = LogWidget()
        self.docks['Log'].addWidget(self.logWidget)
        builtKeys.append('Log')

        panel_docks.placeDocks(self, builtKeys)

        if 'Log' not in enabledDockKeys:
            self.docks['Log'].hide()
        self.logAction.setChecked(not self.docks['Log'].isHidden())
        self.logAction.toggled.connect(self._setLogVisible)

        # Add dock area to layout
        layout.addWidget(self.dockArea)

        # The arrangement this setup file asks for, kept for View > Reset
        # panel layout.  Taken before anything has had a chance to move.
        self._defaultDockState = self.dockArea.saveState()

        # Maximize window
        self.showMaximized()
        self.hide()  # Minimize time the window is displayed while loading multi module window

        # First pass at the dock proportions.  The panels are still empty at
        # this point (their controllers populate them afterwards), so this is
        # only a starting point -- ImConMainController calls
        # applyContentAwareDockSizing() again once everything is built.
        self.applyContentAwareDockSizing()

        # Reset to a compact size so this widget's size hint doesn't push
        # MultiModuleWindow below the screen bottom when embedded.
        # setStretch ratios are proportional so they survive the resize.
        self.resize(800, 600)

        # showMaximized() above made this a top-level window for a moment, and
        # Qt writes a layout-derived *explicit* minimum onto a window when its
        # layout activates.  That minimum outlives the reparenting into
        # MultiModuleWindow's tab widget, where it is no longer recomputed --
        # it would pin the application window to whatever the panels happened
        # to need while they were still empty, and it takes precedence over
        # minimumSizeHint() below.
        self.setMinimumSize(0, 0)

    # ------------------------------------------------------------------
    # Dock sizing
    # ------------------------------------------------------------------

    def applyContentAwareDockSizing(self):
        """Give each dock a stretch factor that reflects how tall its panel is.

        pyqtgraph splits a container's space in proportion to its children's
        stretch factors, so the ``size=(1, 1)`` every dock is created with
        hands a one-row panel exactly as much height as a thirty-row one.
        What used to hide that was panels refusing to shrink: a splitter never
        goes below the sum of its children's minimum heights, so the layout
        was really being decided by minimums.  That is also what pushed the
        window past the bottom of the screen, and why dragging a dock (which
        makes pyqtgraph recompute every size from the stretch factors alone)
        rearranged everything else.

        Sizing from content instead makes both the startup layout and every
        later rearrangement land where it should, and lets the panels stay
        freely shrinkable -- see ``Widget.makeScrollable()``.
        """
        widestPanel = 1
        for widgetKey, dock in self.docks.items():
            widget = self.widgets.get(widgetKey)
            if widget is None or widgetKey == 'Image':
                continue

            hint = (widget.panelContentSizeHint()
                    if hasattr(widget, 'panelContentSizeHint') else widget.sizeHint())
            # A panel of stacked plots is the one in its column that needs
            # the height; a form scrolls.
            placement = panel_docks.placementFor(self, widgetKey)
            spec = panels.panelSpec(widgetKey)
            tallest = _MAX_DOCK_STRETCH * (
                _PLOT_HEIGHT_FACTOR if spec is not None and spec.size is panels.SizeClass.PLOT
                else 1)
            height = min(max(hint.height(), _MIN_DOCK_STRETCH), tallest)
            width = min(max(hint.width(), _MIN_DOCK_WIDTH_STRETCH),
                        _MAX_DOCK_WIDTH_STRETCH)
            if placement.zone is not panels.DockZone.BOTTOM:
                # The strip under the viewer is as wide as the viewer.
                widestPanel = max(widestPanel, width)
            # The splitter divides the column between whole docks, title bar
            # included, so a dock asking for exactly its panel's height opens
            # one title bar short of it -- which is enough to cut off the last
            # row of every panel at once.
            dock.setStretch(width, height + _dockTitleHeight(dock))

        if 'Image' in self.docks:
            # Stretch factors share one scale across the whole area, so the
            # viewer's share has to be expressed against the panel columns
            # beside it (width) and the strip under it (height) rather than
            # as a bare number.
            tallestUnder = max(
                [dock.stretch()[1] for key, dock in self.docks.items()
                 if key != 'Image' and panel_docks.placementFor(self, key).zone
                 is panels.DockZone.BOTTOM] or [_MIN_DOCK_STRETCH])
            self.docks['Image'].setStretch(widestPanel * _IMAGE_WIDTH_MULTIPLE,
                                           tallestUnder * _IMAGE_HEIGHT_MULTIPLE)

    def _setLogVisible(self, visible):
        dock = self.docks.get('Log')
        if dock is not None:
            dock.show() if visible else dock.hide()

    def setNamedLayouts(self, names):
        """Rebuild View > Layouts: save, the saved names, delete, default."""
        menu = self.layoutsMenu
        menu.clear()
        saveAction = menu.addAction('Save current layout as…')
        saveAction.setToolTip('Keep the present panel arrangement under a name.')
        saveAction.triggered.connect(lambda _checked=False: self.sigSaveLayoutAs.emit())
        menu.addSeparator()
        for name in names:
            action = menu.addAction(name)  # the name is data, not a mnemonic
            action.setText(name.replace('&', '&&'))
            action.setToolTip(f'Arrange the panels as saved in “{name}”.')
            action.triggered.connect(
                lambda _checked=False, layoutName=name: self.sigSwitchLayout.emit(layoutName))
        if names:
            menu.addSeparator()
        deleteAction = menu.addAction('Delete layout…')
        deleteAction.setEnabled(bool(names))
        deleteAction.triggered.connect(lambda _checked=False: self.sigDeleteLayout.emit())
        defaultAction = menu.addAction('Default layout')
        defaultAction.setToolTip('Where this hardware setup puts the panels (as Reset panel layout).')
        defaultAction.triggered.connect(lambda _checked=False: self.resetDockLayout())

    def askLayoutName(self, message=''):
        """Ask for the name to save the layout under; None when cancelled."""
        text, ok = QtWidgets.QInputDialog.getText(
            self, 'Save current layout',
            (message + '\n\n' if message else '') + 'Name of the layout:')
        return text if ok else None

    def askToReplaceLayout(self, name):
        answer = QtWidgets.QMessageBox.question(
            self, 'Save current layout', f'A layout named “{name}” exists. Replace it?')
        return answer == QtWidgets.QMessageBox.Yes

    def askLayoutToDelete(self, names):
        """Ask which saved layout to delete and to confirm; None when cancelled."""
        name, ok = QtWidgets.QInputDialog.getItem(
            self, 'Delete layout', 'Layout to delete:', list(names), 0, False)
        if not ok:
            return None
        answer = QtWidgets.QMessageBox.question(
            self, 'Delete layout', f'Delete the layout “{name}”? This cannot be undone.')
        return name if answer == QtWidgets.QMessageBox.Yes else None

    def resetDockLayout(self):
        """ Put the panels back where this hardware setup puts them.

        Dragging a dock makes pyqtgraph recompute every other dock's size, so
        a layout can end up somewhere nobody wanted it; this is the way back
        without restarting.
        """
        if getattr(self, '_defaultDockState', None) is None:
            return
        try:
            panel_docks.restoreLayout(self, self._defaultDockState)
        except Exception as e:
            self.__logger.warning(f'Failed to reset GUI dock layout: {e}')
            return
        finally:
            # pyqtgraph shows every dock it lays out; the Log stays as View > Log says.
            self._setLogVisible(self.logAction.isChecked())
        self.applyContentAwareDockSizing()
        self._redistributeDockSpace()

    def scheduleInitialDockLayout(self):
        """ Ask for one more sizing pass the next time this window is shown.

        Panels are still empty while this view is being constructed, and a
        couple of them (the detector parameter trees) only report their real
        size once they have actually been on screen, so the proportions have
        to be settled after both have happened.  Skipped when a saved layout
        was restored: those splitter sizes are the user's own.
        """
        if self._layoutRestored:
            return
        if self.isVisible():
            QtCore.QTimer.singleShot(0, self._applyInitialDockLayout)
        else:
            self._initialDockLayoutPending = True

    def runWhenShown(self, callback):
        """ Run ``callback`` once this window is on screen and laid out
        (queued: the dock area gets its final size after the show event). """
        if self.isVisible():
            QtCore.QTimer.singleShot(0, callback)
        else:
            self.__dict__.setdefault('_runWhenShown', []).append(callback)

    def _applyInitialDockLayout(self):
        self.applyContentAwareDockSizing()
        self._redistributeDockSpace()

    def _redistributeDockSpace(self):
        """Re-run pyqtgraph's stretch-to-size pass at the window's real size.

        ``Container.updateStretch()`` turns stretch factors into splitter
        sizes using the container's height *at that moment*, and it runs while
        the docks are being added -- long before the window has been given the
        size it opens at.  Without this the proportions computed at startup
        are the ones for an 800x600 window.
        """
        def walk(container):
            # Depth first: a container's own stretch is the sum (or maximum) of
            # its children's, so the children have to be settled before the
            # parent divides its width between them.
            if container is None:
                return
            if hasattr(container, 'count') and hasattr(container, 'widget'):
                for i in range(container.count()):
                    child = container.widget(i)
                    if hasattr(child, 'updateStretch'):
                        walk(child)
            if hasattr(container, 'updateStretch'):
                container.updateStretch()

        walk(self.dockArea.topContainer)

    def minimumSizeHint(self):
        """Never demand more room than the screen has.

        This window is a page of MultiModuleWindow's tab widget, so whatever
        minimum it reports becomes the application window's minimum -- and a
        window that cannot be made as small as the screen opens with its
        bottom edge below it, which no amount of resizing fixes (maximising
        and restoring is the workaround people find).  Panels scroll their own
        contents, so being handed less than they asked for costs a scrollbar,
        not a missing row.
        """
        hint = super().minimumSizeHint()
        screen = self.screen() if hasattr(self, 'screen') else None
        if screen is None:
            screen = QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            hint.setWidth(min(hint.width(), int(available.width() * _MAX_MINIMUM_SCREEN_FRACTION)))
            hint.setHeight(min(hint.height(), int(available.height() * _MAX_MINIMUM_SCREEN_FRACTION)))
        return hint

    def addShortcuts(self, shortcuts):
        """Legacy method - shortcuts are now managed by ShortcutManager.
        
        This method is retained for backward compatibility but is no longer used.
        The ShortcutManager handles all shortcut binding and menu population.
        """
        pass
        
    def updateMenuActionShortcuts(self, effectiveBindings: Dict[str, str]) -> None:
        """Update File menu actions to display their effective shortcut keys.
        
        Updates the QAction text to include the shortcut hint (\tKey) for display.
        The actual keyboard binding is managed by ShortcutManager to avoid conflicts.
        
        Args:
            effectiveBindings: Dict mapping actionId to effective key sequence
        """
        actionInfo = {
            'app.loadParams': (self.loadParamsAction, 'Load parameters from saved HDF5 file…'),
            'app.loadParamsZarr': (self.loadParamsZarrAction, 'Load parameters from saved Zarr store…'),
            'app.saveWidgetStates': (self.saveWidgetStateAction, 'Save Widget States…'),
            'app.loadWidgetStates': (self.loadWidgetStateAction, 'Load Widget States…'),
        }
        
        for actionId, (qAction, baseText) in actionInfo.items():
            keySeq = effectiveBindings.get(actionId)
            if keySeq:
                # Format: "Menu Text\tShortcut" - Qt displays shortcut on the right
                if isinstance(keySeq, list):
                    keySeq = keySeq[0]  # Use first key if multiple
                qAction.setText(f"{baseText}\t{keySeq}")
            else:
                # Action is disabled or has no binding
                qAction.setText(baseText)

    def setHardwareNotice(self, text, tooltip=''):
        """Show (or clear) the non-blocking notice that devices did not start.

        It lives in the status bar, which stays hidden while all is well. The
        user can dismiss it; it comes back only when the set of problems
        changes.
        """
        bar = self.statusBar()
        if self.__dict__.get('_hardwareNoticeLabel') is None:
            self._hardwareNoticeLabel = QtWidgets.QLabel()
            self._hardwareNoticeLabel.setStyleSheet('font-weight: bold;')
            self._hardwareNoticeButton = QtWidgets.QPushButton('Hardware status\u2026', icon=instrumentIcon('settings'))
            self._hardwareNoticeButton.clicked.connect(self.showHardwareStatus)
            self._hardwareNoticeDismiss = QtWidgets.QPushButton('Dismiss', icon=instrumentIcon('cancel'))
            self._hardwareNoticeDismiss.clicked.connect(self._dismissHardwareNotice)
            bar.addWidget(self._hardwareNoticeLabel, 1)
            bar.addPermanentWidget(self._hardwareNoticeButton)
            bar.addPermanentWidget(self._hardwareNoticeDismiss)
            self._hardwareNoticeKey = None
            self._hardwareNoticeDismissedKey = None
        if not text:
            self._hardwareNoticeKey = None
            self._hardwareNoticeDismissedKey = None
            bar.hide()
            return
        key = (text, tooltip)
        self._hardwareNoticeKey = key
        self._hardwareNoticeLabel.setText('\u26a0 ' + text)
        self._hardwareNoticeLabel.setToolTip(tooltip)
        if key != self._hardwareNoticeDismissedKey:
            bar.show()

    def showStatusLine(self, text, error=False):
        """Say what a background job did (a verified copy, a refused action).

        Uses the status bar, which stays hidden while there is nothing to say:
        a success shows for a few seconds, an error stays until the next
        message or until it is dismissed. A hardware notice that is showing
        keeps the bar; it is hidden again only when nothing else is shown.
        """
        bar = self.statusBar()
        if not self.__dict__.get('_statusLineWired'):
            self._statusLineWired = True
            bar.messageChanged.connect(self._hideStatusBarIfIdle)
        bar.showMessage(('\u26a0 ' if error else '') + str(text), 0 if error else 8000)
        bar.show()

    def showPersistentStatus(self, text):
        """Keep ``text`` on the status bar until it is called again with None
        or an empty text (a hook script that is running). Separate from the
        messages of :meth:`showStatusLine`, which it does not replace."""
        label = self.__dict__.get('_persistentStatusLabel')
        bar = self.statusBar()
        if label is None:
            label = self._persistentStatusLabel = QtWidgets.QLabel()
            label.setStyleSheet('padding: 0 8px; font-weight: bold;')
            bar.addPermanentWidget(label)
            if not self.__dict__.get('_statusLineWired'):
                self._statusLineWired = True
                bar.messageChanged.connect(self._hideStatusBarIfIdle)
        label.setText(str(text or ''))
        label.setVisible(bool(text))
        if text:
            bar.show()
        else:
            self._hideStatusBarIfIdle(bar.currentMessage())

    def _hideStatusBarIfIdle(self, message):
        label = self.__dict__.get('_persistentStatusLabel')
        if label is not None and label.isVisible():
            return
        key = self.__dict__.get('_hardwareNoticeKey')
        if not message and (key is None or key == self.__dict__.get('_hardwareNoticeDismissedKey')):
            self.statusBar().hide()

    def setStartupMessages(self, rows):
        """Show the start-up messages (``(level, title, text, detail)``,
        errors first) on the Image viewer's welcome background and in the
        Hardware status window. Returns whether the welcome background took
        them: False without an Image panel, or on a napari too old for it --
        the notice (:meth:`setHardwareNotice`) and Hardware status still
        have them. Only the main viewer shows them: the EtSTED / EtMonalisa
        viewers keep their setup summary alone."""
        rows = list(rows or ())
        statusWidget = self.__dict__.get('hardwareStatusWidget')
        if callable(getattr(statusWidget, 'setStartupMessages', None)):
            statusWidget.setStartupMessages(rows)
        viewer = getattr(self.widgets.get('Image'), 'napariViewer', None)
        setter = getattr(viewer, 'setStartupMessages', None)
        try:
            return bool(callable(setter) and setter(rows, self.showHardwareStatus))
        except Exception as error:
            self.__logger.warning(f'Could not show the start-up messages on the viewer: {error}')
            return False

    def _dismissHardwareNotice(self):
        self._hardwareNoticeDismissedKey = self._hardwareNoticeKey
        self.statusBar().hide()

    def showHardwareStatus(self):
        """Show and raise the global read-only hardware status window."""
        self.hardwareStatusWidget.show()
        self.hardwareStatusWidget.raise_()
        self.hardwareStatusWidget.activateWindow()

    def showCalibrations(self):
        """Show and raise the Calibrations window."""
        self.calibrationsWidget.sigRefreshRequested.emit()
        self.calibrationsWidget.show()
        self.calibrationsWidget.raise_()
        self.calibrationsWidget.activateWindow()

    def showCalibrationRun(self):
        """Show and raise the Measure calibration window."""
        self.calibrationRunWidget.sigRefreshRequested.emit()
        self.calibrationRunWidget.show()
        self.calibrationRunWidget.raise_()
        self.calibrationRunWidget.activateWindow()

    def showPlacement(self):
        """Show and raise the Detector placement window."""
        if self.placementWidget is None:
            return
        self.placementWidget.sigRefreshRequested.emit()
        self.placementWidget.show()
        self.placementWidget.raise_()
        self.placementWidget.activateWindow()

    def setDetectorOverlayChecked(self, checked):
        """Follow the overlay's state without announcing it again."""
        blocked = self.detectorOverlayAction.blockSignals(True)
        self.detectorOverlayAction.setChecked(bool(checked))
        self.detectorOverlayAction.blockSignals(blocked)

    def showTransformCalibration(self):
        """Show and raise the Transform Calibration panel, if the setup has it."""
        panel_docks.showPanel(self, 'TransformCalibration')

    def _refreshTransformsMenu(self):
        # Panels can be added while running, so ask each time the menu opens.
        has = 'TransformCalibration' in self.docks
        self.transformCalibrationAction.setEnabled(has)
        self.transformCalibrationAction.setToolTip(
            'Show the Transform Calibration panel' if has else
            'This setup has no Transform Calibration panel. View > Add panel… adds it.')

    def showPickSetupDialogBlocking(self):
        result = self.pickSetupDialog.exec_()
        return result == QtWidgets.QDialog.Accepted

    def showMemoryLimitsDialog(self):
        """Raise the memory-limits editor."""
        self.memoryLimitsDialog.show()
        self.memoryLimitsDialog.raise_()
        self.memoryLimitsDialog.activateWindow()

    def showScanCapabilitiesDialog(self):
        """Raise the report of what this setup can scan."""
        self.scanCapabilitiesDialog.show()
        self.scanCapabilitiesDialog.raise_()
        self.scanCapabilitiesDialog.activateWindow()

    def showRecordingFolderDialog(self):
        """Raise the recordings-folder editor."""
        self.recordingFolderDialog.show()
        self.recordingFolderDialog.raise_()
        self.recordingFolderDialog.activateWindow()

    def showStorageProfilesDialog(self):
        """Raise the storage-profile editor."""
        self.storageProfilesDialog.show()
        self.storageProfilesDialog.raise_()
        self.storageProfilesDialog.activateWindow()
    def showAfterRecordingDialog(self):
        """Raise the after-recording actions editor."""
        self.afterRecordingDialog.show()
        self.afterRecordingDialog.raise_()
        self.afterRecordingDialog.activateWindow()

    def showSetupFolderDialog(self):
        """Raise the setup-folder editor."""
        self.setupFolderDialog.show()
        self.setupFolderDialog.raise_()
        self.setupFolderDialog.activateWindow()

    def showSessionNotesDialog(self):
        """Raise the (modeless) session-notes editor, opening it if needed."""
        self.sessionNotesDialog.show()
        self.sessionNotesDialog.raise_()
        self.sessionNotesDialog.activateWindow()

    def showPickDatasetsDialogBlocking(self):
        result = self.pickDatasetsDialog.exec_()
        return result == QtWidgets.QDialog.Accepted

    def getLayoutState(self) -> Dict[str, Any]:
        """Return passive GUI layout state for persistence."""
        return {
            'dock_area': self.dockArea.saveState(),
        }

    def setLayoutState(self, state: Dict[str, Any]) -> None:
        """Restore passive GUI layout state if it is compatible with this setup."""
        dockAreaState = state.get('dock_area')
        if dockAreaState is None:
            return

        try:
            # Panels the saved layout does not mention (added to the setup
            # since) go where a fresh layout would put them.
            panel_docks.restoreLayout(self, dockAreaState)
        except Exception as e:
            self.__logger.warning(f'Failed to restore GUI dock layout: {e}')
        else:
            # The saved splitter sizes are the user's own; don't overwrite them
            # with content-derived ones when the window is first shown.
            self._layoutRestored = True
        # pyqtgraph shows every dock it lays out; the Log stays as View > Log says.
        self._setLogVisible(self.logAction.isChecked())

    def closeEvent(self, event):
        self.sigClosing.emit()
        event.accept()

    def showEvent(self, event):
        super().showEvent(event)
        if self._initialDockLayoutPending:
            self._initialDockLayoutPending = False
            # Queued: the dock area has not been given its final size yet
            # while this event is being delivered, and a panel that fills
            # itself in lazily (the detector parameter trees) only reports
            # its real size once it has been shown.
            QtCore.QTimer.singleShot(0, self._applyInitialDockLayout)
        for callback in self.__dict__.pop('_runWhenShown', []):
            QtCore.QTimer.singleShot(0, callback)
        self.sigModuleVisibilityChanged.emit(True)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.sigModuleVisibilityChanged.emit(False)

    def _buildPanelDocks(self, dockInfoDict):
        """ Build the widget and dock of every panel in ``dockInfoDict``, in
        its order; returns the keys built. The docks are placed afterwards,
        all together (see ``panel_docks.placeDock``). """
        built = []
        for widgetKey, dockInfo in dockInfoDict.items():
            if widgetKey == 'Scan':
                # A retired scan type stops ImControl with a message naming
                # its replacement; it is not an optional panel failing.
                retired = retiredScanWidgetTypeError(self.viewSetupInfo.scan.scanWidgetType)
                if retired is not None:
                    raise retired
            elif not self._isKnownWidget(widgetKey):
                # Same rule as availableWidgets, which ignores unknown keys:
                # a layout naming a panel that no longer exists (e.g. the
                # retired single-SLM "SLM", now "SLMs") must not stop ImControl.
                self.__logger.warning(
                    f'widgetLayout names "{widgetKey}", which is not a known'
                    f' widget; skipping it.')
                continue
            experimentalNote = panels.experimentalNote(widgetKey)
            if experimentalNote:
                self.__logger.warning(f'{experimentalNote} See docs/gui.rst.')
            try:
                self._createPanelWidget(widgetKey)
            except Exception as e:
                # One optional panel must not stop ImControl; the core ones
                # still do, as the rest of the application assumes them.
                if panels.isFatalAtStartup(widgetKey):
                    raise
                self.__logger.error(f'Panel {widgetKey} could not be built: {e}',
                                    exc_info=True)
                self.panelBuildErrors[widgetKey] = f'{type(e).__name__}: {e}'
                if isinstance(e, panels.PanelDependencyError):
                    self.showUnavailablePanel(widgetKey, e)
                else:
                    self._forgetAvailableWidget(widgetKey)
                    continue
            self.docks[widgetKey] = titledDock(dockInfo.name, size=(1, 1))
            if widgetKey in self.widgets:
                self.docks[widgetKey].addWidget(self.widgets[widgetKey])
            else:
                self.docks[widgetKey].addWidget(self.panelPlaceholders[widgetKey])
            built.append(widgetKey)
        return built

    @staticmethod
    def _isKnownWidget(widgetKey):
        """ Whether ``widgetKey`` names a widget class, without importing it
        (an import error is a panel failing to build, reported as such). """
        name = f'{widgetKey}Widget'
        return name in widgets.__all__ or name in vars(widgets)

    # ------------------------------------------------------------------
    # Panels: built at startup or added while running (see panel_docks)
    # ------------------------------------------------------------------

    def _createPanelWidget(self, widgetKey):
        """ Build the widget of panel ``widgetKey`` into ``self.widgets`` --
        or, when the panel would do nothing for want of its setup section, a
        placeholder saying so into ``self.panelPlaceholders``. """
        if panel_docks.needsPlaceholder(widgetKey, self.viewSetupInfo):
            placeholder = panel_docks.NotConfiguredPanel(panels.panelSpec(widgetKey))
            self.panelPlaceholders[widgetKey] = placeholder
            return placeholder
        widget = self.factory.createWidget(
            getattr(widgets, f'{widgetKey}Widget')
            if widgetKey != 'Scan' else
            getattr(widgets, f'{widgetKey}Widget{resolve_scan_info(self.viewSetupInfo.scan).frontend_type}'),
            **({'setupSummary': self._setupSummary} if widgetKey in ('EtSTED', 'EtMonalisa') else {})
        )
        self.widgets[widgetKey] = widget
        return widget

    def showUnavailablePanel(self, widgetKey, error):
        """Keep a failed optional dependency's dock, without a live widget."""
        widget = self.widgets.pop(widgetKey, None)
        old = self.panelPlaceholders.pop(widgetKey, None)
        placeholder = panel_docks.UnavailablePanel(panels.panelSpec(widgetKey), error)
        self.panelPlaceholders[widgetKey] = placeholder
        for removed in (widget, old):
            if removed is not None:
                removed.hide()
                removed.setParent(None)
                if removed is widget:
                    self._closeGraphicsViews(widget)
                removed.deleteLater()
        if widgetKey in self.docks:
            self.docks[widgetKey].addWidget(placeholder)
        return placeholder

    def addPanel(self, widgetKey):
        """ Build and dock panel ``widgetKey`` while running; returns its
        widget. Already docked: shown and raised instead. On failure nothing
        of it is left behind and the exception propagates. """
        if widgetKey in self.docks:
            self.showPanel(widgetKey)
            return self.widgets.get(widgetKey)
        layoutBefore = getattr(self, '_defaultDockState', None)
        # removePanel() puts the default layout back if the panel is undone.
        self._layoutBeforePanel = {**getattr(self, '_layoutBeforePanel', {}),
                                   widgetKey: layoutBefore}
        try:
            widget = self._createPanelWidget(widgetKey)
            if widgetKey not in self.widgets:
                raise RuntimeError(f'{widgetKey} still lacks its setup section')
            self.docks[widgetKey] = panel_docks.addPanelDock(self, widgetKey, widget)
            self._rememberAvailableWidget(widgetKey)
            self.applyContentAwareDockSizing()
            # A new row is given the room its content asks for in its column.
            panel_docks.redivideColumnsOf(self, [widgetKey], tabsToo=False)
        except Exception:
            self.removePanel(widgetKey)
            raise
        return widget

    def removePanel(self, widgetKey):
        """ Undo addPanel (or a placeholder's replacement) for ``widgetKey``. """
        widget = self.widgets.pop(widgetKey, None)
        placeholder = self.panelPlaceholders.get(widgetKey)
        if placeholder is not None and widgetKey in self.docks:
            # A panel that replaced its placeholder goes back to it.
            dock = self.docks[widgetKey]
            if widget is not None:
                widget.setParent(None)
            dock.addWidget(placeholder)
            placeholder.show()
        else:
            panel_docks.removePanelDock(self, widgetKey)
            self.panelPlaceholders.pop(widgetKey, None)
            self._forgetAvailableWidget(widgetKey)
            undo = getattr(self, '_layoutBeforePanel', {})
            if widgetKey in undo:
                self._defaultDockState = undo.pop(widgetKey)
        if widget is not None:
            self._closeGraphicsViews(widget)
            widget.deleteLater()

    @staticmethod
    def _closeGraphicsViews(widget):
        """ Empty the pyqtgraph views of a panel that is about to be deleted.

        Left to Qt, a view's scene is torn down item by item in its own order,
        and an item asked for its bounds after its ViewBox is gone (an
        InfiniteLine does that) raises inside the destructor: the process
        crashes at the next event. Closing the view first clears the scene
        while every item is still whole. """
        import pyqtgraph as pg
        for view in widget.findChildren(pg.GraphicsView):
            try:
                view.close()
            except Exception:
                pass

    def replacePlaceholder(self, widgetKey):
        """ Build the real widget of a panel that waited for its section, in
        its dock; returns it. On failure the placeholder stays. """
        placeholder = self.panelPlaceholders.get(widgetKey)
        dock = self.docks.get(widgetKey)
        if placeholder is None or dock is None:
            return self.addPanel(widgetKey)
        try:
            widget = self._createPanelWidget(widgetKey)
            if widget is placeholder:
                raise RuntimeError(f'{widgetKey} still lacks its setup section')
            placeholder.hide()
            placeholder.setParent(None)
            dock.addWidget(widget)
        except Exception:
            self.removePanel(widgetKey)
            raise
        self.applyContentAwareDockSizing()
        self.showPanel(widgetKey)
        return widget

    def dropPlaceholder(self, widgetKey):
        """ Forget the placeholder once its panel is built for good. """
        placeholder = self.panelPlaceholders.pop(widgetKey, None)
        if placeholder is not None:
            placeholder.deleteLater()

    def showPanel(self, widgetKey):
        panel_docks.showPanel(self, widgetKey)

    def _rememberAvailableWidget(self, widgetKey):
        available = self.viewSetupInfo.availableWidgets
        if isinstance(available, list) and widgetKey not in available:
            available.append(widgetKey)

    def _forgetAvailableWidget(self, widgetKey):
        available = self.viewSetupInfo.availableWidgets
        if isinstance(available, list) and widgetKey in available:
            available.remove(widgetKey)


# Stretch factors are relative, and pyqtgraph turns them into splitter sizes
# in proportion to each other, so these are in "pixels of content" units.
_MIN_DOCK_STRETCH = 64     # a one-row panel still gets a usable slice
_MAX_DOCK_STRETCH = 420    # keeps a greedy parameter tree from eating the column
# ...except for a panel of stacked plots (SizeClass.PLOT: Lifetime, Focus
# Lock), which is unreadable squeezed and may ask for this many times as much.
_PLOT_HEIGHT_FACTOR = 2
# A panel column narrower than this is unusable whatever its widgets claim --
# a tree or list reports Qt's default size hint, not the width of its rows.
# The compact panels are laid out for a column of about this width.
_MIN_DOCK_WIDTH_STRETCH = 360
# ...and one unusually wide panel must not squeeze every other column (and the
# viewer) down to nothing. Panels scroll sideways too, so the cost of the cap
# is a horizontal scrollbar on that one panel.
_MAX_DOCK_WIDTH_STRETCH = 480
# Viewer width, in multiples of the widest panel column: with the usual one
# or two columns of panels beside it this leaves the image 60-75% of the
# window (two 360 px columns at 1920 px), and unlike the hard-coded
# 16-against-3-against-1 it does not starve a second column of panels.
_IMAGE_WIDTH_MULTIPLE = 3
# The Log has no size hint worth the name (a text view): this many rows of
# content, against the viewer's _IMAGE_HEIGHT_MULTIPLE of it.
_LOG_HEIGHT_STRETCH = 200
# Viewer height, in multiples of the tallest panel of the strip under it
# (console, log): the strip takes at most a quarter of the viewer's column.
_IMAGE_HEIGHT_MULTIPLE = 3
# The largest fraction of the screen this window may insist on. Anything above
# 1.0 puts the bottom edge off-screen with no way back.
_MAX_MINIMUM_SCREEN_FRACTION = 0.8


def _dockTitleHeight(dock):
    label = getattr(dock, 'label', None)
    if label is None or dock.labelHidden:
        return 0
    return label.sizeHint().height()


@dataclass
class _DockInfo:
    name: str
    yPosition: Optional[int] = None
    """ The row of a setup's ``widgetLayout``; None for the default tables,
    whose panels go to their default stack (``model/panels.py``). """


#: Widget keys retired in favour of another: a setup file naming the old key
#: still boots, with the new panel and a log line asking for the rename.
_RETIRED_WIDGET_KEYS = {
    'FLIMHist': 'Lifetime',   # Lifetime 2.0: the FLIM histogram became the Lifetime widget
}


def _renameRetiredWidgetKeys(keys, logger=None):
    """``keys`` with every retired widget key replaced by its successor (no
    duplicates), logging each rename."""
    renamed = []
    for key in keys:
        new = _RETIRED_WIDGET_KEYS.get(key, key)
        if new != key and logger is not None:
            logger.warning(
                f'availableWidgets names "{key}", which is now "{new}": the setup '
                f'file should say "{new}" (the panel opens either way).'
            )
        if new not in renamed:
            renamed.append(new)
    return renamed


# Display names for every known widget key.  Used when widgetLayout is present
# in the setup JSON so the dock title doesn't have to be specified separately.
# Falls back to the raw key name for unknown/future widgets.
_DOCK_DISPLAY_NAMES = {
    # Not a factory-built widget (see the Log dock in __init__), but listed
    # here so the config editor offers it in availableWidgets and does not
    # flag a setup that asks for it as naming an unknown widget.
    'Log': 'Log',
    'Autofocus': 'Autofocus',
    'FocusLock': 'Focus Lock',
    'EtSTED': 'EtSTED',
    'EtMonalisa': 'EtMonalisa',
    'Positioner': 'Positioner',
    'Laser': 'Laser Control',
    'Rotator': 'Rotator',
    'Instruments': 'Instruments',
    'MotCorr': 'Motorized Correction Collar',
    'SLMs': 'SLMs',
    'SmartPipeline': 'Smart Pipeline',
    'Scan': 'Scan',
    'RotationScan': 'RotationScan',
    'BeadRec': 'Bead Rec',
    'LiveRecon': 'Live Reconstruction',
    'AlignmentLine': 'Alignment Tool',
    'AlignAverage': 'Axial Alignment Tool',
    'AlignXY': 'Rotational Alignment Tool',
    'ULenses': 'uLenses Tool',
    'FFT': 'FFT Tool',
    'Lifetime': 'Lifetime (FLIM / STED)',
    'FlipMirror': 'Flip Mirrors',
    'Watcher': 'File Watcher',
    'ScriptRunner': 'Script Runner',
    'Tiling': 'Tiling',
    'Timelapse': 'Timelapse',
    'BFTimelapse': 'BFTimelapse',
    'LightSheetMulticolor': 'Light-Sheet Multicolor',
    'EtSnouty': 'EtSnouty',
    'SetupStatus': 'Setup Status',
    'SetupModes': 'Setup Modes',
    'TriggerScopeRaster': 'TriggerScope Raster Scan',
    'TriggerScopePLSR': 'TriggerScope pLS-RESOLFT',
    'TriggerScopeGalvoDetection': 'TriggerScope Galvo Detection',
    'TriggerScopePLSRMulticolor': 'TriggerScope pLS-RESOLFT Multicolor',
    'TriggerScopeScan': 'TriggerScope Scan',
    'TriggerScopeLSXYR': 'TriggerScope LS-XY-RESOLFT',
    'LeicaStand': 'Stand',
    'Settings': 'Detector Settings',
    'View': 'Image Controls',
    'ViewerTools': 'Viewer Tools',
    'LineProfile': 'Line Profile',
    'Recording': 'Recording',
    'Console': 'Console',
    'Image': 'Image Display',
    'TransformCalibration': 'Transform Calibration',
}

# The panels a setup builds when its widgetLayout does not place them, with
# their dock titles, in the order they are built: the "right" table first,
# then the "left" one -- the names are historical, and the order is kept
# because controllers are created in it.  Where each dock goes is NOT decided
# here: every panel has a default stack and zone in model/panels.py (STACKS),
# applied by view/panel_docks.py.
_DEFAULT_RIGHT_DOCK_INFOS = {
    'Autofocus':     _DockInfo(name='Autofocus'),
    'FocusLock':     _DockInfo(name='Focus Lock'),
    'EtSTED':        _DockInfo(name='EtSTED'),
    'EtMonalisa':    _DockInfo(name='EtMonalisa'),
    'Positioner':    _DockInfo(name='Positioner'),
    'BSC203':        _DockInfo(name='BSC203 Stage'),
    'Laser':         _DockInfo(name='Laser Control'),
    'Rotator':       _DockInfo(name='Rotator'),
    'Instruments':   _DockInfo(name='Instruments'),
    'MotCorr':       _DockInfo(name='Motorized Correction Collar'),
    'SLMs':          _DockInfo(name='SLMs'),
    'Scan':          _DockInfo(name='Scan'),
    'Lifetime':      _DockInfo(name='Lifetime (FLIM / STED)'),
    'RotationScan':  _DockInfo(name='RotationScan'),
    'BeadRec':       _DockInfo(name='Bead Rec'),
    'LiveRecon':     _DockInfo(name='Live Reconstruction'),
    'AlignmentLine': _DockInfo(name='Alignment Tool'),
    'AlignAverage':  _DockInfo(name='Axial Alignment Tool'),
    'AlignXY':       _DockInfo(name='Rotational Alignment Tool'),
    'ULenses':       _DockInfo(name='uLenses Tool'),
    'TransformCalibration': _DockInfo(name='Transform Calibration'),
    'FFT':           _DockInfo(name='FFT Tool'),
    'FlipMirror':    _DockInfo(name='Flip Mirrors'),
    'Watcher':               _DockInfo(name='File Watcher'),
    'Tiling':               _DockInfo(name='Tiling'),
    'SmartPipeline':        _DockInfo(name='Smart Pipeline'),
    'Timelapse':            _DockInfo(name='Timelapse'),
    'ScriptRunner':          _DockInfo(name='Script Runner'),
    'LightSheetMulticolor': _DockInfo(name='Light-Sheet Multicolor'),
    'EtSnouty':                    _DockInfo(name='EtSnouty'),
    'SetupStatus':                 _DockInfo(name='Setup Status'),
    'SetupModes':                  _DockInfo(name='Setup Modes'),
    'TriggerScopeRaster':          _DockInfo(name='TriggerScope Raster Scan'),
    'TriggerScopePLSR':            _DockInfo(name='TriggerScope pLS-RESOLFT'),
    'TriggerScopeGalvoDetection':  _DockInfo(name='TriggerScope Galvo Detection'),
    'TriggerScopePLSRMulticolor':  _DockInfo(name='TriggerScope pLS-RESOLFT Multicolor'),
    'TriggerScopeScan':            _DockInfo(name='TriggerScope Scan'),
    'TriggerScopeLSXYR':           _DockInfo(name='TriggerScope LS-XY-RESOLFT'),
}
_DEFAULT_LEFT_DOCK_INFOS = {
    'LeicaStand':  _DockInfo(name='Stand'),
    'Settings':    _DockInfo(name='Detector Settings'),
    'View':        _DockInfo(name='Image Controls'),
    'ViewerTools': _DockInfo(name='Viewer Tools'),
    'LineProfile': _DockInfo(name='Line Profile'),
    'Recording':   _DockInfo(name='Recording'),
    'Console':     _DockInfo(name='Console'),
}


def _layoutRows(tab_groups):
    """A ``widgetLayout`` side as rows of panel keys, retired keys renamed."""
    return [_renameRetiredWidgetKeys(group) for group in tab_groups]


def _build_dock_infos_from_layout(tab_groups):
    """Convert a list-of-tab-groups into a {key: _DockInfo} dict.

    Each inner list in *tab_groups* is a tab group (same yPosition).
    Successive inner lists get increasing yPositions so they stack vertically.
    """
    result = {}
    for y_pos, group in enumerate(tab_groups):
        for key in _renameRetiredWidgetKeys(group):
            result[key] = _DockInfo(name=_DOCK_DISPLAY_NAMES.get(key, key), yPosition=y_pos)
    return result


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
