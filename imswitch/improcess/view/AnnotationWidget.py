"""The Annotations panel: text, arrows, shapes and scale bars for figures.

Top to bottom, in the order of the work: a toolbar of drawing tools (and
undo/redo), a style bar that sets the colour, line width, font size, fill and
plane of the next item (and of the selected items), the list of items, an
edit box for the selected item's text or scale-bar length, and the item and
file actions -- including *Export figure…*.

Annotations belong to the selected result, are kept in its physical units,
travel with it when it is saved (HDF5/Zarr/TIFF metadata) and can be saved
and loaded on their own as JSON. They are never ROIs: the ROI manager and
every measurement ignore them.

The layout fits a 340 px dock: icon buttons with tooltips and accessible
names, a flow layout that wraps.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from qtpy import QtCore, QtGui, QtWidgets

from imswitch.imcommon.model.errortext import describeError
from imswitch.imcommon.model import initLogger
from imswitch.imcommon.view.brand import instrumentIcon
from imswitch.improcess.controller.AnnotationLayerSync import (
    PLANE_ALL,
    PLANE_THIS,
    AnnotationLayerSync,
)
from imswitch.improcess.model.annotations import (
    ARROW,
    AUTO_ARROW_HEAD_PT,
    ELLIPSE,
    LINE,
    MAX_ARROW_HEAD_PT,
    MAX_FONT_SIZE_PT,
    MIN_FONT_SIZE_PT,
    POLYLINE,
    RECTANGLE,
    MAX_SCALEBAR_THICKNESS_PT,
    MIN_SCALEBAR_THICKNESS_PT,
    SCALEBAR,
    TEXT,
    AnnotationSet,
    annotations_of,
    attach_annotations,
    display_unit,
)
from imswitch.improcess.model.figure_export import arrow_head_size
from imswitch.improcess.view.FigureExportDialog import ColorButton, showFigureExportDialog
from imswitch.improcess.view.icons import namedIcon
from imswitch.improcess.view.toolbar_tools import FlowLayout, iconToolButton, toolGroup

PANEL_WIDTH_PX = 340
MIN_LINE_WIDTH_PT = 0.25
MAX_LINE_WIDTH_PT = 20.0
#: Sizes are typed to a hundredth of a point (0.25 pt is a common hairline).
STYLE_DECIMALS = 2
LINE_WIDTH_STEP_PT = 0.25
FONT_STEP_PT = 1.0
ARROW_HEAD_STEP_PT = 0.5
#: What an arrowhead spin box shows at 0, where the size follows the line.
AUTO_TEXT = "Auto"
PERCENT = 100
LIST_MIN_HEIGHT_PX = 120
JSON_FILTER = "Annotations (*.json)"
COLOR_SWATCH_PX = 10
#: Space before a style-bar label, so it reads with its own box.
LABEL_GAP_PX = 4

#: ``(kind or None for select, qtawesome icon, accessible text, tooltip)``.
TOOLS = (
    (None, "mdi6.cursor-default-outline", "Select",
     "Select, move and resize annotations (napari's select tool)"),
    (TEXT, "mdi6.format-text", "Text", "Add a text label in the middle of the view"),
    (ARROW, "mdi6.arrow-top-right", "Arrow", "Draw an arrow: drag from the tail to the tip"),
    (LINE, "mdi6.vector-line", "Line", "Draw a straight line"),
    (RECTANGLE, "mdi6.rectangle-outline", "Rectangle", "Draw a rectangle"),
    (ELLIPSE, "mdi6.ellipse-outline", "Ellipse", "Draw an ellipse or circle"),
    (POLYLINE, "mdi6.gesture", "Freehand", "Draw a freehand line: hold the mouse button and drag"),
    (SCALEBAR, "mdi6.ruler", "Scale bar",
     "Place a scale bar (a round length, bottom right of the view); drag to move it"),
)


class _AutoSizeSpin(QtWidgets.QDoubleSpinBox):
    """A size in points whose lowest value, 0, means automatic.

    Stepping away from automatic starts at the automatic size (``autoValue``)
    instead of at the bottom of the range, so one click on the arrow makes the
    head a little larger or smaller than it is.
    """

    def __init__(self, autoValue, parent=None):
        super().__init__(parent)
        self._autoValue = autoValue
        self.setSpecialValueText(AUTO_TEXT)

    def stepBy(self, steps: int) -> None:
        if self.value() == self.minimum() and steps:
            start = float(self._autoValue())
            self.setValue(max(start + steps * self.singleStep(), self.singleStep()))
            return
        # Stepping down stops at the smallest size, not at automatic.
        if steps < 0 and self.value() + steps * self.singleStep() <= self.minimum():
            self.setValue(min(self.value(), self.singleStep()))
            return
        super().stepBy(steps)


def _spin(minimum, maximum, value, suffix, tooltip, step=1.0, spin=None):
    spin = spin if spin is not None else QtWidgets.QDoubleSpinBox()
    spin.setDecimals(STYLE_DECIMALS)
    spin.setRange(minimum, maximum)
    spin.setSingleStep(step)
    spin.setValue(value)
    spin.setSuffix(suffix)
    spin.setToolTip(tooltip)
    spin.setAccessibleName(tooltip)
    spin.setKeyboardTracking(False)
    return spin


def _icon(name: str, owner=None) -> QtGui.QIcon:
    """A Midnight Porcelain symbol (``"trash"``) or a qtawesome name
    (``"mdi6.ruler"``) for the shapes that have no symbol of their own."""
    return namedIcon(name, owner=owner) if "." in name else instrumentIcon(name)


class AnnotationWidget(QtWidgets.QWidget):
    """Annotate the displayed result for figures."""

    def __init__(self, napariViewer, parent=None, *, schedule=None):
        super().__init__(parent)
        self._logger = initLogger(self, tryInheritParent=False)
        self._viewer = napariViewer
        self._result = None
        self._allResults: list = []
        self._copySource = None
        self._updatingList = False
        if schedule is None:
            def schedule(function):
                QtCore.QTimer.singleShot(0, function)
        self.sync = AnnotationLayerSync(napariViewer, schedule=schedule)
        self.sync.add_listener(self._refreshList)
        self.sync.add_selection_listener(self._reflectLayerSelection)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        # -- tools -------------------------------------------------------------
        self.toolButtons: dict = {}
        self._toolGroup = QtWidgets.QButtonGroup(self)
        self._toolGroup.setExclusive(True)
        buttons = []
        for kind, icon, text, tooltip in TOOLS:
            button = iconToolButton(_icon(icon, self), tooltip, text=text,
                                    checkable=kind not in (TEXT, SCALEBAR), parent=self)
            button.clicked.connect(lambda _checked=False, k=kind: self._toolClicked(k))
            if button.isCheckable():
                self._toolGroup.addButton(button)
            self.toolButtons[kind] = button
            buttons.append(button)
        self.undoButton = iconToolButton(_icon("undo", self), "Undo the last change",
                                         text="Undo", parent=self)
        self.redoButton = iconToolButton(_icon("redo", self), "Redo",
                                         text="Redo", parent=self)
        self.undoButton.clicked.connect(self.sync.undo)
        self.redoButton.clicked.connect(self.sync.redo)
        toolRow = FlowLayout()
        toolRow.addWidget(toolGroup(*buttons[:4], parent=self))
        toolRow.addWidget(toolGroup(*buttons[4:], parent=self))
        toolRow.addWidget(toolGroup(self.undoButton, self.redoButton, parent=self))
        layout.addLayout(toolRow)

        # -- style bar ---------------------------------------------------------
        style = self.sync.default_style
        self.colorButton = ColorButton(style.color, "Colour")
        self.colorButton.setToolTip("Colour of the next item and of the selected items")
        self.lineWidthSpin = _spin(MIN_LINE_WIDTH_PT, MAX_LINE_WIDTH_PT, style.line_width_pt,
                                   " pt", "Line width in the exported figure",
                                   step=LINE_WIDTH_STEP_PT)
        self.headLengthSpin = _spin(
            AUTO_ARROW_HEAD_PT, MAX_ARROW_HEAD_PT, style.head_length_pt, " pt",
            "Length of an arrowhead, tip to base, in the exported figure "
            f"(0 = {AUTO_TEXT}: follows the line width)",
            step=ARROW_HEAD_STEP_PT, spin=_AutoSizeSpin(lambda: self._autoHeadSize()[0]))
        self.headWidthSpin = _spin(
            AUTO_ARROW_HEAD_PT, MAX_ARROW_HEAD_PT, style.head_width_pt, " pt",
            "Width of an arrowhead across its base, in the exported figure "
            f"(0 = {AUTO_TEXT}: follows its length)",
            step=ARROW_HEAD_STEP_PT, spin=_AutoSizeSpin(lambda: self._autoHeadSize()[1]))
        self.barThicknessSpin = _spin(
            MIN_SCALEBAR_THICKNESS_PT, MAX_SCALEBAR_THICKNESS_PT,
            self.sync.default_scalebar_thickness_pt, " pt",
            "Thickness of a scale bar in the exported figure (selected bar and next ones)")
        self.fontSpin = _spin(MIN_FONT_SIZE_PT, MAX_FONT_SIZE_PT, style.font_size_pt, " pt",
                              "Font size in the exported figure", step=FONT_STEP_PT)
        self.fillCheck = QtWidgets.QCheckBox("Fill")
        self.fillCheck.setToolTip("Fill rectangles, ellipses and closed shapes")
        self.fillOpacitySpin = QtWidgets.QSpinBox()
        self.fillOpacitySpin.setRange(0, PERCENT)
        self.fillOpacitySpin.setValue(int(round(style.fill_opacity * PERCENT)))
        self.fillOpacitySpin.setSuffix(" %")
        self.fillOpacitySpin.setToolTip("Opacity of the fill")
        self.fillOpacitySpin.setAccessibleName("Fill opacity")
        self.planeCombo = QtWidgets.QComboBox()
        self.planeCombo.addItem("All planes", PLANE_ALL)
        self.planeCombo.addItem("This plane", PLANE_THIS)
        self.planeCombo.setToolTip(
            "Show new items on every plane of a stack, or only on the plane shown now")
        self.planeCombo.setAccessibleName("Planes")
        styleRow = FlowLayout()
        lineLabel = QtWidgets.QLabel("Line")
        lineLabel.setBuddy(self.lineWidthSpin)
        fontLabel = QtWidgets.QLabel("Font")
        fontLabel.setBuddy(self.fontSpin)
        for label in (lineLabel, fontLabel):
            label.setContentsMargins(LABEL_GAP_PX, 0, 0, 0)
        barLabel = QtWidgets.QLabel("Bar")
        barLabel.setBuddy(self.barThicknessSpin)
        barLabel.setContentsMargins(LABEL_GAP_PX, 0, 0, 0)
        styleRow.addWidget(toolGroup(self.colorButton, lineLabel, self.lineWidthSpin,
                                     fontLabel, self.fontSpin, parent=self))
        headLabel = QtWidgets.QLabel("Head")
        headLabel.setBuddy(self.headLengthSpin)
        headLabel.setContentsMargins(LABEL_GAP_PX, 0, 0, 0)
        headLabel.setToolTip("Arrowhead: length and width")
        styleRow.addWidget(toolGroup(headLabel, self.headLengthSpin, self.headWidthSpin, parent=self))
        styleRow.addWidget(toolGroup(barLabel, self.barThicknessSpin, parent=self))
        styleRow.addWidget(toolGroup(self.fillCheck, self.fillOpacitySpin, self.planeCombo, parent=self))
        layout.addLayout(styleRow)
        self.colorButton.sigColorChanged.connect(lambda c: self._styleChanged(color=c))
        self.lineWidthSpin.valueChanged.connect(lambda v: self._styleChanged(line_width_pt=float(v)))
        self.fontSpin.valueChanged.connect(lambda v: self._styleChanged(font_size_pt=float(v)))
        self.headLengthSpin.valueChanged.connect(
            lambda v: self._styleChanged(head_length_pt=float(v)))
        self.headWidthSpin.valueChanged.connect(
            lambda v: self._styleChanged(head_width_pt=float(v)))
        self.barThicknessSpin.valueChanged.connect(self._barThicknessChanged)
        self.fillCheck.toggled.connect(lambda v: self._styleChanged(fill=bool(v)))
        self.fillCheck.toggled.connect(self.fillOpacitySpin.setEnabled)
        self.fillOpacitySpin.setEnabled(style.fill)
        self.fillOpacitySpin.valueChanged.connect(
            lambda v: self._styleChanged(fill_opacity=float(v) / PERCENT))
        self.planeCombo.currentIndexChanged.connect(self._planeModeChanged)

        # -- status and the same-grid hint -------------------------------------
        self.statusLabel = QtWidgets.QLabel("No result selected")
        self.statusLabel.setWordWrap(True)
        layout.addWidget(self.statusLabel)
        hintRow = QtWidgets.QHBoxLayout()
        self.copyHintLabel = QtWidgets.QLabel("")
        self.copyHintLabel.setWordWrap(True)
        self.copyButton = QtWidgets.QPushButton("Copy", icon=instrumentIcon('duplicate'))
        self.copyButton.setToolTip("Copy those annotations onto this result")
        self.copyButton.clicked.connect(self._copyFromSameGrid)
        hintRow.addWidget(self.copyHintLabel, 1)
        hintRow.addWidget(self.copyButton)
        self._hintHost = QtWidgets.QWidget()
        self._hintHost.setLayout(hintRow)
        hintRow.setContentsMargins(0, 0, 0, 0)
        self._hintHost.hide()
        layout.addWidget(self._hintHost)

        # -- list --------------------------------------------------------------
        self.itemList = QtWidgets.QTreeWidget()
        self.itemList.setColumnCount(2)
        self.itemList.setHeaderLabels(["Item", "Shown on"])
        self.itemList.setRootIsDecorated(False)
        self.itemList.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.itemList.setMinimumHeight(LIST_MIN_HEIGHT_PX)
        self.itemList.setToolTip("Tick to show, untick to hide; the last item is drawn on top")
        self.itemList.header().setStretchLastSection(False)
        self.itemList.header().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self.itemList.header().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.itemList.itemSelectionChanged.connect(self._listSelectionChanged)
        self.itemList.itemChanged.connect(self._itemChanged)
        layout.addWidget(self.itemList, 1)

        editRow = QtWidgets.QHBoxLayout()
        self.editLabel = QtWidgets.QLabel("Text")
        self.editField = QtWidgets.QLineEdit()
        self.editField.setPlaceholderText("Select a text or scale bar")
        self.editField.setToolTip("Text of the selected label, or length of the selected scale bar")
        self.editField.setAccessibleName("Text or length of the selected item")
        self.editField.editingFinished.connect(self._applyEdit)
        editRow.addWidget(self.editLabel)
        editRow.addWidget(self.editField, 1)
        layout.addLayout(editRow)

        # -- item and file actions ---------------------------------------------
        def action(icon, text, tooltip, slot):
            button = iconToolButton(_icon(icon, self), tooltip, text=text, parent=self)
            button.clicked.connect(lambda _checked=False: slot())
            return button

        self.duplicateButton = action("duplicate", "Duplicate", "Duplicate the selected items",
                                      self._duplicate)
        self.upButton = action("mdi6.arrow-up", "Move up", "Draw the selected items later (on top)",
                               lambda: self._move(+1))
        self.downButton = action("mdi6.arrow-down", "Move down", "Draw the selected items earlier",
                                 lambda: self._move(-1))
        self.planeButton = action("mdi6.layers-outline", "Plane",
                                  "Switch the selected items between this plane only and all planes",
                                  self._togglePlane)
        self.deleteButton = action("trash", "Delete", "Delete the selected items",
                                   self._delete)
        self.clearButton = action("clear", "Clear all",
                                  "Delete every annotation of this result (Undo brings them back)",
                                  self.sync.clear)
        self.saveButton = action("save", "Save annotations",
                                 "Save annotations… as a JSON file, to reuse them on another image",
                                 self.saveAnnotationsInteractive)
        self.loadButton = action("open-folder", "Load annotations",
                                 "Load annotations… from a JSON file (replaces these; Undo restores)",
                                 self.loadAnnotationsInteractive)
        self.exportButton = action("export", "Export figure",
                                   "Export figure… with these annotations (SVG, PDF, PNG, TIFF)",
                                   self.openExportDialog)
        actionRow = FlowLayout()
        actionRow.addWidget(toolGroup(self.duplicateButton, self.upButton, self.downButton,
                                      self.planeButton, self.deleteButton, parent=self))
        actionRow.addWidget(toolGroup(self.clearButton, self.saveButton, self.loadButton, parent=self))
        actionRow.addWidget(toolGroup(self.exportButton, parent=self))
        layout.addLayout(actionRow)

        self._refreshList()

    # -- result following ---------------------------------------------------

    def setCurrentResult(self, result) -> None:
        """Show the annotations of ``result`` (called when the selection moves)."""
        self._result = result
        annotations = annotations_of(result) if self._resultHasImage(result) else None
        self.sync.attach(annotations)
        self._updateCopyHint()

    def setAvailableResults(self, results, selected=None) -> None:
        self._allResults = [entry[1] if isinstance(entry, tuple) else entry for entry in (results or [])]
        self._updateCopyHint()

    @staticmethod
    def _resultHasImage(result) -> bool:
        data = getattr(result, "data", None)
        return result is not None and len(getattr(data, "shape", ()) or ()) >= 2

    def currentResult(self):
        return self._result

    def _updateCopyHint(self) -> None:
        self._copySource = None
        current = self.sync.annotations
        if current is not None and len(current) == 0 and self._result is not None:
            space = getattr(self._result, "coordinate_space_uid", None)
            for other in self._allResults:
                if other is self._result or not space:
                    continue
                if getattr(other, "coordinate_space_uid", None) != space:
                    continue
                theirs = annotations_of(other, create=False)
                if theirs is not None and len(theirs):
                    self._copySource = other
                    break
        if self._copySource is not None:
            self.copyHintLabel.setText(
                f"“{getattr(self._copySource, 'name', 'another result')}” on the same pixel "
                f"grid has {len(annotations_of(self._copySource, create=False))} annotation(s).")
        self._hintHost.setVisible(self._copySource is not None)

    def _copyFromSameGrid(self) -> None:
        source = annotations_of(self._copySource, create=False) if self._copySource else None
        if source is not None:
            self.sync.replace_all(source.copy())
        self._updateCopyHint()

    # -- tools and style ----------------------------------------------------

    def _toolClicked(self, kind) -> None:
        if self.sync.annotations is None:
            self.statusLabel.setText("Select an image result to annotate")
            return
        if kind == TEXT:
            item = self.sync.add_text()
            if item is not None:
                self._selectRows([item.id])
                self.editField.setFocus()
                self.editField.selectAll()
            return
        if kind == SCALEBAR:
            item = self.sync.add_scale_bar()
            if item is not None:
                self._selectRows([item.id])
            # Scale bars can also be drawn: the line tool, as a scale bar.
            self.sync.pending_kind = SCALEBAR
            return
        self.sync.set_tool(kind)

    def _styleChanged(self, **changes) -> None:
        style = self.sync.default_style
        for key, value in changes.items():
            setattr(style, key, value)
        ids = self.selectedIds()
        if ids:
            self.sync.apply_style(ids, **changes)

    def _autoHeadSize(self) -> tuple[float, float]:
        """``(length, width)`` an arrowhead has now where a box says Auto."""
        style = self.sync.default_style
        length, _width = arrow_head_size(style.line_width_pt, style.head_length_pt)
        return arrow_head_size(style.line_width_pt, length)

    def _showStyle(self, item) -> None:
        """Show ``item``'s style in the style bar; it becomes the next item's.

        Nothing is edited: the boxes are set without their signals.
        """
        style = item.style
        self.sync.default_style = copy.deepcopy(style)
        widgets = (self.colorButton, self.lineWidthSpin, self.fontSpin, self.fillCheck,
                   self.fillOpacitySpin, self.headLengthSpin, self.headWidthSpin)
        blocked = [widget.blockSignals(True) for widget in widgets]
        try:
            self.colorButton.setColor(style.color)
            self.lineWidthSpin.setValue(float(style.line_width_pt))
            self.fontSpin.setValue(float(style.font_size_pt))
            self.fillCheck.setChecked(bool(style.fill))
            self.fillOpacitySpin.setValue(int(round(style.fill_opacity * PERCENT)))
            self.headLengthSpin.setValue(float(style.head_length_pt))
            self.headWidthSpin.setValue(float(style.head_width_pt))
        finally:
            for widget, was in zip(widgets, blocked):
                widget.blockSignals(was)
        self.fillOpacitySpin.setEnabled(bool(style.fill))

    def _barThicknessChanged(self, value) -> None:
        """The thickness of the selected scale bars, and of the next one."""
        self.sync.default_scalebar_thickness_pt = float(value)
        annotations = self.sync.annotations
        ids = [item_id for item_id in self.selectedIds()
               if annotations is not None and annotations.find(item_id) is not None
               and annotations.find(item_id).kind == SCALEBAR]
        if ids:
            self.sync.apply_style(ids, thickness_pt=float(value))

    def _planeModeChanged(self, _index=None) -> None:
        self.sync.plane_mode = str(self.planeCombo.currentData())

    # -- list ---------------------------------------------------------------

    def _refreshList(self) -> None:
        annotations = self.sync.annotations
        selected = set(self.selectedIds())
        items = list(reversed(annotations.items)) if annotations is not None else []  # top first
        current = [str(self.itemList.topLevelItem(i).data(0, QtCore.Qt.UserRole))
                   for i in range(self.itemList.topLevelItemCount())]
        self._updatingList = True
        try:
            if current != [item.id for item in items]:
                # Rebuilt only when the items or their order changed; a
                # visibility tick is answered in place, never by deleting the
                # row whose signal is being handled.
                self.itemList.clear()
                for item in items:
                    row = QtWidgets.QTreeWidgetItem(["", ""])
                    row.setData(0, QtCore.Qt.UserRole, item.id)
                    row.setFlags(row.flags() | QtCore.Qt.ItemIsUserCheckable)
                    self.itemList.addTopLevelItem(row)
            unit = annotations.unit if annotations is not None else "px"
            for index, item in enumerate(items):
                row = self.itemList.topLevelItem(index)
                row.setText(0, item.summary(unit))
                row.setText(1, item.plane_text())
                row.setCheckState(0, QtCore.Qt.Checked if item.visible else QtCore.Qt.Unchecked)
                swatch = QtGui.QPixmap(COLOR_SWATCH_PX, COLOR_SWATCH_PX)
                swatch.fill(QtGui.QColor(item.style.color))
                row.setIcon(0, QtGui.QIcon(swatch))
                row.setToolTip(0, f"{item.summary(unit)} — colour {item.style.color}")
                row.setSelected(item.id in selected)
        finally:
            self._updatingList = False
        self._updateStatus()
        self._updateButtons()
        self._updateEditField()

    def _updateStatus(self) -> None:
        annotations = self.sync.annotations
        if annotations is None:
            self.statusLabel.setText("No image result selected")
            return
        name = getattr(self._result, "name", "result")
        unit = display_unit(annotations.unit)
        text = f"{name} · {len(annotations)} item(s) · positions in {unit}"
        if unit == "px":
            text += " (no calibration)"
        if not self.sync.axes_match():
            axes = "-".join(annotations.plane_axes)
            text += f" · drawn on the {axes} plane; switch the view back to edit them"
        self.statusLabel.setText(text)

    def _updateButtons(self) -> None:
        has_set = self.sync.annotations is not None
        has_items = has_set and len(self.sync.annotations) > 0
        has_selection = bool(self.selectedIds())
        for button in self.toolButtons.values():
            button.setEnabled(has_set)
        self.undoButton.setEnabled(self.sync.can_undo())
        self.redoButton.setEnabled(self.sync.can_redo())
        for button in (self.duplicateButton, self.upButton, self.downButton,
                       self.planeButton, self.deleteButton):
            button.setEnabled(has_selection)
        self.clearButton.setEnabled(has_items)
        self.saveButton.setEnabled(has_items)
        self.loadButton.setEnabled(has_set)

    def selectedIds(self) -> list[str]:
        return [str(row.data(0, QtCore.Qt.UserRole)) for row in self.itemList.selectedItems()]

    def _selectRows(self, ids) -> None:
        self.sync.select_ids(ids)
        self._reflectLayerSelection(ids)

    def _reflectLayerSelection(self, ids) -> None:
        # A shape being dragged has no annotation id until release. Echoing
        # these ids to napari would deselect that shape during mouse-down.
        wanted = set(ids)
        self._updatingList = True
        try:
            for index in range(self.itemList.topLevelItemCount()):
                row = self.itemList.topLevelItem(index)
                row.setSelected(str(row.data(0, QtCore.Qt.UserRole)) in wanted)
        finally:
            self._updatingList = False
        self._updateButtons()
        self._updateEditField()

    def _listSelectionChanged(self) -> None:
        if self._updatingList:
            return
        self.sync.select_ids(self.selectedIds())
        self._updateButtons()
        self._updateEditField()

    def _itemChanged(self, row, column) -> None:
        if self._updatingList or column != 0:
            return
        item_id = str(row.data(0, QtCore.Qt.UserRole))
        self.sync.set_visible(item_id, row.checkState(0) == QtCore.Qt.Checked)

    def _selectedItem(self):
        ids = self.selectedIds()
        if len(ids) != 1 or self.sync.annotations is None:
            return None
        return self.sync.annotations.find(ids[0])

    def _updateEditField(self) -> None:
        item = self._selectedItem()
        if item is not None:
            self._showStyle(item)
        if item is not None and item.kind == SCALEBAR:
            # Show the selected bar's own thickness without editing it.
            blocked = self.barThicknessSpin.blockSignals(True)
            self.barThicknessSpin.setValue(float(item.thickness_pt))
            self.barThicknessSpin.blockSignals(blocked)
        editable = item is not None and item.kind in (TEXT, SCALEBAR)
        self.editField.setEnabled(editable)
        if not editable:
            self.editLabel.setText("Text")
            self.editField.clear()
            return
        if item.kind == TEXT:
            self.editLabel.setText("Text")
            self.editField.setText(item.text)
        else:
            self.editLabel.setText(f"Length ({display_unit(self.sync.annotations.unit)})")
            self.editField.setText(f"{item.length:g}")

    def _applyEdit(self) -> None:
        item = self._selectedItem()
        if item is None:
            return
        value = self.editField.text()
        if item.kind == TEXT and value != item.text:
            self.sync.set_text(item.id, value)
        elif item.kind == SCALEBAR:
            try:
                length = float(value.replace(",", "."))
            except ValueError:
                self._updateEditField()
                return
            if length > 0 and length != item.length:
                self.sync.set_length(item.id, length)
        self._selectRows([item.id])

    # -- item actions -------------------------------------------------------

    def _duplicate(self) -> None:
        new_ids = self.sync.duplicate(self.selectedIds())
        self._selectRows(new_ids)

    def _move(self, step: int) -> None:
        ids = self.selectedIds()
        self.sync.move(ids, step)
        self._selectRows(ids)

    def _togglePlane(self) -> None:
        ids = self.selectedIds()
        items = [self.sync.annotations.find(i) for i in ids]
        all_planes = all(item is not None and item.plane is None for item in items)
        self.sync.set_plane(ids, this_plane=all_planes)
        self._selectRows(ids)

    def _delete(self) -> None:
        self.sync.remove(self.selectedIds())

    # -- files --------------------------------------------------------------

    def saveAnnotations(self, path) -> Path:
        path = Path(path)
        if path.suffix.lower() != ".json":
            path = path.with_suffix(".json")
        path.write_text(self.sync.annotations.to_json(indent=2), encoding="utf-8")
        return path

    def loadAnnotations(self, path) -> None:
        loaded = AnnotationSet.from_json(Path(path).read_text(encoding="utf-8"))
        self.sync.replace_all(loaded)

    def saveAnnotationsInteractive(self) -> None:
        if self.sync.annotations is None:
            return
        name = str(getattr(self._result, "name", "") or "annotations")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save annotations", f"{name}.annotations.json", JSON_FILTER)
        if path:
            try:
                self.saveAnnotations(path)
            except OSError as exc:
                QtWidgets.QMessageBox.warning(self, "Save annotations", describeError(exc, "Save annotations"))

    def loadAnnotationsInteractive(self) -> None:
        if self.sync.annotations is None:
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load annotations", "", JSON_FILTER)
        if not path:
            return
        try:
            self.loadAnnotations(path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            QtWidgets.QMessageBox.warning(self, "Load annotations",
                                          f"Could not load the annotations:\n{exc}")

    def openExportDialog(self):
        return showFigureExportDialog(self._viewer, resultProvider=self.currentResult,
                                      parent=self.window())

    def attachAnnotationSet(self, annotations: AnnotationSet) -> None:
        """Give the current result ``annotations`` (used by tests and scripts)."""
        if self._result is not None:
            attach_annotations(self._result, annotations)
        self.sync.attach(annotations)


__all__ = ["AnnotationWidget", "PANEL_WIDTH_PX"]
