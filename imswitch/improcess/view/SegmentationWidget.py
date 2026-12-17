"""Interactive segmentation panel for ImProcess.

The panel reads top to bottom in the order of the work: how to threshold
(*Method*, with only that method's own settings shown), what to keep (*Min
area*, *Region*), the optional *Clean-up* steps (collapsed), then the preview
and the commit on one button row: **Preview** / **Clear** / *Live* and
**Segment**. Region actions (**Add ROIs**, **Export**) work on the last
committed segmentation.

The layout is built for a narrow dock: short form labels with the detail in
tooltips, units as spin-box suffixes, no fixed large widths, and the
histogram shown only while there is a preview to explain.

The preview is computed off the GUI thread. **Preview** snapshots the plane on
screen and the settings, and asks for :class:`SegmentationPreview` through the
preview path the processor panels share (``sigPreviewRequested`` ->
``ResultProcessorController.previewProcessor`` -> ``previewFinished``); only
the newest request is answered, and one the view has moved on from is dropped.
The overlay and the histogram are drawn here, on the GUI thread, when it comes
back. Without a controller (a panel built on its own) the same computation
runs inline.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from qtpy import QtCore, QtWidgets

from imswitch.improcess.view.icons import improcessIcon
from imswitch.improcess.view.runstate import RunState
from imswitch.improcess.analysis.segmentation import SegmentationAnalysis
from imswitch.improcess.analysis.segmentation_preview import (  # noqa: F401 - re-exported
    HISTOGRAM_MAX_BINS,
    HISTOGRAM_MIN_BINS,
    HISTOGRAM_PIXELS_PER_BIN,
    SegmentationPreview,
    preview_data_for_analysis,
)
from imswitch.imcommon.algorithms.layer_selection import active_image_layer
from imswitch.improcess.processors import SegmentationProcessor
from imswitch.improcess.processors._extraction import axis_labels_for_data
from imswitch.improcess.processors.execution import execute_preview
from imswitch.improcess.view.preview_controls import (  # noqa: F401 - LIVE_PREVIEW_DELAY_MS re-exported
    COMPUTING_PREVIEW_TEXT,
    LIVE_PREVIEW_DELAY_MS,
    PREVIEW_CLEARED_TEXT,
    VIEW_CHANGED_TEXT,
    PreviewControls,
    compact_button as _compact,
)

#: ``(method id, label, tooltip)``. The id is what the processor reads.
METHODS = (
    ("otsu", "Otsu", "Automatic threshold that best separates two intensity populations."),
    ("triangle", "Triangle", "Automatic threshold for a dim foreground on a large background peak."),
    ("yen", "Yen", "Automatic threshold that maximises the entropy between the two classes."),
    ("manual", "Manual", "Use the threshold you type."),
    ("local", "Local (adaptive)", "A threshold per neighbourhood, for uneven illumination."),
    ("watershed", "Watershed", "Otsu threshold, then touching objects are split at their narrowest point."),
)

#: Spin-box ranges and defaults. Sizes and radii are in pixels.
THRESHOLD_LIMIT = 1e12
THRESHOLD_DECIMALS = 6
MAX_AREA_PX = 999_999_999
MAX_RADIUS_PX = 1000
MAX_BLOCK_PX = 9999
DEFAULT_MIN_AREA_PX = 10
DEFAULT_LOCAL_BLOCK_PX = 51
MIN_LOCAL_BLOCK_PX = 3
#: The local block must be odd, so the arrows step over even sizes.
LOCAL_BLOCK_STEP = 2
DEFAULT_SEED_DISTANCE_PX = 5
SMOOTH_DECIMALS = 2
RADIUS_DECIMALS = 1
PIXEL_SUFFIX = " px"
AREA_SUFFIX = " px²"
PERCENT_SUFFIX = " %"
PERCENT = 100

#: Overlay opacity. One control sets both preview kinds; a panel built
#: without it (tests construct the widget piecemeal) keeps these per kind.
DEFAULT_PREVIEW_OPACITY_PERCENT = 50
LABELS_PREVIEW_OPACITY = 0.5
MASK_PREVIEW_OPACITY = 0.45
MASK_PREVIEW_COLORMAP = "green"

#: The histogram: a fixed, short strip shown only while a preview exists.
HISTOGRAM_HEIGHT_PX = 96
HISTOGRAM_GRID_ALPHA = 0.2
HISTOGRAM_BRUSH = (120, 120, 120, 150)
HISTOGRAM_PEN = "#888"
THRESHOLD_LINE_COLOR = "#ff5555"
THRESHOLD_LINE_WIDTH = 2
THRESHOLD_LABEL_POSITION = 0.9

#: Narrow enough for a 320 px dock. A spin box otherwise asks for the width
#: of its largest possible value (13 digits for the threshold).
FIELD_MIN_WIDTH_PX = 60
PANEL_MARGIN_PX = 4
PANEL_SPACING_PX = 4

PREVIEW_MODES = (("Labels", "labels"), ("Mask", "mask"))


def _narrow(field: QtWidgets.QWidget) -> QtWidgets.QWidget:
    """Let ``field`` shrink to a narrow dock and grow with a wide one."""
    field.setMinimumWidth(FIELD_MIN_WIDTH_PX)
    field.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    return field


def _spin(minimum, maximum, value, *, suffix="", tooltip="", step=None) -> QtWidgets.QSpinBox:
    spin = QtWidgets.QSpinBox()
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    if suffix:
        spin.setSuffix(suffix)
    if step is not None:
        spin.setSingleStep(step)
    spin.setToolTip(tooltip)
    return _narrow(spin)


def _double_spin(minimum, maximum, value, decimals, *, suffix="", tooltip="") -> QtWidgets.QDoubleSpinBox:
    spin = QtWidgets.QDoubleSpinBox()
    spin.setDecimals(decimals)
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    if suffix:
        spin.setSuffix(suffix)
    spin.setToolTip(tooltip)
    return _narrow(spin)


class _PreviewRequest:
    """One preview asked for: the snapshot it computes on and where to draw it."""

    __slots__ = ("layer", "image", "params", "job", "offset")

    def __init__(self, *, layer, image, params, job, offset):
        self.layer = layer
        self.image = image
        self.params = params
        self.job = job
        self.offset = offset


def _separator() -> QtWidgets.QFrame:
    line = QtWidgets.QFrame()
    line.setFrameShape(QtWidgets.QFrame.HLine)
    line.setFrameShadow(QtWidgets.QFrame.Sunken)
    return line


class SegmentationWidget(QtWidgets.QWidget):
    """Threshold + connected-component segmentation for the active image layer."""

    sigRunRequested = QtCore.Signal(object, dict)
    sigCancelRequested = QtCore.Signal()
    """**Cancel** was pressed while a run was going."""
    sigPreviewRequested = QtCore.Signal(object, object, dict)
    """``(job, [plane], params)``: compute this preview off the GUI thread, then
    call ``previewFinished(outcome)``. Only the newest request is answered."""
    sigPreviewCancelRequested = QtCore.Signal()
    """The outstanding preview is no longer wanted (the view changed, Clear)."""

    #: Whether a controller computes the previews in the background
    #: (``setPreviewInBackground``); otherwise they run inline.
    _previewInBackground = False
    #: The preview asked for and not answered yet, or None.
    _pending_preview = None

    # Class attribute so layer-resolution helpers work even on partially
    # constructed instances (unit tests build the widget via __new__).
    _preview_layer_name = "Segmentation preview"
    _binary_preview_layer_name = "Binarization preview"
    #: True while the panel adds, updates or removes its own preview layer.
    #: napari makes a newly added layer the active one, and the panel drops
    #: its preview when the active layer changes -- without this flag,
    #: pressing Preview removed the layer it had just added.
    _changing_own_layers = False

    def __init__(self, napariViewer, roiManagerWidget=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._viewer = napariViewer
        self._roiManagerWidget = roiManagerWidget
        self._rois: list = []
        self._last_analysis: SegmentationAnalysis | None = None
        self._currentResult = None
        self.processor = SegmentationProcessor()
        self._dims_connection = None
        self._layer_selection_connection = None
        self._thresholdLine = None
        #: Where the last preview cut, so the histogram marker and the summary
        #: line cannot describe different numbers.
        self._last_preview_threshold = None
        #: Pixel offset of the previewed window within the full frame.
        self._preview_offset = (0, 0)

        # --- how to threshold -------------------------------------------- #
        self.methodCombo = _narrow(QtWidgets.QComboBox())
        for index, (method, label, tooltip) in enumerate(METHODS):
            self.methodCombo.addItem(label, method)
            self.methodCombo.setItemData(index, tooltip, QtCore.Qt.ToolTipRole)
        self.methodCombo.setToolTip("How the foreground is told from the background.")

        self.thresholdSpin = _double_spin(
            -THRESHOLD_LIMIT, THRESHOLD_LIMIT, 0.0, THRESHOLD_DECIMALS,
            tooltip="Pixels above this value, in image units, are foreground.",
        )
        self.localBlockSpin = _spin(
            MIN_LOCAL_BLOCK_PX, MAX_BLOCK_PX, DEFAULT_LOCAL_BLOCK_PX,
            suffix=PIXEL_SUFFIX, step=LOCAL_BLOCK_STEP,
            tooltip="Size of the neighbourhood each local threshold is computed over "
                    "(odd; an even size is rounded up). Larger than the objects.",
        )
        self.localOffsetSpin = _double_spin(
            -THRESHOLD_LIMIT, THRESHOLD_LIMIT, 0.0, THRESHOLD_DECIMALS,
            tooltip="Subtracted from each local threshold, in image units. "
                    "Raise it to drop faint background.",
        )
        self.watershedDistanceSpin = _spin(
            1, MAX_BLOCK_PX, DEFAULT_SEED_DISTANCE_PX, suffix=PIXEL_SUFFIX,
            tooltip="Smallest distance between two object centres. Raise it if "
                    "single objects are split; lower it if touching ones are not.",
        )
        self.minAreaSpin = _spin(
            1, MAX_AREA_PX, DEFAULT_MIN_AREA_PX, suffix=AREA_SUFFIX,
            tooltip="Objects smaller than this many pixels are dropped.",
        )

        # Segment inside a region only. The threshold is what makes this worth
        # having: computed over the ROI's pixels rather than the whole frame,
        # so a bright structure elsewhere cannot set the level for the region
        # actually being looked at.
        self.roiCombo = _narrow(QtWidgets.QComboBox())
        self.roiCombo.setToolTip(
            "Segment only inside an ROI from the ROI manager. The threshold is "
            "computed from that region's pixels alone."
        )
        self.roiModeCombo = _narrow(QtWidgets.QComboBox())
        self.roiModeCombo.addItem("Mask outside", "mask")
        self.roiModeCombo.addItem("Crop to region", "crop")
        self.roiModeCombo.setToolTip(
            "Mask keeps the whole frame so the labels stay aligned with the "
            "input; Crop puts the region on its own smaller grid."
        )

        # A grid rather than a QFormLayout: rows that do not apply to the
        # method are hidden, and Qt 5's form layout keeps the spacing of a
        # hidden row while a grid drops it.
        form = QtWidgets.QGridLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(PANEL_SPACING_PX)
        form.setColumnStretch(1, 1)
        #: field -> its row label, for showing and hiding a whole row.
        self._rowLabels = {}
        for row, (text, field) in enumerate((
            ("Method", self.methodCombo),
            ("Threshold", self.thresholdSpin),
            ("Block", self.localBlockSpin),
            ("Offset", self.localOffsetSpin),
            ("Seed gap", self.watershedDistanceSpin),
            ("Min area", self.minAreaSpin),
            ("Region", self.roiCombo),
            ("Outside", self.roiModeCombo),
        )):
            label = QtWidgets.QLabel(text)
            label.setToolTip(field.toolTip())
            label.setBuddy(field)
            form.addWidget(label, row, 0)
            form.addWidget(field, row, 1)
            self._rowLabels[field] = label

        # --- optional clean-up (collapsed: all off by default) ----------- #
        self.smoothSpin = _double_spin(
            0.0, MAX_RADIUS_PX, 0.0, SMOOTH_DECIMALS, suffix=PIXEL_SUFFIX,
            tooltip="Gaussian smoothing before the threshold (sigma). 0 is off.",
        )
        self.backgroundSpin = _double_spin(
            0.0, MAX_RADIUS_PX, 0.0, RADIUS_DECIMALS, suffix=PIXEL_SUFFIX,
            tooltip="Subtract an uneven background (top-hat) with this radius, "
                    "larger than the objects. 0 is off.",
        )
        self.morphologySpin = _spin(
            0, MAX_RADIUS_PX, 0, suffix=PIXEL_SUFFIX,
            tooltip="Opening then closing of the mask with a disk of this radius: "
                    "removes specks and closes small gaps. 0 is off.",
        )
        self.fillHolesCheck = QtWidgets.QCheckBox("Fill holes")
        self.fillHolesCheck.setToolTip("Fill holes enclosed by an object.")
        self.clearBorderCheck = QtWidgets.QCheckBox("Clear border")
        self.clearBorderCheck.setToolTip("Drop objects that touch the image edge.")
        from imswitch.improcess.processors.psf_resolution._params import CollapsibleSection

        self.cleanupSection = CollapsibleSection("Clean-up", collapsed=True, parent=self)
        self._configureForm(self.cleanupSection.form)
        # The same spacing as the grid above, so the two read as one form.
        self.cleanupSection.form.setSpacing(PANEL_SPACING_PX)
        self.cleanupSection.form.addRow("Smooth", self.smoothSpin)
        self.cleanupSection.form.addRow("Background", self.backgroundSpin)
        self.cleanupSection.form.addRow("Open/close", self.morphologySpin)
        checks = QtWidgets.QHBoxLayout()
        checks.setContentsMargins(0, 0, 0, 0)
        checks.addWidget(self.fillHolesCheck)
        checks.addWidget(self.clearBorderCheck)
        checks.addStretch()
        self.cleanupSection.form.addRow(checks)

        # --- preview ------------------------------------------------------ #
        self.previewModeCombo = QtWidgets.QComboBox()
        for label, mode in PREVIEW_MODES:
            self.previewModeCombo.addItem(label, mode)
        self.previewModeCombo.setToolTip(
            "Labels colours each object; Mask shows the thresholded pixels "
            "before objects are separated and filtered."
        )
        self.opacitySpin = _spin(
            0, PERCENT, DEFAULT_PREVIEW_OPACITY_PERCENT, suffix=PERCENT_SUFFIX,
            tooltip="Opacity of the preview overlay.",
        )
        showRow = QtWidgets.QHBoxLayout()
        showRow.setContentsMargins(0, 0, 0, 0)
        showLabel = QtWidgets.QLabel("Show")
        showRow.addWidget(showLabel)
        showRow.addWidget(self.previewModeCombo, 1)
        showRow.addWidget(QtWidgets.QLabel("Opacity"))
        showRow.addWidget(self.opacitySpin, 1)

        # A button, not only a checkbox. Segmentation over a large frame is
        # not cheap, so by default a click is the whole trigger; *Live* opts
        # into recomputing after each change, once the typing has stopped.
        # The same row, words and timing as the processor panels' preview.
        self._previewControls = PreviewControls(
            self,
            preview_tooltip=(
                "Segment the plane on screen with these settings and show the result. "
                "Nothing recomputes until this is pressed again, unless Live is on."
            ),
        )
        self.previewButton = self._previewControls.previewButton
        self.previewClearButton = self._previewControls.clearButton
        self.liveCheck = self._previewControls.liveCheck
        self.runButton = QtWidgets.QPushButton("Segment", icon=improcessIcon('segmentation'))
        self.runButton.setToolTip(
            "Segment the selected result and add the labels to the result list."
        )
        buttons = QtWidgets.QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        # Two pixels between the buttons: with the Segment icon the row would
        # otherwise need more than a 320 px dock with a wider system font.
        buttons.setSpacing(2)
        buttons.addWidget(self.previewButton)
        buttons.addWidget(self.previewClearButton)
        buttons.addWidget(self.liveCheck)
        buttons.addStretch()
        buttons.addWidget(self.runButton)
        self._runState = RunState(self.runButton, buttons, self.sigCancelRequested.emit)
        self.cancelButton = self._runState.cancelButton
        for button in (self.runButton, self.cancelButton):
            _compact(button)

        # What the threshold actually did to the data. A number in a label
        # says where the level landed; the histogram says whether it landed
        # between two populations or through the middle of one.
        self.histogramPlot = pg.PlotWidget()
        # No fill of its own: the panel's background shows through, in either theme.
        self.histogramPlot.setBackground(None)
        self.histogramPlot.setFixedHeight(HISTOGRAM_HEIGHT_PX)
        self.histogramPlot.setMinimumWidth(FIELD_MIN_WIDTH_PX)
        self.histogramPlot.showGrid(x=True, y=True, alpha=HISTOGRAM_GRID_ALPHA)
        self.histogramPlot.hideAxis("left")
        self.histogramPlot.setMouseEnabled(x=True, y=False)
        self.histogramPlot.setToolTip(
            "Intensity histogram of the pixels the preview considered, with "
            "the threshold it found"
        )
        self.histogramPlot.setVisible(False)

        self.summaryLabel = QtWidgets.QLabel("Preview to tune, then Segment the selected result.")
        self.summaryLabel.setWordWrap(True)

        # --- what to do with the committed objects ------------------------ #
        self.prefixEdit = _narrow(QtWidgets.QLineEdit("Seg"))
        self.prefixEdit.setToolTip(
            "ROIs added to the ROI manager are named with this prefix and a number."
        )
        self.addRoisButton = QtWidgets.QPushButton("Add ROIs", icon=improcessIcon('roi-manager'))
        self.addRoisButton.setToolTip(
            "Add each object of the last segmentation to the ROI manager as an ROI."
        )
        self.exportButton = QtWidgets.QToolButton()
        self.exportButton.setText("Export")
        self.exportButton.setToolTip("Save the last segmentation's object table.")
        self.exportButton.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self.exportButton.setToolButtonStyle(QtCore.Qt.ToolButtonTextOnly)
        exportMenu = QtWidgets.QMenu(self.exportButton)
        self.exportCsvAction = exportMenu.addAction("Object table (CSV)…")
        self.exportCsvAction.setToolTip("Area, bounds and intensity of each object.")
        self.exportJsonAction = exportMenu.addAction("Labels and table (JSON)…")
        self.exportJsonAction.setToolTip("The label image, the object table and the settings used.")
        self.exportButton.setMenu(exportMenu)
        output = QtWidgets.QHBoxLayout()
        output.setContentsMargins(0, 0, 0, 0)
        prefixLabel = QtWidgets.QLabel("Name")
        prefixLabel.setToolTip(self.prefixEdit.toolTip())
        output.addWidget(prefixLabel)
        self._align_label_columns(
            list(self._rowLabels.values()),
            [
                self.cleanupSection.form.labelForField(field)
                for field in (self.smoothSpin, self.backgroundSpin, self.morphologySpin)
            ],
        )
        output.addWidget(self.prefixEdit, 1)
        output.addWidget(self.addRoisButton)
        output.addWidget(self.exportButton)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(PANEL_MARGIN_PX, PANEL_MARGIN_PX, PANEL_MARGIN_PX, PANEL_MARGIN_PX)
        layout.setSpacing(PANEL_SPACING_PX)
        layout.addLayout(form)
        layout.addWidget(self.cleanupSection)
        layout.addLayout(showRow)
        layout.addLayout(buttons)
        layout.addWidget(self.histogramPlot)
        layout.addWidget(self.summaryLabel)
        layout.addWidget(_separator())
        layout.addLayout(output)
        layout.addStretch()

        self._liveTimer = self._previewControls.liveTimer
        self._previewControls.sigPreview.connect(self._update_preview)
        self._previewControls.sigClear.connect(self._clear_preview)

        self.runButton.clicked.connect(self.run)
        self.addRoisButton.clicked.connect(self.add_rois_to_manager)
        self.exportCsvAction.triggered.connect(self.export_csv)
        self.exportJsonAction.triggered.connect(self.export_json)
        self.methodCombo.currentIndexChanged.connect(self._update_manual_enabled)
        self.roiCombo.currentIndexChanged.connect(self._update_region_rows)
        self.opacitySpin.valueChanged.connect(self._apply_preview_opacity)
        for spin in (
            self.thresholdSpin, self.localBlockSpin, self.localOffsetSpin,
            self.watershedDistanceSpin, self.minAreaSpin, self.smoothSpin,
            self.backgroundSpin, self.morphologySpin,
        ):
            spin.valueChanged.connect(self._settings_changed)
        for check in (self.fillHolesCheck, self.clearBorderCheck):
            check.toggled.connect(self._settings_changed)
        for combo in (self.methodCombo, self.roiCombo, self.roiModeCombo, self.previewModeCombo):
            combo.currentIndexChanged.connect(self._settings_changed)

        self._update_manual_enabled()
        self.refreshROIChoices()
        self._update_cleanup_title()
        self._update_region_actions()
        # Connected for the panel's lifetime rather than while a checkbox is
        # ticked: their job now is to drop a preview that no longer matches the
        # view, which matters whenever one is on screen.
        self._connect_viewer_events()

    @staticmethod
    def _configureForm(form: QtWidgets.QFormLayout) -> None:
        """Short labels on the left, fields that take the remaining width."""
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.DontWrapRows)
        form.setLabelAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)

    def _align_label_columns(self, labels, indentedLabels) -> None:
        """One label width for every row, so the fields line up.

        ``indentedLabels`` sit in the clean-up section, whose rows are
        indented; they are that much narrower so their fields start at the
        same x as the others.
        """
        indent = self.cleanupSection.form.contentsMargins().left()
        width = max(
            [label.sizeHint().width() for label in labels]
            + [label.sizeHint().width() + indent for label in indentedLabels]
        )
        for label in labels:
            label.setMinimumWidth(width)
        for label in indentedLabels:
            label.setMinimumWidth(width - indent)

    # -- what the controls ask for ----------------------------------------

    def _method(self) -> str:
        """The selected method's id (``"otsu"``, ``"manual"`` ...)."""
        combo = self.methodCombo
        data = getattr(combo, "currentData", None)
        method = data() if callable(data) else None
        return str(method or combo.currentText())

    def _settings_changed(self, *_args) -> None:
        """A setting changed: recompute the preview soon if *Live* is on."""
        self._update_cleanup_title()
        self._schedule_live_preview()

    def _live_enabled(self) -> bool:
        check = self.__dict__.get("liveCheck")
        return bool(check is not None and check.isChecked())

    def _schedule_live_preview(self) -> None:
        timer = self.__dict__.get("_liveTimer")
        if timer is not None and self._live_enabled():
            timer.start()

    def _update_cleanup_title(self) -> None:
        """Say on the collapsed header how many clean-up steps are on."""
        section = self.__dict__.get("cleanupSection")
        if section is None:
            return
        active = sum((
            self.smoothSpin.value() > 0,
            self.backgroundSpin.value() > 0,
            self.morphologySpin.value() > 0,
            self.fillHolesCheck.isChecked(),
            self.clearBorderCheck.isChecked(),
        ))
        section.setTitle(f"Clean-up ({active} on)" if active else "Clean-up")

    def _preview_opacity(self, preview_mode: str) -> float:
        spin = self.__dict__.get("opacitySpin")
        if spin is not None:
            return spin.value() / PERCENT
        return MASK_PREVIEW_OPACITY if preview_mode == "mask" else LABELS_PREVIEW_OPACITY

    def _apply_preview_opacity(self, *_args) -> None:
        layer = self._get_preview_layer()
        if layer is not None:
            try:
                layer.opacity = self._preview_opacity(self._preview_mode())
            except Exception:
                pass

    def _update_region_actions(self) -> None:
        """Add ROIs / Export work on the last committed segmentation; the
        button says how many objects that is."""
        button = self.__dict__.get("addRoisButton")
        if button is None:
            return
        regions = getattr(self._last_analysis, "regions", None)
        if regions is None:
            button.setText("Add ROIs")
        else:
            button.setText(f"Add {len(regions)} ROI" + ("" if len(regions) == 1 else "s"))
        _compact(button)
        button.setEnabled(regions is not None)
        self.exportButton.setEnabled(regions is not None)

    def _set_histogram_visible(self, visible: bool) -> None:
        setter = getattr(self.histogramPlot, "setVisible", None)
        if callable(setter):
            setter(bool(visible))

    def run(self) -> None:
        """Commit button: segment the current result and emit sigRunRequested.
        
        The processor extracts the 2D plane itself (_extract_2d), so we segment
        the whole current result. The preview operates on the active layer (visual
        tuning); commit segments the current result.
        """
        if self._currentResult is None:
            self.summaryLabel.setText("No result selected. Load or create a result first.")
            return
        # The preview on screen stays (it is what was tuned); one still being
        # computed is not wanted any more.
        self._drop_pending_preview()
        try:
            self.sigRunRequested.emit(self._currentResult, self.parameterValues())
        except Exception as exc:
            self.summaryLabel.setText(str(exc))

    def setCurrentResult(self, result):
        """Conform to result-processor widget contract: store the current result."""
        from imswitch.improcess.processors.segmentation.result import SegmentationResult
        
        self._currentResult = result
        self.refreshROIChoices()
        # A preview computed against the previous result describes that one.
        self._invalidate_preview()
        # Enable/disable Segment button based on whether result has image data
        has_image = result is not None and hasattr(result, 'data') and result.data is not None
        # Only an image: a spot table or a label image has data too, and
        # "segmenting" it made a nonsense result out of a (points x columns) grid.
        applies = has_image and bool(SegmentationProcessor().accepts(result))
        self._allowRun(applies)
        if has_image and not applies:
            self.summaryLabel.setText(
                f"Segmentation needs an image; the current result is a "
                f"{getattr(result, 'kind', 'non-image')} result."
            )
        
        # Capture analysis from SegmentationResult for ROI export
        if isinstance(result, SegmentationResult):
            self._last_analysis = getattr(result, "analysis", None)
        else:
            # Non-segmentation result: clear cached analysis
            # (ROI export will show "Run segmentation first.")
            self._last_analysis = None
        self._update_region_actions()

    def _allowRun(self, allowed: bool) -> None:
        """Whether Run may be pressed, were nothing running."""
        # Read through __dict__: a widget built without its __init__ (tests do)
        # has no run state, and a plain getattr on it raises.
        state = self.__dict__.get("_runState")
        if state is None:
            self.runButton.setEnabled(allowed)
        else:
            state.setRunEnabled(allowed)

    def isRunning(self) -> bool:
        return self._runState.running

    def setRunning(self, running: bool) -> None:
        """Show that a run is going (Run off, Cancel on) or that it ended."""
        self._runState.setRunning(running)

    def setStatusText(self, text: str):
        """Conform to result-processor widget contract: forward to summaryLabel."""
        self.summaryLabel.setText(text)

    def parameterValues(self) -> dict:
        """Conform to result-processor widget contract: return current params.

        Keys MUST match SegmentationProcessor.apply()'s param contract
        (threshold_method/threshold_value/smooth_sigma/background_radius/
        morphology_radius/...), otherwise the processor silently falls back to
        its defaults and the panel's controls are ignored on commit.
        """
        from imswitch.improcess.analysis.roi_restriction import ROI_PARAM

        restriction = self._restriction()
        params = {
            "threshold_method": self._method(),
            "threshold_value": self.thresholdSpin.value(),
            "min_area": self.minAreaSpin.value(),
            "smooth_sigma": self.smoothSpin.value(),
            "background_radius": self.backgroundSpin.value(),
            "morphology_radius": self.morphologySpin.value(),
            "fill_holes": self.fillHolesCheck.isChecked(),
            "clear_border": self.clearBorderCheck.isChecked(),
            "local_block_size": self.localBlockSpin.value(),
            "local_offset": self.localOffsetSpin.value(),
            "watershed_min_distance": self.watershedDistanceSpin.value(),
        }
        if restriction is not None:
            params[ROI_PARAM] = restriction
        plane = self._plane_indices()
        if plane:
            params["axis_indices"] = plane
        return params

    def _plane_indices(self) -> str:
        """The plane on screen as ``Label=index`` for the processor.

        The preview segments the plane the viewer shows; without this the
        commit would segment plane 0 of every other axis, a different image
        from the one that was tuned.
        """
        result = self._currentResult
        data = getattr(result, "data", None)
        if data is None or np.ndim(data) <= 2:
            return ""
        shape = np.shape(data)
        labels = axis_labels_for_data(result, np.empty((0,) * len(shape)))
        step = self._current_step(len(shape))
        return ", ".join(
            f"{labels[axis]}={min(max(step[axis], 0), shape[axis] - 1)}"
            for axis in range(len(shape) - 2)
        )

    def setRoiManagerWidget(self, roiManagerWidget) -> None:
        """Wire (or rewire) the ROI Manager dependency at runtime.

        Called by the main view after a runtime-loaded ROI manager dock comes
        up so 'Push to ROI manager' starts working without restarting the app.
        """
        self._roiManagerWidget = roiManagerWidget
        self.refreshROIChoices()

    def add_rois_to_manager(self) -> None:
        if self._last_analysis is None:
            self.summaryLabel.setText("Run segmentation first.")
            return
        if self._roiManagerWidget is None:
            self.summaryLabel.setText("ROI Manager panel is not enabled.")
            return
        prefix = self.prefixEdit.text().strip() or "Seg"
        count = self._roiManagerWidget.add_rois(self._last_analysis.rois(name_prefix=prefix))
        self.summaryLabel.setText(f"Added {count} ROI(s) to ROI Manager.")

    def export_csv(self) -> None:
        if self._last_analysis is None:
            self.summaryLabel.setText("Run segmentation first.")
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Segmentation Regions",
            "",
            "CSV files (*.csv)",
        )
        if path:
            self.write_csv(Path(path))
            self.summaryLabel.setText(f"Exported {len(self._last_analysis.regions)} region(s).")

    def export_json(self) -> None:
        if self._last_analysis is None:
            self.summaryLabel.setText("Run segmentation first.")
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Segmentation",
            "",
            "JSON files (*.json)",
        )
        if path:
            self.write_json(Path(path))
            self.summaryLabel.setText(f"Exported {len(self._last_analysis.regions)} region(s).")

    def write_csv(self, path: Path) -> None:
        if self._last_analysis is None:
            raise ValueError("Run segmentation first")
        rows = self._last_analysis.region_rows()
        fieldnames = ["label", "area_pixels", "bounds", "mean_intensity", "max_intensity"]
        with Path(path).open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    def write_json(self, path: Path) -> None:
        if self._last_analysis is None:
            raise ValueError("Run segmentation first")
        payload = {
            "metadata": self._last_analysis.metadata,
            "regions": self._last_analysis.region_rows(),
            "labels": self._last_analysis.labels.tolist(),
        }
        with Path(path).open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)

    def _update_manual_enabled(self, *_args) -> None:
        """Show only the selected method's own settings."""
        method = self._method()
        self._set_row_visible(self.thresholdSpin, method == "manual")
        self._set_row_visible(self.localBlockSpin, method == "local")
        self._set_row_visible(self.localOffsetSpin, method == "local")
        self._set_row_visible(self.watershedDistanceSpin, method == "watershed")

    def _update_region_rows(self, *_args) -> None:
        """*Outside* only matters once a region is chosen."""
        self._set_row_visible(self.roiModeCombo, self.roiCombo.currentData() is not None)

    def _set_row_visible(self, field, visible: bool) -> None:
        """Show or hide a row of the settings grid, label and all."""
        labels = self.__dict__.get("_rowLabels")
        if labels is None:
            # Built without its layout (tests): enabling is all there is.
            field.setEnabled(visible)
            return
        labels[field].setVisible(visible)
        field.setVisible(visible)

    # -- segmenting inside a region --------------------------------------

    def refreshROIChoices(self) -> None:
        """Re-offer the ROI manager's visible ROIs with an extent."""
        from imswitch.imcommon.algorithms.roi_geometry import roi_capabilities

        rois = []
        panel = self._roiManagerWidget
        if panel is not None:
            try:
                rois = [
                    roi for roi in panel.rois()
                    if roi.visible and roi_capabilities(roi.roi_type).is_area
                ]
            except Exception:
                rois = []
        self._rois = rois

        current = self.roiCombo.currentData()
        self.roiCombo.blockSignals(True)
        self.roiCombo.clear()
        self.roiCombo.addItem("Whole image", None)
        for roi in rois:
            self.roiCombo.addItem(f"{roi.name} ({roi.roi_type})", roi.uid)
        if current is not None:
            self.roiCombo.setCurrentIndex(max(0, self.roiCombo.findData(current)))
        self.roiCombo.blockSignals(False)
        self.roiCombo.setEnabled(bool(rois))
        self.roiModeCombo.setEnabled(bool(rois))
        if "_rowLabels" in self.__dict__:
            self._update_region_rows()

    def selectedROIs(self) -> list:
        uid = self.roiCombo.currentData()
        if uid is None:
            return []
        return [roi for roi in self._rois if roi.uid == uid]

    def _restriction(self):
        """The P-R restriction this panel is asking for, or None.

        The same object the generic processor panel builds, so the commit path
        applies it through the machinery that already records which ROI set
        produced a result -- rather than this panel inventing a second way to
        crop.
        """
        from imswitch.improcess.analysis.roi_restriction import ROIRestriction

        rois = self.selectedROIs()
        if not rois:
            return None
        panel = self._roiManagerWidget
        active = getattr(panel, "active_set", None)
        active = active() if callable(active) else None
        return ROIRestriction(
            rois=tuple(rois),
            mode=str(self.roiModeCombo.currentData() or "mask"),
            set_uid=str(getattr(active, "uid", "")),
            set_name=str(getattr(active, "name", "")),
            set_revision=int(getattr(active, "revision", 0) or 0),
        )

    def _restrict_preview_image(self, image):
        """``(image_to_segment, mask_of_pixels_considered)``.

        Masked-out pixels become NaN rather than zero. The thresholders ignore
        non-finite values, so the level is computed from the region's own
        pixels -- which is the point of restricting at all. Zeros would instead
        add a large dark population and drag every automatic threshold down.
        """
        import numpy as np

        self._preview_offset = (0, 0)
        rois = self.selectedROIs()
        if not rois:
            return image, None
        from imswitch.imcommon.algorithms.roi_geometry import roi_mask

        mask = np.zeros(image.shape, dtype=bool)
        for roi in rois:
            mask |= roi_mask(roi, image.shape)
        if not mask.any():
            return image, None
        if str(self.roiModeCombo.currentData() or "mask") == "crop":
            rows = np.flatnonzero(mask.any(axis=1))
            cols = np.flatnonzero(mask.any(axis=0))
            window = (slice(rows[0], rows[-1] + 1), slice(cols[0], cols[-1] + 1))
            # Where the crop sits in the full frame. The preview overlay is a
            # smaller array than the image it describes, so without this it
            # would be drawn at the origin -- labels for one part of the frame
            # sitting over another.
            self._preview_offset = (int(rows[0]), int(cols[0]))
            return np.asarray(image[window], dtype=float), mask[window]
        restricted = np.asarray(image, dtype=float).copy()
        restricted[~mask] = np.nan
        return restricted, mask

    def _preview_translate(self, layer) -> list[float]:
        """Where to draw the preview, in world units.

        Zero unless the preview was cropped to a region, in which case the
        overlay covers only part of the frame and has to be placed where that
        part actually is.
        """
        offset = getattr(self, "_preview_offset", (0, 0))
        scale = self._spatial_layer_scale(layer)
        return [float(offset[0]) * scale[0], float(offset[1]) * scale[1]]

    # -- the intensity histogram ------------------------------------------

    def _update_histogram(self, image, threshold) -> None:
        """Counts of the pixels the preview considered, and where it cut.

        The pixels *considered*, not the whole frame: with a region selected
        those differ, and a histogram of everything would not explain the
        threshold that was chosen.
        """
        from imswitch.improcess.analysis.segmentation_preview import histogram_of

        self._draw_histogram(histogram_of(image), threshold)

    def _draw_histogram(self, histogram, threshold) -> None:
        """Draw ``(counts, edges)`` (None: hide the plot) with the threshold marked."""
        self.histogramPlot.clear()
        self._thresholdLine = None
        if histogram is None:
            self._set_histogram_visible(False)
            return
        counts, edges = histogram
        self._set_histogram_visible(True)
        # stepMode draws the bars against bin *edges*, so the plot shows where
        # each count actually sits rather than at a bin's midpoint.
        self.histogramPlot.plot(
            edges, counts, stepMode="center", fillLevel=0,
            brush=HISTOGRAM_BRUSH, pen=pg.mkPen(HISTOGRAM_PEN),
        )
        if threshold is not None and np.isfinite(threshold):
            self._thresholdLine = pg.InfiniteLine(
                pos=float(threshold), angle=90,
                pen=pg.mkPen(THRESHOLD_LINE_COLOR, width=THRESHOLD_LINE_WIDTH),
                label=f"{float(threshold):.4g}",
                labelOpts={"position": THRESHOLD_LABEL_POSITION, "color": THRESHOLD_LINE_COLOR},
            )
            self.histogramPlot.addItem(self._thresholdLine)

    def _hide_preview(self) -> None:
        self._drop_pending_preview()
        self._changing_own_layers = True
        try:
            self._remove_preview_layer()
        finally:
            self._changing_own_layers = False
        self.histogramPlot.clear()
        self._set_histogram_visible(False)
        self._thresholdLine = None

    def _clear_preview(self) -> None:
        """**Clear**: remove the preview and stop *Live* from bringing it back."""
        live = self.__dict__.get("liveCheck")
        if live is not None:
            live.setChecked(False)
        self._hide_preview()
        self.summaryLabel.setText(PREVIEW_CLEARED_TEXT)

    def _invalidate_preview(self) -> None:
        """Drop a preview that no longer describes what is on screen.

        A preview left lying over a different slice or a different layer is
        not merely stale -- it is a labelling of one image drawn on top of
        another. Without *Live*, removing it and saying so leaves the
        recomputation to the user; with *Live*, a new preview follows shortly.
        One still being computed for the old view is dropped the same way.
        """
        pending = self._pending_preview is not None
        if not self._has_preview_layer() and not pending:
            return
        self._hide_preview()
        self.summaryLabel.setText(VIEW_CHANGED_TEXT)

    # -- computing the preview (off the GUI thread) ------------------------

    def setPreviewInBackground(self, on: bool) -> None:
        """A controller computes this panel's previews off the GUI thread."""
        self._previewInBackground = bool(on)

    def isPreviewPending(self) -> bool:
        """Whether a preview was asked for and has not come back yet."""
        return self._pending_preview is not None

    def _drop_pending_preview(self) -> None:
        """Forget the preview being computed; its result will be ignored."""
        if self._pending_preview is None:
            return
        self._pending_preview = None
        if self._previewInBackground:
            self.sigPreviewCancelRequested.emit()

    def _preview_request(self):
        """Snapshot what a preview needs, on the GUI thread, or None (said why).

        The plane is copied: the worker must not read an array the viewer may
        replace or rewrite while it computes.
        """
        layer = self._active_image_layer()
        image = self._image_2d_from_layer(layer)
        if image is None:
            self.summaryLabel.setText("Preview: no image layer selected.")
            return None
        try:
            method = self._method()
            image, considered = self._restrict_preview_image(np.array(image, copy=True))
            params = {
                "threshold_method": method,
                "threshold_value": self.thresholdSpin.value() if method == "manual" else None,
                "min_area": self.minAreaSpin.value(),
                "smooth_sigma": self.smoothSpin.value(),
                "background_radius": self.backgroundSpin.value(),
                "morphology_radius": self.morphologySpin.value(),
                "fill_holes": self.fillHolesCheck.isChecked(),
                "clear_border": self.clearBorderCheck.isChecked(),
                "local_block_size": self.localBlockSpin.value(),
                "local_offset": self.localOffsetSpin.value(),
                "watershed_min_distance": self.watershedDistanceSpin.value(),
            }
        except Exception as exc:
            self.summaryLabel.setText(str(exc))
            return None
        return _PreviewRequest(
            layer=layer,
            image=image,
            params=params,
            job=SegmentationPreview(self._preview_mode(), considered),
            offset=tuple(getattr(self, "_preview_offset", (0, 0))),
        )

    def _update_preview(self) -> None:
        """**Preview**: ask for a preview of the plane on screen.

        With a controller the computation runs off the GUI thread and the panel
        stays responsive (the status line says a preview is being computed);
        a newer request supersedes this one. Without one it runs inline.
        """
        request = self._preview_request()
        if request is None:
            return
        self._pending_preview = request
        if self._previewInBackground:
            self.summaryLabel.setText(COMPUTING_PREVIEW_TEXT)
            self.sigPreviewRequested.emit(request.job, [request.image], request.params)
            return
        self.previewFinished(execute_preview(request.job, [request.image], request.params, None))

    def previewFinished(self, outcome) -> None:
        """The answer to the newest ``sigPreviewRequested``; draw it, on the GUI thread.

        Ignored when the panel no longer wants it (the view changed, Clear, a
        run). Errors go to the status line.
        """
        request, self._pending_preview = self._pending_preview, None
        if request is None:
            return
        if outcome.cancelled:
            self.summaryLabel.setText("Preview cancelled.")
            return
        if outcome.failures:
            self.summaryLabel.setText(str(outcome.failures[0][1]))
            return
        if not outcome.results:
            self.summaryLabel.setText("The preview produced nothing.")
            return
        output = outcome.results[0]
        analysis = output.analysis
        try:
            self._preview_offset = request.offset
            self._last_preview_threshold = float(analysis.threshold)
            self._draw_histogram(output.histogram, analysis.threshold)
            preview_mode = output.preview_mode
            preview_data = output.preview_data
            self._changing_own_layers = True
            try:
                self._show_preview_layer(request.layer, analysis, preview_mode, preview_data)
            finally:
                self._changing_own_layers = False
            count = len(analysis.regions)
            if preview_mode == "mask":
                foreground = int(np.count_nonzero(preview_data))
                share = PERCENT * foreground / max(1, preview_data.size)
                self.summaryLabel.setText(
                    f"Preview mask: {share:.1f} % foreground, {count} region(s) "
                    f"at threshold {analysis.threshold:.6g}."
                )
            else:
                self.summaryLabel.setText(
                    f"Preview: {count} region(s) at threshold {analysis.threshold:.6g}."
                )
        except Exception as exc:
            self.summaryLabel.setText(str(exc))

    def closeEvent(self, event) -> None:
        # A closed panel must not leave a preview computing for nobody.
        self._drop_pending_preview()
        self._liveTimer.stop()
        super().closeEvent(event)

    def _show_preview_layer(self, layer, analysis, preview_mode, preview_data) -> None:
        """Add the preview layer, or update the one already in the viewer."""
        preview_name = self._current_preview_layer_name(preview_mode)
        self._remove_inactive_preview_layers(preview_name)
        preview_layer = self._get_preview_layer(preview_name)
        preview_metadata = {
            "axis_labels": ["Y", "X"],
            "scale_unit": self._layer_scale_unit(layer),
            "segmentation": analysis.metadata,
            "preview_mode": preview_mode,
        }
        if preview_layer is None:
            # napari activates freshly added layers; restore the previous
            # active layer so the preview never becomes its own source.
            try:
                prev_active = self._viewer.layers.selection.active
            except Exception:
                prev_active = None
            if preview_mode == "mask":
                self._viewer.add_image(
                    preview_data,
                    name=preview_name,
                    scale=self._spatial_layer_scale(layer),
                    translate=self._preview_translate(layer),
                    opacity=self._preview_opacity(preview_mode),
                    colormap=MASK_PREVIEW_COLORMAP,
                    blending="translucent",
                    metadata=preview_metadata,
                )
            else:
                self._viewer.add_labels(
                    preview_data,
                    name=preview_name,
                    scale=self._spatial_layer_scale(layer),
                    translate=self._preview_translate(layer),
                    opacity=self._preview_opacity(preview_mode),
                    metadata=preview_metadata,
                )
            if prev_active is not None:
                try:
                    self._viewer.layers.selection.active = prev_active
                except Exception:
                    pass
        else:
            preview_layer.data = preview_data
            preview_layer.scale = self._spatial_layer_scale(layer)
            try:
                preview_layer.translate = self._preview_translate(layer)
            except Exception:
                pass
            try:
                preview_layer.metadata = preview_metadata
            except Exception:
                pass

    def _on_view_changed(self) -> None:
        """The slice or the active layer changed; drop a preview that is now stale.

        Changes the panel makes itself (adding its preview layer, putting the
        source layer back as the active one) are not a change of view.
        """
        if self._changing_own_layers:
            return
        self._invalidate_preview()
        # With *Live* on, the preview follows the view instead of going away.
        self._schedule_live_preview()

    def _connect_viewer_events(self) -> None:
        try:
            if self._dims_connection is None:
                self._dims_connection = self._viewer.dims.events.current_step.connect(
                    lambda _: self._on_view_changed()
                )
        except Exception:
            pass
        try:
            if self._layer_selection_connection is None:
                self._layer_selection_connection = self._viewer.layers.selection.events.active.connect(
                    lambda _: self._on_view_changed()
                )
        except Exception:
            pass

    def _disconnect_viewer_events(self) -> None:
        try:
            if self._dims_connection is not None:
                self._viewer.dims.events.current_step.disconnect(self._dims_connection)
                self._dims_connection = None
        except Exception:
            pass
        try:
            if self._layer_selection_connection is not None:
                self._viewer.layers.selection.events.active.disconnect(self._layer_selection_connection)
                self._layer_selection_connection = None
        except Exception:
            pass

    def _preview_layer_names(self) -> tuple[str, str]:
        return (self._preview_layer_name, self._binary_preview_layer_name)

    def _preview_mode(self) -> str:
        combo = getattr(self, "previewModeCombo", None)
        try:
            text = str(combo.currentText()).strip().lower()
        except Exception:
            text = ""
        return "mask" if "mask" in text or "binar" in text else "labels"

    def _current_preview_layer_name(self, preview_mode: str | None = None) -> str:
        mode = preview_mode or self._preview_mode()
        return self._binary_preview_layer_name if mode == "mask" else self._preview_layer_name

    @staticmethod
    def _preview_data_for_analysis(analysis: SegmentationAnalysis, preview_mode: str) -> np.ndarray:
        return preview_data_for_analysis(analysis, preview_mode)

    def _get_preview_layer(self, name: str | None = None):
        names = (name,) if name is not None else self._preview_layer_names()
        try:
            for layer in self._viewer.layers:
                if getattr(layer, "name", "") in names:
                    return layer
        except Exception:
            pass
        return None

    def _has_preview_layer(self) -> bool:
        return self._get_preview_layer() is not None

    def _remove_preview_layer(self) -> None:
        try:
            for preview_name in self._preview_layer_names():
                preview_layer = self._get_preview_layer(preview_name)
                if preview_layer is not None:
                    self._viewer.layers.remove(preview_layer)
        except Exception:
            pass

    def _remove_inactive_preview_layers(self, active_name: str) -> None:
        try:
            for preview_name in self._preview_layer_names():
                if preview_name == active_name:
                    continue
                preview_layer = self._get_preview_layer(preview_name)
                if preview_layer is not None:
                    self._viewer.layers.remove(preview_layer)
        except Exception:
            pass

    def _current_image_2d(self):
        layer = self._active_image_layer()
        return self._image_2d_from_layer(layer)

    def _image_2d_from_layer(self, layer):
        if layer is None:
            return None
        data = np.asarray(layer.data)
        if data.ndim < 2:
            return None
        if data.ndim == 2:
            return data
        step = self._current_step(data.ndim)
        indexer = []
        for axis, size in enumerate(data.shape):
            if axis >= data.ndim - 2:
                indexer.append(slice(None))
            else:
                indexer.append(min(max(step[axis], 0), size - 1))
        return np.asarray(data[tuple(indexer)])

    @staticmethod
    def _spatial_layer_scale(layer) -> list[float]:
        try:
            scale = [float(value) for value in layer.scale]
        except Exception:
            scale = []
        if len(scale) >= 2:
            return scale[-2:]
        return [1.0, 1.0]

    @staticmethod
    def _layer_scale_unit(layer) -> str:
        try:
            unit = layer.metadata.get("scale_unit", None)
        except Exception:
            unit = None
        return str(unit or "px")

    def _current_step(self, ndim: int) -> tuple[int, ...]:
        try:
            step = tuple(int(v) for v in self._viewer.dims.current_step)
        except Exception:
            step = ()
        if len(step) < ndim:
            step = (*step, *(0 for _ in range(ndim - len(step))))
        return step

    def _active_image_layer(self):
        # Preview layers must never be picked as a segmentation source.
        return active_image_layer(
            self._viewer, exclude_names=self._preview_layer_names()
        )
