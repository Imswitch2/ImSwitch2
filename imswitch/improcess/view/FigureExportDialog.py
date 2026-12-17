"""The *Export figure* dialog: the displayed image as SVG, PDF, PNG or TIFF.

Reads what the viewer shows (see :mod:`~imswitch.improcess.model.figure_capture`)
each time an option changes, shows a small preview, and writes the file with
:func:`~imswitch.improcess.model.figure_export.export_figure`. The layout fits
a 340 px wide dialog: a form of short labels, details in tooltips.

The figure's scale bar is its own; napari's on-screen scale bar toggle is not
touched.
"""

from __future__ import annotations

import os
import weakref
from pathlib import Path

import numpy as np
from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model.errortext import describeError
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.model.annotations import annotations_of, display_unit
from imswitch.improcess.model.figure_capture import CaptureError, capture_viewer
from imswitch.improcess.model.figure_export import (
    CORNERS,
    DEFAULT_DPI,
    DEFAULT_FONT_SIZE_PT,
    DEFAULT_PIXEL_SCALE,
    DEFAULT_SCALEBAR_THICKNESS_PT,
    DEFAULT_WIDTH_MM,
    FORMAT_SUFFIXES,
    MAX_DPI,
    MAX_PIXEL_SCALE,
    MIN_DPI,
    MM_PER_INCH,
    POINTS_PER_INCH,
    ColorBarSpec,
    FigureSize,
    LegendSpec,
    ScaleBarSpec,
    compute_layout,
    export_figure,
    rasterize,
    scale_bar_length,
)

#: The dialog is built for this width (a docked panel's).
DIALOG_WIDTH_PX = 340
#: Width of the preview thumbnail, in screen pixels.
PREVIEW_WIDTH_PX = 300
PREVIEW_MAX_HEIGHT_PX = 180
#: Options settle for this long before the preview is redrawn.
PREVIEW_DELAY_MS = 200
MIN_WIDTH_MM = 10.0
MAX_WIDTH_MM = 1000.0
WIDTH_DECIMALS = 1
MAX_SCALEBAR_LENGTH = 1e9
SCALEBAR_DECIMALS = 4
MIN_FONT_PT = 4.0
MAX_FONT_PT = 72.0
MIN_THICKNESS_PT = 0.5
MAX_THICKNESS_PT = 20.0
COLOR_SWATCH_PX = 16
#: Characters a number box keeps visible at minimum.
SPIN_MIN_CHARS = 9

FORMAT_CHOICES = (
    ("svg", "SVG (vector)"),
    ("pdf", "PDF (vector)"),
    ("png", "PNG (image)"),
    ("tiff", "TIFF (image)"),
)
FORMAT_FILTERS = {
    "svg": "SVG figure (*.svg)",
    "pdf": "PDF figure (*.pdf)",
    "png": "PNG image (*.png)",
    "tiff": "TIFF image (*.tif *.tiff)",
}
BACKGROUND_CHOICES = (("black", "Black"), ("white", "White"), ("transparent", "Transparent"))
CORNER_LABELS = {
    "top-left": "Top left",
    "top-right": "Top right",
    "bottom-left": "Bottom left",
    "bottom-right": "Bottom right",
}


def _combo(choices, tooltip: str) -> QtWidgets.QComboBox:
    combo = QtWidgets.QComboBox()
    for value, label in choices:
        combo.addItem(label, value)
    combo.setToolTip(tooltip)
    combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
    return combo


def _spin(minimum, maximum, value, *, decimals=0, suffix="", tooltip="") -> QtWidgets.QAbstractSpinBox:
    spin = QtWidgets.QDoubleSpinBox() if decimals else QtWidgets.QSpinBox()
    if decimals:
        spin.setDecimals(decimals)
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    spin.setSuffix(suffix)
    spin.setToolTip(tooltip)
    spin.setKeyboardTracking(False)
    # Sized for a few digits and the suffix, not for the widest value of the
    # range, so two boxes share a row of a 340 px dialog.
    spin.setMinimumWidth(spin.fontMetrics().averageCharWidth() * SPIN_MIN_CHARS)
    spin.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
    return spin


