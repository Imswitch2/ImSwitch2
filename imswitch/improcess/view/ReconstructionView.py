import warnings

import numpy as np
from qtpy import QtCore, QtWidgets

from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view.guitools import naparitools
from imswitch.imcommon.view.guitools.napari_3d_controls import Napari3DControls
from imswitch.imcommon.view.guitools.napari_camera import Viewer3D, is_3d
from imswitch.improcess.model.content_summary import describe_result
from imswitch.improcess.model.contrast import safe_display_levels
from imswitch.improcess.model.lazy_array import is_dask_array
from . import guitools
from .ContentDelegate import ARRIVAL_ROLE, FOLDED_TEXT_ROLE, ContentDelegate
from .NapariStormDisplay import NapariStormDisplay
from .gallery_view import GalleryView, is_gallery_layer


def _spec_kind(spec) -> str:
    return str(getattr(spec, "kind", "image") or "image")


def _spec_role(spec) -> str:
    return str(getattr(spec, "role", "primary") or "primary")


def _spec_component(spec) -> str:
    component = getattr(spec, "component", None)
    if component:
        return str(component)
    metadata = getattr(spec, "metadata", None) or {}
    if metadata.get("component"):
        return str(metadata["component"])
    return str(getattr(spec, "name", "layer"))


#: Keys carrying spatial provenance, written onto every rendered layer.
IDENTITY_KEYS = (
    "result_uid",
    "dataset_uid",
    "coordinate_space_uid",
    "identity_kind",
    "lineage",
    "plane_axes",
    "view_mode",
    "axes",
)


def _applyIdentityMetadata(layer, identity, *, overrides=None) -> None:
    """Write spatial provenance onto a layer, or clear it when unknown.

    Cleared rather than left stale when ``identity`` is None: metadata from a
    previously displayed result would otherwise claim this image is something
    it is not, which is worse than having no provenance at all.
    """
    if layer is None:
        return
    if not identity:
        for key in IDENTITY_KEYS:
            layer.metadata.pop(key, None)
        return
    for key in IDENTITY_KEYS:
        if key in identity:
            layer.metadata[key] = identity[key]
    for key, value in (overrides or {}).items():
        if value is not None:
            layer.metadata[key] = value


def _viewer3dOf(view):
    """The view's 3D controller, or None for a view built bare (tests, a
    half-built shell). Read from ``__dict__``: ``getattr`` on a QObject whose
    ``__init__`` never ran raises RuntimeError."""
    return getattr(view, "__dict__", {}).get("viewer3d")


def _refresh3d(view) -> None:
    """In 3D: the spatial z, y, x on screen, whatever order the data is in."""
    viewer3d = _viewer3dOf(view)
    if viewer3d is not None:
        viewer3d.refresh()


def _pauseGallery(view) -> None:
    """Take the slice gallery down while the layers are rebuilt.

    Module functions reading ``__dict__``, not methods: the render methods
    are also driven on lightweight stand-ins that have no gallery.
    """
    gallery = getattr(view, "__dict__", {}).get("gallery")
    if gallery is not None:
        gallery.pause()


def _resumeGallery(view) -> None:
    """Draw the slice gallery again on the layers just rendered."""
    gallery = getattr(view, "__dict__", {}).get("gallery")
    if gallery is not None:
        gallery.resume()


