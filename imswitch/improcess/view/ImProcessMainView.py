import os

import numpy as np
import pyqtgraph as pg
from pyqtgraph.dockarea import Dock
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.view.guitools import docks as docktools
from imswitch.imcommon.view.guitools.dockarea import StableDockArea, isDockShown, setDockVisible
from imswitch.imcommon.view.guitools.docks import titledDock
from pyqtgraph.parametertree import Parameter, ParameterTree
from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view import PickDatasetsDialog
from imswitch.imcommon.view.LogWidget import LogWidget
from imswitch.improcess.model.runtime_tools import (
    RuntimeAnalysisToolSpec,
    runtime_analysis_panel_shortcuts,
)
from imswitch.improcess.model.display_preferences import (
    IMAGE_DISPLAY_NAPARI,
    IMAGE_DISPLAY_WINDOWS,
    load_display_preferences,
)
from imswitch.improcess.model.luts import IMAGE_LUTS
from imswitch.improcess.model.timepoint_scope import TimepointScope
from imswitch.improcess.model import panel_placement
from imswitch.imcommon.model.dock_placement import DockZone, SizeClass
from .DataFrame import DataFrame
from .DataWorkspaceFrame import DataWorkspaceFrame
from .LoadedDataFrame import LoadedDataFrame
from .ProcessingQueueFrame import ProcessingQueueFrame
from .ColocalizationWidget import ColocalizationWidget
from .MultiDataFrame import MultiDataFrame
from .MulticolorWidget import MulticolorWidget
from .DirectoryWatcherFrame import DirectoryWatcherFrame
from .ProcessingSessionFrame import ProcessingSessionFrame
from .FolderPreferencesDialog import FolderPreferencesDialog
from .window_mode import UNSUPPORTED_TOOLTIP, panel_tool, restrict_panel, unsupported_tools
from .ReconstructionView import ReconstructionView
from .GraphWidget import GraphWidget
from .MetadataWidget import MetadataWidget
from .SmlmRenderWidget import SmlmRenderWidget
from .ProfileWidget import ProfileWidget
from .PythonConsoleWidget import PythonConsoleWidget
from .PSFResolutionWidget import PSFResolutionWidget
from .ROIManagerWidget import ROIManagerWidget
from .ROIStatsWidget import ROIStatsWidget
from .ResultProcessorWidget import ResultProcessorWidget
from .ResultsTableWidget import ResultsTableWidget
from .ScanParamsDialog import ScanParamsDialog
from .SegmentationWidget import SegmentationWidget
from .tool_menu import make_menu_button, populate_category_menu
from .guitools import BetterPushButton
from .icons import improcessIcon
from imswitch.imcommon.view.guitools import theme_tokens as tokens


# The largest fraction of the screen this window may insist on. Anything above
# 1.0 puts the bottom edge off-screen with no way back.
_MAX_MINIMUM_SCREEN_FRACTION = 0.8


# Opening sizes of the docks, as pyqtgraph stretch factors (it divides a
# column or row in proportion to them), in pixels of a 1920x1080 window:
# side columns of about this width ...
_SIDE_COLUMN_WIDTH = 380
# ... the viewer the rest of the width with two such columns open (with only
# the left one it is wider still) ...
_VIEWER_WIDTH = 1920 - 2 * _SIDE_COLUMN_WIDTH
# ... and three quarters of the height, over the strip of tables under it.
_VIEWER_HEIGHT = 720
_STRIP_HEIGHT = 240
# Heights of the stacks of a side column, by what their panels hold.
_STACK_HEIGHT = {SizeClass.COMPACT: 100, SizeClass.FORM: 450, SizeClass.PLOT: 600}


def _dockSize(title: str) -> tuple:
    """The (width, height) stretch a dock titled ``title`` opens with."""
    zone = panel_placement.placementFor(title).zone
    if zone is DockZone.CENTRE:
        return (_VIEWER_WIDTH, _VIEWER_HEIGHT)
    if zone is DockZone.BOTTOM:
        return (_VIEWER_WIDTH, _STRIP_HEIGHT)
    return (_SIDE_COLUMN_WIDTH,
            _STACK_HEIGHT.get(panel_placement.sizeClassOf(title), _STACK_HEIGHT[SizeClass.FORM]))


def _restrict_if_window_mode(view, spec) -> None:
    """A panel opened (or reopened) after startup is restricted like the rest.

    A module function reading the mode defensively: the dock-building methods
    are also driven on lightweight stand-in views in tests, which have no
    display mode and must behave as the napari default.
    """
    if getattr(view, "_imageDisplayMode", None) != IMAGE_DISPLAY_WINDOWS:
        return
    tool = panel_tool(spec.widget_kind, spec.processor_id)
    if tool is not None:
        _restrict_panel_for_window_mode(view, tool)


def _restrict_panel_for_window_mode(view, tool) -> None:
    """Disable a napari-only panel and put the reason where the pointer will be:
    on the panel, its dock title, its View entry and its Tools action.

    A function on the view's attributes rather than a method, so it applies to
    any object that has them.
    """
    restrict_panel(
        getattr(view, tool.attribute, None), getattr(view, '_dockVisibilityActions', None)
    )
    action = getattr(view, '_analysisToolActions', {}).get(tool.id)
    if action is not None:
        action.setToolTip(UNSUPPORTED_TOOLTIP)
        action.setStatusTip(UNSUPPORTED_TOOLTIP)


def _annotationWidget(viewer):
    """The Annotations panel, imported when first opened."""
    from .AnnotationWidget import AnnotationWidget

    return AnnotationWidget(viewer)


def _sorterWidget():
    """The Sorter panel, imported when first opened."""
    from .SorterWidget import SorterWidget

    return SorterWidget()