class ColorButton(QtWidgets.QToolButton):
    """A small button showing a colour; clicking it opens a colour picker."""

    sigColorChanged = QtCore.Signal(str)

    def __init__(self, color: str = "#ffffff", text: str = "Colour", parent=None):
        super().__init__(parent)
        self._color = color
        self.setText(text)
        self.setAccessibleName(text)
        self.setToolTip(f"{text}: click to choose")
        self.clicked.connect(self._choose)
        self._paint()

    def color(self) -> str:
        return self._color

    def setColor(self, color: str) -> None:
        if QtGui.QColor(color).isValid() and color != self._color:
            self._color = QtGui.QColor(color).name()
            self._paint()
            self.sigColorChanged.emit(self._color)

    def _paint(self) -> None:
        pixmap = QtGui.QPixmap(COLOR_SWATCH_PX, COLOR_SWATCH_PX)
        pixmap.fill(QtGui.QColor(self._color))
        self.setIcon(QtGui.QIcon(pixmap))
        self.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)

    def _choose(self) -> None:
        color = QtWidgets.QColorDialog.getColor(QtGui.QColor(self._color), self, self.text())
        if color.isValid():
            self.setColor(color.name())


class FigureExportDialog(QtWidgets.QDialog):
    """Export the displayed image, with overlays and annotations, as a figure."""

    sigExported = QtCore.Signal(str)

    def __init__(self, viewer, *, resultProvider=None, parent=None):
        super().__init__(parent)
        self._logger = initLogger(self, tryInheritParent=False)
        self.setWindowTitle("Export figure")
        self.setModal(False)
        self._viewer = viewer
        self._resultProvider = resultProvider or (lambda: None)
        self._folder = ""
        self._previewTimer = QtCore.QTimer(self)
        self._previewTimer.setSingleShot(True)
        self._previewTimer.setInterval(PREVIEW_DELAY_MS)
        self._previewTimer.timeout.connect(self.updatePreview)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.previewLabel = QtWidgets.QLabel("No image")
        self.previewLabel.setAlignment(QtCore.Qt.AlignCenter)
        self.previewLabel.setMinimumHeight(PREVIEW_MAX_HEIGHT_PX // 2)
        self.previewLabel.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        self.previewLabel.setToolTip("Preview of the exported figure")
        self.previewLabel.setAccessibleName("Figure preview")
        layout.addWidget(self.previewLabel)

        form = QtWidgets.QFormLayout()
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.DontWrapRows)
        form.setLabelAlignment(QtCore.Qt.AlignRight)
        layout.addLayout(form)

        self.formatCombo = _combo(
            FORMAT_CHOICES,
            "SVG and PDF keep text, shapes and the scale bar as vectors and embed the "
            "image pixel for pixel; PNG and TIFF are images at the chosen DPI",
        )
        form.addRow("Format", self.formatCombo)

        self.sizeModeCombo = _combo(
            (("width", "Width"), ("pixel_scale", "Pixel scale")),
            "Width: the printed width of the image. Pixel scale: each image pixel "
            "becomes this many output pixels",
        )
        self.sizeModeCombo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        self.widthSpin = _spin(MIN_WIDTH_MM, MAX_WIDTH_MM, DEFAULT_WIDTH_MM,
                               decimals=WIDTH_DECIMALS, suffix=" mm",
                               tooltip="Printed width of the image (a journal column is about 85 mm)")
        self.pixelScaleSpin = _spin(1, MAX_PIXEL_SCALE, DEFAULT_PIXEL_SCALE, suffix=" px",
                                    tooltip="Output pixels per image pixel")
        sizeRow = QtWidgets.QHBoxLayout()
        sizeRow.setSpacing(4)
        sizeRow.addWidget(self.widthSpin, 1)
        sizeRow.addWidget(self.pixelScaleSpin, 1)
        # The mode choice is the row's label ("Width" or "Pixel scale"). Beside
        # a "Size" label, the label, the combo and the spin box together were
        # about as wide as the dialog's 340 px, and wider with a wider font.
        form.addRow(self.sizeModeCombo, sizeRow)
        self.dpiSpin = _spin(MIN_DPI, MAX_DPI, DEFAULT_DPI, suffix=" dpi",
                             tooltip="Resolution: pixels per inch of PNG/TIFF, and the "
                                     "printed size of a pixel scale")
        form.addRow("Resolution", self.dpiSpin)

        self.cropCombo = _combo(
            (("image", "Whole image"), ("view", "Current view")),
            "Export the whole image, or only the part visible in the viewer",
        )
        form.addRow("Area", self.cropCombo)
        self.backgroundCombo = _combo(
            BACKGROUND_CHOICES, "Colour around the image (behind the colour bar)")
        form.addRow("Background", self.backgroundCombo)

        includeBox = QtWidgets.QGroupBox("Include")
        includeGrid = QtWidgets.QGridLayout(includeBox)
        includeGrid.setContentsMargins(6, 4, 6, 4)
        includeGrid.setVerticalSpacing(2)
        self.overlaysCheck = QtWidgets.QCheckBox("Overlays")
        self.overlaysCheck.setToolTip("Visible label masks, ROI outlines and points layers")
        self.annotationsCheck = QtWidgets.QCheckBox("Annotations")
        self.annotationsCheck.setToolTip("The annotations of this result shown on this plane")
        self.scaleBarCheck = QtWidgets.QCheckBox("Scale bar")
        self.scaleBarCheck.setToolTip("A scale bar drawn by the figure (independent of the viewer's)")
        self.legendCheck = QtWidgets.QCheckBox("Channel names")
        self.legendCheck.setToolTip("The names of the channels, written in their colours")
        self.colorBarCheck = QtWidgets.QCheckBox("Colour bar")
        self.colorBarCheck.setToolTip("Colour scale with the display limits (one channel only)")
        for check in (self.overlaysCheck, self.annotationsCheck, self.scaleBarCheck):
            check.setChecked(True)
        for index, check in enumerate((self.overlaysCheck, self.annotationsCheck,
                                       self.scaleBarCheck, self.legendCheck, self.colorBarCheck)):
            includeGrid.addWidget(check, index // 2, index % 2)
        layout.addWidget(includeBox)

        self.scaleBarBox = QtWidgets.QGroupBox("Scale bar")
        barForm = QtWidgets.QFormLayout(self.scaleBarBox)
        barForm.setContentsMargins(6, 4, 6, 4)
        barForm.setVerticalSpacing(2)
        barForm.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        self.barAutoCheck = QtWidgets.QCheckBox("Auto")
        self.barAutoCheck.setChecked(True)
        self.barAutoCheck.setToolTip("Pick a round length about a fifth of the image width")
        self.barLengthSpin = _spin(0.0, MAX_SCALEBAR_LENGTH, 10.0, decimals=SCALEBAR_DECIMALS,
                                   tooltip="Length of the scale bar in the image's unit")
        lengthRow = QtWidgets.QHBoxLayout()
        lengthRow.setSpacing(4)
        lengthRow.addWidget(self.barAutoCheck)
        lengthRow.addWidget(self.barLengthSpin, 1)
        barForm.addRow("Length", lengthRow)
        self.barPositionCombo = _combo([(c, CORNER_LABELS[c]) for c in CORNERS],
                                       "Corner of the image the scale bar sits in")
        self.barPositionCombo.setCurrentIndex(CORNERS.index("bottom-right"))
        self.barColorButton = ColorButton("#ffffff", "Scale bar colour")
        self.barLabelCheck = QtWidgets.QCheckBox("Label")
        self.barLabelCheck.setChecked(True)
        self.barLabelCheck.setToolTip("Write the length above the bar")
        positionRow = QtWidgets.QHBoxLayout()
        positionRow.setSpacing(4)
        positionRow.addWidget(self.barPositionCombo, 1)
        positionRow.addWidget(self.barColorButton)
        positionRow.addWidget(self.barLabelCheck)
        barForm.addRow("Place", positionRow)
        self.barThicknessSpin = _spin(MIN_THICKNESS_PT, MAX_THICKNESS_PT,
                                      DEFAULT_SCALEBAR_THICKNESS_PT, decimals=1, suffix=" pt",
                                      tooltip="Thickness of the bar")
        self.barFontSpin = _spin(MIN_FONT_PT, MAX_FONT_PT, DEFAULT_FONT_SIZE_PT, decimals=1,
                                 suffix=" pt", tooltip="Font size of the scale bar label, "
                                                       "the channel names and the colour bar")
        styleRow = QtWidgets.QHBoxLayout()
        styleRow.setSpacing(4)
        styleRow.addWidget(self.barThicknessSpin, 1)
        styleRow.addWidget(self.barFontSpin, 1)
        barForm.addRow("Style", styleRow)
        layout.addWidget(self.scaleBarBox)

        self.summaryLabel = QtWidgets.QLabel("")
        self.summaryLabel.setWordWrap(True)
        self.summaryLabel.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        layout.addWidget(self.summaryLabel)

        buttons = QtWidgets.QHBoxLayout()
        self.refreshButton = QtWidgets.QPushButton("Refresh", icon=instrumentIcon('refresh'))
        self.refreshButton.setToolTip("Read the viewer again (after changing the slice, "
                                      "contrast or layers)")
        self.exportButton = QtWidgets.QPushButton("Export…", icon=instrumentIcon('export'))
        self.exportButton.setToolTip("Choose a file and write the figure")
        self.exportButton.setDefault(True)
        closeButton = QtWidgets.QPushButton("Close", icon=instrumentIcon('cancel'))
        closeButton.clicked.connect(self.close)
        buttons.addWidget(self.refreshButton)
        buttons.addStretch(1)
        buttons.addWidget(self.exportButton)
        buttons.addWidget(closeButton)
        layout.addLayout(buttons)

        for signal in (
            self.formatCombo.currentIndexChanged, self.sizeModeCombo.currentIndexChanged,
            self.widthSpin.valueChanged, self.pixelScaleSpin.valueChanged,
            self.dpiSpin.valueChanged, self.cropCombo.currentIndexChanged,
            self.backgroundCombo.currentIndexChanged, self.overlaysCheck.toggled,
            self.annotationsCheck.toggled, self.scaleBarCheck.toggled, self.legendCheck.toggled,
            self.colorBarCheck.toggled, self.barAutoCheck.toggled, self.barLengthSpin.valueChanged,
            self.barPositionCombo.currentIndexChanged, self.barColorButton.sigColorChanged,
            self.barThicknessSpin.valueChanged, self.barFontSpin.valueChanged,
            self.barLabelCheck.toggled,
        ):
            signal.connect(self.schedulePreview)
        self.refreshButton.clicked.connect(self.updatePreview)
        self.exportButton.clicked.connect(self.exportInteractive)
        self._syncEnabled()
        self.resize(DIALOG_WIDTH_PX, self.sizeHint().height())

    # -- options ------------------------------------------------------------

    def _syncEnabled(self) -> None:
        pixel_scale = self.sizeModeCombo.currentData() == "pixel_scale"
        self.widthSpin.setVisible(not pixel_scale)
        self.pixelScaleSpin.setVisible(pixel_scale)
        self.scaleBarBox.setEnabled(self.scaleBarCheck.isChecked())
        self.barLengthSpin.setEnabled(not self.barAutoCheck.isChecked())

    def currentFormat(self) -> str:
        return str(self.formatCombo.currentData())

    def setFormat(self, fmt: str) -> None:
        index = self.formatCombo.findData(fmt)
        if index >= 0:
            self.formatCombo.setCurrentIndex(index)

    def _annotations(self):
        return annotations_of(self._resultProvider(), create=False)

    def buildSpec(self):
        """The figure the current options describe (raises CaptureError)."""
        crop_to_view = self.cropCombo.currentData() == "view"
        spec = capture_viewer(
            self._viewer,
            annotations=self._annotations(),
            include_overlays=self.overlaysCheck.isChecked(),
            include_annotations=self.annotationsCheck.isChecked(),
            crop_to_view=crop_to_view,
        )
        spec.size = FigureSize(
            mode=str(self.sizeModeCombo.currentData()),
            width_mm=float(self.widthSpin.value()),
            dpi=float(self.dpiSpin.value()),
            pixel_scale=float(self.pixelScaleSpin.value()),
        )
        spec.background = str(self.backgroundCombo.currentData())
        font = float(self.barFontSpin.value())
        if self.scaleBarCheck.isChecked():
            spec.scale_bar = ScaleBarSpec(
                length=None if self.barAutoCheck.isChecked() else float(self.barLengthSpin.value()),
                position=str(self.barPositionCombo.currentData()),
                color=self.barColorButton.color(),
                thickness_pt=float(self.barThicknessSpin.value()),
                show_label=self.barLabelCheck.isChecked(),
                font_size_pt=font,
            )
        if self.legendCheck.isChecked():
            spec.legend = LegendSpec(font_size_pt=font)
        if self.colorBarCheck.isChecked():
            spec.colorbar = ColorBarSpec(font_size_pt=font)
        return spec

    # -- preview ------------------------------------------------------------

    def schedulePreview(self, *_args) -> None:
        self._syncEnabled()
        self._previewTimer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self.updatePreview()

    def updatePreview(self) -> None:
        self._previewTimer.stop()
        try:
            spec = self.buildSpec()
            layout = compute_layout(spec)
        except (CaptureError, ValueError) as exc:
            self.previewLabel.setPixmap(QtGui.QPixmap())
            self.previewLabel.setText(str(exc))
            self.summaryLabel.setText("")
            self.exportButton.setEnabled(False)
            return
        self.exportButton.setEnabled(True)
        width_mm = layout.width_pt / POINTS_PER_INCH * MM_PER_INCH
        height_mm = layout.height_pt / POINTS_PER_INCH * MM_PER_INCH
        pixels_w, pixels_h = layout.raster_size()
        parts = [f"{width_mm:.1f} × {height_mm:.1f} mm"]
        if self.currentFormat() in ("png", "tiff"):
            parts.append(f"{pixels_w} × {pixels_h} px")
        else:
            parts.append(f"image {layout.image_cols} × {layout.image_rows} px embedded")
        if spec.scale_bar is not None:
            length = scale_bar_length(spec)
            if length > 0:
                parts.append(f"scale bar {length:g} {display_unit(spec.unit)}")
        if spec.unit == "px":
            parts.append("no calibration: lengths in pixels")
        self.summaryLabel.setText(" · ".join(parts))
        width_available = max(1, min(PREVIEW_WIDTH_PX, self.previewLabel.width() or PREVIEW_WIDTH_PX))
        dpi = width_available / (layout.width_pt / POINTS_PER_INCH)
        if layout.height_pt / POINTS_PER_INCH * dpi > PREVIEW_MAX_HEIGHT_PX:
            dpi = PREVIEW_MAX_HEIGHT_PX / (layout.height_pt / POINTS_PER_INCH)
        try:
            pixels = rasterize(spec, dpi)
        except Exception as exc:  # noqa: BLE001 - the preview must not break the dialog
            self._logger.debug("Preview failed: %s", exc)
            self.previewLabel.setText("No preview")
            return
        pixels = np.ascontiguousarray(pixels)
        image = QtGui.QImage(pixels.data, pixels.shape[1], pixels.shape[0],
                             4 * pixels.shape[1], QtGui.QImage.Format_RGBA8888).copy()
        self.previewLabel.setPixmap(QtGui.QPixmap.fromImage(image))
        # Tall enough for the whole thumbnail: a clipped preview hides exactly
        # the corners where the scale bar and the channel names sit.
        self.previewLabel.setMinimumHeight(image.height())

    # -- export -------------------------------------------------------------

    def defaultFileName(self) -> str:
        result = self._resultProvider()
        name = str(getattr(result, "name", "") or "figure")
        safe = "".join(ch if ch.isalnum() or ch in "-_. " else "_" for ch in name).strip() or "figure"
        return safe + FORMAT_SUFFIXES[self.currentFormat()]

    def exportTo(self, path) -> Path:
        """Write the figure to ``path`` in the selected format; returns the path."""
        fmt = self.currentFormat()
        path = Path(path)
        allowed = {FORMAT_SUFFIXES[fmt]} | ({".tif", ".tiff"} if fmt == "tiff" else set())
        if path.suffix.lower() not in allowed:
            path = path.with_suffix(FORMAT_SUFFIXES[fmt])
        written = export_figure(self.buildSpec(), path, fmt)
        self.summaryLabel.setText(f"Saved {written.name}")
        self.sigExported.emit(str(written))
        return written

    def exportInteractive(self) -> None:
        fmt = self.currentFormat()
        start = os.path.join(self._folder, self.defaultFileName()) if self._folder else self.defaultFileName()
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export figure", start, FORMAT_FILTERS[fmt])
        if not path:
            return
        self._folder = str(Path(path).parent)
        try:
            self.exportTo(path)
        except Exception as exc:  # noqa: BLE001 - shown to the user, not swallowed
            self._logger.error("Could not export the figure: %s", exc)
            QtWidgets.QMessageBox.warning(self, "Export figure", f"Could not export the figure:\n{describeError(exc)}")


#: One dialog per viewer, so options survive closing and reopening it.
_DIALOGS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def showFigureExportDialog(viewer, *, resultProvider=None, parent=None) -> FigureExportDialog:
    """Open (or raise) the export dialog of ``viewer``."""
    dialog = None
    try:
        dialog = _DIALOGS.get(viewer)
    except TypeError:
        dialog = None
    if dialog is None:
        dialog = FigureExportDialog(viewer, resultProvider=resultProvider, parent=parent)
        try:
            _DIALOGS[viewer] = dialog
        except TypeError:
            pass
    elif resultProvider is not None:
        dialog._resultProvider = resultProvider
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    dialog.updatePreview()
    return dialog


__all__ = ["ColorButton", "FigureExportDialog", "showFigureExportDialog"]