class ReconstructionView(QtWidgets.QFrame):
    """Frame for showing the reconstructed image: the embedded napari display.

    Implements :class:`~imswitch.improcess.view.result_display.ResultDisplay`
    (rendering and contrast) and
    :class:`~imswitch.improcess.view.result_display.ResultListPane` (the list
    of loaded results); ``_test/test_result_display.py`` guards both.
    """

    # Signals
    sigItemSelected = QtCore.Signal()
    sigSelectionChanged = QtCore.Signal()
    sigResultsRemoved = QtCore.Signal()
    #: "Save result…" was picked for a list entry. Payload: the result.
    sigSaveResultRequested = QtCore.Signal(object)
    sigAxisStepChanged = QtCore.Signal(tuple)
    sigUserDimsInteracted = QtCore.Signal()
    sigViewChanged = QtCore.Signal()
    sigApplyViewToSelected = QtCore.Signal()
    sigLockSlicePerResultChanged = QtCore.Signal(bool)
    sigLockZoomPerResultChanged = QtCore.Signal(bool)
    #: (layer metadata, (min, max)) -- a rendered layer's contrast changed,
    #: however it was changed: our toolbar, napari's own slider, or a render.
    sigImageLevelsChanged = QtCore.Signal(object, object)

    # Methods
    def __init__(
        self,
        *args,
        setupSummary=None,
        showLayerControls: bool = True,
        useNapariStormViewer: bool = False,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._logger = initLogger(self)

        # Image Widget
        naparitools.addNapariGrayclipColormap()
        self.napariViewer = naparitools.EmbeddedNapari(setupSummary=setupSummary)
        #: The camera rule of the 3D view (guitools.napari_camera).
        self.viewer3d = Viewer3D(self.napariViewer)
        self.napariViewer.dims.events.connect(self.dimsChanged)
        # `dims.events.current_step` is NOT an input-intent event: napari also
        # emits it when live image layers swap their data or change extent.
        # Catch real Qt gestures in the embedded napari dimension controls.
        # QApplication filters remain attached when napari rebuilds a slider
        # (for example after a result changes its dimensionality).
        self._qtDimsControls = getattr(
            getattr(self.napariViewer.window, "_qt_viewer", None), "dims", None
        )
        self.userDimsGestureTracking = False
        app = QtWidgets.QApplication.instance()
        if app is not None and self._qtDimsControls is not None:
            app.installEventFilter(self)
            self.userDimsGestureTracking = True
        naparitools.NapariUpdateLevelsWidget.addToViewer(self.napariViewer)

        self.imgLayer = self.napariViewer.add_image(
            np.zeros((1, 1)), rgb=False, name='Reconstruction', colormap='grayclip', protected=True
        )
        self._watchLevels(self.imgLayer)
        self.setNapariLayerControlsVisible(showLayerControls)
        # Consecutive slices side by side (toolbar *Gallery*); it replaces
        # napari's grid button, which puts layers, not slices, side by side.
        self.gallery = GalleryView(self.napariViewer, sourceLayer=self.getActiveImageLayer)
        self._hideNapariGridButton()
        self._displayLayers = []
        self._imgLayerIsDisplayAnchor = False
        # Optional GPU point-cloud backend for localization results. Retained
        # across selections, so it deliberately sits outside _displayLayers,
        # which is cleared and rebuilt on every result change. None unless the
        # config asks for it; the adapter then gates itself again on the
        # optional package actually being installed.
        self.napariStormDisplay = (
            NapariStormDisplay(self.napariViewer, loan=self.viewer3d.loan)
            if useNapariStormViewer else None
        )
        # Tracks which managed/protected layer is the selected result's canonical
        # output (may be a labels/points layer, not imgLayer) so the toolbar and
        # active-image accessors can target it by role rather than by identity.
        self._primaryLayer = self.imgLayer
        self._primaryComponent = None

        # Button group for choosing view
        self.chooseViewGroup = QtWidgets.QButtonGroup()
        self.chooseViewBox = QtWidgets.QGroupBox('Choose view')
        # What the modes mean in 3D. In 2D a mode is the data transposed so
        # that the plane it names is the last two axes (Standard (z, y, x),
        # Bottom (y, z, x), Left (x, z, y)). Drawn transposed in 3D that is a
        # mirrored or rotated volume, so 3D always draws z, y, x and the mode
        # only aims the camera along the axis the 2D plane is normal to
        # (napari_camera.plane_view): Standard looks along z, Bottom along y
        # (the z-x plane up front), Left along x (the z-y plane up front).
        # Rotate freely afterwards; the camera is aimed again only when the
        # mode changes.
        self.chooseViewBox.setToolTip(
            'In 3D the volume is always drawn as z, y, x. The view only sets '
            'the direction the camera looks from: Standard along z, Bottom '
            'along y, Left along x.'
        )
        self.viewLayout = QtWidgets.QVBoxLayout()

        self.standardView = QtWidgets.QRadioButton('Standard view')
        self.standardView.viewName = 'standard'
        self.chooseViewGroup.addButton(self.standardView)
        self.viewLayout.addWidget(self.standardView)

        self.bottomView = QtWidgets.QRadioButton('Bottom side view')
        self.bottomView.viewName = 'bottom'
        self.chooseViewGroup.addButton(self.bottomView)
        self.viewLayout.addWidget(self.bottomView)

        self.leftView = QtWidgets.QRadioButton('Left side view')
        self.leftView.viewName = 'left'
        self.chooseViewGroup.addButton(self.leftView)
        self.viewLayout.addWidget(self.leftView)

        self.lockSlicePerResult = QtWidgets.QCheckBox('Lock slice per result')
        self.lockSlicePerResult.setToolTip(
            'When enabled, each reconstruction/view remembers its own spatial slice. '
            'When disabled, compatible views share the most recently selected slice '
            'to make comparisons across reconstructions easier.'
        )
        self.applyViewToSelected = QtWidgets.QPushButton('Apply view to selected')
        self.applyViewToSelected.setToolTip(
            'Use the current named view for all selected reconstructions. '
            'Results without that XY, XZ or YZ plane are skipped.'
        )
        self.applyViewToSelected.setEnabled(False)
        self.lockZoomPerResult = QtWidgets.QCheckBox('Lock zoom per result')
        self.lockZoomPerResult.setToolTip(
            'When enabled, each reconstruction/view remembers its own zoom and center. '
            'When disabled, compatible XY/YZ/XZ views share the most recent camera '
            'to make visual comparisons easier.'
        )

        self.viewLayout.addWidget(self.lockSlicePerResult)
        self.viewLayout.addWidget(self.applyViewToSelected)
        self.viewLayout.addWidget(self.lockZoomPerResult)
        # Rendering, slice plane, perspective, axes, scale bar: 3D view only.
        # Kept for the session (the settings beside it are not saved either).
        self.view3dControls = Napari3DControls(self.napariViewer)
        self.view3dControls.bind(self.viewer3d)
        self.viewLayout.addWidget(self.view3dControls)

        self.chooseViewBox.setLayout(self.viewLayout)
        self.chooseViewGroup.buttonClicked.connect(self.sigViewChanged)
        self.applyViewToSelected.clicked.connect(self.sigApplyViewToSelected)
        self.lockSlicePerResult.toggled.connect(self.sigLockSlicePerResultChanged)
        self.lockZoomPerResult.toggled.connect(self.sigLockZoomPerResultChanged)

        # List for storing sevral data sets. Each entry shows its name over
        # an icon and a line saying what it holds (image, Z-stack, curve, ...).
        self.reconList = QtWidgets.QListWidget()
        self.reconList.setItemDelegate(ContentDelegate(describe_result, self.reconList))
        self.reconList.setUniformItemSizes(True)
        self.reconList.currentItemChanged.connect(self.sigItemSelected)
        # Selection can change without the current item moving (Ctrl+A,
        # Ctrl-click deselect), and multi-input toolbar actions gate on the
        # selection — so it needs its own signal.
        self.reconList.itemSelectionChanged.connect(self.sigSelectionChanged)
        self.reconList.itemSelectionChanged.connect(self._updateApplyViewEnabled)
        self.reconList.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        # Right-click an entry to save it: a table (localizations, measured
        # points) has no image in the viewer to remind anyone of File > Save.
        self.reconList.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.reconList.customContextMenuRequested.connect(self._reconListContextMenu)
        removeReconBtn = guitools.BetterPushButton('Remove current', icon=instrumentIcon('trash'))
        removeReconBtn.clicked.connect(self.removeRecon)
        removeAllReconBtn = guitools.BetterPushButton('Remove all', icon=instrumentIcon('trash'))
        removeAllReconBtn.clicked.connect(self.removeAllRecon)

        # Set initial states
        self.standardView.setChecked(True)
        self._defaultViewLabels = [
            (self.standardView, 'Standard view', 'standard'),
            (self.bottomView, 'Bottom side view', 'bottom'),
            (self.leftView, 'Left side view', 'left'),
        ]

        # --- Left pane: the napari viewer, with the whole pane ------------
        # The view chooser used to be a column of its own between the canvas
        # and the results list: 140 px taken from the image for a box with
        # nothing under it. It is the top of the list pane now, which is as
        # wide anyway and has the height to spare.
        leftPane = QtWidgets.QWidget()
        self._canvasPane = leftPane
        leftLayout = QtWidgets.QVBoxLayout(leftPane)
        leftLayout.setContentsMargins(0, 0, 0, 0)
        leftLayout.addWidget(self.napariViewer.get_widget())

        # --- Right pane: view chooser, reconstruction list, its buttons ---
        rightPane = QtWidgets.QWidget()
        rightLayout = QtWidgets.QVBoxLayout(rightPane)
        rightLayout.setContentsMargins(0, 0, 0, 0)
        rightLayout.setSpacing(2)
        rightLayout.addWidget(self.chooseViewBox)
        rightLayout.addWidget(self.reconList, 1)
        self.groupCombo = QtWidgets.QComboBox()
        self.groupCombo.addItem('Group: off', '')
        self.groupCombo.addItem('Group: by source', 'source')
        self.groupCombo.addItem('Group: by sort category', 'category')
        self.groupCombo.setToolTip(
            'Fold the list into groups. The group of the current result shows '
            'every entry; each other group shows one (its newest result), and '
            'selecting that entry unfolds its group. Nothing is removed: folded '
            'results stay in the list.\n'
            'By source: the results made from the same recording.\n'
            'By sort category: the categories of a Sorter pass.'
        )
        self.groupCombo.currentIndexChanged.connect(
            lambda _index: self.setGrouping(self.groupCombo.currentData())
        )
        rightLayout.addWidget(self.groupCombo)
        self._grouping = ''
        self._refolding = False
        self.reconList.currentItemChanged.connect(self._refold)
        self.reconList.model().rowsInserted.connect(self._refold)
        self.reconList.model().rowsRemoved.connect(self._refold)
        # A relabelled entry (the Sorter's Apply) may have changed its group.
        self.reconList.itemChanged.connect(self._refold)
        self.reconList.itemSelectionChanged.connect(self._deselectFolded)
        rightLayout.addWidget(removeReconBtn)
        rightLayout.addWidget(removeAllReconBtn)
        # Keep the pane from being squeezed below readable width while still
        # allowing the user to drag it down to the handle (collapsed state).
        rightPane.setMinimumWidth(0)
        self.reconList.setMinimumWidth(80)
        self._reconListPane = rightPane

        # --- QSplitter: drag the handle left/right to resize the list, ----
        # drag fully right to snap it shut to a thin band that can be
        # dragged back to expand.
        self._reconSplitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self._reconSplitter.addWidget(leftPane)
        self._reconSplitter.addWidget(rightPane)
        self._reconSplitter.setStretchFactor(0, 1)
        self._reconSplitter.setStretchFactor(1, 0)
        self._reconSplitter.setCollapsible(0, False)
        self._reconSplitter.setCollapsible(1, True)
        self._reconSplitter.setHandleWidth(8)
        # Initial size hint: ~80% viewer / 20% list. setSizes uses pixels
        # but Qt scales them to the widget's actual width on first show.
        self._reconSplitter.setSizes([800, 200])

        outerLayout = QtWidgets.QVBoxLayout(self)
        outerLayout.setContentsMargins(0, 0, 0, 0)
        outerLayout.addWidget(self._reconSplitter)

    #: The smallest viewer worth showing. The docks beside napari's canvas
    #: scroll (``naparitools.makeViewerDocksShrinkable``), so the view can be
    #: squeezed to this; without the cap one more napari dock would again
    #: decide how tall the panels under the viewer may be.
    minimumViewerHeight = 200

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QtCore.QSize(hint.width(), min(hint.height(), self.minimumViewerHeight))

    def setCanvasVisible(self, visible: bool) -> None:
        """Show or hide the napari canvas pane, leaving the results list in place.

        Window mode shows results in their own windows, so the canvas has
        nothing to draw; the list pane (and the viewer object itself, which
        napari plugins and the storm display still use) stay.
        """
        self._canvasPane.setVisible(bool(visible))
        # The named-view and multi-selection actions are still useful with
        # one window per result. Slice and zoom are already window-local.
        # (They sit at the top of the list pane in both modes.)
        self.chooseViewBox.show()
        self.lockSlicePerResult.setVisible(bool(visible))
        self.lockZoomPerResult.setVisible(bool(visible))

    def setGallery(self, tiles: int) -> None:
        """Show ``tiles`` consecutive slices of the active image side by side
        (2..25); 1 restores the single slice."""
        self.gallery.setTiles(int(tiles))

    def _hideNapariGridButton(self) -> None:
        """napari's grid mode tiles *layers*; the slice gallery replaces it here."""
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', FutureWarning)
                warnings.simplefilter('ignore', DeprecationWarning)
                buttons = self.napariViewer.window.qt_viewer.viewerButtons
            buttons.gridViewButton.setVisible(False)
        except Exception as exc:
            self._logger.debug("Could not hide napari's grid button: %s", exc)

    def setNapariLayerControlsVisible(self, visible: bool) -> None:
        """Show/hide napari's built-in layer controls dock."""
        try:
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', FutureWarning)
                warnings.simplefilter('ignore', DeprecationWarning)
                qt_viewer = self.napariViewer.window.qt_viewer
            dock = getattr(qt_viewer, 'dockLayerControls', None)
            if dock is not None:
                dock.setVisible(bool(visible))
        except Exception as exc:
            self._logger.debug(
                "Could not set napari layer-controls visibility: %s",
                exc,
            )

    # --- Recon list pane controls -----------------------------------------

    def toggleReconListPane(self) -> None:
        """Collapse the recon-list pane to a thin band, or restore it.

        Bound to the ``View > Reconstructions list`` menu action.  Remembers
        the last expanded width so the user gets back the size they had.
        """
        sizes = self._reconSplitter.sizes()
        if len(sizes) < 2:
            return
        if sizes[1] == 0:
            restore_to = getattr(self, '_reconListLastSize', 0) or 200
            total = sum(sizes) or (restore_to + 800)
            self._reconSplitter.setSizes([total - restore_to, restore_to])
        else:
            self._reconListLastSize = sizes[1]
            total = sum(sizes)
            self._reconSplitter.setSizes([total, 0])

    def isReconListPaneCollapsed(self) -> bool:
        sizes = self._reconSplitter.sizes()
        return len(sizes) >= 2 and sizes[1] == 0

    def eventFilter(self, watched, event):
        """Tell the controller about *actual* napari slider gestures.

        Qt current_step changes alone cannot distinguish a mouse/keyboard
        action from layer.data-induced dimension resets. Tracking the input
        also covers Napari's dynamically recreated QtDimSliderWidget sliders
        without depending on their private names or axis-index map.
        """
        if self.userDimsGestureTracking and event.type() in (
            QtCore.QEvent.MouseButtonPress,
            QtCore.QEvent.MouseButtonDblClick,
            QtCore.QEvent.MouseButtonRelease,
            QtCore.QEvent.MouseMove,
            QtCore.QEvent.Wheel,
            QtCore.QEvent.KeyPress,
        ) and isinstance(watched, QtWidgets.QWidget):
            # A drag may continue long after the mouse-press event's deferred
            # capture: listen to each button-held move so its final selected
            # T, not the old press location, remains pinned.
            if (event.type() == QtCore.QEvent.MouseMove and
                    not event.buttons()):
                return super().eventFilter(watched, event)
            dims = self._qtDimsControls
            if dims is not None and (watched is dims or dims.isAncestorOf(watched)):
                widget = watched
                while widget is not None and widget is not dims:
                    if isinstance(widget, (
                        QtWidgets.QAbstractSlider, QtWidgets.QAbstractSpinBox,
                        QtWidgets.QLineEdit,
                    )):
                        self.sigUserDimsInteracted.emit()
                        break
                    widget = widget.parentWidget()
        return super().eventFilter(watched, event)

    def dimsChanged(self, event):
        if event.type == 'current_step':
            self.sigAxisStepChanged.emit(event.value)

    def addNewData(self, reconObj, name):
        """Add an entry, de-duplicating the label with a ``.N`` suffix.

        For producers that can legitimately emit results under a repeated name
        (reconstructing the same file twice, say), so the entries stay tellable
        apart. Callers whose name is already unique should use
        :meth:`addNamedData` instead.
        """
        ind = 0
        for i in range(self.reconList.count()):
            if name + '.' + str(ind) == self.reconList.item(i).data(0):
                ind += 1
        return self.addNamedData(reconObj, name + '.' + str(ind))

    def addNamedData(self, reconObj, name):
        """Add an entry labelled exactly ``name`` -- no de-duplicating suffix.

        Used by the live path, where the run name (the timelapse folder) is
        already unique per job, so a ``.0`` would be noise.

        Returns:
            The created ``QListWidgetItem``, so a caller can keep updating that
            specific entry rather than whichever one happens to be selected.
        """
        listItem = QtWidgets.QListWidgetItem(name)
        listItem.setData(1, reconObj)
        self.reconList.addItem(listItem)
        # ClearAndSelect: setCurrentItem(item) alone adds to the selection of
        # this extended-selection list, so every new result joined the ones
        # selected before it, the next toolbar operation ran on all of them,
        # and the number of results doubled with each step.
        self.reconList.setCurrentItem(listItem, QtCore.QItemSelectionModel.ClearAndSelect)
        return listItem

    def replaceData(self, oldObj, newObj, name) -> bool:
        """Put ``newObj`` where ``oldObj`` is listed, under ``name``.

        Returns whether ``oldObj`` was found; the caller adds ``newObj`` as a
        new entry when it was not (the user removed it while the run went).
        The entry keeps its place and its selection, so a table refined step
        by step stays one entry.
        """
        for i in range(self.reconList.count()):
            item = self.reconList.item(i)
            if item.data(1) is oldObj:
                item.setData(1, newObj)
                item.setText(name)
                return True
        return False

    def selectData(self, reconObj) -> bool:
        """Select the list entry holding ``reconObj`` by object identity."""
        for i in range(self.reconList.count()):
            item = self.reconList.item(i)
            if item.data(1) is reconObj:
                self.reconList.setCurrentItem(
                    item, QtCore.QItemSelectionModel.ClearAndSelect)
                return True
        return False

    def removeData(self, reconObj) -> bool:
        """Remove one reconstruction by object identity."""
        for i in range(self.reconList.count()):
            item = self.reconList.item(i)
            if item.data(1) is reconObj:
                self.reconList.takeItem(i)
                self.sigResultsRemoved.emit()
                return True
        return False

    def _reconListMenu(self, item):
        """The context menu of a list entry; ``None`` off an entry."""
        if item is None:
            return None
        result = item.data(1)
        menu = QtWidgets.QMenu(self.reconList)
        save = menu.addAction('Save result…')
        save.setToolTip('Save this result in a format that fits its kind')
        save.setEnabled(result is not None)
        save.triggered.connect(
            lambda _checked=False, obj=result: self.sigSaveResultRequested.emit(obj)
        )
        return menu

    def _reconListContextMenu(self, pos) -> None:
        menu = self._reconListMenu(self.reconList.itemAt(pos))
        if menu is not None:
            menu.exec_(self.reconList.viewport().mapToGlobal(pos))

    def getCurrentItemIndex(self):
        currentItem = self.reconList.currentItem()
        if currentItem is None:
            return None
        return self.reconList.indexFromItem(currentItem).row()

    def getDataAtIndex(self, index):
        if index is None or index < 0 or index >= self.reconList.count():
            return None
        item = self.reconList.item(index)
        return item.data(1) if item is not None else None

    def getCurrentItemData(self):
        currentItem = self.reconList.currentItem()
        return currentItem.data(1) if currentItem is not None else None

    def getAllItemDatas(self):
        for i in range(self.reconList.count()):
            item = self.reconList.item(i)
            yield item.text(), item.data(1)

    def _updateApplyViewEnabled(self):
        self.applyViewToSelected.setEnabled(bool(self.reconList.selectedItems()))

    def getSelectedItemDatas(self):
        for item in self.reconList.selectedItems():
            yield item.text(), item.data(1)

    def getViewName(self):
        return self.chooseViewGroup.checkedButton().viewName

    def setViewModes(self, viewModes, selectedName=None):
        if not viewModes:
            buttons = []
            for button, text, view_name in self._defaultViewLabels:
                button.setText(text)
                button.viewName = view_name
                button.setVisible(True)
                buttons.append(button)
        else:
            buttons = [self.standardView, self.bottomView, self.leftView]
            for index, button in enumerate(buttons):
                if index < len(viewModes):
                    mode = viewModes[index]
                    button.setText(mode.name)
                    button.viewName = mode.name
                    button.setVisible(True)
                else:
                    button.setVisible(False)

        visible = [button for button in buttons if not button.isHidden()]
        selected = next(
            (button for button in visible if button.viewName == selectedName),
            None,
        )
        (selected or (visible[0] if visible else self.standardView)).setChecked(True)


    def isSliceLockedPerResult(self):
        """Whether spatial slice positions are restored per reconstruction."""
        return bool(self.lockSlicePerResult.isChecked())

    def isZoomLockedPerResult(self):
        """Whether camera zoom/center are restored per reconstruction."""
        return bool(self.lockZoomPerResult.isChecked())

    def getDimensionStepState(self):
        """Return current napari slider positions keyed by semantic axis label."""
        try:
            dims = self.napariViewer.dims
            labels = tuple(str(label) for label in dims.axis_labels)
            steps = tuple(int(step) for step in dims.current_step)
            if len(labels) != len(steps):
                return {}
            return {label: steps[index] for index, label in enumerate(labels)}
        except Exception:
            return {}

    def setDimensionStepState(self, state):
        """Restore slider positions by axis label, clamping to available slices."""
        if not state:
            return
        try:
            dims = self.napariViewer.dims
            labels = tuple(str(label) for label in dims.axis_labels)
            nsteps = tuple(int(value) for value in getattr(dims, 'nsteps', ()))
            for axis, label in enumerate(labels):
                if label not in state:
                    continue
                step = int(state[label])
                if axis < len(nsteps):
                    hi = max(0, nsteps[axis] - 1)
                else:
                    # Fallback for older napari: current_step is an index and
                    # a unit-step dimension's range upper bound is its max index.
                    hi = max(0, int(dims.range[axis][1]))
                dims.set_current_step(axis, max(0, min(step, hi)))
        except Exception as exc:
            self._logger.debug('Could not restore napari dimension steps: %s', exc)

    def getDimensionPositionState(self):
        """Return current napari world positions keyed by semantic axis label."""
        try:
            dims = self.napariViewer.dims
            labels = tuple(str(label) for label in dims.axis_labels)
            points = getattr(dims, 'point', None)
            if points is not None and len(points) == len(labels):
                return {label: float(points[index]) for index, label in enumerate(labels)}

            # Older napari fallback: derive the world point from the dimension
            # range and its discrete current step.
            current = tuple(int(step) for step in dims.current_step)
            ranges = tuple(dims.range)
            if len(current) != len(labels) or len(ranges) != len(labels):
                return {}
            positions = {}
            for axis, label in enumerate(labels):
                start, _stop, increment = ranges[axis]
                positions[label] = float(start) + float(increment) * current[axis]
            return positions
        except Exception:
            return {}

    def setDimensionPositionState(self, state):
        """Restore world positions by semantic axis, using napari's own mapping.

        ``Dims.set_point`` performs the world-coordinate -> discrete-step
        conversion for the newly displayed result. The fallback implements the
        same nearest-step/clamping rule for older napari versions.
        """
        if not state:
            return
        try:
            dims = self.napariViewer.dims
            labels = tuple(str(label) for label in dims.axis_labels)
            set_point = getattr(dims, 'set_point', None)
            ranges = tuple(dims.range)
            for axis, label in enumerate(labels):
                if label not in state or axis >= len(ranges):
                    continue
                value = float(state[label])
                start, stop, increment = (float(v) for v in ranges[axis])
                lo, hi = sorted((start, stop))
                value = max(lo, min(value, hi))
                if callable(set_point):
                    set_point(axis, value)
                    continue
                if increment == 0:
                    step = 0
                else:
                    step = int(round((value - start) / increment))
                nsteps = tuple(int(v) for v in getattr(dims, 'nsteps', ()))
                max_step = max(0, nsteps[axis] - 1) if axis < len(nsteps) else max(0, step)
                dims.set_current_step(axis, max(0, min(step, max_step)))
        except Exception as exc:
            self._logger.debug('Could not restore napari dimension positions: %s', exc)

    def getDimensionOrder(self):
        """Return napari's raw axis order for the result currently on screen.

        In 3D that is the order the 2D view has (saved when 3D was entered):
        3D shows the spatial z, y, x whatever the 2D order is, and must not be
        remembered as the user's "roll dimensions" choice.
        """
        viewer3d = _viewer3dOf(self)
        if viewer3d is None:
            return tuple(self.napariViewer.dims.order)
        return viewer3d.order_for_2d()

    def setDimensionOrder(self, order=None):
        """Restore a raw napari axis order, or natural order when unavailable.

        ``order`` is deliberately kept separate from ProcessingResult view
        modes: it captures the user's direct napari "roll dimensions" choice.
        """
        dims = self.napariViewer.dims
        ndim = int(dims.ndim)
        natural = tuple(range(ndim))
        try:
            requested = tuple(int(v) for v in order) if order is not None else natural
        except (TypeError, ValueError):
            requested = natural
        if len(requested) != ndim or sorted(requested) != list(range(ndim)):
            requested = natural
        viewer3d = _viewer3dOf(self)
        if viewer3d is not None and viewer3d.in3d:
            # 2D only: 3D draws the spatial z, y, x. The order is kept for the
            # way back to 2D, and 3D re-derives its own from the labels.
            viewer3d.set_order_2d(requested)
            viewer3d.refresh()
            return
        if tuple(dims.order) != requested:
            dims.order = requested

    def getDisplayedPlaneAxes(self):
        """Semantic labels of the axes currently drawn on the 2-D canvas.

        Napari's ``dims.order`` is global viewer state.  Reading the final
        displayed axes after a result/view change lets the controller decide
        whether an existing camera is meaningful for the new plane (XY->XY)
        or must be refit (XY->YZ/XZ).
        """
        try:
            dims = self.napariViewer.dims
            labels = tuple(str(label) for label in dims.axis_labels)
            order = tuple(int(index) for index in dims.order)
            ndisplay = max(1, int(dims.ndisplay))
            if len(labels) != len(order):
                return ()
            return tuple(labels[index] for index in order[-ndisplay:])
        except Exception:
            return ()

    def getCameraState(self):
        """Return the small part of the 2-D napari camera worth preserving.

        None in 3D: a 2-D zoom and centre mean nothing to the 3-D camera,
        and putting one back would shift a rotated volume off screen.
        """
        if is_3d(self.napariViewer):
            return None
        try:
            camera = self.napariViewer.camera
            return {
                "center": tuple(float(value) for value in camera.center),
                "zoom": float(camera.zoom),
            }
        except Exception:
            return None

    def setCameraState(self, state):
        """Restore a camera state captured by :meth:`getCameraState`."""
        if not state:
            return
        if is_3d(self.napariViewer):
            # No 2-D camera to give back: fit the new layers, keep the angles.
            viewer3d = _viewer3dOf(self)
            if viewer3d is not None:
                viewer3d.reset_view()
            return
        try:
            camera = self.napariViewer.camera
            camera.center = tuple(float(value) for value in state["center"])
            camera.zoom = float(state["zoom"])
        except Exception as exc:
            self._logger.debug("Could not restore napari camera state: %s", exc)

    def getImage(self):
        return self.imgLayer.data

    def tryFastLiveUpdate(self, result, transposeOrder) -> bool:
        """Attempt an in-place pixel swap for a repeat live-reconstruction update.

        ImSwitch-1 style: no layer add/remove, no ``display_layers()`` rebuild
        (that recomputes per-base contrast over the whole growing volume), no
        axis-label / colormap / scale-bar reconfiguration -- just reassign each
        existing layer's ``.data`` and ``refresh()``.

        This is a "try" method: calling it *is* the update, and the return value
        reports whether it happened. ``True`` means the layers now show
        ``result``; ``False`` means nothing was touched and the caller should
        fall back to the full :meth:`setDisplayLayers` / :meth:`setImage` path
        (the layer structure or a shape no longer matches).

        Every target is validated *before* any assignment, so a mismatch can
        never leave the layers partially updated.
        """
        try:
            arrays = (
                list(result.display_layer_data())
                if hasattr(result, "display_layer_data") else []
            )
        except Exception as exc:
            self._logger.debug("tryFastLiveUpdate: display_layer_data() failed (%s)", exc)
            return False

        try:
            if arrays:
                anchor = getattr(self, "_imgLayerIsDisplayAnchor", False)
                # display_layers() routes the first image-kind spec (base 0 for
                # MoNaLISA) to imgLayer and the rest to _displayLayers, in order.
                targets = ([self.imgLayer] if anchor else []) + list(self._displayLayers)
                if len(arrays) != len(targets):
                    return False
                pairs = []
                for layer, arr in zip(targets, arrays):
                    arr = np.asarray(arr)
                    if (transposeOrder and len(transposeOrder) == arr.ndim
                            and tuple(transposeOrder) != tuple(range(arr.ndim))):
                        arr = arr.transpose(*transposeOrder)
                    if tuple(arr.shape) != tuple(np.shape(layer.data)):
                        return False
                    pairs.append((layer, arr))
            else:
                im = np.asarray(result.data).transpose(*transposeOrder)
                if tuple(im.shape) != tuple(np.shape(self.imgLayer.data)):
                    return False
                pairs = [(self.imgLayer, im)]
        except Exception as exc:
            self._logger.debug("tryFastLiveUpdate: fell back (%s)", exc)
            return False

        for layer, arr in pairs:
            try:
                # The live GUI's provisional raster is updated IN PLACE. If
                # napari already points at that exact array view, only refresh
                # pixels: reassigning `layer.data` on every frame needlessly
                # recomputes dims.current_step and moves the timepoint slider.
                # Shape AND pointer/strides must match; sharing part of a
                # buffer is insufficient (it may be another channel/slice).
                current = layer.data
                same_view = current is arr or (
                    isinstance(current, np.ndarray) and
                    isinstance(arr, np.ndarray) and
                    current.shape == arr.shape and
                    current.dtype == arr.dtype and
                    current.strides == arr.strides and
                    current.__array_interface__["data"][0] ==
                        arr.__array_interface__["data"][0]
                )
                if not same_view:
                    layer.data = arr
                layer.refresh()
            except Exception as exc:
                self._logger.debug("tryFastLiveUpdate: layer.data swap failed (%s)", exc)
                return False
        return True

    def moveDimStep(self, axis: int, step: int) -> None:
        """Move one napari dims slider to ``step`` (clamped), e.g. the live
        timepoint axis."""
        try:
            dims = self.napariViewer.dims
            if 0 <= axis < dims.ndim:
                # ``nsteps``, not ``range``: the range is in world units, so on
                # an axis scaled by 0.2 µm its end is 1.8 for ten planes.
                nsteps = getattr(dims, "nsteps", None)
                hi = (int(nsteps[axis]) - 1 if nsteps is not None
                      else int(dims.range[axis][1]))
                hi = max(0, hi)
                try:
                    # The slice gallery runs along the axis last moved.
                    dims.last_used = axis
                except Exception:
                    pass
                dims.set_current_step(axis, max(0, min(int(step), hi)))
        except Exception as exc:
            self._logger.debug("moveDimStep(%s, %s) failed: %s", axis, step, exc)

    def _setScaleBarUnit(self, unit):
        """Set the napari scale-bar unit, but only when it changed.

        Skips redundant assignments (they fire on every live-reconstruction
        redraw) and silences the napari >=0.6 ``FutureWarning`` about setting
        ``ScaleBar.unit`` directly -- the deprecation is upstream's to resolve.
        """
        try:
            if getattr(self.napariViewer.scale_bar, 'unit', None) == unit:
                return
        except Exception:
            pass
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', FutureWarning)
            self.napariViewer.scale_bar.unit = unit

    def setImage(self, im, axisLabels, axisScales=None, scaleUnit="px", colormap="grayclip",
                 name=None, identity=None):
        _pauseGallery(self)
        self._clearDisplayLayers()
        self._imgLayerIsDisplayAnchor = False
        # A prior labels/points-primary result may have hidden imgLayer; a plain
        # image result restores it as the (visible) primary again.
        self.imgLayer.visible = True
        self._primaryLayer = self.imgLayer
        self._primaryComponent = None
        # Name the layer after the result (single source of truth for "current image").
        # When name is given, tools operating on the active layer will see this result's name.
        if name is not None:
            self.imgLayer.name = str(name)
        else:
            self.imgLayer.name = 'Reconstruction'
        self.imgLayer.colormap = colormap
        if not is_dask_array(im):
            # A dask array stays one: napari reads the plane on screen from it,
            # where np.asarray would read every plane of a lazy result first.
            im = np.asarray(im)
        if im.ndim < 2:
            # napari's image layer holds planes; a lower-rank array leaves its
            # transform and units disagreeing about the rank and every later
            # cursor move raises inside napari. Every caller should have
            # refused already; this is the last gate before the layer.
            self._logger.warning(
                "setImage: %r has shape %s and cannot be shown as an image",
                name or 'Reconstruction', im.shape,
            )
            self.clearImage()
            return
        old_ndim = self.imgLayer.data.ndim
        new_ndim = im.ndim
        if axisScales is None:
            axisScales = [1.0] * new_ndim

        self._logger.debug(
            "setImage: shape=%s  ndim %d→%d  labels=%s  scales=%s  unit=%s  name=%s",
            im.shape, old_ndim, new_ndim,
            list(axisLabels), [f"{s:.4g}" for s in axisScales], scaleUnit, name or 'Reconstruction',
        )

        self._patchLayerForNdimChange(self.imgLayer, old_ndim, new_ndim, "setImage")

        # Set data — fires set_data → _on_matrix_change (safe now)
        self.imgLayer.data = im

        # Set scale after data so layer.ndim is already correct
        try:
            self.imgLayer.scale = tuple(axisScales)
        except Exception as exc:
            self._logger.warning("setImage: could not set layer scale %s: %s", axisScales, exc)

        try:
            self.napariViewer.dims.axis_labels = tuple(axisLabels)
        except Exception as exc:
            self._logger.warning("setImage: could not set axis_labels %s: %s", axisLabels, exc)
        # In 3D: the spatial z, y, x on screen, whatever order the data is in.
        _refresh3d(self)

        try:
            self.imgLayer.metadata["axis_labels"] = list(axisLabels)
            self.imgLayer.metadata["scale_unit"] = scaleUnit
            # Store source_result for per-result display settings persistence (levels, colormap).
            # Persistence code (_storeDisplayLayerState, _activeDisplayLayerId) compares this
            # against result.name to ensure settings round-trip correctly even after renaming.
            if name is not None:
                self.imgLayer.metadata["source_result"] = str(name)
            else:
                self.imgLayer.metadata.pop("source_result", None)
            self._setScaleBarUnit("µm" if scaleUnit == "um" else scaleUnit)
            # A single-image result has no components. Leaving the previous
            # result's component behind made this layer claim to be one, and
            # its display settings were then filed under a component name
            # nothing would ever look for again.
            self.imgLayer.metadata.pop("component", None)
            # Spatial provenance travels with the layer, beside the scale and
            # unit that were already written here, so anything measuring this
            # image can read what it is measuring from one object.
            _applyIdentityMetadata(self.imgLayer, identity)
        except Exception as exc:
            self._logger.debug("setImage: could not set scale_bar unit: %s", exc)
        _resumeGallery(self)

    def setDisplayLayers(self, layerSpecs, identity=None):
        _pauseGallery(self)
        # A 3D result replaced by another 3D result keeps the canvas (and the
        # user's rotation): the canvas is given back only for one that is not.
        incoming3d = any(
            (getattr(spec, "metadata", None) or {}).get("ndisplay") == 3
            for spec in list(layerSpecs or [])
        )
        self._clearDisplayLayers(keep3d=incoming3d)
        specs = []
        for spec in list(layerSpecs or []):
            data = spec.data
            ndim = int(getattr(data, "ndim", np.ndim(data)))
            if _spec_kind(spec) in ("image", "labels") and ndim < 2:
                self._logger.warning(
                    "setDisplayLayers: skipping %r (shape %s): an image layer needs two axes",
                    spec.name, tuple(getattr(data, "shape", ()) or ()),
                )
                continue
            empty = (data.size == 0) if hasattr(data, "size") else (len(data) == 0)
            if empty:
                # Nothing found is a normal outcome. An empty layer (a points
                # layer of zero rows with per-point styling, a zero-size image)
                # raises inside napari and leaves the viewer half-built.
                self._logger.info("setDisplayLayers: %r is empty; not shown", spec.name)
                continue
            specs.append(spec)
        if not specs:
            self.clearImage()
            return

        # The protected imgLayer is permanently an Image layer (a napari layer's
        # type is fixed at creation), so route the FIRST image-kind spec through
        # it (stable reference the contrast toolbar/active-image accessors rely
        # on) and render every other spec as a fresh managed layer of its
        # declared kind. When no spec is an image, imgLayer is hidden — a
        # labels/points-primary result renders purely through managed layers.
        img_spec_index = next(
            (i for i, spec in enumerate(specs)
             if _spec_kind(spec) == "image"),
            None,
        )
        self._imgLayerIsDisplayAnchor = img_spec_index is not None
        self._primaryComponent = None
        self._primaryLayer = None

        for index, spec in enumerate(specs):
            if index == img_spec_index:
                layer = self._applyImageSpecToImgLayer(spec)
            else:
                layer = self._addManagedLayer(spec)
            # A display layer can sit on its own pixel grid, so its own
            # coordinate space wins over the parent result's.
            _applyIdentityMetadata(
                layer,
                identity,
                overrides={
                    'coordinate_space_uid': getattr(spec, 'coordinate_space_uid', None),
                    'component': _spec_component(spec),
                },
            )
            if layer is None:
                continue
            if _spec_role(spec) == "primary":
                self._primaryComponent = _spec_component(spec)
                self._primaryLayer = layer

        if img_spec_index is None:
            # No image to anchor the protected layer — keep it present but out
            # of the way; the primary is a managed labels/points/shapes layer.
            self.imgLayer.visible = False
            self.imgLayer.name = 'Reconstruction'
            self.imgLayer.metadata.pop("source_result", None)

        # A result whose layers are 3D geometry (e.g. points on the Poincaré
        # sphere) asks for the 3D canvas; the next result that does not ask
        # gets the 2D canvas back only if this view switched it.
        wants3d = any((spec.metadata or {}).get("ndisplay") == 3 for spec in specs)
        try:
            viewer3d = _viewer3dOf(self)
            if viewer3d is None:
                pass
            elif wants3d:
                viewer3d.loan.take()
            else:
                viewer3d.loan.give_back()
        except Exception as exc:
            self._logger.debug("setDisplayLayers: could not set ndisplay: %s", exc)

        first = specs[0]
        try:
            self.napariViewer.dims.axis_labels = tuple(first.axis_labels)
        except Exception as exc:
            self._logger.warning("setDisplayLayers: could not set axis_labels %s: %s",
                                 first.axis_labels, exc)
        # In 3D: the spatial z, y, x on screen, whatever order the data is in.
        _refresh3d(self)

        try:
            self._setScaleBarUnit(
                "µm" if first.scale_unit == "um" else first.scale_unit
            )
        except Exception as exc:
            self._logger.debug("setDisplayLayers: could not set scale_bar unit: %s", exc)

        # Re-activate the image anchor when there is one (keeps the contrast
        # toolbar targeting an intensity layer); otherwise activate the primary
        # managed layer so tools operate on the result the list shows.
        active = self.imgLayer if img_spec_index is not None else self._primaryLayer
        if active is not None:
            try:
                self.napariViewer.layers.selection.active = active
            except Exception as exc:
                self._logger.debug(
                    "setDisplayLayers: could not select active layer: %s", exc)
        _resumeGallery(self)

    def _applyImageSpecToImgLayer(self, spec):
        """Render an image-kind spec into the reused protected imgLayer."""
        data = np.asarray(spec.data)
        axisScales = spec.axis_scales if spec.axis_scales is not None else [1.0] * data.ndim
        metadata = dict(spec.metadata or {})
        metadata.setdefault("axis_labels", list(spec.axis_labels))
        metadata.setdefault("scale_unit", spec.scale_unit)
        metadata.setdefault("component", _spec_component(spec))

        layer = self.imgLayer
        old_ndim = layer.data.ndim
        layer.visible = True
        layer.name = spec.name
        layer.colormap = spec.colormap
        try:
            layer.rgb = bool(spec.rgb)
        except Exception:
            pass
        self._patchLayerForNdimChange(layer, old_ndim, data.ndim, "setDisplayLayers")
        layer.data = data
        layer.scale = tuple(axisScales)
        layer.metadata.update(metadata)
        layer.visible = bool(spec.visible)
        if spec.display_levels is not None:
            safe_levels = safe_display_levels(*spec.display_levels)
            layer.contrast_limits_range = safe_levels
            layer.contrast_limits = safe_levels
        return layer

    def _addManagedLayer(self, spec):
        """Add a fresh managed napari layer of the spec's declared kind.

        Image/context layers become ``add_image``; labels/points/shapes use the
        matching napari constructor. Managed layers are removable (unlike the
        protected imgLayer) and are tracked in ``_displayLayers`` so the next
        result render clears them.
        """
        kind = _spec_kind(spec)
        data = np.asarray(spec.data)
        axisScales = spec.axis_scales if spec.axis_scales is not None else [1.0] * data.ndim
        metadata = dict(spec.metadata or {})
        metadata.setdefault("axis_labels", list(spec.axis_labels))
        metadata.setdefault("scale_unit", spec.scale_unit)
        metadata.setdefault("component", _spec_component(spec))
        extra = dict(spec.layer_kwargs or {})

        try:
            if kind == "labels":
                layer = self.napariViewer.add_labels(
                    data.astype(np.int32, copy=False),
                    name=spec.name,
                    scale=tuple(axisScales),
                    metadata=metadata,
                    visible=bool(spec.visible),
                    **extra,
                )
            elif kind == "points":
                # points scale must match coordinate dimensionality (N, D).
                point_scale = (
                    tuple(axisScales)
                    if data.ndim == 2 and data.shape[1] == len(axisScales)
                    else None
                )
                layer = self.napariViewer.add_points(
                    data,
                    name=spec.name,
                    scale=point_scale,
                    metadata=metadata,
                    visible=bool(spec.visible),
                    **extra,
                )
            elif kind == "shapes":
                layer = self.napariViewer.add_shapes(
                    data,
                    name=spec.name,
                    scale=tuple(axisScales),
                    metadata=metadata,
                    visible=bool(spec.visible),
                    **extra,
                )
            else:  # "image" (context/overlay image) or unknown -> image
                layer = self.napariViewer.add_image(
                    data,
                    rgb=bool(spec.rgb),
                    name=spec.name,
                    colormap=spec.colormap,
                    scale=tuple(axisScales),
                    metadata=metadata,
                    visible=bool(spec.visible),
                    **extra,
                )
                if spec.display_levels is not None:
                    safe_levels = safe_display_levels(*spec.display_levels)
                    layer.contrast_limits_range = safe_levels
                    layer.contrast_limits = safe_levels
        except Exception as exc:
            self._logger.warning(
                "setDisplayLayers: could not add %s layer %r: %s",
                kind, spec.name, exc,
            )
            return None

        self._watchLevels(layer)
        self._displayLayers.append(layer)
        return layer

    def _patchLayerForNdimChange(self, layer, old_ndim: int, new_ndim: int, context: str) -> None:
        """Pre-size napari's vispy units tuple before changing layer dimensionality.

        VispyBaseLayer._world_to_layer_units_scale is created for the layer's
        original ndim and can lag behind when an existing image layer receives
        data with a different ndim. The set_data event then indexes that stale
        tuple with the new displayed dims and can raise IndexError. Patch it
        before assigning layer.data.
        """
        if old_ndim == new_ndim:
            return

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                canvas = self.napariViewer.window._qt_viewer.canvas
            vispy_layer = canvas.layer_to_visual[layer]
            old_wts = vispy_layer._world_to_layer_units_scale
            vispy_layer._world_to_layer_units_scale = (1,) * new_ndim
            self._logger.debug(
                "%s: patched vispy _world_to_layer_units_scale len %d -> len %d "
                "(was %s)",
                context, len(old_wts), new_ndim, old_wts,
            )
        except Exception as exc:
            self._logger.warning(
                "%s: could not patch vispy _world_to_layer_units_scale "
                "(ndim %d->%d): %s - IndexError may still fire in napari callback",
                context, old_ndim, new_ndim, exc,
            )

    def _watchLevels(self, layer) -> None:
        """Announce this layer's contrast whenever it changes.

        Contrast is changed from three places -- our toolbar, napari's own
        slider, and a render that applies a result's remembered levels -- and
        only the first of those used to be noticed. Listening to the layer
        itself catches all three, so what is on screen is recorded the moment
        it changes rather than at some later moment that has to be arranged.
        """
        if not hasattr(layer, 'contrast_limits'):
            return          # labels, points, shapes: there is no contrast to remember
        events = getattr(getattr(layer, 'events', None), 'contrast_limits', None)
        if events is None and not hasattr(layer, 'contrast_limits'):
            # Labels and Points layers have no contrast to remember.
            return
        if events is None:
            # Not silent: a layer nobody can watch is a layer whose contrast
            # is quietly not remembered, and that is the failure this exists
            # to end.
            self._logger.warning(
                "Layer %r has no contrast_limits event; contrast changes made "
                "on it cannot be remembered per result.",
                getattr(layer, 'name', layer),
            )
            return
        try:
            events.connect(
                lambda event, layer=layer: self._onLevelsChanged(layer)
            )
        except Exception as exc:
            self._logger.warning("Could not watch contrast limits: %s", exc)

    def _onLevelsChanged(self, layer) -> None:
        metadata = dict(getattr(layer, 'metadata', None) or {})
        levels = getattr(layer, 'contrast_limits', None)
        if levels is None:
            return
        self.sigImageLevelsChanged.emit(metadata, tuple(float(v) for v in levels))

    def _clearDisplayLayers(self, keep3d=False):
        for layer in list(getattr(self, "_displayLayers", [])):
            try:
                self.napariViewer.layers.remove(layer)
            except Exception:
                pass
        self._displayLayers = []
        # Leaving a 3D result: give the 2D canvas back if a result took it.
        try:
            viewer3d = _viewer3dOf(self)
            if not keep3d and viewer3d is not None:
                viewer3d.loan.give_back()
        except Exception as exc:
            self._logger.debug("could not restore 2D display: %s", exc)

    def clearImage(self):
        _pauseGallery(self)
        self._clearDisplayLayers()
        self.imgLayer.visible = True
        self.imgLayer.name = 'Reconstruction'
        self.imgLayer.metadata.pop("source_result", None)
        self.imgLayer.metadata.pop("component", None)
        self.imgLayer.data = np.zeros((1, 1))
        self._primaryLayer = self.imgLayer
        self._primaryComponent = None
        _resumeGallery(self)

    def getImageDisplayLevels(self):
        return self.imgLayer.contrast_limits

    def setImageDisplayLevels(self, minimum, maximum):
        self.imgLayer.contrast_limits = safe_display_levels(minimum, maximum)

    def setImageDisplayLevelsRange(self, minimum, maximum):
        self.imgLayer.contrast_limits_range = safe_display_levels(minimum, maximum)

    def getActiveImageLayer(self):
        """Return the active image-like Napari layer, falling back to imgLayer.

        "Image-like" means the data really is an array, not merely that the
        layer has the two attributes. A point-cloud layer has ``contrast_limits``
        *and* a ``data`` holding a tuple of geometry arrays, so attribute
        presence alone let it through to every contrast tool built on this
        accessor, where the tuple then failed whatever tried to take its min
        and max.
        """
        layer = None
        try:
            layer = self.napariViewer.layers.selection.active
        except Exception:
            layer = None
        if is_gallery_layer(layer):
            # The gallery stands in for a layer; the tools act on that one.
            source = getattr(self.__dict__.get("gallery"), "source", None)
            return source if source is not None else self.imgLayer
        if (
            layer is not None
            and hasattr(layer, "contrast_limits")
            and isinstance(getattr(layer, "data", None), np.ndarray)
        ):
            return layer
        return self.imgLayer

    def getActiveImage(self):
        return self.getActiveImageLayer().data

    def getActiveImageLayerMetadata(self):
        metadata = getattr(self.getActiveImageLayer(), "metadata", None)
        return dict(metadata or {})

    def getActiveImageLayerName(self) -> str:
        return str(getattr(self.getActiveImageLayer(), "name", ""))

    def getImageLayerStates(self) -> list[dict]:
        states = []
        for layer in self._imageLayers():
            layer_id = self._imageLayerId(layer)
            if layer_id is None:
                continue
            levels = getattr(layer, "contrast_limits", None)
            states.append(
                {
                    "id": layer_id,
                    "name": str(getattr(layer, "name", layer_id)),
                    "visible": bool(getattr(layer, "visible", True)),
                    "colormap": self._colormapName(layer),
                    # Every layer's contrast, not only the active one's. The
                    # two used to disagree: switching results remembered the
                    # colormap of each layer and the levels of one.
                    "display_levels": (
                        tuple(float(v) for v in levels)
                        if levels is not None else None
                    ),
                    "metadata": dict(getattr(layer, "metadata", {}) or {}),
                }
            )
        return states

    def getActiveImageDisplayLevels(self):
        return self.getActiveImageLayer().contrast_limits

    def setActiveImageDisplayLevels(self, minimum, maximum):
        self.getActiveImageLayer().contrast_limits = safe_display_levels(minimum, maximum)

    def getActiveImageColormap(self) -> str:
        return self._colormapName(self.getActiveImageLayer())

    def setActiveImageColormap(self, colormap: str) -> None:
        self.getActiveImageLayer().colormap = str(colormap)

    def setImageLayerVisible(self, layer_id: str, visible: bool) -> None:
        layer = self._imageLayerById(layer_id)
        if layer is not None:
            layer.visible = bool(visible)

    def setImageLayerColormap(self, layer_id: str, colormap: str) -> None:
        layer = self._imageLayerById(layer_id)
        if layer is not None:
            layer.colormap = str(colormap)

    def getActiveImageDisplayLevelsRange(self):
        layer = self.getActiveImageLayer()
        return getattr(layer, "contrast_limits_range", None)

    def setActiveImageDisplayLevelsRange(self, minimum, maximum):
        layer = self.getActiveImageLayer()
        if hasattr(layer, "contrast_limits_range"):
            layer.contrast_limits_range = safe_display_levels(minimum, maximum)

    def removeRecon(self):
        rows = sorted(
            {index.row() for index in self.reconList.selectedIndexes()},
            reverse=True,
        )
        if not rows and self.reconList.currentRow() >= 0:
            rows = [self.reconList.currentRow()]
        self._takeRows(rows)

    def removeResults(self, results) -> int:
        """Remove the entries of ``results`` (by identity) from the list, the
        same way *Remove current* does; returns how many were listed. Only
        the list changes: no file is touched."""
        wanted = {id(result) for result in results}
        rows = [
            row for row in range(self.reconList.count())
            if id(self.reconList.item(row).data(1)) in wanted
        ]
        if rows:
            self._takeRows(sorted(rows, reverse=True))
        return len(rows)

    # -- grouping by source --------------------------------------------------

    def grouping(self) -> str:
        """``""`` (off), ``"source"`` or ``"category"``."""
        return self._grouping

    def setGrouping(self, mode) -> None:
        """Fold the list by source or by sort category, or show every entry."""
        mode = str(mode or '')
        index = self.groupCombo.findData(mode)
        if index < 0:
            mode, index = '', 0
        self._grouping = mode
        if self.groupCombo.currentIndex() != index:
            self.groupCombo.setCurrentIndex(index)
        self._refold()

    def _refold(self, *_args) -> None:
        """Show or hide the entries for the current row (see ``result_groups``)."""
        if self._refolding:
            return
        self._refolding = True
        try:
            from imswitch.improcess.model.result_groups import (
                fold_plan, folded_text, group_key, grouped_order,
            )

            count = self.reconList.count()
            # Members of a group stand together while grouping is on; off,
            # the list is back in the order the results arrived.
            arrival = []
            for row in range(count):
                item = self.reconList.item(row)
                number = item.data(ARRIVAL_ROLE)
                if not isinstance(number, int):
                    number = self._nextArrival = getattr(self, '_nextArrival', 0) + 1
                    item.setData(ARRIVAL_ROLE, number)
                arrival.append(number)
            keys = [group_key(self.reconList.item(row).data(1), self._grouping)
                    if self._grouping else None for row in range(count)]
            order = grouped_order(keys, arrival)
            if order != list(range(count)):
                self._reorderRows(order)
                keys = [keys[row] for row in order]
            if self._grouping:
                current = self.reconList.currentRow()
                visible, folded = fold_plan(keys, current if current >= 0 else None)
            else:
                visible, folded = [True] * count, {}
            for row in range(count):
                item = self.reconList.item(row)
                if item.isHidden() == visible[row]:
                    item.setHidden(not visible[row])
                wanted = (
                    folded_text(folded[row], self._grouping, keys[row])
                    if row in folded else None
                )
                if item.data(FOLDED_TEXT_ROLE) != wanted:
                    item.setData(FOLDED_TEXT_ROLE, wanted)
        finally:
            self._refolding = False

    def _reorderRows(self, order) -> None:
        """Put the rows in ``order`` (old row numbers), keeping the current
        entry and the selection; no signal says anything changed, because
        nothing but the position of the entries did."""
        widget = self.reconList
        current = widget.currentItem()
        selected = [item for item in widget.selectedItems()]
        blocked = widget.blockSignals(True)
        try:
            items = [widget.item(row) for row in order]
            while widget.count():
                widget.takeItem(0)
            for item in items:
                widget.addItem(item)
            if current is not None:
                widget.setCurrentItem(current, QtCore.QItemSelectionModel.NoUpdate)
            widget.clearSelection()
            for item in selected:
                item.setSelected(True)
        finally:
            widget.blockSignals(blocked)

    def _deselectFolded(self) -> None:
        """Select All must not reach entries that are folded away: an action
        on the selection would then act on results nobody can see."""
        if not self._grouping:
            return
        for item in self.reconList.selectedItems():
            if item.isHidden():
                item.setSelected(False)

    def _takeRows(self, rows) -> None:
        """Take ``rows`` (highest first) out of the list and say so once."""
        for row in rows:
            self.reconList.takeItem(row)
        # Explicit rather than relying on the selection signal: consumers
        # listing the loaded results must never keep offering a removed one.
        self.sigResultsRemoved.emit()

    def removeAllRecon(self):
        self.reconList.clear()
        self.sigResultsRemoved.emit()

    def resetView(self):
        """Fit the view to the layers; in 3D the camera angles are kept."""
        viewer3d = _viewer3dOf(self)
        if viewer3d is None:
            self.napariViewer.reset_view()
        else:
            viewer3d.reset_view()

    @staticmethod
    def _colormapName(layer) -> str:
        colormap = getattr(layer, "colormap", "grayclip")
        return str(getattr(colormap, "name", colormap))

    def _imageLayers(self) -> list:
        return [self.imgLayer, *list(getattr(self, "_displayLayers", []))]

    def _imageLayerById(self, layer_id: str):
        requested = str(layer_id)
        for layer in self._imageLayers():
            if self._imageLayerId(layer) == requested:
                return layer
        return None

    @staticmethod
    def _imageLayerId(layer):
        metadata = dict(getattr(layer, "metadata", {}) or {})
        component = metadata.get("component")
        if component:
            return str(component)
        name = getattr(layer, "name", None)
        return str(name) if name else None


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