class ImProcessMainView(QtWidgets.QMainWindow):
    sigSaveReconstruction = QtCore.Signal()
    sigSaveReconstructionAll = QtCore.Signal()
    sigSaveCoeffs = QtCore.Signal()
    sigSaveCoeffsAll = QtCore.Signal()
    sigOpenFolderPreferences = QtCore.Signal()
    # View > Layouts: named panel arrangements (imcommon/model/named_layouts.py)
    sigSaveLayoutAs = QtCore.Signal()
    sigSwitchLayout = QtCore.Signal(str)
    sigDeleteLayout = QtCore.Signal()
    #: The user picked an image display in Preferences > Image display
    #: (``"napari"`` or ``"windows"``); it applies at the next start.
    sigImageDisplayChosen = QtCore.Signal(str)

    sigReconstuctCurrent = QtCore.Signal()
    sigCancelReconstruction = QtCore.Signal()
    sigReconstructMultiConsolidated = QtCore.Signal()
    sigReconstructMultiIndividual = QtCore.Signal()
    sigQuickLoadData = QtCore.Signal()
    sigQuickLoadVirtualData = QtCore.Signal()
    sigUpdate = QtCore.Signal()

    sigShowPatternChanged = QtCore.Signal(bool)
    sigFindPattern = QtCore.Signal()
    sigShowScanParamsClicked = QtCore.Signal()
    sigPatternParamsChanged = QtCore.Signal()

    sigFilesDropped = QtCore.Signal(list)  # List of pathlib.Path objects

    # Emitted when the user picks a different reconstructor in the Parameters
    # dock header. Carries the plugin id (e.g. "view-only", "monalisa").
    sigActiveReconstructorChanged = QtCore.Signal(str)
    sigLoadProcessorRequested = QtCore.Signal(str)
    # Emitted when the user picks a reconstructor to load at runtime from
    # Tools -> Load reconstructor. Carries the plugin id.
    sigLoadReconstructorRequested = QtCore.Signal(str)
    # Emitted when the user asks to re-scan the drop-in analysis plugins folder.
    sigReloadPluginsRequested = QtCore.Signal()
    # Workflows: export the current result's provenance as a workflow file,
    # or run a workflow file and publish its results.
    sigExportWorkflowRequested = QtCore.Signal()
    # The methods text, software and a rerun check of the current result.
    sigReproducibilityRequested = QtCore.Signal()
    sigRunWorkflowRequested = QtCore.Signal()
    # Batch forms of the same: the workflow's reconstruction step is bound
    # to each selected result, or its source to each chosen file.
    sigRunWorkflowOnResultsRequested = QtCore.Signal()
    sigRunWorkflowOverFilesRequested = QtCore.Signal()
    # The workflow editor: a window to build, validate and run workflow files,
    # optionally opened on the steps that made the current result.
    sigOpenWorkflowEditor = QtCore.Signal()
    sigEditWorkflowOfResultRequested = QtCore.Signal()

    sigImageAutoContrastRequested = QtCore.Signal()
    sigImageResetContrastRequested = QtCore.Signal()
    sigImageContrastDialogRequested = QtCore.Signal()
    sigImageChannelControlsRequested = QtCore.Signal()
    sigImageLutChanged = QtCore.Signal(str)
    sigImageResetViewRequested = QtCore.Signal()
    #: Slice gallery: how many consecutive slices to show (1 = off).
    sigImageGalleryChanged = QtCore.Signal(int)
    sigImageDuplicateRequested = QtCore.Signal()
    sigImageUseAsDataRequested = QtCore.Signal()
    sigImageCropSubstackRequested = QtCore.Signal()
    sigImageMaxProjectionRequested = QtCore.Signal()
    sigImageSplitStackRequested = QtCore.Signal()
    sigImageSplitChannelsRequested = QtCore.Signal()
    sigImageMergeChannelsRequested = QtCore.Signal()
    sigImageStackCombineRequested = QtCore.Signal()
    sigImageCalculatorRequested = QtCore.Signal()
    sigImageMakeCompositeRequested = QtCore.Signal()
    sigImageMakeRgbRequested = QtCore.Signal()

    sigConfigureShortcuts = QtCore.Signal()
    # Emitted on show/hide (i.e. module tab switches in the multi-module
    # window) so the ShortcutManager only keeps the visible module's set live.
    sigModuleVisibilityChanged = QtCore.Signal(bool)

    sigClosing = QtCore.Signal()

    def __init__(
        self,
        showParameterPanel: bool = True,
        showNapariLayerControls: bool = True,
        useNapariStormViewer: bool = False,
        showSmlmRenderPanel: bool = False,
        showReconstructionPanel: bool = True,
        showActionsPanel: bool = True,
        showFileWatcherPanel: bool = True,
        showSessionPanel: bool = True,
        showMultiDataPanel: bool = True,
        showCurrentDataPanel: bool = True,
        showResultsPanel: bool = True,
        showGraphPanel: bool = True,
        showProfilePanel: bool = True,
        showMetadataPanel: bool = False,
        showFRCPanel: bool = False,
        showROIStatsPanel: bool = False,
        showProjectionPanel: bool = False,
        showROIManagerPanel: bool = False,
        showSegmentationPanel: bool = False,
        showPSFResolutionPanel: bool = False,
        showColocalizationPanel: bool = False,
        showMulticolorPanel: bool = False,
        showLogPanel: bool = False,
        imageDisplay: str | None = None,
        *args,
        setupSummary=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.setWindowTitle('Image Processing')
        self.setAcceptDrops(True)
        self._logger = initLogger(self, tryInheritParent=False)

        # self parameters
        self.r_l_text = 'Right/Left'
        self.u_d_text = 'Up/Down'
        self.b_f_text = 'Back/Forth'
        self.timepoints_text = 'Timepoints'
        self.p_text = 'pos'
        self.n_text = 'neg'

        # Actions in menubar
        menuBar = self.menuBar()
        file = menuBar.addMenu('&File')

        self._fileActions: dict[str, QtWidgets.QAction] = {}
        self._fileToolbar = self.addToolBar('File tools')
        self._fileToolbar.setObjectName('ImProcessFileToolsToolbar')
        self._fileToolbar.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)

        # Keyboard bindings for these actions are owned by the ShortcutManager
        # (configurable, Fiji-parity defaults); actions carry no hard-coded
        # setShortcut so a binding is never registered twice. The effective
        # keys are displayed via updateActionShortcutDisplays().
        self._shortcutActions: dict[str, QtWidgets.QAction] = {}

        quickLoadAction = QtWidgets.QAction(
            improcessIcon('quick-load-data', self),
            'Open data…',
            self,
        )
        quickLoadAction.triggered.connect(self.sigQuickLoadData)
        quickLoadAction.setToolTip('Open data as Current Data')
        quickLoadAction.setStatusTip('Open data as Current Data')
        file.addAction(quickLoadAction)
        self._shortcutActions['file.quick-load'] = quickLoadAction
        self._addFileToolAction('quick-load-data', quickLoadAction)

        quickLoadVirtualAction = QtWidgets.QAction(
            improcessIcon('quick-load-virtual-data', self),
            'Open virtual data…',
            self,
        )
        quickLoadVirtualAction.setToolTip('Open data as a lazy virtual stack')
        quickLoadVirtualAction.setStatusTip('Open data as a lazy virtual stack')
        quickLoadVirtualAction.triggered.connect(self.sigQuickLoadVirtualData)
        file.addAction(quickLoadVirtualAction)
        self._shortcutActions['file.quick-load-virtual'] = quickLoadVirtualAction
        self._addFileToolAction('quick-load-virtual-data', quickLoadVirtualAction)

        file.addSeparator()

        saveReconAction = QtWidgets.QAction(
            improcessIcon('save-reconstruction', self),
            'Save result…',
            self,
        )
        saveReconAction.triggered.connect(self.sigSaveReconstruction)
        saveReconAction.setToolTip(
            'Save the active result in a format that fits its kind '
            '(an image as OME-TIFF, HDF5 or OME-Zarr; a localization table '
            'as Picasso HDF5 or CSV)'
        )
        saveReconAction.setStatusTip(saveReconAction.toolTip())
        file.addAction(saveReconAction)
        self._shortcutActions['file.save-reconstruction'] = saveReconAction
        self._addFileToolAction('save-reconstruction', saveReconAction)
        saveReconAllAction = QtWidgets.QAction('Save all results…', self)
        saveReconAllAction.triggered.connect(self.sigSaveReconstructionAll)
        saveReconAllAction.setToolTip(
            'Save every result in the list into one folder, each in the '
            'default format of its kind'
        )
        saveReconAllAction.setStatusTip(saveReconAllAction.toolTip())
        file.addAction(saveReconAllAction)
        self._shortcutActions['file.save-reconstruction-all'] = saveReconAllAction
        saveCoeffsAction = QtWidgets.QAction('Save coefficients of reconstruction…', self)
        saveCoeffsAction.triggered.connect(self.sigSaveCoeffs)
        file.addAction(saveCoeffsAction)
        self._shortcutActions['file.save-coeffs'] = saveCoeffsAction
        saveCoeffsAllAction = QtWidgets.QAction('Save all coefficients…', self)
        saveCoeffsAllAction.triggered.connect(self.sigSaveCoeffsAll)
        file.addAction(saveCoeffsAllAction)
        self._shortcutActions['file.save-coeffs-all'] = saveCoeffsAllAction
        file.addSeparator()
        exportFigureAction = QtWidgets.QAction(
            improcessIcon('export-figure', self), 'Export figure…', self
        )
        exportFigureAction.setToolTip(
            'Export the displayed image with its overlays and annotations '
            '(SVG, PDF, PNG or TIFF)'
        )
        exportFigureAction.setStatusTip(exportFigureAction.toolTip())
        exportFigureAction.triggered.connect(
            lambda _checked=False: self.openFigureExportDialog()
        )
        file.addAction(exportFigureAction)
        self._addFileToolAction('export-figure', exportFigureAction)


        # Toolbars split along the result-unification invariant: Image holds
        # display-only actions (never publish a result), Image operations
        # holds result-producing ones; Tools carries the built-in panels and
        # Plugins the drop-in analysis plugins.
        self._imageActions: dict[str, QtWidgets.QAction] = {}
        # Image actions window mode cannot serve yet (see window_mode.py): they
        # stay disabled whatever the active result would otherwise allow.
        self._blockedImageActions: set[str] = set()
        self._imageDisplayMode = IMAGE_DISPLAY_NAPARI
        self._imageLutActions: dict[str, QtWidgets.QAction] = {}
        self._imageMenu = menuBar.addMenu('&Image')
        self._imageOpsMenu = menuBar.addMenu('&Operations')
        self._analysisMenu = menuBar.addMenu('&Tools')
        self._workflowsMenu = menuBar.addMenu('&Workflows')
        self._buildWorkflowsMenu(self._workflowsMenu)
        self._pluginsMenu = menuBar.addMenu('&Plugins')
        self._imageToolbar = self.addToolBar('Image')
        self._imageToolbar.setObjectName('ImProcessImageDisplayToolbar')
        self._imageToolbar.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        self._imageOpsToolbar = self.addToolBar('Image operations')
        self._imageOpsToolbar.setObjectName('ImProcessImageOperationsToolbar')
        self._imageOpsToolbar.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        self._buildImageToolbar()
        self._buildImageOpsToolbar()
        self.setImageActionsEnabled(False)

        self._analysisToolActions: dict[str, QtWidgets.QAction] = {}
        self._processorToolbar = self.addToolBar('Tools')
        self._processorToolbar.setObjectName('ImProcessToolsToolbar')
        self._processorToolbar.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        # Analysis tools, one submenu per category (Fiji style). The same menu
        # hangs off the toolbar button and Tools > Analysis tools.
        self._toolsMenu = QtWidgets.QMenu('Analysis tools', self)
        self._toolsMenu.setObjectName('ImProcessAnalysisToolsMenu')
        self._toolMenuActions: dict[str, QtWidgets.QAction] = {}
        self._toolsButton = make_menu_button(
            self._toolsMenu,
            'Tools',
            'Built-in analysis tools by category; a ticked tool is open',
        )
        self._processorToolbar.addWidget(self._toolsButton)
        self._analysisMenu.addMenu(self._toolsMenu)
        self._analysisMenu.addSeparator()
        self._processorToolbar.addSeparator()
        self._processorToolbar.addWidget(QtWidgets.QLabel('Panels: '))
        self._buildAnalysisToolShortcuts()
        self._buildLoadReconstructorMenu()

        self._pluginsToolbar = self.addToolBar('Plugins')
        self._pluginsToolbar.setObjectName('ImProcessPluginsToolbar')
        self._pluginsToolbar.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        self._pluginToolsMenu = QtWidgets.QMenu('Analysis plugins', self)
        self._pluginToolsMenu.setObjectName('ImProcessAnalysisPluginsMenu')
        self._pluginToolMenuActions: dict[str, QtWidgets.QAction] = {}
        self._pluginsButton = make_menu_button(
            self._pluginToolsMenu,
            'Plugins',
            'Installed drop-in analysis plugins by category',
        )
        self._pluginsToolbar.addWidget(self._pluginsButton)
        self._pluginsMenu.addMenu(self._pluginToolsMenu)
        self._pluginsMenu.addSeparator()
        self._buildPluginsMenu()
        # Placeholders until the controller's first refresh fills both menus.
        self.setAvailableRuntimeProcessors([])
        self.setAvailablePluginTools([])

        # Shortcuts menu: the configure entry opens the shared editor; the
        # ShortcutManager fills the rest with the effective bindings.
        self.shortcutsMenu = menuBar.addMenu('&Shortcuts')
        configureShortcutsAction = QtWidgets.QAction('Configure shortcuts…', self)
        configureShortcutsAction.triggered.connect(self.sigConfigureShortcuts)
        self.shortcutsMenu.addAction(configureShortcutsAction)
        self.shortcutsMenu.addSeparator()

        self.dataFrame = DataFrame()
        self.loadedDataFrame = LoadedDataFrame()
        self.multiDataFrame = MultiDataFrame()
        self.directoryWatcherFrame = DirectoryWatcherFrame()
        self.processingSessionFrame = ProcessingSessionFrame()
        self.processingQueueFrame = ProcessingQueueFrame()

        btnFrame = BtnFrame()
        self._btnFrame = btnFrame
        self.dataWorkspaceFrame = DataWorkspaceFrame(
            self.loadedDataFrame,
            self.processingSessionFrame,
            self.processingQueueFrame,
            self.multiDataFrame,
            btnFrame,
            show_session=showSessionPanel,
            show_multidata=showMultiDataPanel,
            show_actions=showActionsPanel,
        )
        self.dataFrame.sigOpenDataClicked.connect(self.sigQuickLoadData)
        self.dataFrame.sigProcessCurrentClicked.connect(self.sigReconstuctCurrent)
        self.loadedDataFrame.sigQuickLoadRequested.connect(self.sigQuickLoadData)
        self.multiDataFrame.sigProcessIndividualRequested.connect(
            self.sigReconstructMultiIndividual
        )
        self.multiDataFrame.sigProcessConsolidatedRequested.connect(
            self.sigReconstructMultiConsolidated
        )

        btnFrame.sigReconstuctCurrent.connect(self.sigReconstuctCurrent)
        btnFrame.sigCancelReconstruction.connect(self.sigCancelReconstruction)
        btnFrame.sigReconstructMultiConsolidated.connect(self.sigReconstructMultiConsolidated)
        btnFrame.sigReconstructMultiIndividual.connect(self.sigReconstructMultiIndividual)
        btnFrame.sigQuickLoadData.connect(self.sigQuickLoadData)
        btnFrame.quickLoadDataBtn.hide()
        btnFrame.sigUpdate.connect(self.sigUpdate)

        self.reconstructionWidget = ReconstructionView(
            setupSummary=setupSummary,
            showLayerControls=showNapariLayerControls,
            useNapariStormViewer=useNapariStormViewer,
        )
        # With separate image windows the ROI Manager, ROI stats and Profile are
        # given a stand-in viewer backed by the active window instead of the
        # napari viewer (the controller binds the window manager to it).
        if imageDisplay is None:
            imageDisplay = load_display_preferences().imageDisplay
        self._windowViewer = None
        if imageDisplay == IMAGE_DISPLAY_WINDOWS:
            from .window_tools import ActiveWindowViewer

            self._windowViewer = ActiveWindowViewer()
        self.graphWidget = GraphWidget() if showGraphPanel else None
        if self.graphWidget is not None:
            self._fileToolbar.addAction(self.graphWidget.exportImageAction)
        self.profileWidget = (
            ProfileWidget(self.roiToolViewer())
            if showProfilePanel
            else None
        )
        self.metadataWidget = MetadataWidget() if showMetadataPanel else None
        self.smlmRenderWidget = SmlmRenderWidget() if showSmlmRenderPanel else None
        # Registry-backed startup panels are created by the controller after
        # plugin registration. The view is constructed first, so building
        # ResultProcessorWidget instances here would race an empty registry.
        self._startupRuntimeAnalysisToolIds = []
        self.frcWidget = None
        self.roiStatsWidget = (
            ROIStatsWidget(self.roiToolViewer())
            if showROIStatsPanel
            else None
        )
        self.roiManagerWidget = (
            ROIManagerWidget(self.roiToolViewer())
            if showROIManagerPanel
            else None
        )
        self.projectionWidget = None
        if showProjectionPanel:
            self._startupRuntimeAnalysisToolIds.append('projection')
        if showFRCPanel:
            self._startupRuntimeAnalysisToolIds.append('frc')
        self.segmentationWidget = (
            SegmentationWidget(
                self.reconstructionWidget.napariViewer,
                roiManagerWidget=self.roiManagerWidget,
            )
            if showSegmentationPanel
            else None
        )
        self.psfResolutionWidget = (
            PSFResolutionWidget(
                self.reconstructionWidget.napariViewer,
                roiManagerWidget=self.roiManagerWidget,
            )
            if showPSFResolutionPanel
            else None
        )
        self.colocalizationWidget = (
            ColocalizationWidget(
                self.reconstructionWidget.napariViewer,
                roiManagerWidget=self.roiManagerWidget,
            )
            if showColocalizationPanel
            else None
        )
        self.multicolorWidget = (
            MulticolorWidget(self.reconstructionWidget.napariViewer)
            if showMulticolorPanel
            else None
        )
        # The plot controls are there whether or not the Graph panel was opened
        # at startup (``graphPanel`` is off by default): Plot opens the panel.
        self.resultsTableWidget = ResultsTableWidget(
            show_filter=True, show_csv=True, show_plot=True, show_clear=True
        )
        self.resultsTableWidget.sigPlotRequested.connect(self._onTablePlotRequested)

        self.parTree = ReconParTree()
        self.showPatBool = self.parTree.p.param('Show pattern')
        self.showPatBool.sigValueChanged.connect(lambda _, v: self.sigShowPatternChanged.emit(v))
        self.bleachBool = self.parTree.p.param('Bleaching correction')
        self.extension = self.parTree.p.param('File extension')
        self.findPatBtn = self.parTree.p.param('Pattern').param('Find pattern')
        self.findPatBtn.sigActivated.connect(self.sigFindPattern)
        self.scanParWinBtn = self.parTree.p.param('Scanning parameters')
        self.scanParWinBtn.sigActivated.connect(self.sigShowScanParamsClicked)
        self.parTree.p.param('Pattern').sigTreeStateChanged.connect(self.sigPatternParamsChanged)
        self.scanParWinBtn = self.parTree.p.param('Scanning parameters')
        self.scanParWinBtn.sigActivated.connect(self.sigShowScanParamsClicked)

        self.scanParamsDialog = ScanParamsDialog(
            self, self.r_l_text, self.u_d_text, self.b_f_text,
            self.timepoints_text, self.p_text, self.n_text
        )

        self.pickDatasetsDialog = PickDatasetsDialog(self, allowMultiSelect=True)
        self.folderPreferencesDialog = FolderPreferencesDialog(self)

        # Parameter tree lives inside a host frame so setParameterWidget can
        # swap the active reconstructor's parameter widget without disturbing
        # the surrounding dock. A small picker above the tree both shows
        # which reconstructor's parameters are currently displayed and lets
        # the user switch between registered reconstructors.
        parameterFrame = QtWidgets.QFrame()
        parameterGrid = QtWidgets.QGridLayout()
        parameterGrid.setContentsMargins(0, 0, 0, 0)
        parameterGrid.setVerticalSpacing(2)
        parameterFrame.setLayout(parameterGrid)
        self._activeReconstructorCombo = QtWidgets.QComboBox()
        self._activeReconstructorCombo.setToolTip(
            'Active reconstructor — pick another to swap the parameter tree'
        )
        self._activeReconstructorCombo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.AdjustToContents
        )
        # When the user (not setActiveReconstructorName) changes the combo,
        # emit the public signal so the controller can install the matching
        # parameter widget. We use activated/currentIndexChanged with a
        # blockSignals guard rather than the textActivated convenience.
        self._activeReconstructorCombo.currentIndexChanged.connect(
            self._on_active_reconstructor_combo_changed
        )
        parameterGrid.addWidget(self._activeReconstructorCombo, 0, 0)
        parameterGrid.addWidget(self.parTree, 1, 0)
        # What the source inspection found, for every reconstructor rather than
        # only the ones whose own widget happens to implement a hook for it.
        # A recording that stopped at four of six scan positions used to open
        # looking like an ordinary four-frame stack, because the inspection
        # that knew better had nowhere to go.
        self.sourceInspectionLabel = QtWidgets.QLabel()
        self.sourceInspectionLabel.setWordWrap(True)
        self.sourceInspectionLabel.setTextInteractionFlags(
            QtCore.Qt.TextSelectableByMouse
        )
        self.sourceInspectionLabel.setStyleSheet(
            f'QLabel {{ color: {tokens.WARN}; padding: 4px; }}'
        )
        self.sourceInspectionLabel.hide()
        parameterGrid.addWidget(self.sourceInspectionLabel, 2, 0)
        # Which timepoints of a series to reconstruct: the same box for every
        # reconstructor that supports series (shown only for a source that is
        # one timepoint of one). Its values ride along with the plugin's own.
        from imswitch.improcess.view.SeriesOptionsBox import SeriesOptionsBox

        self.seriesBox = SeriesOptionsBox()
        parameterGrid.addWidget(self.seriesBox, 3, 0)
        self.parameterGrid = parameterGrid

        # Single DockArea backs the central widget so every panel is a
        # free-floating, dockable, tab-able Dock — mirrors ImControl's layout.
        self.dockArea = StableDockArea()
        # A floated panel whose window is closed, and whose old place is
        # gone, goes where the default placement puts it.
        self.dockArea.returnPlacement = self._placeReturningDock
        self.setCentralWidget(self.dockArea)
        self.docks: dict[str, Dock] = {}
        # IDs of analysis tools whose docks were created via the runtime
        # 'Load processor' path (not the startup config block).  Persistence
        # only snapshots this set so config-driven panels can't drag stale
        # state into a session whose setup JSON no longer asks for them.
        self._runtimeAnalysisToolIds: set[str] = set()

        # Every dock is built first and placed afterwards, all together, by
        # its default placement (model/panel_placement.py): the data a
        # reconstruction starts from in the column left of the viewer, the
        # tools that work on a result as tabs in the column right of it, and
        # the Results table, Graph and Profile as tabs of a strip under it.

        # The docks the config switches off: hidden once they are placed, as
        # pyqtgraph shows every dock it inserts.
        startHidden = set()
        # --- Left column: parameters + buttons + data tabs ---
        parametersDock = titledDock('Parameters', size=_dockSize('Parameters'))
        parametersDock.addWidget(parameterFrame)
        self.docks['Parameters'] = parametersDock
        self.parameterDock = parametersDock
        if getattr(parametersDock, 'label', None) is not None:
            parametersDock.label.setText('Reconstructor')
        if not showParameterPanel:
            startHidden.add('Parameters')

        self.dataWorkspaceDock = titledDock('Data', size=_dockSize('Data'))
        self.dataWorkspaceDock.addWidget(self.dataWorkspaceFrame)
        self.docks['Data'] = self.dataWorkspaceDock
        # Compatibility aliases: controller code historically raises these
        # panels as separate docks. They now select a tab in the shared DATA dock.
        self.processingSessionDock = self.dataWorkspaceDock
        self.multiDataDock = self.dataWorkspaceDock

        self.currentDataDock = titledDock('Current data', size=_dockSize('Current data'))
        # In a scroll area: laid out, the panel is 446 px wide, which made
        # the whole left column that wide on every screen.
        self.currentDataDock.addWidget(docktools.ShrinkablePanel(self.dataFrame))
        self.docks['Current data'] = self.currentDataDock
        if not showCurrentDataPanel:
            startHidden.add('Current data')

        self._showFileWatcherPanel = bool(showFileWatcherPanel)
        self.directoryWatcherDock = titledDock('Directory watcher', size=_dockSize('Directory watcher'))
        self.directoryWatcherDock.addWidget(self.directoryWatcherFrame)
        self.docks['Directory watcher'] = self.directoryWatcherDock
        if not showFileWatcherPanel:
            startHidden.add('Directory watcher')

        # --- Center: reconstruction view ---
        reconstructionDock = titledDock('Reconstruction', size=_dockSize('Reconstruction'))
        reconstructionDock.addWidget(self.reconstructionWidget)
        self.dockArea.addDock(reconstructionDock)
        self.docks['Reconstruction'] = reconstructionDock
        self._reconstructionDock = reconstructionDock
        self._autoRevealReconstructionDock = not showReconstructionPanel
        if not showReconstructionPanel:
            startHidden.add('Reconstruction')
        self.reconstructionWidget.sigItemSelected.connect(
            self._maybeAutoRevealReconstructionDock
        )

        # --- Optional analysis panels: tools right, tables under the viewer ---
        analysisPanels = [
            ('Graph', self.graphWidget),
            ('Profile', self.profileWidget),
            ('Metadata', self.metadataWidget),
            ('SMLM render', self.smlmRenderWidget),
            ('Results', self.resultsTableWidget),
            ('Projection', self.projectionWidget),
            ('Segmentation', self.segmentationWidget),
            ('PSF resolution', self.psfResolutionWidget),
            ('Colocalization', self.colocalizationWidget),
            ('Multicolor', self.multicolorWidget),
            ('FRC', self.frcWidget),
            ('ROI manager', self.roiManagerWidget),
            ('ROI stats', self.roiStatsWidget),
        ]
        for title, widget in analysisPanels:
            if widget is None:
                continue
            dock = titledDock(title, size=_dockSize(title))
            dock.addWidget(widget)
            self.docks[title] = dock
            if title == 'Results':
                self.resultsDock = dock
                if not showResultsPanel:
                    startHidden.add(title)

        # --- Log panel: built always, hidden until asked for ---
        # Registered here, before the View menu is populated, so it picks up a
        # View > Log toggle from the loop below like any other dock.  Built even
        # when hidden: it costs an empty text view, and a standalone bundle has
        # no console behind it -- on macOS the log would otherwise be
        # unreachable.  The records it shows were buffered long before this.
        logDock = titledDock('Log', size=_dockSize('Log'))
        self.logWidget = LogWidget()
        logDock.addWidget(self.logWidget)
        self.docks['Log'] = logDock
        if not showLogPanel:
            startHidden.add('Log')

        docktools.placeDocks(self.dockArea, self.docks,
                             [title for title in self.docks if title != 'Reconstruction'],
                             panel_placement.placementFor, 'Reconstruction')
        docktools.raiseFirstTabs(self.dockArea, self.docks, panel_placement.placementFor)
        for title in startHidden:
            setDockVisible(self.docks[title], False)
        # Until the window is shown the dock area has a made-up size: the
        # default layout is divided by the docks' stretch once it has the
        # real one -- unless a saved layout, with its own sizes, comes first.
        self._divideDefaultLayoutOnShow = True

        # Snapshot the default layout for the View > Reset layout action and
        # for callers that drop a corrupt persisted state.
        self._captureDefaultDockState()

        # --- View menu: toggle each dock + reset layout ---
        viewMenu = menuBar.addMenu('&View')
        self._viewMenu = viewMenu
        self._dockVisibilityActions: dict[str, QtWidgets.QAction] = {}
        dock_menu_titles = {
            'Parameters': 'Reconstructor',
        }
        for title, dock in self.docks.items():
            self._addDockVisibilityAction(
                title, dock, display_title=dock_menu_titles.get(title)
            )
        viewMenu.addSeparator()
        # Reconstruction-list pane lives inside the Reconstruction widget, not
        # in its own Dock — wire a dedicated toggle so users have a menu
        # affordance alongside the splitter drag handle.
        if hasattr(self.reconstructionWidget, 'toggleReconListPane'):
            reconListToggle = QtWidgets.QAction('Reconstructions list', self, checkable=True)
            reconListToggle.setChecked(True)
            reconListToggle.toggled.connect(
                lambda checked: self._setReconListPaneVisible(checked)
            )
            viewMenu.addAction(reconListToggle)
            self._reconListToggleAction = reconListToggle
        viewMenu.addSeparator()
        resetLayoutAction = QtWidgets.QAction('Reset layout', self)
        resetLayoutAction.triggered.connect(self.resetLayout)
        viewMenu.addAction(resetLayoutAction)
        # Named layouts, as in ImControl: the saved names are put in by
        # setNamedLayouts once the controller has read them.
        from imswitch.imcommon.view.guitools.named_layouts_menu import MENU_TOOLTIP
        self.layoutsMenu = viewMenu.addMenu('Layouts')
        self.layoutsMenu.setToolTipsVisible(True)
        self.layoutsMenu.setToolTip(MENU_TOOLTIP)
        self.setNamedLayouts([])

        # Window menu: the open image windows plus Tile and Cascade. Built
        # always, shown only in window mode (setImageDisplayMode).
        self.windowMenu = menuBar.addMenu('&Window')
        self.windowMenu.menuAction().setVisible(False)

        self._buildPreferencesMenu(menuBar)

        pg.setConfigOption('imageAxisOrder', 'row-major')

        self._connectResultPusher(self.profileWidget)
        self._connectResultPusher(self.roiStatsWidget)
        self._connectResultPusher(self.roiManagerWidget)
        self._connectResultPusher(self.graphWidget)
        self._connectResultPusher(self.metadataWidget)

    def _buildWorkflowsMenu(self, menu: QtWidgets.QMenu) -> None:
        """The workflow commands, in a menu of their own: the editor, the
        workflow of the current result, and the runs that publish results."""
        workflowEditorAction = QtWidgets.QAction('Workflow editor…', self)
        workflowEditorAction.setToolTip(
            'Build, edit, validate and run ImProcess workflow files; every installed '
            'reconstructor and processor is offered with its parameters'
        )
        workflowEditorAction.triggered.connect(
            lambda _checked=False: self.sigOpenWorkflowEditor.emit()
        )
        menu.addAction(workflowEditorAction)
        editWorkflowAction = QtWidgets.QAction('Edit workflow of current result…', self)
        editWorkflowAction.setToolTip(
            'Open the steps that made the current result in the workflow editor, '
            'to change them and run them again'
        )
        editWorkflowAction.triggered.connect(
            lambda _checked=False: self.sigEditWorkflowOfResultRequested.emit()
        )
        menu.addAction(editWorkflowAction)
        menu.addSeparator()
        exportWorkflowAction = QtWidgets.QAction('Export workflow of current result…', self)
        exportWorkflowAction.setToolTip(
            'Write the steps that made the current result as a workflow file '
            '(YAML) that can be run again headlessly or on other data'
        )
        exportWorkflowAction.triggered.connect(
            lambda _checked=False: self.sigExportWorkflowRequested.emit()
        )
        menu.addAction(exportWorkflowAction)
        reproducibilityAction = QtWidgets.QAction('Methods and reproducibility of current result…', self)
        reproducibilityAction.setToolTip(
            'The steps, parameters, software versions and citations that made the current result, '
            'and a check that rerunning them gives the same pixels'
        )
        reproducibilityAction.triggered.connect(
            lambda _checked=False: self.sigReproducibilityRequested.emit()
        )
        menu.addAction(reproducibilityAction)
        menu.addSeparator()
        runWorkflowAction = QtWidgets.QAction('Run workflow…', self)
        runWorkflowAction.setToolTip(
            'Run a workflow file; its results are added to the reconstruction list'
        )
        runWorkflowAction.triggered.connect(
            lambda _checked=False: self.sigRunWorkflowRequested.emit()
        )
        menu.addAction(runWorkflowAction)
        runOnResultsAction = QtWidgets.QAction('Run workflow on selected results…', self)
        runOnResultsAction.setToolTip(
            'Apply the processing steps of a workflow file to every selected result: '
            'its reconstruction step is replaced by each result in turn'
        )
        runOnResultsAction.triggered.connect(
            lambda _checked=False: self.sigRunWorkflowOnResultsRequested.emit()
        )
        menu.addAction(runOnResultsAction)
        runOverFilesAction = QtWidgets.QAction('Run workflow over files…', self)
        runOverFilesAction.setToolTip(
            'Run a workflow file once per chosen recording; every result is added '
            'to the reconstruction list'
        )
        runOverFilesAction.triggered.connect(
            lambda _checked=False: self.sigRunWorkflowOverFilesRequested.emit()
        )
        menu.addAction(runOverFilesAction)

    def _buildPreferencesMenu(self, menuBar) -> None:
        """Add Preferences, last of ImProcess's own menus: settings of this
        computer, kept between sessions. MultiModuleWindow appends the
        application-wide entries to this same menu, after a separator."""
        self._preferencesMenu = menuBar.addMenu('&Preferences')
        self._preferencesMenu.setToolTipsVisible(True)
        self.folderPreferencesAction = QtWidgets.QAction('Default folders…', self)
        self.folderPreferencesAction.setToolTip(
            'Where the open and save dialogs start on this computer. Kept'
            ' between sessions.'
        )
        self.folderPreferencesAction.triggered.connect(self.sigOpenFolderPreferences)
        self._preferencesMenu.addAction(self.folderPreferencesAction)

        # Image display: where results are shown. Read at startup, so a choice
        # here applies the next time ImProcess starts.
        self._imageDisplayMenu = self._preferencesMenu.addMenu('Image display')
        self._imageDisplayMenu.setToolTipsVisible(True)
        self._imageDisplayActions: dict[str, QtWidgets.QAction] = {}
        displayGroup = QtWidgets.QActionGroup(self)
        displayGroup.setExclusive(True)
        for choice, text, tip in (
            (IMAGE_DISPLAY_NAPARI, 'Embedded viewer (napari)',
             'Show results in the napari viewer inside the main window (default).'),
            (IMAGE_DISPLAY_WINDOWS, 'Separate windows (Fiji-style)',
             'Show each result in a window of its own, like ImageJ. The image toolbar '
             'acts on the active window.'),
        ):
            action = QtWidgets.QAction(text, self, checkable=True)
            action.setToolTip(tip)
            displayGroup.addAction(action)
            action.triggered.connect(
                lambda _checked=False, value=choice: self.sigImageDisplayChosen.emit(value)
            )
            self._imageDisplayMenu.addAction(action)
            self._imageDisplayActions[choice] = action
        self._imageDisplayActions[IMAGE_DISPLAY_NAPARI].setChecked(True)

    def setImageDisplayChoiceChecked(self, choice: str) -> None:
        """Tick the saved choice in Preferences > Image display."""
        action = self._imageDisplayActions.get(choice)
        if action is not None:
            action.setChecked(True)

    def roiToolViewer(self):
        """What the ROI Manager, ROI stats and Profile draw on and read: the napari
        viewer, or with separate windows the stand-in backed by the active window."""
        if self._windowViewer is not None:
            return self._windowViewer
        return self.reconstructionWidget.napariViewer

    def bindWindowManager(self, manager) -> None:
        """Point the window-mode ROI tools at ``manager``'s active window."""
        if self._windowViewer is not None:
            self._windowViewer.bind(manager)

    def imageDisplayMode(self) -> str:
        """The display this session runs with (fixed at startup)."""
        return self._imageDisplayMode

    def setImageDisplayMode(self, mode: str) -> None:
        """Run in ``mode``: ``"windows"`` hides the napari canvas (the results list
        stays), shows the Window menu and disables the napari-only tools."""
        self._imageDisplayMode = mode
        windows = mode == IMAGE_DISPLAY_WINDOWS
        self.windowMenu.menuAction().setVisible(windows)
        self.reconstructionWidget.setCanvasVisible(not windows)
        self.setImageDisplayChoiceChecked(mode)
        if not windows:
            return
        for tool in unsupported_tools():
            if tool.kind == 'panel':
                _restrict_panel_for_window_mode(self, tool)
            elif tool.kind == 'image-action':
                self._blockedImageActions.add(tool.id)
                action = self._imageActions.get(tool.id)
                if action is not None:
                    action.setEnabled(False)
                    action.setToolTip(UNSUPPORTED_TOOLTIP)
            elif tool.kind == 'menu':
                menu = getattr(self, tool.attribute, None)
                if menu is not None:
                    menu.menuAction().setEnabled(False)
                    menu.menuAction().setToolTip(UNSUPPORTED_TOOLTIP)

    def _restrictIfWindowMode(self, spec) -> None:
        _restrict_if_window_mode(self, spec)

    def requestFilePathFromUser(self, caption=None, defaultFolder=None, nameFilter=None,
                                isSaving=False):
        func = (QtWidgets.QFileDialog().getOpenFileName if not isSaving
                else QtWidgets.QFileDialog().getSaveFileName)

        return func(self, caption=caption, directory=defaultFolder, filter=nameFilter)[0]

    def requestFolderPathFromUser(self, caption=None, defaultFolder=None):
        return QtWidgets.QFileDialog.getExistingDirectory(caption=caption, directory=defaultFolder)

    def setAvailableRuntimeProcessors(
        self,
        entries: list,
        placeholder: str = 'No analysis tools',
    ) -> None:
        """Fill the built-in analysis-tool menu.

        ``entries`` are :class:`~imswitch.improcess.view.tool_menu.ToolMenuEntry`
        or ``(id, title[, category[, description[, open]]])`` tuples; every
        tool is listed, open ones ticked.
        """
        self._toolMenuActions = populate_category_menu(
            self._toolsMenu, entries, self._onAnalysisToolPicked, placeholder=placeholder,
        )

    def setAvailablePluginTools(
        self,
        entries: list,
        placeholder: str = 'No plugins installed',
    ) -> None:
        """Fill the drop-in plugin menu, grouped by the plugins' own categories."""
        footer = []
        store_action = getattr(self, '_pluginMenuActions', {}).get('browse-online')
        if store_action is not None:
            footer.append(store_action)
        self._pluginToolMenuActions = populate_category_menu(
            self._pluginToolsMenu,
            entries,
            self._onAnalysisToolPicked,
            placeholder=placeholder,
            footer_actions=footer,
        )

    def _onAnalysisToolPicked(self, tool_id: str) -> None:
        # Built-in tools and drop-in plugins load through the same runtime
        # path; picking an open one raises its panel.
        if tool_id:
            self.sigLoadProcessorRequested.emit(str(tool_id))

    def _buildLoadReconstructorMenu(self) -> None:
        """Add Tools -> Load reconstructor, filled by the controller.

        The Parameters-dock picker only offers reconstructors that are
        registered, and the setup file decides which built-ins those are. This
        submenu lists every reconstructor ImProcess knows about but has not
        loaded, so one can be brought in for the session without editing the
        setup file or hunting for its source.
        """
        self._analysisMenu.addSeparator()
        self._loadReconstructorMenu = self._analysisMenu.addMenu('Load reconstructor')
        self._loadReconstructorMenu.setToolTipsVisible(True)
        self._loadReconstructorActions: dict[str, QtWidgets.QAction] = {}
        self.setAvailableReconstructors([])

    def setAvailableReconstructors(
        self,
        choices: list[tuple[str, str, str]],
        placeholder: str = 'All reconstructors loaded',
    ) -> None:
        """Fill Tools -> Load reconstructor with ``(id, name, description)``
        entries; an empty list leaves a disabled placeholder."""
        menu = self._loadReconstructorMenu
        menu.clear()
        self._loadReconstructorActions = {}
        if not choices:
            action = menu.addAction(placeholder)
            action.setEnabled(False)
            return
        for plugin_id, plugin_name, description in choices:
            action = QtWidgets.QAction(str(plugin_name or plugin_id), menu)
            tooltip = str(description or '') or f'Load the {plugin_name} reconstructor'
            action.setToolTip(tooltip)
            action.setStatusTip(tooltip)
            action.triggered.connect(
                lambda _checked=False, pid=str(plugin_id): (
                    self.sigLoadReconstructorRequested.emit(pid)
                )
            )
            menu.addAction(action)
            self._loadReconstructorActions[str(plugin_id)] = action

    def openFigureExportDialog(self):
        """Open the Export figure dialog for what the viewer shows."""
        from .FigureExportDialog import showFigureExportDialog

        return showFigureExportDialog(
            self.reconstructionWidget.napariViewer,
            resultProvider=self.reconstructionWidget.getCurrentItemData,
            parent=self,
        )

    def _addFileToolAction(
        self,
        action_id: str,
        action: QtWidgets.QAction,
    ) -> QtWidgets.QAction:
        self._fileToolbar.addAction(action)
        self._fileActions[str(action_id)] = action
        return action

    def _buildAnalysisToolShortcuts(self) -> None:
        for shortcut in runtime_analysis_panel_shortcuts():
            self._addAnalysisToolAction(
                shortcut.id,
                shortcut.title,
                shortcut.tooltip,
                improcessIcon(shortcut.id, self),
            )
        self._addAnalysisDockAction(
            'results-table',
            'Results',
            'Open the results table panel',
            'Results',
        )

    def _addAnalysisToolAction(
        self,
        tool_id: str,
        text: str,
        tooltip: str,
        icon,
    ) -> QtWidgets.QAction:
        action = QtWidgets.QAction(icon, text, self)
        action.setToolTip(tooltip)
        action.setStatusTip(tooltip)
        action.triggered.connect(
            lambda _checked=False, current_id=str(tool_id): (
                self.sigLoadProcessorRequested.emit(current_id)
            )
        )
        self._processorToolbar.addAction(action)
        self._analysisMenu.addAction(action)
        self._analysisToolActions[str(tool_id)] = action
        self._shortcutActions[f'panel.{tool_id}'] = action
        return action

    def _addAnalysisDockAction(
        self,
        action_id: str,
        text: str,
        tooltip: str,
        dock_title: str,
    ) -> QtWidgets.QAction:
        action = QtWidgets.QAction(improcessIcon(action_id, self), text, self)
        action.setToolTip(tooltip)
        action.setStatusTip(tooltip)
        action.triggered.connect(
            lambda _checked=False, title=str(dock_title): self.raiseDockByTitle(title)
        )
        self._processorToolbar.addAction(action)
        self._analysisMenu.addAction(action)
        self._analysisToolActions[str(action_id)] = action
        self._shortcutActions[f'panel.{action_id}'] = action
        return action

    def updateActionShortcutDisplays(self, effectiveBindings: dict) -> None:
        """Show effective shortcut keys on the menu/toolbar actions.

        Display-only (``text\\tKey``): the actual keyboard bindings are owned
        by the ShortcutManager, so setting QAction shortcuts here would
        register every key twice and make them ambiguous.
        """
        for action_id, action in self._shortcutActions.items():
            base_text = action.property('shortcutBaseText')
            if base_text is None:
                base_text = action.text()
                action.setProperty('shortcutBaseText', base_text)
            key = effectiveBindings.get(action_id)
            if isinstance(key, list):
                key = key[0] if key else None
            action.setText(f'{base_text}\t{key}' if key else base_text)
            tooltip = action.property('shortcutBaseTooltip')
            if tooltip is None:
                tooltip = action.toolTip()
                action.setProperty('shortcutBaseTooltip', tooltip)
            action.setToolTip(f'{tooltip} ({key})' if key else tooltip)

    def _buildPluginsMenu(self) -> None:
        """Populate the top-level Plugins menu and toolbar actions.

        Mirrors Picasso: a folder-opener so users can find where to drop their
        ``.py`` files, and a reload action so newly-added plugins appear without
        restarting ImProcess. The store and reload actions are also placed on
        the Plugins toolbar next to the plugin menu button, and the store
        action closes the plugin menu itself.
        """
        self._pluginMenuActions: dict[str, QtWidgets.QAction] = {}

        store_action = QtWidgets.QAction(
            improcessIcon('plugin-store', self), 'Browse online plugins...', self
        )
        store_action.setToolTip(
            'Install, update or remove analysis plugins from the online registry'
        )
        store_action.setStatusTip(store_action.toolTip())
        store_action.triggered.connect(
            lambda _checked=False: self._openPluginStore()
        )
        self._pluginsMenu.addAction(store_action)
        self._pluginMenuActions['browse-online'] = store_action
        self._pluginsMenu.addSeparator()

        open_action = QtWidgets.QAction(
            improcessIcon('plugin-folder', self), 'Open plugins folder...', self
        )
        open_action.setToolTip(
            'Open the folder where drop-in analysis plugins (.py) are discovered'
        )
        open_action.setStatusTip(open_action.toolTip())
        open_action.triggered.connect(
            lambda _checked=False: self._openUserPluginsFolder()
        )
        self._pluginsMenu.addAction(open_action)
        self._pluginMenuActions['open-folder'] = open_action

        add_action = QtWidgets.QAction(
            improcessIcon('plugin-add', self), 'Add plugin file...', self
        )
        add_action.setToolTip(
            'Copy a plugin file (.py) into the plugins folder and reload'
        )
        add_action.setStatusTip(add_action.toolTip())
        add_action.triggered.connect(
            lambda _checked=False: self._addPluginFiles()
        )
        self._pluginsMenu.addAction(add_action)
        self._pluginMenuActions['add-file'] = add_action

        reload_action = QtWidgets.QAction(
            improcessIcon('plugin-reload', self), 'Reload plugins', self
        )
        reload_action.setToolTip(
            'Re-scan the plugins folder for newly added or removed analysis tools'
        )
        reload_action.setStatusTip(reload_action.toolTip())
        reload_action.triggered.connect(
            lambda _checked=False: self.sigReloadPluginsRequested.emit()
        )
        self._pluginsMenu.addAction(reload_action)
        self._pluginMenuActions['reload'] = reload_action

        self._pluginsToolbar.addSeparator()
        self._pluginsToolbar.addAction(store_action)
        self._pluginsToolbar.addAction(add_action)
        self._pluginsToolbar.addAction(reload_action)

        # Installed napari plugins as one-way endpoints for results. The menu
        # is populated by NapariEndpointController when it opens, so that
        # what it offers reflects the current result and the installed set.
        self._pluginsMenu.addSeparator()
        self._napariPluginsMenu = self._pluginsMenu.addMenu('napari plugins')
        self._napariPluginsMenu.setToolTipsVisible(True)
        self._fijiMenu = self._pluginsMenu.addMenu('Fiji')
        self._fijiMenu.setToolTipsVisible(True)

    def napariPluginsMenu(self) -> QtWidgets.QMenu:
        """The submenu the napari endpoint controller fills in."""
        return self._napariPluginsMenu

    def fijiMenu(self) -> QtWidgets.QMenu:
        """The submenu the Fiji controller fills in."""
        return self._fijiMenu

    def _openUserPluginsFolder(self) -> None:
        """Open the drop-in plugins directory in the system file browser."""
        from imswitch.improcess.plugins import user_plugins_directory

        directory = user_plugins_directory(create=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(directory))

    def _addPluginFiles(self) -> None:
        """Copy user-chosen plugin files into the plugins folder and reload.

        The one-click form of "open the folder, copy the file, reload": what
        someone who just wrote a reconstructor or processor wants from the
        menu bar. Files that discovery would not see (not ``.py``, or
        underscore-prefixed) are reported rather than copied.
        """
        from imswitch.improcess.plugins import (
            install_plugin_files,
            user_plugins_directory,
        )

        paths, _selected_filter = QtWidgets.QFileDialog.getOpenFileNames(
            self, 'Add plugin file', '', 'Python plugin (*.py);;All files (*)'
        )
        if not paths:
            return
        directory = user_plugins_directory(create=True)
        installed, skipped = install_plugin_files(
            paths, directory, overwrite=self._confirmPluginOverwrite
        )
        parts = []
        if installed:
            names = ', '.join(os.path.basename(path) for path in installed)
            parts.append(f'Added plugin file(s): {names}')
        if skipped:
            parts.append('Not added: ' + '; '.join(skipped))
        self.showStatusMessage('. '.join(parts), timeout_ms=10000)
        if installed:
            self.sigReloadPluginsRequested.emit()

    def _confirmPluginOverwrite(self, name: str) -> bool:
        reply = QtWidgets.QMessageBox.question(
            self,
            'Replace plugin file?',
            f'A plugin file named {name!r} already exists in the plugins '
            'folder. Replace it?',
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        return reply == QtWidgets.QMessageBox.Yes

    def _openPluginStore(self) -> None:
        """Open the online plugin store; reload plugins after any change."""
        from imswitch.improcess.view.PluginStoreDialog import PluginStoreDialog

        dialog = PluginStoreDialog(
            self, on_change=self.sigReloadPluginsRequested.emit
        )
        dialog.exec_()

    def startupRuntimeAnalysisToolIds(self) -> list[str]:
        """Return registry-backed analysis panels requested at startup."""
        return list(getattr(self, '_startupRuntimeAnalysisToolIds', ()))

    def createStartupRuntimeAnalysisWidgets(self) -> None:
        """Create configured registry-backed panels after plugins are loaded."""
        created = False
        for tool_id in self.startupRuntimeAnalysisToolIds():
            title = self.ensureRuntimeAnalysisWidget(
                tool_id,
                runtime_loaded=False,
            )
            created = created or title is not None
        if created:
            self._captureDefaultDockState()

    def ensureRuntimeAnalysisWidget(
        self,
        processor_id: str,
        *,
        runtime_loaded: bool = True,
    ) -> str | None:
        """Create/show the matching analysis dock for a runtime-loaded processor.

        Returns the dock title on success, ``None`` when the request cannot be
        satisfied (unknown processor id, widget construction crashed, dock
        assembly failed).  All construction work is wrapped in try/except so
        a single misbehaving widget never leaves the dock area half-built or
        crashes ImProcess.
        """
        specs = self._runtimeAnalysisToolSpecs()
        spec = specs.get(processor_id)
        if spec is None:
            self._logger.warning(
                f'No runtime analysis widget registered for id {processor_id!r}'
            )
            return None
        title = spec.title
        dock = self.docks.get(title)
        if dock is not None:
            setDockVisible(dock, True)
            self._safeRaiseDock(dock)
            if spec.widget_kind in ('roi-manager', 'segmentation'):
                self._wireROIManagerToDependentWidgets()
            self._syncDockVisibilityActions()
            _restrict_if_window_mode(self, spec)
            return title

        try:
            factory = self._runtimeAnalysisToolFactory(spec)
            widget = factory()
        except Exception:
            self._logger.exception(
                f'Failed to construct runtime analysis widget for {processor_id!r}'
            )
            self._showStatusMessage(
                f'Could not open {title}; see log for traceback.', 6000
            )
            return None

        try:
            dock = titledDock(title, size=_dockSize(title))
            dock.addWidget(widget)
            # A tab of its stack: the tools column, or the strip under the
            # viewer for a table or a curve (model/panel_placement.py).
            docktools.placeDock(self.dockArea, self.docks, title, dock,
                                panel_placement.placementFor, 'Reconstruction')
            self.docks[title] = dock
            # Mark only user-loaded tools for layout persistence. Config-driven
            # startup panels use this same construction path after plugin
            # registration, but must still stay out of the persisted runtime set.
            if runtime_loaded:
                self._runtimeAnalysisToolIds.add(processor_id)
            setattr(self, spec.attribute, widget)
            if spec.widget_kind in ('roi-manager', 'segmentation', 'result-processor'):
                # Any of these may be opened first, and the wiring runs in
                # both directions, so it is redone whenever one arrives.
                self._wireROIManagerToDependentWidgets()
            if spec.widget_kind in ('profile', 'roi-stats', 'metadata', 'roi-manager', 'graph'):
                # 'graph' too: its Push to table was wired only when the panel
                # was built at startup, so a Graph opened later (the default)
                # pushed its rows nowhere.
                self._connectResultPusher(widget)
            if spec.widget_kind == 'graph':
                self._fileToolbar.addAction(widget.exportImageAction)
                self._wireGraphToDependentWidgets()
            self._addDockVisibilityAction(title, dock)
            setDockVisible(dock, True)
            self._safeRaiseDock(dock)
            self._syncDockVisibilityActions()
            _restrict_if_window_mode(self, spec)
        except Exception:
            # Roll back partial dock state so subsequent attempts can retry
            # without colliding with an orphaned dock entry.
            self._logger.exception(
                f'Failed to install runtime analysis dock for {processor_id!r}'
            )
            self.docks.pop(title, None)
            # Also drop the runtime-set entry if we got that far before the
            # exception, so the next save doesn't persist a tool we couldn't
            # actually install.
            self._runtimeAnalysisToolIds.discard(processor_id)
            try:
                widget.setParent(None)
            except Exception:
                pass
            self._showStatusMessage(
                f'Could not dock {title}; see log for traceback.', 6000
            )
            return None
        return title

    def _captureDefaultDockState(self) -> None:
        self._defaultDockState = self.dockArea.saveState()
        self._defaultDockVisibility = {
            title: isDockShown(dock)
            for title, dock in self.docks.items()
        }

    def _showStatusMessage(self, message: str, timeout_ms: int = 4000) -> None:
        """Best-effort status-bar message for runtime-loader failures."""
        try:
            self.statusBar().showMessage(message, timeout_ms)
        except Exception:
            pass

    def _buildImageToolbar(self) -> None:
        """Display-only actions: adjust how the active result is shown."""
        self._addImageAction(
            'auto-contrast',
            'Auto contrast',
            'Automatically stretch display levels for the active image',
            improcessIcon('auto-contrast', self),
            self.sigImageAutoContrastRequested,
        )
        self._addImageAction(
            'brightness-contrast',
            'Brightness/Contrast...',
            'Open the brightness and contrast min/max dialog',
            improcessIcon('brightness-contrast', self),
            self.sigImageContrastDialogRequested,
        )
        self._addImageAction(
            'reset-contrast',
            'Reset contrast',
            'Reset display levels to the finite data range',
            improcessIcon('reset-contrast', self),
            self.sigImageResetContrastRequested,
        )
        self._addImageLutSelector()
        self._addImageAction(
            'channels',
            'Channels...',
            'Show per-channel visibility and LUT controls',
            improcessIcon('channels', self),
            self.sigImageChannelControlsRequested,
        )
        self._imageToolbar.addSeparator()
        self._imageMenu.addSeparator()
        self._addImageAction(
            'reset-view',
            'Reset view',
            'Reset the reconstruction viewer camera',
            improcessIcon('reset-view', self),
            self.sigImageResetViewRequested,
        )
        self._addImageGallerySelector()

    def _addImageGallerySelector(self) -> None:
        """*Gallery*: the slice on screen and the next ones beside it."""
        from imswitch.improcess.model.gallery import GALLERY_LAYOUTS, GALLERY_OFF

        self._imageToolbar.addWidget(QtWidgets.QLabel(' Gallery: '))
        self._imageGalleryCombo = QtWidgets.QComboBox()
        self._imageGalleryCombo.setToolTip(
            'Show the current slice and the next ones side by side, left to right '
            'and top to bottom (2 = 2x1 ... 25 = 5x5). The first tile is the slice '
            'on screen, the one the Sorter sorts.'
        )
        self._imageGalleryCombo.addItem('Off', GALLERY_OFF)
        for tiles, (columns, rows) in GALLERY_LAYOUTS.items():
            self._imageGalleryCombo.addItem(f'{tiles} ({columns}\u00d7{rows})', tiles)
        self._imageGalleryCombo.activated.connect(
            lambda _index: self.sigImageGalleryChanged.emit(
                int(self._imageGalleryCombo.currentData())
            )
        )
        self._imageToolbar.addWidget(self._imageGalleryCombo)

    def _buildImageOpsToolbar(self) -> None:
        """Result-producing operations: each publishes a new ProcessingResult."""
        self._addImageAction(
            'duplicate',
            'Duplicate',
            'Duplicate the selected results',
            improcessIcon('duplicate', self),
            self.sigImageDuplicateRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'use-as-data',
            'Use as reconstruction input',
            'Add the selected results to the data list, so a reconstructor can run on them',
            improcessIcon('duplicate', self),
            self.sigImageUseAsDataRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'crop-substack',
            'Crop/Substack...',
            'Create a cropped or ranged substack from the active result',
            improcessIcon('crop-substack', self),
            self.sigImageCropSubstackRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'max-projection',
            'Max projection',
            'Create a max projection of each selected result along the default stack axis',
            improcessIcon('max-projection', self),
            self.sigImageMaxProjectionRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'split-stack',
            'Split stack',
            'Split each selected stack into one result per plane',
            improcessIcon('split-stack', self),
            self.sigImageSplitStackRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'split-channels',
            'Split channels',
            'Split a C, Channel or Base axis of each selected result into one result per channel',
            improcessIcon('split-channels', self),
            self.sigImageSplitChannelsRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'merge-channels',
            'Merge channels...',
            'Merge loaded results into a C-axis channel stack '
            '(the reconstructions-list selection is pre-checked)',
            improcessIcon('merge-channels', self),
            self.sigImageMergeChannelsRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'stack-combine',
            'Stack/Combine...',
            'Stack or concatenate loaded results into one output '
            '(the reconstructions-list selection is pre-checked)',
            improcessIcon('stack-combine', self),
            self.sigImageStackCombineRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'image-calculator',
            'Image calculator...',
            'Pixel-wise arithmetic between two loaded results',
            improcessIcon('image-calculator', self),
            self.sigImageCalculatorRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'make-composite',
            'Make composite',
            'Render a C, Channel or Base axis of each selected result as colored display layers',
            improcessIcon('make-composite', self),
            self.sigImageMakeCompositeRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )
        self._addImageAction(
            'make-rgb',
            'Make RGB',
            'Bake a C, Channel or Base axis into an RGB visualization result',
            improcessIcon('make-rgb', self),
            self.sigImageMakeRgbRequested,
            toolbar=self._imageOpsToolbar,
            menu=self._imageOpsMenu,
        )

    def _addImageAction(
        self,
        action_id: str,
        text: str,
        tooltip: str,
        icon,
        signal,
        *,
        shortcut: str | None = None,
        toolbar: QtWidgets.QToolBar | None = None,
        menu: QtWidgets.QMenu | None = None,
    ) -> QtWidgets.QAction:
        action = QtWidgets.QAction(icon, text, self)
        action.setToolTip(tooltip)
        action.setStatusTip(tooltip)
        if shortcut:
            action.setShortcut(shortcut)
        action.triggered.connect(lambda _checked=False, sig=signal: sig.emit())
        (toolbar if toolbar is not None else self._imageToolbar).addAction(action)
        (menu if menu is not None else self._imageMenu).addAction(action)
        self._imageActions[action_id] = action
        self._shortcutActions[f'image.{action_id}'] = action
        return action

    def _addImageLutSelector(self) -> None:
        self._imageToolbar.addSeparator()
        self._imageToolbar.addWidget(QtWidgets.QLabel('LUT: '))
        self._imageLutCombo = QtWidgets.QComboBox()
        self._imageLutCombo.setToolTip('Colormap for the active image layer')
        for lut_id, label in IMAGE_LUTS:
            self._imageLutCombo.addItem(label, lut_id)
        self._imageLutCombo.activated.connect(self._onImageLutActivated)
        self._imageToolbar.addWidget(self._imageLutCombo)

        menu = self._imageMenu.addMenu('LUT')
        group = QtWidgets.QActionGroup(self)
        group.setExclusive(True)
        for lut_id, label in IMAGE_LUTS:
            action = QtWidgets.QAction(label, self)
            action.setCheckable(True)
            action.setData(lut_id)
            action.triggered.connect(
                lambda _checked=False, value=lut_id: self._setImageLutFromUser(value)
            )
            group.addAction(action)
            menu.addAction(action)
            self._imageLutActions[lut_id] = action
        self.setImageLutValue("grayclip")

    def _onImageLutActivated(self, _index: int) -> None:
        self._setImageLutFromUser(str(self._imageLutCombo.currentData()))

    def _setImageLutFromUser(self, lut_id: str) -> None:
        self.setImageLutValue(lut_id)
        self.sigImageLutChanged.emit(str(lut_id))

    def showStatusMessage(self, message: str, timeout_ms: int = 6000) -> None:
        """Show a transient message in the status bar.

        Public counterpart of ``_showStatusMessage`` for controllers: an
        operation that fails because of what the user picked has to say so
        somewhere, and a log line is not somewhere.
        """
        self._showStatusMessage(message, timeout_ms)

    def setImageActionsEnabled(self, enabled: bool) -> None:
        for action_id, action in self._imageActions.items():
            action.setEnabled(bool(enabled) and action_id not in self._blockedImageActions)
        self.setImageLutEnabled(enabled)

    def setImageActionEnabled(self, action_id: str, enabled: bool) -> None:
        action = self._imageActions.get(action_id)
        if action is not None:
            action.setEnabled(bool(enabled) and action_id not in self._blockedImageActions)

    def imageAction(self, action_id: str) -> QtWidgets.QAction | None:
        return self._imageActions.get(action_id)

    def fileAction(self, action_id: str) -> QtWidgets.QAction | None:
        return self._fileActions.get(action_id)

    def analysisToolAction(self, tool_id: str) -> QtWidgets.QAction | None:
        return self._analysisToolActions.get(tool_id)

    def setImageLutEnabled(self, enabled: bool) -> None:
        if hasattr(self, "_imageLutCombo"):
            self._imageLutCombo.setEnabled(bool(enabled))
        for action in getattr(self, "_imageLutActions", {}).values():
            action.setEnabled(bool(enabled))

    def setImageLutValue(self, lut_id: str) -> None:
        lut_id = str(lut_id or "grayclip")
        if hasattr(self, "_imageLutCombo"):
            index = self._imageLutCombo.findData(lut_id)
            if index < 0:
                index = self._imageLutCombo.findData("grayclip")
            blocked = self._imageLutCombo.blockSignals(True)
            try:
                self._imageLutCombo.setCurrentIndex(max(0, index))
            finally:
                self._imageLutCombo.blockSignals(blocked)
        for action_lut, action in getattr(self, "_imageLutActions", {}).items():
            blocked = action.blockSignals(True)
            try:
                action.setChecked(action_lut == lut_id)
            finally:
                action.blockSignals(blocked)

    def _connectResultPusher(self, widget):
        if widget is None:
            return
        sig = getattr(widget, "sigResultPushed", None)
        if sig is not None:
            sig.connect(self._onResultPushed)
        plot_sig = getattr(widget, "sigPlotPushed", None)
        if plot_sig is not None:
            plot_sig.connect(self._onPlotPushed)

    def _onPlotPushed(self, payload) -> None:
        """Add a curve pushed by a panel to the Graph and bring it into view.

        The Graph otherwise only ever shows the current result's own plots,
        which is why two profiles could be measured but never compared: the
        first was replaced the moment the second result was selected.
        """
        graph = getattr(self, 'graphWidget', None)
        if graph is None:
            # Panels are runtime-loaded; pushing to a panel that has never
            # been opened should open it, not drop the measurement. The
            # request goes through the loader so the Graph gets its
            # controller, exactly as the toolbar button does.
            self.sigLoadProcessorRequested.emit('graph')
            graph = getattr(self, 'graphWidget', None)
        if graph is None:
            self._showStatusMessage("Could not open the Graph panel; see log.")
            return
        try:
            graph.addPlotPayload(payload)
        except Exception:
            self._logger.exception("Could not add a pushed plot to the Graph panel")
            return
        self.raiseDockByTitle("Graph")

    def _onResultPushed(self, columns, records):
        self.appendResultTableRecords(columns, records)

    def appendResultTableRecords(self, columns, records) -> None:
        """Append rows to the shared Results table and bring it into view.

        The Results dock is an accumulating measurement log (Profile pushes,
        ROI statistics, and table-kind results all extend it), so rows are
        appended rather than replacing what is already there. The dock is
        shown as well as raised: it starts hidden when the panel is disabled
        at startup, and silently dropping measurements into a hidden dock is
        indistinguishable from losing them.
        """
        records = list(records)
        if not records:
            return
        self.resultsTableWidget.append_records(list(columns), records)
        self.raiseDockByTitle('Results')

    def _onTablePlotRequested(self, spec):
        """Render a results-table plot request into the shared Graph panel."""
        if getattr(self, 'graphWidget', None) is None:
            # The Graph is a runtime panel; open it the way a pushed plot does.
            self.sigLoadProcessorRequested.emit('graph')
        if getattr(self, 'graphWidget', None) is None:
            self._showStatusMessage("Could not open the Graph panel; see log.")
            return
        try:
            from imswitch.improcess.model.table_plots import build_plot_payloads

            payloads = build_plot_payloads(
                self.resultsTableWidget.get_columns(),
                self.resultsTableWidget.get_records(),
                dict(spec),
            )
        except Exception as exc:
            self._showStatusMessage(f"Could not plot: {exc}")
            return
        self.graphWidget.setPlotPayloads(list(payloads))
        dock = self.docks.get("Graph")
        if dock is not None:
            self._safeRaiseDock(dock)

    def raiseDockByTitle(self, title: str) -> bool:
        dock = self.docks.get(str(title))
        if dock is None:
            return False
        setDockVisible(dock, True)
        self._safeRaiseDock(dock)
        self._syncDockVisibilityActions()
        return True

    def _safeRaiseDock(self, dock) -> None:
        """Bring a dock to the front without crashing on non-tab containers.

        pyqtgraph's Dock.raiseDock() delegates to container().raiseDock(self),
        which is only implemented on TContainer (tab groups). When a dock
        lives in a VContainer or HContainer (vertical / horizontal stack —
        which is exactly what addDock('bottom', anchor) produces for runtime
        analysis panels) the call raises AttributeError. There is nothing to
        raise in that case, so swallowing the error is the right behavior.
        """
        # A panel that is asked to the front is switched on: raising alone
        # would show its content without its tab, until the next move hid
        # it again.
        if getattr(dock, '_userHidden', False):
            try:
                setDockVisible(dock, True, raiseTab=False)
            except Exception:  # noqa: BLE001 -- the raise below is still tried
                pass
            sync = getattr(self, '_syncDockVisibilityActions', None)
            if callable(sync):
                sync()
        try:
            dock.raiseDock()
        except AttributeError:
            pass
        except Exception:
            self._logger.debug(
                f'Unexpected error raising dock {getattr(dock, "name", None)!r}',
                exc_info=True,
            )

    def isRuntimeAnalysisToolLoaded(self, tool_id: str) -> bool:
        spec = self._runtimeAnalysisToolSpecs().get(tool_id)
        if spec is None:
            return True
        return spec.title in self.docks

    def _runtimeAnalysisToolSpecs(self):
        from imswitch.improcess.model.runtime_tools import runtime_analysis_tool_specs

        return runtime_analysis_tool_specs()

    def _runtimeAnalysisToolAttributes(self):
        return {
            tool_id: spec.attribute
            for tool_id, spec in self._runtimeAnalysisToolSpecs().items()
        }

    def _runtimeAnalysisToolFactory(self, spec: RuntimeAnalysisToolSpec):
        viewer = self.reconstructionWidget.napariViewer
        factories = {
            'result-processor': lambda: self._makeResultProcessorWidget(
                spec.processor_id or spec.id
            ),
            'analysis-tool': lambda: self._makeUserAnalysisToolWidget(spec.id),
            'graph': lambda: GraphWidget(),
            'console': lambda: PythonConsoleWidget(),
            'profile': lambda: ProfileWidget(self.roiToolViewer()),
            'metadata': lambda: MetadataWidget(),
            'segmentation': lambda: SegmentationWidget(
                viewer,
                roiManagerWidget=self.roiManagerWidget,
            ),
            'psf-resolution': lambda: PSFResolutionWidget(
                viewer,
                roiManagerWidget=self.roiManagerWidget,
            ),
            'colocalization': lambda: ColocalizationWidget(
                viewer,
                roiManagerWidget=self.roiManagerWidget,
            ),
            'multicolor': lambda: MulticolorWidget(viewer),
            'roi-manager': lambda: ROIManagerWidget(self.roiToolViewer()),
            'roi-stats': lambda: ROIStatsWidget(self.roiToolViewer()),
            'annotations': lambda: _annotationWidget(viewer),
            'sorter': _sorterWidget,
        }
        try:
            return factories[spec.widget_kind]
        except KeyError as exc:
            raise KeyError(
                f"Unknown runtime analysis widget kind: {spec.widget_kind!r}"
            ) from exc

    def _makeUserAnalysisToolWidget(self, tool_id: str):
        # Build standalone plugin widget on the GUI thread.
        from imswitch.improcess.model.analysis_tools import get_user_analysis_tool
        from qtpy import QtWidgets

        tool = get_user_analysis_tool(tool_id)()
        widget = tool.make_widget(self)
        if not isinstance(widget, QtWidgets.QWidget):
            raise TypeError(f"AnalysisTool {tool_id!r} must return a QWidget")
        return widget

    def _makeResultProcessorWidget(self, processor_id: str):
        from imswitch.improcess.reconstructors.registry import get_registry

        # get_processor now raises KeyError with helpful diagnostic if not found
        processor = get_registry().get_processor(processor_id)
        # The viewer is what a Preview computes on and draws in; panels of
        # processors that do not offer one ignore it.
        return ResultProcessorWidget(
            processor, napariViewer=self.reconstructionWidget.napariViewer
        )

    def getRuntimeAnalysisWidget(self, tool_id: str):
        attr_name = self._runtimeAnalysisToolAttributes().get(tool_id)
        return getattr(self, attr_name, None) if attr_name else None

    def _wireROIManagerToDependentWidgets(self) -> None:
        """Late-binding: hand the ROI Manager to widgets that already exist
        but were constructed before it. Uses the public setRoiManagerWidget
        contract on each consumer rather than poking the private attribute,
        so consumers can refresh internal state on the swap if they need to."""
        roi_manager = getattr(self, 'roiManagerWidget', None)
        if roi_manager is None:
            return
        for attr in ('segmentationWidget', 'psfResolutionWidget', 'colocalizationWidget'):
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            setter = getattr(widget, 'setRoiManagerWidget', None)
            if callable(setter):
                try:
                    setter(roi_manager)
                except Exception:
                    self._logger.exception(
                        f'Could not wire ROI Manager into {attr}'
                    )
            elif hasattr(widget, '_roiManagerWidget'):
                widget._roiManagerWidget = roi_manager
        # Processor panels that accept an ROI restriction (P-R) need the same
        # late binding, and there can be many of them open at once. Iterated
        # over the runtime tool registry rather than over this view's
        # attributes: the attribute sweep it started as was gated on `docks`
        # being non-empty, which has nothing to do with whether a processor
        # panel exists, and it reached every string and layout on the view.
        for tool_id in self._runtimeAnalysisToolAttributes():
            widget = self.getRuntimeAnalysisWidget(tool_id)
            setter = getattr(type(widget), 'setROIManagerWidget', None)
            if widget is None or not callable(setter):
                continue
            try:
                setter(widget, roi_manager)
            except Exception:
                self._logger.exception(
                    f'Could not wire the ROI Manager into {tool_id!r}'
                )

        # The reverse direction: the ROI manager seeds *Limit to threshold*
        # from the Segmentation panel, and either panel may be opened first.
        segmentation = getattr(self, 'segmentationWidget', None)
        setter = getattr(type(roi_manager), 'setSegmentationWidget', None)
        if segmentation is not None and callable(setter):
            try:
                setter(roi_manager, segmentation)
            except Exception:
                self._logger.exception(
                    'Could not wire Segmentation into the ROI Manager'
                )

    def _wireGraphToDependentWidgets(self) -> None:
        """Late-binding: connect table plot requests after Graph runtime load."""
        if getattr(self, 'graphWidget', None) is None:
            return
        table = getattr(self, 'resultsTableWidget', None)
        if table is None:
            return
        try:
            table.sigPlotRequested.disconnect(self._onTablePlotRequested)
        except Exception:
            pass
        try:
            table.sigPlotRequested.connect(self._onTablePlotRequested)
        except Exception:
            self._logger.exception('Could not wire results table plot action to Graph')

    def _maybeAutoRevealReconstructionDock(self, *args) -> None:
        """Show the reconstruction dock when hidden-at-startup data arrives."""
        if not getattr(self, '_autoRevealReconstructionDock', False):
            return
        self._autoRevealReconstructionDock = False
        self.raiseDockByTitle('Reconstruction')

    def _setReconListPaneVisible(self, visible: bool) -> None:
        """Drive the reconstruction-list pane state from the View menu.

        The pane lives behind a QSplitter inside ``ReconstructionView``; we
        only need to flip it when the user's request disagrees with the
        current state so dragging the splitter doesn't get reverted by a
        stale menu check.
        """
        recon = getattr(self, 'reconstructionWidget', None)
        if recon is None or not hasattr(recon, 'toggleReconListPane'):
            return
        collapsed = recon.isReconListPaneCollapsed()
        if visible and collapsed:
            recon.toggleReconListPane()
        elif not visible and not collapsed:
            recon.toggleReconListPane()

    @staticmethod
    def _setDockVisible(dock, visible: bool) -> None:
        """Show or hide a dock, its tab and -- when it was the last one
        showing -- its tab group (``dockarea.setDockVisible``)."""
        setDockVisible(dock, bool(visible), raiseTab=False)

    def _placeReturningDock(self, dock) -> bool:
        for title, known in self.docks.items():
            if known is dock:
                docktools.placeDock(self.dockArea, self.docks, title, dock,
                                    panel_placement.placementFor, 'Reconstruction')
                return True
        return False

    def isDirectoryWatcherRunning(self) -> bool:
        """Whether a directory watch is currently monitoring."""
        live = getattr(self.directoryWatcherFrame, 'liveCheck', None)
        return bool(live is not None and live.isChecked())

    def stopDirectoryWatcher(self) -> None:
        """Stop any running watch by clearing the monitoring checkbox.

        Clearing it emits ``sigLiveChanged(False)`` through the frame's own
        wiring, which is what actually shuts the watcher down -- the view
        never owns the run. Already-idle is left alone, so no spurious
        signal is emitted.
        """
        live = getattr(self.directoryWatcherFrame, 'liveCheck', None)
        if live is not None and live.isChecked():
            live.setChecked(False)

    def confirmDirectoryWatcherInterruption(self) -> bool:
        """Ask before an action that would end a running watch; True = go on.

        Returns ``True`` immediately when nothing is running, so callers can
        guard unconditionally -- the same shape as ``confirm_bulk_publish``.
        """
        if not self.isDirectoryWatcherRunning():
            return True
        reply = QtWidgets.QMessageBox.question(
            self,
            'Stop directory watching?',
            'Directory watching is running. Changing the reconstructor '
            'will stop it, and the timelapse currently being processed '
            'will not be finished. Continue?',
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        return reply == QtWidgets.QMessageBox.Yes

    def setSessionStreamingCapability(self, label: str, supported: bool, reason: str) -> None:
        footer = getattr(self, '_btnFrame', None)
        if footer is not None:
            footer.setSessionStreamingCapability(label, supported, reason)

    def setSessionAutoProcessingAvailable(self, available: bool) -> None:
        tooltip = (
            'Enable Auto for the displayed Session folder only. Navigation does not '
            'move Auto; use Auto here in the navigation row. Existing recordings '
            'are never backfilled.'
            if available else 'Enable Monitor to use Auto-reconstruction.'
        )
        self.processingSessionFrame.setAutoProcessingAvailable(available, tooltip)
        footer = getattr(self, '_btnFrame', None)
        if footer is not None:
            footer.setAutoProcessingAvailable(available, tooltip)

    def setDirectoryWatcherAvailable(self, available: bool) -> None:
        """Show the Directory watcher only for reconstructors that stream.

        The panel starts a live streaming run, so a reconstructor with no
        ``make_session()`` has nothing to offer it -- leaving it visible
        invites the user to start a watch that could never produce a result.

        Hiding a *running* watch would be worse than showing it, so the
        monitoring checkbox is cleared on the way out. That emits
        ``sigLiveChanged(False)`` through the frame's existing wiring, which
        is what actually stops the watcher -- the dock never owns the run.

        The startup flag still wins: a panel the config switched off stays
        off for every reconstructor.
        """
        dock = self.docks.get('Directory watcher')
        if dock is None:
            return

        show = bool(available) and self._showFileWatcherPanel
        if not show:
            self.stopDirectoryWatcher()
        self._setDockVisible(dock, show)
        self._syncDockVisibilityActions()

    def setUpdateReconstructionEnabled(self, enabled: bool, tooltip: str = "") -> None:
        widget = getattr(self, 'parTree', None)
        setter = getattr(widget, 'setUpdateReconstructionEnabled', None)
        if callable(setter):
            setter(bool(enabled), str(tooltip or ""))

    def setBatchProcessingAvailable(self, available: bool) -> None:
        btnFrame = getattr(self, '_btnFrame', None)
        if btnFrame is not None:
            btnFrame.setBatchProcessingAvailable(bool(available))

    def setReconstructionActionsVisible(
        self,
        reconstruct_current: bool = True,
        update_reconstruction: bool = True,
        reconstruct_multidata: bool = True,
        multidata_consolidate: str = 'enabled',
        multidata_labels: tuple[str, str] | None = None,
    ) -> None:
        """Show or hide the modality-specific DATA-footer actions.

        - reconstruct_current: hide for pass-through plugins (process() is a
          no-op wrap, so the data has already auto-routed to the viewer).
        - update_reconstruction: retained for API compatibility; unified
          MoNaLISA now owns its Update action inside the Scanning controls.
        - reconstruct_multidata: show/hide the whole multidata button.
        - multidata_consolidate: 'enabled', 'disabled' (visible but greyed,
          with a tooltip saying the active plugin cannot consolidate) or
          'hidden' (pass-through plugins, where consolidation has no meaning).
        - multidata_labels: optional ``(button_text, individual_action_text)``
          override so pass-through plugins can present the batch action as
          'load to viewer' instead of 'reconstruct'; None restores defaults.
        """
        btnFrame = getattr(self, '_btnFrame', None)
        if btnFrame is None:
            return
        btnFrame.setActionAvailability(
            reconstruct_current=bool(reconstruct_current),
            update_reconstruction=bool(update_reconstruction),
            reconstruct_multidata=bool(reconstruct_multidata),
        )
        if hasattr(self, 'dataFrame'):
            # Current data remains an inspector; processing lives in DATA footer.
            self.dataFrame.setProcessCurrentVisible(False)
        if hasattr(btnFrame, 'reconMultiBtn'):
            button_text, individual_text = (
                multidata_labels
                if multidata_labels is not None
                else ('Reconstruct multidata', 'Reconstruct data items individually')
            )
            btnFrame.reconMultiBtn.setText(button_text)
            if hasattr(btnFrame, 'reconMultiIndividual'):
                btnFrame.reconMultiIndividual.setText(individual_text)
            if hasattr(btnFrame, 'reconMultiConsolidated'):
                consolidated = btnFrame.reconMultiConsolidated
                consolidated.setVisible(multidata_consolidate != 'hidden')
                consolidated.setEnabled(multidata_consolidate == 'enabled')
                tooltip = (
                    '' if multidata_consolidate == 'enabled'
                    else 'The active reconstructor cannot merge multiple data '
                         'items into one reconstruction; items can only be '
                         'processed individually.'
                )
                consolidated.setToolTip(tooltip)
                consolidated.setStatusTip(tooltip)
        btnFrame.setSingleMultiAction(multidata_consolidate == 'hidden')
        if hasattr(self, 'multiDataFrame'):
            # Multi-data owns collection management only; processing is exposed
            # by the shared DATA footer.
            self.multiDataFrame.setProcessActionsVisible(False)

    def setCurrentDataProcessingEnabled(self, enabled: bool) -> None:
        """Enable Current-data processing only when the displayed source is stable."""
        btnFrame = getattr(self, '_btnFrame', None)
        if btnFrame is not None:
            btnFrame.setCurrentDataProcessingEnabled(bool(enabled))
        if hasattr(self, 'dataFrame'):
            self.dataFrame.setProcessCurrentEnabled(bool(enabled))

    def setCurrentTimeLapseContext(self, context) -> None:
        btnFrame = getattr(self, '_btnFrame', None)
        if btnFrame is not None:
            btnFrame.setCurrentTimeLapseContext(context)

    def setReconstructionJobState(
        self, running: bool, *, progress=None, status: str = "", item_index=None,
        item_total=None, item_label=""
    ) -> None:
        btnFrame = getattr(self, '_btnFrame', None)
        if btnFrame is not None:
            btnFrame.setReconstructionJobState(
                running, progress=progress, status=status, item_index=item_index,
                item_total=item_total, item_label=item_label
            )
        if hasattr(self, 'dataFrame'):
            ready = bool(
                getattr(btnFrame, '_currentDataProcessingEnabled', True)
                if btnFrame is not None else True
            )
            self.dataFrame.setProcessCurrentEnabled(ready and not bool(running))
        if hasattr(self, 'multiDataFrame'):
            self.multiDataFrame.processBtn.setEnabled(not bool(running))

    def confirmReconstructionMemory(self, estimate, budget: int) -> bool:
        def human_bytes(value):
            value = float(value)
            for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
                if value < 1024 or unit == "TiB":
                    return f"{value:.1f} {unit}"
                value /= 1024

        shape = " × ".join(str(size) for size in estimate.output_shape)
        suggestions = ""
        if estimate.suggestions:
            suggestions = "\n\nTo reduce memory: " + "; ".join(
                estimate.suggestions
            ) + "."
        message = (
            f"The {estimate.description} is estimated to produce {shape} and "
            f"allocate {human_bytes(estimate.canvas_bytes)} for the canvas plus "
            f"{human_bytes(estimate.weight_bytes)} for weights "
            f"({human_bytes(estimate.required_bytes)} total).\n\n"
            f"The current safety budget is {human_bytes(budget)}. Continue "
            f"anyway?{suggestions}"
        )
        reply = QtWidgets.QMessageBox.question(
            self,
            "Large reconstruction",
            message,
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No,
        )
        return reply == QtWidgets.QMessageBox.Yes

    def setReconstructorChoices(
        self,
        choices: list[tuple[str, str]],
        current_id: str | None = None,
    ) -> None:
        """Fill the Parameters-dock picker with the registered reconstructors.

        ``choices`` is a list of ``(plugin_id, display_name)`` pairs. The
        plugin id is stored as the item's userData so user picks resolve back
        to the registry without name-collision risk. When ``current_id`` is
        provided and matches an entry, that entry is preselected.
        """
        combo = self._activeReconstructorCombo
        combo.blockSignals(True)
        combo.clear()
        for plugin_id, plugin_name in choices:
            combo.addItem(str(plugin_name or plugin_id or '—'), userData=plugin_id)
        if current_id is not None:
            for i in range(combo.count()):
                if combo.itemData(i) == current_id:
                    combo.setCurrentIndex(i)
                    break
        combo.blockSignals(False)
        self._updateParametersDockTitle()

    def setActiveReconstructorName(self, name: str) -> None:
        """Sync the Parameters-dock picker to the named reconstructor.

        If the name matches an existing combo entry, select it; otherwise
        insert a transient ``userData=None`` placeholder so a controller-
        driven name that isn't yet in the choice list still shows up. The
        dock title is also updated in both cases.
        """
        display = name.strip() if name else ''
        combo = self._activeReconstructorCombo
        combo.blockSignals(True)
        matched = False
        for i in range(combo.count()):
            if combo.itemText(i) == display:
                combo.setCurrentIndex(i)
                matched = True
                break
        if not matched and display:
            combo.addItem(display, userData=None)
            combo.setCurrentIndex(combo.count() - 1)
        combo.blockSignals(False)
        self._updateParametersDockTitle()

    def _updateParametersDockTitle(self) -> None:
        display = self._activeReconstructorCombo.currentText().strip()
        dock = self.docks.get('Parameters') if hasattr(self, 'docks') else None
        if dock is None:
            return
        title = f'Reconstructor — {display}' if display else 'Reconstructor'
        try:
            dock.setTitle(title)
        except Exception:
            pass

    def _on_active_reconstructor_combo_changed(self, index: int) -> None:
        """User picked a different reconstructor — relay the plugin id to
        the controller via ``sigActiveReconstructorChanged``."""
        combo = self._activeReconstructorCombo
        if index < 0 or index >= combo.count():
            return
        plugin_id = combo.itemData(index)
        if plugin_id is None:
            # Transient placeholder inserted by setActiveReconstructorName for
            # an unknown name — nothing actionable for the controller.
            self._updateParametersDockTitle()
            return
        self._updateParametersDockTitle()
        self.sigActiveReconstructorChanged.emit(str(plugin_id))

    def raiseCurrentDataDock(self):
        self._safeRaiseDock(self.currentDataDock)

    def raiseMultiDataDock(self):
        if hasattr(self, 'dataWorkspaceFrame'):
            self.dataWorkspaceFrame.selectMultiData()
        self._safeRaiseDock(self.dataWorkspaceDock)

    def raiseLoadedDataDock(self):
        if hasattr(self, 'dataWorkspaceFrame'):
            self.dataWorkspaceFrame.selectLoaded()
        self._safeRaiseDock(self.dataWorkspaceDock)

    def raiseSessionDock(self):
        if hasattr(self, 'dataWorkspaceFrame'):
            self.dataWorkspaceFrame.selectSession()
        self._safeRaiseDock(self.dataWorkspaceDock)

    def raiseProcessingQueueDock(self):
        if hasattr(self, 'dataWorkspaceFrame'):
            self.dataWorkspaceFrame.selectQueue()
        self._safeRaiseDock(self.dataWorkspaceDock)

    def getLayoutState(self) -> dict:
        """Return passive GUI layout state for persistence.

        Also serializes the list of runtime-loaded analysis tool ids so
        :meth:`setLayoutState` can recreate their docks before applying
        ``dockArea.restoreState`` — otherwise napari-side docks added at
        runtime would be silently dropped by ``missing='ignore'``.
        """
        # Snapshot just the tool ids whose docks currently exist.
        loaded_ids = self.runtimeAnalysisToolIdsLoaded()
        return {
            'dock_area': self.dockArea.saveState(),
            'runtime_analysis_tool_ids': loaded_ids,
        }

    def setLayoutState(self, state: dict) -> None:
        """Restore passive GUI layout state if it is compatible with this setup."""
        if not isinstance(state, dict):
            return

        # Recreate runtime-loaded docks BEFORE restoreState so the dock area
        # has the matching titles to restore positions for.
        for tool_id in state.get('runtime_analysis_tool_ids', []) or []:
            try:
                self.ensureRuntimeAnalysisWidget(tool_id)
            except Exception:
                self._logger.exception(
                    f'Failed to recreate runtime analysis tool {tool_id!r} during '
                    f'layout restore'
                )

        dockAreaState = state.get('dock_area')
        if dockAreaState is None:
            self._applyStartupHiddenDocks()
            self._syncDockVisibilityActions()
            return
        try:
            # Docks the saved layout does not mention (a tool opened from the
            # setup since) go where a fresh layout puts them.
            docktools.restoreLayout(self.dockArea, self.docks, dockAreaState,
                                    panel_placement.placementFor, 'Reconstruction')
            self._divideDefaultLayoutOnShow = False
        except Exception:
            # A corrupt or incompatible saved state should never block startup;
            # fall back to the default placement silently.
            pass
        self._applyStartupHiddenDocks()
        self._syncDockVisibilityActions()

    # --- View > Layouts ---------------------------------------------------------

    def setNamedLayouts(self, names) -> None:
        """Rebuild View > Layouts: save, the saved names, delete, default."""
        from imswitch.imcommon.view.guitools.named_layouts_menu import fillLayoutsMenu
        fillLayoutsMenu(
            self.layoutsMenu, names,
            onSave=self.sigSaveLayoutAs.emit, onSwitch=self.sigSwitchLayout.emit,
            onDelete=self.sigDeleteLayout.emit, onDefault=self.resetLayout,
            defaultToolTip='The panels as ImProcess starts with them for this setup (as Reset layout).')

    def askLayoutName(self, message=''):
        from imswitch.imcommon.view.guitools.named_layouts_menu import askLayoutName
        return askLayoutName(self, message)

    def askToReplaceLayout(self, name):
        from imswitch.imcommon.view.guitools.named_layouts_menu import askToReplaceLayout
        return askToReplaceLayout(self, name)

    def askLayoutToDelete(self, names):
        from imswitch.imcommon.view.guitools.named_layouts_menu import askLayoutToDelete
        return askLayoutToDelete(self, names)

    def showStatusLine(self, text, error=False) -> None:
        """A layout saved, deleted or refused: an error stays until the next message."""
        self.showStatusMessage(f'⚠ {text}' if error else text, 0 if error else 6000)

    def getNamedLayoutState(self) -> dict:
        """What a named layout keeps: the layout state (dock arrangement and
        the analysis tools opened at run time) and which panels are shown."""
        state = self.getLayoutState()
        # isDockShown: a tab behind another is Qt-hidden but shown
        state['shown'] = {title: bool(isDockShown(dock)) for title, dock in self.docks.items()}
        return state

    def setNamedLayoutState(self, state: dict) -> None:
        """Arrange the panels as a named layout has them: the tools it had
        open are opened, the docks arranged, and each panel it names shown or
        hidden as it was (a panel it does not name keeps its place)."""
        self.setLayoutState(state)
        for title, shown in dict((state or {}).get('shown') or {}).items():
            dock = self.docks.get(title)
            if dock is not None:
                setDockVisible(dock, bool(shown), raiseTab=False)
        self._syncDockVisibilityActions()

    def runtimeAnalysisToolIdsLoaded(self) -> list[str]:
        """Return ids of analysis tools loaded via the *runtime* path.

        Excludes config-driven panels (e.g. ``segmentationPanel: true`` in
        the setup JSON) so the persisted state stays in sync with each
        session's setup config — otherwise a panel that the user removed
        from their setup file would come back via persistence as if it
        were runtime-loaded.

        Defensive: a dock the user closed since loading at runtime drops
        out automatically (its title is no longer in ``self.docks``).
        """
        specs = self._runtimeAnalysisToolSpecs()
        return sorted(
            tool_id
            for tool_id in self._runtimeAnalysisToolIds
            if tool_id in specs and specs[tool_id].title in self.docks
        )

    def resetLayout(self) -> None:
        """Restore the default dock arrangement captured at construction."""
        default_state = getattr(self, '_defaultDockState', None)
        if default_state is None:
            return
        try:
            docktools.restoreLayout(self.dockArea, self.docks, default_state,
                                    panel_placement.placementFor, 'Reconstruction')
        except Exception:
            return
        self._divideDefaultLayout()
        default_visibility = getattr(self, '_defaultDockVisibility', {})
        for title, dock in self.docks.items():
            setDockVisible(dock, default_visibility.get(title, True), raiseTab=False)
        self._syncDockVisibilityActions()

    def _applyStartupHiddenDocks(self) -> None:
        """Keep config-hidden startup docks hidden after layout restore."""
        for title, visible in getattr(self, '_defaultDockVisibility', {}).items():
            if visible:
                continue
            dock = self.docks.get(title)
            if dock is not None:
                setDockVisible(dock, False)

    def _syncDockVisibilityActions(self) -> None:
        """Keep the View-menu checkboxes in sync with the current dock visibility."""
        actions = getattr(self, '_dockVisibilityActions', None)
        if not actions:
            return
        for title, action in actions.items():
            dock = self.docks.get(title)
            if dock is None:
                continue
            action.blockSignals(True)
            action.setChecked(isDockShown(dock))
            action.blockSignals(False)

    def _addDockVisibilityAction(
        self, title: str, dock: Dock, *, display_title: str | None = None
    ) -> None:
        actions = getattr(self, '_dockVisibilityActions', None)
        if actions is None or title in actions:
            return
        action = QtWidgets.QAction(display_title or title, self, checkable=True)
        action.setChecked(isDockShown(dock))
        action.toggled.connect(lambda checked, d=dock: setDockVisible(d, bool(checked)))
        view_menu = getattr(self, '_viewMenu', None)
        if view_menu is not None:
            view_menu.addAction(action)
        actions[title] = action

    def addNewData(self, reconObj, name):
        self.reconstructionWidget.addNewData(reconObj, name)

    def setSourceInspection(self, summary: str, severity: str = 'warning') -> None:
        """Show, in the Parameters dock, what is unusual about the loaded data.

        Shared by every reconstructor: the alternative was a per-plugin hook
        that exactly one plugin implemented, so for the default view the whole
        inspection -- an incomplete scan included -- was assembled and then
        discarded.
        """
        label = getattr(self, 'sourceInspectionLabel', None)
        if label is None:
            return
        if not summary:
            label.clear()
            label.hide()
            return
        colour = tokens.DANGER if severity == 'error' else tokens.WARN
        label.setStyleSheet(f'QLabel {{ color: {colour}; padding: 4px; }}')
        label.setText(summary)
        label.show()

    def setParameterWidget(self, widget):
        """Replace the legacy parameter tree with the active reconstructor UI."""
        old = self.parameterGrid.itemAtPosition(1, 0)
        if old is not None and old.widget() is not None:
            old.widget().setParent(None)
        self.parTree = widget
        self.parameterGrid.addWidget(widget, 1, 0)

        self.showPatBool = None
        self.bleachBool = None
        self.extension = None
        self.findPatBtn = None
        self.scanParWinBtn = None

        p = getattr(widget, "p", None)
        if p is None:
            return
        try:
            self.showPatBool = p.param('Show pattern')
            self.showPatBool.sigValueChanged.connect(
                lambda _, v: self.sigShowPatternChanged.emit(v)
            )
        except Exception:
            pass
        try:
            self.bleachBool = p.param('Bleaching correction')
        except Exception:
            pass
        try:
            self.extension = p.param('File extension')
        except Exception:
            pass
        try:
            self.findPatBtn = p.param('Pattern').param('Find pattern')
            self.findPatBtn.sigActivated.connect(self.sigFindPattern)
            p.param('Pattern').sigTreeStateChanged.connect(self.sigPatternParamsChanged)
        except Exception:
            pass
        try:
            self.scanParWinBtn = p.param('Scanning parameters')
            self.scanParWinBtn.sigActivated.connect(self.sigShowScanParamsClicked)
        except Exception:
            pass

    def getReconstructionParams(self):
        params = dict(self.parTree.get_values()) if hasattr(self.parTree, "get_values") else {}
        box = getattr(self, "seriesBox", None)
        if box is not None:
            # Empty while the box is hidden: a source that is not part of a
            # series reconstructs exactly as before.
            params.update(box.get_values())
        return params

    def setSeriesInfo(self, info, default: str = "this") -> None:
        """Offer this timepoint / all / a range for ``info``, or hide the box."""
        box = getattr(self, "seriesBox", None)
        if box is not None:
            box.set_series(info, default)

    def getMultiDatas(self):
        dataList = self.multiDataFrame.dataList
        for i in range(dataList.count()):
            yield dataList.item(i).data(1)

    def showScanParamsDialog(self, blocking=False):
        if blocking:
            result = self.scanParamsDialog.exec_()
            return result == QtWidgets.QDialog.Accepted
        else:
            self.scanParamsDialog.show()

    def showPickDatasetsDialog(self, blocking=False):
        if blocking:
            result = self.pickDatasetsDialog.exec_()
            return result == QtWidgets.QDialog.Accepted
        else:
            self.pickDatasetsDialog.show()

    def showFolderPreferencesDialog(self):
        """Raise the default-folders editor."""
        self.folderPreferencesDialog.show()
        self.folderPreferencesDialog.raise_()
        self.folderPreferencesDialog.activateWindow()

    def getPatternParams(self):
        if getattr(self, "findPatBtn", None) is None:
            return (0, 0, 1, 1)
        patternPars = self.parTree.p.param('Pattern')
        return (np.mod(patternPars.param('Row-offset').value(),
                       patternPars.param('Row-period').value()),
                np.mod(patternPars.param('Col-offset').value(),
                       patternPars.param('Col-period').value()),
                patternPars.param('Row-period').value(),
                patternPars.param('Col-period').value())

    def setPatternParams(self, rowOffset, colOffset, rowPeriod, colPeriod):
        if getattr(self, "findPatBtn", None) is None:
            return
        patternPars = self.parTree.p.param('Pattern')
        patternPars.param('Row-offset').setValue(rowOffset)
        patternPars.param('Col-offset').setValue(colOffset)
        patternPars.param('Row-period').setValue(rowPeriod)
        patternPars.param('Col-period').setValue(colPeriod)

    def getComputeDevice(self):
        if getattr(self, "parTree", None) is None:
            return "CPU"
        return self.parTree.p.param('CPU/GPU').value()

    def getPixelSizeNm(self):
        if getattr(self, "parTree", None) is None:
            return 1
        return self.parTree.p.param('Pixel size').value()

    def getFwhmNm(self):
        if getattr(self, "parTree", None) is None:
            return 1
        return self.parTree.p.param('Reconstruction options').param('PSF FWHM').value()

    def getBgModelling(self):
        if getattr(self, "parTree", None) is None:
            return "Constant"
        return self.parTree.p.param('Reconstruction options').param('BG modelling').value()

    def getBgGaussianSize(self):
        if getattr(self, "parTree", None) is None:
            return 1
        return self.parTree.p.param('Reconstruction options').param('BG modelling') \
            .param('BG Gaussian size').value()

    def closeEvent(self, event):
        self.sigClosing.emit()
        event.accept()

    def minimumSizeHint(self):
        """ Never demand more room than the screen has.

        This view is a page of MultiModuleWindow's tab widget, so its minimum
        is the application window's minimum too -- one module insisting on
        more height than the screen has opens *every* tab with its bottom edge
        below the screen, with no way to resize it back.
        """
        hint = super().minimumSizeHint()
        screen = self.screen() if hasattr(self, 'screen') else None
        if screen is None:
            screen = QtWidgets.QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            hint.setWidth(min(hint.width(),
                              int(available.width() * _MAX_MINIMUM_SCREEN_FRACTION)))
            hint.setHeight(min(hint.height(),
                               int(available.height() * _MAX_MINIMUM_SCREEN_FRACTION)))
        return hint

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, '_divideDefaultLayoutOnShow', False):
            # Once the window has its size (after this event is handled).
            QtCore.QTimer.singleShot(0, self._divideDefaultLayout)
        self.sigModuleVisibilityChanged.emit(True)

    def _divideDefaultLayout(self) -> None:
        """Size the default layout's columns and rows by their docks' stretch
        (``_dockSize``) for the size the window has now; on the next show
        when it is not shown yet."""
        if not self.isVisible():
            self._divideDefaultLayoutOnShow = True
            return
        self._divideDefaultLayoutOnShow = False
        docktools.divideByStretch(self.dockArea)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.sigModuleVisibilityChanged.emit(False)

    def dragEnterEvent(self, event):
        """Accept drag events containing file URLs."""
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()
    
    def dropEvent(self, event):
        """Process dropped files and emit sigFilesDropped signal."""
        from pathlib import Path
        from imswitch.improcess.model.dataset_sources import has_zarr_ancestor
        
        urls = event.mimeData().urls()
        paths = []
        rejected = []
        
        # Supported extensions
        supported_exts = {'.hdf5', '.hdf', '.h5', '.tiff', '.tif', '.zarr'}
        
        for url in urls:
            path = Path(url.toLocalFile())
            
            if not path.exists():
                continue
            
            # Check file extension
            if path.suffix.lower() in supported_exts or has_zarr_ancestor(path):
                paths.append(path)
            else:
                rejected.append(path.name)
        
        # Show rejection message if any files were rejected
        if rejected:
            self.statusBar().showMessage(
                f"Rejected unsupported files: {', '.join(rejected)} "
                f"(supported: HDF5, Zarr, TIFF)",
                5000
            )
        
        # Emit signal with accepted paths
        if paths:
            self.sigFilesDropped.emit(paths)
            event.acceptProposedAction()
        else:
            event.ignore()

class ReconParTree(ParameterTree):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Parameter tree for the reconstruction
        params = [
            {'name': 'Pixel size', 'type': 'float', 'value': 77, 'suffix': 'nm'},
            {'name': 'Reconstruction method', 'type': 'list',
             'value': 'Fast Gauss MoNaLISA',
             'values': ['Fast Gauss MoNaLISA', 'MoNaLISA'],
             'tip': (
                 'Fast Gauss MoNaLISA (default) uses the low-latency Gaussian '
                 'reassignment path that live reconstruction always uses. '
                 'MoNaLISA runs the full post-acquisition SignalExtractor path.'
             )},
            {'name': 'CPU/GPU', 'type': 'list', 'values': ['GPU', 'CPU']},
            {'name': 'Pattern', 'type': 'group', 'children': [
                {'name': 'Row-offset', 'type': 'float', 'value': 9.89, 'limits': (0, 9999)},
                {'name': 'Col-offset', 'type': 'float', 'value': 10.4, 'limits': (0, 9999)},
                {'name': 'Row-period', 'type': 'float', 'value': 11.05, 'limits': (0, 9999)},
                {'name': 'Col-period', 'type': 'float', 'value': 11.05, 'limits': (0, 9999)},
                {'name': 'Find pattern', 'type': 'action'}]},
            {'name': 'Reconstruction options', 'type': 'group', 'children': [
                {'name': 'PSF FWHM', 'type': 'float', 'value': 220, 'limits': (0, 9999),
                 'suffix': 'nm'},
                {'name': 'BG modelling', 'type': 'list',
                 'values': ['Constant', 'Gaussian', 'No background'], 'children': [
                    {'name': 'BG Gaussian size', 'type': 'float', 'value': 500, 'suffix': 'nm'}]}]},
            {'name': 'Scanning parameters', 'type': 'action'},
            {'name': 'Show pattern', 'type': 'bool'},
            {'name': 'Bleaching correction', 'type': 'bool'},
            {'name': 'Auto-detect scan orientation', 'type': 'bool', 'value': True,
             'tip': (
                 'Override the scan-params dialog by picking the fast/slow axis '
                 'and pos/neg direction that minimize total variation of the '
                 'reconstructed image.'
             )},
            {'name': 'File extension', 'type': 'list', 'values': ['hdf5', 'zarr']},
        ]

        self.p = Parameter.create(name='params', type='group', children=params)
        self.setParameters(self.p, showTop=False)
        self._writable = True

    def get_values(self) -> dict:
        """Return MoNaLISA reconstruction parameters from the legacy tree."""
        pattern_pars = self.p.param('Pattern')
        recon_opts = self.p.param('Reconstruction options')
        bg_modelling = recon_opts.param('BG modelling')

        return {
            'pixel_size_nm': self.p.param('Pixel size').value(),
            'reconstruction_method': self.p.param('Reconstruction method').value(),
            'device': self.p.param('CPU/GPU').value(),
            'row_offset': pattern_pars.param('Row-offset').value(),
            'col_offset': pattern_pars.param('Col-offset').value(),
            'row_period': pattern_pars.param('Row-period').value(),
            'col_period': pattern_pars.param('Col-period').value(),
            'psf_fwhm_nm': recon_opts.param('PSF FWHM').value(),
            'bg_modelling': bg_modelling.value(),
            'bg_gaussian_size_nm': bg_modelling.param('BG Gaussian size').value(),
            'bleaching_correction': self.p.param('Bleaching correction').value(),
            'auto_scan_orientation': self.p.param('Auto-detect scan orientation').value(),
        }


class _ElidedMethodLabel(QtWidgets.QLabel):
    """Read-only reconstruction name; give way to the action controls."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fullText = '—'
        self.setMinimumWidth(0)
        self.setMaximumWidth(180)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed
        )
        self.setForegroundRole(QtGui.QPalette.Mid)
        self.setMethod('—')

    def setMethod(self, name: str) -> None:
        self._fullText = str(name or '—')
        self.setToolTip(
            f'Selected reconstruction: {self._fullText}\n'
            'Change the method in the Parameters dock.'
        )
        self.updateGeometry()
        self._refreshText()

    def sizeHint(self):
        hint = super().sizeHint()
        # Layout width follows the actual method, not the shortened text
        # currently displayed after a previous narrow resize.
        text_width = self.fontMetrics().horizontalAdvance(self._fullText) + 8
        hint.setWidth(min(self.maximumWidth(), text_width))
        return hint

    def _refreshText(self) -> None:
        available = max(0, self.contentsRect().width())
        self.setText(self.fontMetrics().elidedText(
            self._fullText, QtCore.Qt.ElideRight, available
        ))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refreshText()


class BtnFrame(QtWidgets.QFrame):
    """Compact contextual action/progress footer for the DATA workspace."""

    sigReconstuctCurrent = QtCore.Signal()
    sigCancelReconstruction = QtCore.Signal()
    sigReconstructMultiConsolidated = QtCore.Signal()
    sigReconstructMultiIndividual = QtCore.Signal()
    sigQuickLoadData = QtCore.Signal()
    sigUpdate = QtCore.Signal()  # retained for compatibility; MoNaLISA owns its Update UI
    sigProcessSelectedRequested = QtCore.Signal(str, str)  # context, next/end
    sigAddSelectedToMultiDataRequested = QtCore.Signal(str)
    sigAutoProcessingChanged = QtCore.Signal(bool)
    sigProcessWhileAcquiringChanged = QtCore.Signal(bool)
    sigQueuePauseResumeRequested = QtCore.Signal()
    sigQueueSkipCurrentRequested = QtCore.Signal()
    sigQueueRemoveSelectedRequested = QtCore.Signal()
    sigQueueMoveSelectedRequested = QtCore.Signal(int)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._reconstructionRunning = False
        self._currentDataProcessingEnabled = True
        self._context = 'loaded'
        self._selectionCounts = {'loaded': 0, 'session': 0}
        self._sessionSelectionAvailability = (True, True)
        self._timeLapseSelections = {'loaded': None, 'session': None}
        self._currentTimeLapseContext = None
        self._timepointScopeMode = 'all'
        self._timepointScopeRange = None
        self._multiDataCount = 0
        self._batchProcessingAvailable = True
        self._featureReconstructCurrent = True
        self._featureReconstructMulti = True
        self._queueSnapshot = {}
        self._queueProgress = {}
        self._queueSelectionState = (False, False, False)
        self._autoProcessingAvailable = False
        self._sessionActive = False
        self._processWhileAcquiring = False
        self._autoProcessingTooltip = ''
        self._streamingCapable = False
        self._streamingReason = 'No streaming reconstructor selected.'
        self._directItemIndex = None
        self._directItemTotal = None
        self._directItemLabel = ''

        # Selection in Loaded/Session is the reconstruction scope. Keep the
        # historical direct-current signal for compatibility, but do not expose
        # a competing Current-vs-selected action in the DATA footer.
        self.reconCurrBtn = BetterPushButton('Reconstruct current', icon=improcessIcon('reconstruct'))
        self.reconCurrBtn.clicked.connect(self.sigReconstuctCurrent)
        self.quickLoadDataBtn = BetterPushButton('Quick load data', icon=improcessIcon('quick-load-data'))
        self.quickLoadDataBtn.clicked.connect(self.sigQuickLoadData)
        self.quickLoadDataBtn.hide()

        self.scopeLabel = QtWidgets.QLabel('Scope:')
        self.scopeCombo = QtWidgets.QComboBox()
        self.scopeCombo.addItem('All T', 'all')
        self.scopeCombo.addItem('Current T', 'current')
        self.scopeCombo.addItem('Range…', 'range')
        self.scopeCombo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        self.scopeCombo.setToolTip('Choose which timepoints of the selected logical lapse to reconstruct')
        self.scopeCombo.currentIndexChanged.connect(self._timepointScopeChanged)

        # A normal push button avoids the split QToolButton's taller size hint
        # and keeps the primary action row visually consistent. "Process next"
        # remains available from the Session dataset context menu.
        self.processSelectedBtn = BetterPushButton('Reconstruct', icon=improcessIcon('reconstruct'))
        self.processSelectedBtn.clicked.connect(
            lambda: self.sigProcessSelectedRequested.emit(self._context, 'end')
        )

        self.addToMultiDataBtn = BetterPushButton('+ Multi-data')
        self.addToMultiDataBtn.setToolTip('Add selected datasets to Multi-data')
        self.addToMultiDataBtn.clicked.connect(
            lambda: self.sigAddSelectedToMultiDataRequested.emit(self._context)
        )
        self.selectedReconstructionLabel = _ElidedMethodLabel()
        self.autoProcessCheck = QtWidgets.QCheckBox('Auto')
        self.autoProcessCheck.toggled.connect(self._autoProcessingToggled)
        self.processWhileAcquiringCheck = QtWidgets.QCheckBox('Live')
        self.processWhileAcquiringCheck.setToolTip(
            'Reconstruct committed frames during acquisition when the source '
            'and reconstructor support it; otherwise wait until completion.'
        )
        self.processWhileAcquiringCheck.toggled.connect(
            self.sigProcessWhileAcquiringChanged
        )

        # A push button like the ones around it (same height, centred label);
        # with its menu set, a click opens the menu.
        self.reconMultiBtn = BetterPushButton('Reconstruct multidata')
        self.reconMultiBtn.setIcon(improcessIcon('reconstruct-batch'))
        # Explicit menu (rather than actions added to the button) so a disabled
        # 'Consolidate' entry can explain itself through its tooltip.
        self.reconMultiMenu = QtWidgets.QMenu(self.reconMultiBtn)
        self.reconMultiMenu.setToolTipsVisible(True)
        self.reconMultiConsolidated = self.reconMultiMenu.addAction(
            'Consolidate into a single reconstruction'
        )
        self.reconMultiConsolidated.triggered.connect(self.sigReconstructMultiConsolidated)
        self.reconMultiIndividual = self.reconMultiMenu.addAction(
            'Reconstruct data items individually'
        )
        self.reconMultiIndividual.triggered.connect(self.sigReconstructMultiIndividual)
        self.reconMultiBtn.setMenu(self.reconMultiMenu)
        # With its menu taken away (one entry left) the button does that entry.
        self.reconMultiBtn.clicked.connect(self._onMultiClicked)

        self.queuePauseResumeBtn = BetterPushButton('Pause')
        self.queuePauseResumeBtn.clicked.connect(self.sigQueuePauseResumeRequested)
        self.queueRemoveBtn = BetterPushButton('Remove')
        self.queueRemoveBtn.setToolTip('Remove selected waiting job(s)')
        self.queueRemoveBtn.clicked.connect(self.sigQueueRemoveSelectedRequested)
        self.queueMoveUpBtn = QtWidgets.QToolButton()
        self.queueMoveUpBtn.setText('↑')
        self.queueMoveUpBtn.setToolTip('Move selected waiting job(s) earlier')
        self.queueMoveUpBtn.clicked.connect(
            lambda: self.sigQueueMoveSelectedRequested.emit(-1)
        )
        self.queueMoveDownBtn = QtWidgets.QToolButton()
        self.queueMoveDownBtn.setText('↓')
        self.queueMoveDownBtn.setToolTip('Move selected waiting job(s) later')
        self.queueMoveDownBtn.clicked.connect(
            lambda: self.sigQueueMoveSelectedRequested.emit(1)
        )

        self.cancelReconstructionBtn = BetterPushButton('Cancel', icon=instrumentIcon('cancel'))
        self.cancelReconstructionBtn.clicked.connect(self._cancelCurrentWork)

        self.progressPrefix = QtWidgets.QLabel()
        self.progressPrefix.setMinimumWidth(0)
        self.progressPrefix.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred
        )
        self.reconstructionProgress = QtWidgets.QProgressBar()
        self.reconstructionProgress.setRange(0, 1000)
        self.reconstructionProgress.setTextVisible(False)
        self.reconstructionProgress.setMinimumWidth(70)
        self.reconstructionProgress.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
        )
        self.progressPercentLabel = QtWidgets.QLabel('')
        self.progressPercentLabel.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        self.reconstructionStatus = QtWidgets.QLabel()
        self.reconstructionStatus.setMinimumWidth(0)
        self.reconstructionStatus.setSizePolicy(
            QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred
        )

        self.actionRow = QtWidgets.QWidget()
        action_layout = QtWidgets.QHBoxLayout(self.actionRow)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(4)
        for widget in (
            self.reconCurrBtn, self.scopeLabel, self.scopeCombo,
            self.processSelectedBtn, self.addToMultiDataBtn,
            self.reconMultiBtn, self.queuePauseResumeBtn, self.queueRemoveBtn,
            self.queueMoveUpBtn, self.queueMoveDownBtn,
        ):
            action_layout.addWidget(widget)
        # One row in Session: Reconstruct / + Multi-data / method ... Auto / Live.
        # The method label elides first if the Data dock becomes narrow.
        action_layout.addWidget(self.selectedReconstructionLabel)
        action_layout.addStretch(1)
        action_layout.addWidget(self.autoProcessCheck)
        action_layout.addWidget(self.processWhileAcquiringCheck)

        self.progressRow = QtWidgets.QWidget()
        progress_layout = QtWidgets.QHBoxLayout(self.progressRow)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(4)
        progress_layout.addWidget(self.progressPrefix, 2)
        progress_layout.addWidget(self.reconstructionProgress, 3)
        progress_layout.addWidget(self.progressPercentLabel)
        progress_layout.addWidget(self.reconstructionStatus, 2)
        progress_layout.addWidget(self.cancelReconstructionBtn)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(3)
        layout.addWidget(self.actionRow)
        layout.addWidget(self.progressRow)
        self.progressRow.hide()

        self.setContext('loaded')

    def setContext(self, context: str) -> None:
        context = str(context or 'loaded')
        if context not in {'loaded', 'session', 'queue', 'multidata'}:
            context = 'loaded'
        self._context = context
        # Scope is an operator preference, not a property of the selected data.
        # Keep it when reconstruction or workspace navigation changes selection.
        self._syncContextVisibility()
        self._syncProcessingEnabled()
        if not self._reconstructionRunning:
            self._showQueueStatus()

    def setTimeLapseSelection(self, context: str, descriptor) -> None:
        context = str(context or '')
        if context not in self._timeLapseSelections:
            return
        normalized = None
        if isinstance(descriptor, dict) and descriptor.get('identity'):
            total = int(descriptor.get('total') or 0)
            if total > 0:
                normalized = {
                    'identity': tuple(descriptor.get('identity')),
                    'total': total,
                }
        self._timeLapseSelections[context] = normalized
        # Replacing a selected dataset must not reset All / Current T / Range.
        # The effective range is bounded by the selected lapse below.
        self._syncScopeVisibility()
        self._syncProcessingEnabled()

    def setCurrentTimeLapseContext(self, context) -> None:
        normalized = None
        if isinstance(context, dict) and context.get('identity'):
            normalized = {
                'identity': tuple(context.get('identity')),
                'position': int(context.get('position') or 0),
                'total': int(context.get('total') or 0),
                'ready': bool(context.get('ready', False)),
            }
        self._currentTimeLapseContext = normalized
        self._syncScopeVisibility()
        self._syncProcessingEnabled()

    def selectedTimepointScope(self):
        descriptor = self._timeLapseSelections.get(self._context)
        if descriptor is None:
            return TimepointScope.all()
        if self._timepointScopeMode == 'current':
            if not self._currentScopeAvailable():
                return None
            return TimepointScope.single(self._currentTimeLapseContext['position'])
        if self._timepointScopeMode == 'range' and self._timepointScopeRange is not None:
            total = int(descriptor['total'])
            first, last = self._timepointScopeRange
            # Remember the requested range but bound it for smaller lapses.
            # An out-of-range request should never submit an invalid queue job.
            return TimepointScope.range(
                min(first, total - 1), min(last, total - 1)
            )
        return TimepointScope.all()

    def _currentScopeAvailable(self) -> bool:
        descriptor = self._timeLapseSelections.get(self._context)
        current = self._currentTimeLapseContext
        return bool(
            descriptor is not None
            and current is not None
            and current.get('ready')
            and tuple(descriptor.get('identity') or ()) == tuple(current.get('identity') or ())
            and 0 <= int(current.get('position', -1)) < int(descriptor.get('total') or 0)
        )

    def _setCurrentScopeItemEnabled(self, enabled: bool) -> None:
        model = self.scopeCombo.model()
        item = model.item(1) if hasattr(model, 'item') else None
        if item is not None:
            item.setEnabled(bool(enabled))

    def _resetTimepointScope(self) -> None:
        self._timepointScopeMode = 'all'
        self._timepointScopeRange = None
        with QtCore.QSignalBlocker(self.scopeCombo):
            self.scopeCombo.setItemText(2, 'Range…')
            self.scopeCombo.setCurrentIndex(0)

    def _syncScopeVisibility(self) -> None:
        descriptor = self._timeLapseSelections.get(self._context)
        visible = bool(self._context in {'loaded', 'session'} and descriptor is not None)
        self.scopeLabel.setVisible(visible)
        self.scopeCombo.setVisible(visible)
        self._setCurrentScopeItemEnabled(self._currentScopeAvailable())
        if self._timepointScopeRange is not None and descriptor is not None:
            total = int(descriptor['total'])
            first, last = self._timepointScopeRange
            bounded = TimepointScope.range(min(first, total - 1), min(last, total - 1))
            self.scopeCombo.setItemText(2, f'Range {bounded.label(total)}')
        elif self._timepointScopeRange is None:
            self.scopeCombo.setItemText(2, 'Range…')
        if visible:
            self.scopeCombo.setToolTip(
                f"Reconstruct timepoints from this {int(descriptor['total'])}-point logical lapse"
            )

    def _timepointScopeChanged(self, index: int) -> None:
        mode = str(self.scopeCombo.itemData(int(index)) or 'all')
        if mode == 'current' and not self._currentScopeAvailable():
            self._resetTimepointScope()
            self._syncProcessingEnabled()
            return
        if mode == 'range':
            selected = self._chooseTimepointRange()
            if selected is None:
                # Cancel returns to the previously committed mode.
                target = {'all': 0, 'current': 1, 'range': 2}.get(self._timepointScopeMode, 0)
                with QtCore.QSignalBlocker(self.scopeCombo):
                    self.scopeCombo.setCurrentIndex(target)
                return
            self._timepointScopeRange = selected
            self._timepointScopeMode = 'range'
            total = int((self._timeLapseSelections.get(self._context) or {}).get('total') or 0)
            self.scopeCombo.setItemText(
                2, f"Range {TimepointScope.range(*selected).label(total)}"
            )
        else:
            self._timepointScopeMode = mode
            self._timepointScopeRange = None
        self._syncProcessingEnabled()

    def _chooseTimepointRange(self):
        descriptor = self._timeLapseSelections.get(self._context)
        total = int((descriptor or {}).get('total') or 0)
        if total <= 0:
            return None
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Timepoint range')
        form = QtWidgets.QFormLayout(dialog)
        first = QtWidgets.QSpinBox()
        last = QtWidgets.QSpinBox()
        first.setRange(1, total)
        last.setRange(1, total)
        if self._timepointScopeRange is not None:
            first.setValue(min(total, self._timepointScopeRange[0] + 1))
            last.setValue(min(total, self._timepointScopeRange[1] + 1))
        else:
            first.setValue(1)
            last.setValue(total)
        form.addRow('From:', first)
        form.addRow('To:', last)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QtWidgets.QDialog.Accepted:
            return None
        start = int(first.value()) - 1
        stop = int(last.value()) - 1
        if stop < start:
            start, stop = stop, start
        return start, stop

    def setSelectionCount(self, context: str, count: int) -> None:
        context = str(context or '')
        if context in self._selectionCounts:
            self._selectionCounts[context] = max(0, int(count or 0))
        self._syncProcessingEnabled()

    def setSessionSelectionAvailability(self, reconstruct: bool, multidata: bool) -> None:
        self._sessionSelectionAvailability = (bool(reconstruct), bool(multidata))
        self._syncProcessingEnabled()

    def setMultiDataCount(self, count: int) -> None:
        self._multiDataCount = max(0, int(count or 0))
        self._syncProcessingEnabled()

    def setBatchProcessingAvailable(self, available: bool) -> None:
        self._batchProcessingAvailable = bool(available)
        self._syncProcessingEnabled()

    def setActionAvailability(
        self, *, reconstruct_current: bool, update_reconstruction: bool,
        reconstruct_multidata: bool
    ) -> None:
        self._featureReconstructCurrent = bool(reconstruct_current)
        self._featureReconstructMulti = bool(reconstruct_multidata)
        self._syncContextVisibility()
        self._syncProcessingEnabled()

    def setUpdateEnabled(self, enabled: bool, tooltip: str = '') -> None:
        # Compatibility shim: Update reconstruction now lives in the unified
        # MoNaLISA Scanning controls where its availability can be exact.
        return

    def _autoProcessingToggled(self, checked: bool) -> None:
        self.sigAutoProcessingChanged.emit(bool(checked))
        self._syncContextVisibility()

    def setSessionActive(self, active: bool) -> None:
        self._sessionActive = bool(active)
        self._syncProcessingEnabled()

    def setAutoProcessingAvailable(self, available: bool, tooltip: str = '') -> None:
        self._autoProcessingAvailable = bool(available)
        self._autoProcessingTooltip = str(tooltip or '')
        self.autoProcessCheck.setToolTip(self._autoProcessingTooltip)
        self._syncContextVisibility()
        # Availability changes when Watching is toggled, independently of
        # dataset selection. Do not wait for a selection change to enable Auto.
        self._syncProcessingEnabled()

    def setSessionStreamingCapability(self, label: str, supported: bool, reason: str) -> None:
        """Show the active Parameters selection without introducing a selector."""
        self.selectedReconstructionLabel.setMethod(str(label or '—'))
        self._streamingCapable = bool(supported)
        self._streamingReason = str(reason or (
            'The selected reconstruction supports acquisition-time streaming.'
            if supported else 'This reconstruction has no streaming implementation.'
        ))
        self.processWhileAcquiringCheck.setToolTip(self._streamingReason)
        self._syncProcessingEnabled()

    def setQueueSelectionState(self, has_selection: bool, can_up: bool, can_down: bool) -> None:
        self._queueSelectionState = (bool(has_selection), bool(can_up), bool(can_down))
        self._syncProcessingEnabled()

    def _syncContextVisibility(self) -> None:
        data_context = self._context in {'loaded', 'session'}
        queue_context = self._context == 'queue'
        multi_context = self._context == 'multidata'
        # Current data is inspection state; reconstruction is selection-driven.
        self.reconCurrBtn.setVisible(False)
        self.processSelectedBtn.setVisible(data_context)
        self.addToMultiDataBtn.setVisible(data_context)
        self.autoProcessCheck.setVisible(
            self._context == 'session' and self._autoProcessingAvailable
        )
        self.selectedReconstructionLabel.setVisible(self._context == 'session')
        self.processWhileAcquiringCheck.setVisible(
            self._context == 'session' and self._autoProcessingAvailable
            and self.autoProcessCheck.isChecked()
        )
        self.reconMultiBtn.setVisible(multi_context and self._featureReconstructMulti)
        for widget in (
            self.queuePauseResumeBtn, self.queueRemoveBtn,
            self.queueMoveUpBtn, self.queueMoveDownBtn,
        ):
            widget.setVisible(queue_context)
        self._syncScopeVisibility()

    def _syncProcessingEnabled(self) -> None:
        count = self._selectionCounts.get(self._context, 0)
        snapshot = self._queueSnapshot or {}
        queue_current = snapshot.get('current')
        waiting_count = int(snapshot.get('waiting_count', len(snapshot.get('waiting', ()) or ())) or 0)
        queue_blocking = queue_current is not None or (
            waiting_count > 0 and not bool(snapshot.get('paused', False))
        )
        direct_available = not self._reconstructionRunning and not queue_blocking

        self.reconCurrBtn.setEnabled(
            bool(self._currentDataProcessingEnabled and direct_available)
        )
        self.processSelectedBtn.setText(
            'Reconstruct' if count <= 1 else f'Reconstruct ({count})'
        )
        scope_valid = not (
            self._timepointScopeMode == 'current'
            and self._timeLapseSelections.get(self._context) is not None
            and not self._currentScopeAvailable()
        )
        can_process, can_add = (self._sessionSelectionAvailability
                                if self._context == 'session' else (True, True))
        self.processSelectedBtn.setEnabled(
            bool(
                self._batchProcessingAvailable and count > 0 and can_process
                and not self._reconstructionRunning and scope_valid
            )
        )
        self.addToMultiDataBtn.setEnabled(bool(count > 0 and can_add))
        self.autoProcessCheck.setEnabled(bool(self._autoProcessingAvailable and self._sessionActive))
        self.processWhileAcquiringCheck.setEnabled(bool(
            self._autoProcessingAvailable and self._sessionActive
            and self.autoProcessCheck.isChecked() and self._streamingCapable
        ))
        self.reconMultiBtn.setEnabled(bool(direct_available and self._multiDataCount > 0))

        paused = bool(snapshot.get('paused', False))
        current = snapshot.get('current')
        waiting = list(snapshot.get('waiting', ()) or ())
        waiting_count = int(snapshot.get('waiting_count', len(waiting)) or 0)
        self.queuePauseResumeBtn.setText('Resume' if paused else 'Pause')
        self.queuePauseResumeBtn.setEnabled(bool(current or waiting_count or paused))
        has_selection, can_up, can_down = self._queueSelectionState
        self.queueRemoveBtn.setEnabled(has_selection)
        self.queueMoveUpBtn.setEnabled(can_up)
        self.queueMoveDownBtn.setEnabled(can_down)

    def setCurrentDataProcessingEnabled(self, enabled: bool) -> None:
        self._currentDataProcessingEnabled = bool(enabled)
        self._syncProcessingEnabled()

    def setProcessingQueue(self, snapshot: dict | None) -> None:
        snapshot = dict(snapshot or {})
        self._queueSnapshot = snapshot
        self._queueProgress = dict(snapshot.get('current_progress') or self._queueProgress or {})
        auto_enabled = bool(snapshot.get('auto_enabled', False))
        self.autoProcessCheck.blockSignals(True)
        self.autoProcessCheck.setChecked(auto_enabled)
        self.autoProcessCheck.blockSignals(False)
        self.processWhileAcquiringCheck.blockSignals(True)
        self.processWhileAcquiringCheck.setChecked(bool(
            snapshot.get('process_while_acquiring', False)
        ))
        self.processWhileAcquiringCheck.blockSignals(False)
        self._syncContextVisibility()
        # Queue snapshots update the Auto/Live checkbox values while signals
        # are blocked. Re-evaluate their enabled states now, rather than
        # waiting for the first reconstruction or another unrelated UI event.
        self._syncProcessingEnabled()
        if not self._reconstructionRunning:
            self._showQueueStatus()

    def setQueueProgress(self, state: dict | None) -> None:
        state = dict(state or {})
        self._queueProgress = dict(state.get('current_progress') or {})
        current = state.get('current')
        if current is not None:
            snapshot = dict(self._queueSnapshot or {})
            snapshot['current'] = current
            self._queueSnapshot = snapshot
        if not self._reconstructionRunning:
            self._showQueueStatus()

    @staticmethod
    def _job_prefix(job) -> str:
        if job is None:
            return ''
        label = str(getattr(job, 'label', '') or 'Data')
        total_timepoints = getattr(job, 'timepoint_total', None)
        if total_timepoints:
            try:
                scope = getattr(job, 'timepoint_scope', TimepointScope.all())
                label = f"{label} · {scope.label(total_timepoints)}"
            except Exception:
                pass
        index = max(1, int(getattr(job, 'batch_index', 1) or 1))
        total = max(1, int(getattr(job, 'batch_total', 1) or 1))
        if total > 1:
            return f'Item {index} / {total} · {label}'
        return label

    def _showProgressLine(
        self, *, prefix: str = '', fraction=None, status: str = '', cancellable=False,
        indeterminate=False, status_tooltip: str = ''
    ) -> None:
        prefix = str(prefix or '')
        status = str(status or '')
        self.progressPrefix.setText(prefix)
        self.progressPrefix.setToolTip(prefix)
        self.reconstructionStatus.setText(status)
        self.reconstructionStatus.setToolTip(str(status_tooltip or status))
        if indeterminate:
            self.reconstructionProgress.setRange(0, 0)
            self.progressPercentLabel.setText('')
            self.reconstructionProgress.show()
        elif fraction is not None:
            value = max(0.0, min(1.0, float(fraction)))
            self.reconstructionProgress.setRange(0, 1000)
            self.reconstructionProgress.setValue(int(round(value * 1000)))
            self.progressPercentLabel.setText(f'{int(round(value * 100))}%')
            self.reconstructionProgress.show()
        else:
            self.reconstructionProgress.hide()
            self.progressPercentLabel.setText('')
        self.cancelReconstructionBtn.setVisible(bool(cancellable))
        self.progressRow.setVisible(bool(prefix or status or fraction is not None or indeterminate))

    def _showQueueStatus(self) -> None:
        snapshot = self._queueSnapshot or {}
        current = snapshot.get('current')
        waiting = list(snapshot.get('waiting', ()) or ())
        waiting_count = int(snapshot.get('waiting_count', len(waiting)) or 0)
        paused = bool(snapshot.get('paused', False))
        if current is not None:
            progress = dict(self._queueProgress or snapshot.get('current_progress') or {})
            fraction = progress.get('fraction')
            status = str(progress.get('status') or 'Reconstructing')
            self._showProgressLine(
                prefix=self._job_prefix(current),
                fraction=fraction,
                status=status,
                cancellable=True,
                indeterminate=(fraction is None),
            )
        else:
            terminal = dict(snapshot.get('last_terminal_status') or {})
            if terminal.get('kind') == 'error':
                self._showProgressLine(
                    prefix=str(terminal.get('label') or ''),
                    status=str(terminal.get('status') or 'Reconstruction failed.'),
                    status_tooltip=str(terminal.get('detail') or ''),
                )
            elif waiting_count or snapshot.get('pending_arrivals'):
                pending_count = len(snapshot.get('pending_arrivals') or ())
                prefix = f'{waiting_count} waiting' if waiting_count else ''
                if pending_count:
                    prefix = ' · '.join(filter(None, (prefix, f'{pending_count} awaiting source')))
                self._showProgressLine(
                    prefix=prefix,
                    status='Paused' if paused else '',
                )
            elif paused:
                self._showProgressLine(prefix='Queue paused')
            else:
                self.progressRow.hide()

    def _onMultiClicked(self) -> None:
        if self.reconMultiBtn.menu() is None:
            self.sigReconstructMultiIndividual.emit()

    def setSingleMultiAction(self, single_action: bool) -> None:
        """Use a direct action when consolidation is unavailable by design."""
        if single_action:
            self.reconMultiBtn.setMenu(None)
            self.reconMultiBtn.setToolTip(self.reconMultiIndividual.text())
        else:
            self.reconMultiBtn.setMenu(self.reconMultiMenu)
            self.reconMultiBtn.setToolTip('')

    def setReconstructionJobState(
        self, running: bool, *, progress=None, status: str = '', item_index=None,
        item_total=None, item_label=''
    ) -> None:
        running = bool(running)
        self._reconstructionRunning = running
        if item_index is not None:
            self._directItemIndex = int(item_index)
        if item_total is not None:
            self._directItemTotal = int(item_total)
        if item_label:
            self._directItemLabel = str(item_label)
        self._syncProcessingEnabled()
        if running or progress is not None:
            total = max(1, int(self._directItemTotal or 1))
            index = max(1, min(total, int(self._directItemIndex or 1)))
            label = str(self._directItemLabel or '')
            prefix = f'Item {index} / {total} · {label}' if total > 1 else label
            self._showProgressLine(
                prefix=prefix,
                fraction=progress,
                status=str(status or ''),
                cancellable=running,
                indeterminate=(running and progress is None),
            )
        elif status:
            self._showProgressLine(prefix='', status=str(status))
        else:
            self._showQueueStatus()

    def _cancelCurrentWork(self) -> None:
        if self._reconstructionRunning:
            self.sigCancelReconstruction.emit()
            return
        if (self._queueSnapshot or {}).get('current') is not None:
            self.sigQueueSkipCurrentRequested.emit()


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
